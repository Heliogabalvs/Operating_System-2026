"""模拟磁盘文件系统：超级块、位图、目录、链接分配。"""
import os
import struct
import threading
import time

from . import config as C

MAGIC = b"OSSIM001"
SUPER_FMT = "<8sIIIIIIII"
SUPER_SIZE = struct.calcsize(SUPER_FMT)
ENTRY_FMT = "<32sIIIqI8x"
ENTRY_SIZE = struct.calcsize(ENTRY_FMT)
LINK_FMT = "<60sI"
LINK_SIZE = struct.calcsize(LINK_FMT)


def entry_pack(name, start, count, size, created, used=1):
    """把一条目录项打包成 64 字节：文件名转 UTF-8 截到 32 B，其余字段按 struct 格式写入。"""
    nb = name.encode("utf-8")[:32]
    return struct.pack(ENTRY_FMT, nb, start, count, size, int(created), used)


def entry_unpack(raw):
    """把 64 字节目录块解成目录项 dict；used 为 0（空项）或长度不足时返回 None。"""
    if len(raw) < ENTRY_SIZE:
        return None
    name, start, count, size, created, used = struct.unpack(ENTRY_FMT, raw[:ENTRY_SIZE])
    if used == 0:
        return None
    name = name.split(b"\x00", 1)[0].decode("utf-8", errors="replace")
    return {"name": name, "start": start, "count": count, "size": size, "created": created, "used": used}


def link_pack(chunk, next_block):
    """把数据块内容与下一块号打包成 64 字节：前 60 B 为数据（补零），后 4 B 为 next。"""
    return struct.pack(LINK_FMT, chunk[:C.DATA_PER_BLOCK].ljust(C.DATA_PER_BLOCK, b"\x00"), next_block)


def link_unpack(raw):
    """把 64 字节的链接块解包成 (60 B 数据, 下一块号)。"""
    data, nxt = struct.unpack(LINK_FMT, raw[:LINK_SIZE])
    return data, nxt


class DiskFileSystem:
    def __init__(self, io):
        """初始化磁盘文件系统：保存 DiskIO 与锁，建位图与目录数组，然后从盘上加载或格式化。"""
        self.io = io
        self.lock = threading.RLock()
        self.bitmap = bytearray(C.DISK_BYTES // 8)
        self.dir = [None] * C.DIR_ENTRIES
        self.owner = {}
        self._load_or_format()

    # ---------- 格式化与加载 ----------
    def _format(self):
        """格式化一块新盘：写超级块，把元数据区 0–34 与交换区 960–1023 置为已用，清空目录与交换区。"""
        self.io.preallocate(C.DISK_BYTES)
        super_raw = struct.pack(
            SUPER_FMT, MAGIC, C.BLOCK_SIZE, C.TOTAL_BLOCKS, C.DATA_START,
            C.SWAP_START, C.SWAP_BLOCKS, C.DIR_START, C.DIR_ENTRIES, C.DATA_PER_BLOCK,
        )
        self.io.write_block(C.SUPER_BLOCK, super_raw)
        self.bitmap = bytearray(C.DISK_BYTES // 8)
        for b in range(C.DATA_START):
            self._bit_set(b, True)
        for b in range(C.SWAP_START, C.SWAP_START + C.SWAP_BLOCKS):
            self._bit_set(b, True)
        self._save_bitmap()
        zero = b"\x00" * C.BLOCK_SIZE
        for i in range(C.DIR_ENTRIES):
            self.io.write_block(C.DIR_START + i, zero)
        for b in range(C.SWAP_START, C.SWAP_START + C.SWAP_BLOCKS):
            self.io.write_block(b, zero)
        self.dir = [None] * C.DIR_ENTRIES
        self.owner = {}

    def _load_or_format(self):
        """读超级块并校验；不匹配就调用 _format 重新格式化，匹配就加载位图与目录项并重建 owner。"""
        raw = self.io.read_block(C.SUPER_BLOCK)
        expected = (
            MAGIC, C.BLOCK_SIZE, C.TOTAL_BLOCKS, C.DATA_START,
            C.SWAP_START, C.SWAP_BLOCKS, C.DIR_START, C.DIR_ENTRIES, C.DATA_PER_BLOCK,
        )
        ok = False
        if len(raw) >= SUPER_SIZE:
            try:
                ok = struct.unpack(SUPER_FMT, raw[:SUPER_SIZE]) == expected
            except struct.error:
                ok = False
        if not ok:
            self._format()
            return
        b1 = self.io.read_block(C.BITMAP_BLOCKS[0])
        b2 = self.io.read_block(C.BITMAP_BLOCKS[1])
        self.bitmap = bytearray(b1 + b2)
        self.dir = [None] * C.DIR_ENTRIES
        for i in range(C.DIR_ENTRIES):
            self.dir[i] = entry_unpack(self.io.read_block(C.DIR_START + i))
        self.owner = {}
        self._rebuild_owner()

    # ---------- 位图 ----------
    def _bit_get(self, block):
        """读取位图中第 block 位的值（True 表示该块已占用）。"""
        return bool(self.bitmap[block // 8] & (1 << (block % 8)))

    def _bit_set(self, block, value):
        """把位图中第 block 位设为 value（占用 / 空闲）。"""
        byte = block // 8
        mask = 1 << (block % 8)
        if value:
            self.bitmap[byte] |= mask
        else:
            self.bitmap[byte] &= (0xFF ^ mask)

    def _save_bitmap(self):
        """把 1024 位位图写回 1–2 号两个盘块。"""
        self.io.write_block(C.BITMAP_BLOCKS[0], bytes(self.bitmap[0:C.BLOCK_SIZE]))
        self.io.write_block(C.BITMAP_BLOCKS[1], bytes(self.bitmap[C.BLOCK_SIZE:C.BLOCK_SIZE * 2]))

    def alloc_block(self):
        """从数据区 35–959 顺序扫描位图，找到第一个空闲块就置位并返回块号；盘满返回 None。"""
        for b in range(C.DATA_START, C.DATA_END + 1):
            if not self._bit_get(b):
                self._bit_set(b, True)
                return b
        return None

    # ---------- 目录 ----------
    def _validate_name(self, name):
        """校验文件名：非空、UTF-8 不超过 32 字节、不含路径分隔符；不合法时抛 ValueError。"""
        if not isinstance(name, str) or not name.strip():
            raise ValueError("File name cannot be empty")
        if len(name.encode("utf-8")) > 32:
            raise ValueError("File name too long (UTF-8 max 32 bytes)")
        bad = ["/", os.sep]
        if os.altsep:
            bad.append(os.altsep)
        for ch in bad:
            if ch and ch in name:
                raise ValueError("File name cannot contain path separators")

    def _find(self, name):
        """按文件名线性查找目录，返回 (槽位号, 目录项)；找不到返回 (None, None)。"""
        for i, e in enumerate(self.dir):
            if e and e["name"] == name:
                return i, e
        return None, None

    def _find_free_slot(self):
        """返回第一个空闲目录槽位号；目录 32 项都满时返回 None。"""
        for i, e in enumerate(self.dir):
            if e is None:
                return i
        return None

    def get_entry(self, name):
        """按文件名取目录项的一份副本；找不到抛 FileNotFoundError。"""
        with self.lock:
            _, e = self._find(name)
            if e is None:
                raise FileNotFoundError("File not found: " + name)
            return dict(e)

    def list_files(self):
        """返回磁盘上所有有效目录项（dict 副本）的列表。"""
        with self.lock:
            return [dict(e) for e in self.dir if e is not None]

    def _write_entry(self, slot, e):
        """把目录项 e 写回到目录区第 slot 个盘块。"""
        raw = entry_pack(e["name"], e["start"], e["count"], e["size"], e["created"])
        self.io.write_block(C.DIR_START + slot, raw)

    # ---------- 链接 ----------
    def _walk(self, start):
        """沿 next 指针走链接链，返回块号列表；带 seen 集合和长度上限，防止坏链死循环。"""
        blocks = []
        seen = set()
        b = start
        guard = 0
        while b != C.END_PTR and 0 <= b < C.TOTAL_BLOCKS and b not in seen and guard < C.DATA_BLOCKS:
            blocks.append(b)
            seen.add(b)
            raw = self.io.read_block(b)
            if len(raw) < LINK_SIZE:
                break
            _, nxt = struct.unpack(LINK_FMT, raw[:LINK_SIZE])
            b = nxt
            guard += 1
        return blocks

    def chain(self, name):
        """返回文件名对应的完整盘块号链；找不到文件抛 FileNotFoundError。"""
        with self.lock:
            _, e = self._find(name)
            if e is None:
                raise FileNotFoundError("File not found: " + name)
            return self._walk(e["start"])

    def _rebuild_owner(self):
        """扫描目录中每个文件的链，重建 owner 映射（块号 → 文件名）。"""
        owner = {}
        for e in self.dir:
            if e is None:
                continue
            for b in self._walk(e["start"]):
                owner[b] = e["name"]
        self.owner = owner

    def owner_snapshot(self):
        """返回 owner 映射的一份浅拷贝（块号 → 文件名）。"""
        with self.lock:
            return dict(self.owner)

    # ---------- 文件操作 ----------
    def _write_chain(self, blocks, content):
        """把 content 按 60 B 分块依次写进 blocks 链，每块写入数据和下一块号，链尾写 0xFFFFFFFF。"""
        for i, b in enumerate(blocks):
            chunk = content[i * C.DATA_PER_BLOCK:(i + 1) * C.DATA_PER_BLOCK]
            nxt = blocks[i + 1] if i + 1 < len(blocks) else C.END_PTR
            self.io.write_block(b, link_pack(chunk, nxt))

    def create_file(self, name, content):
        """新建文件：校验名称、申请数据块、写链与 FCB、保存位图；中途失败回滚已分配的块。返回新目录项。"""
        if isinstance(content, str):
            content = content.encode("utf-8")
        content = bytes(content)
        with self.lock:
            self._validate_name(name)
            if self._find(name)[1] is not None:
                raise ValueError("File already exists")
            need = (len(content) + C.DATA_PER_BLOCK - 1) // C.DATA_PER_BLOCK
            blocks = []
            for _ in range(need):
                b = self.alloc_block()
                if b is None:
                    for x in blocks:
                        self._bit_set(x, False)
                    raise RuntimeError("Disk is full")
                blocks.append(b)
            slot = self._find_free_slot()
            if slot is None:
                for x in blocks:
                    self._bit_set(x, False)
                raise RuntimeError("Directory is full")
            self._write_chain(blocks, content)
            e = {
                "name": name,
                "start": blocks[0] if blocks else C.END_PTR,
                "count": len(blocks),
                "size": len(content),
                "created": int(time.time()),
                "used": 1,
            }
            self.dir[slot] = e
            for b in blocks:
                self.owner[b] = name
            self._write_entry(slot, e)
            self._save_bitmap()
            return dict(e)

    def read_all(self, name):
        """按目录项的 size 读回整个文件内容，返回 bytes。"""
        with self.lock:
            _, e = self._find(name)
            if e is None:
                raise FileNotFoundError("File not found: " + name)
            parts = []
            for b in self._walk(e["start"]):
                raw = self.io.read_block(b)
                data, _ = link_unpack(raw)
                parts.append(data)
            return b"".join(parts)[:e["size"]]

    def write_file(self, name, content):
        """覆盖写文件：按新长度扩链或缩链，重写每块数据与 next 指针，更新 FCB 并保存位图。"""
        if isinstance(content, str):
            content = content.encode("utf-8")
        content = bytes(content)
        with self.lock:
            _, e = self._find(name)
            if e is None:
                raise FileNotFoundError("File not found: " + name)
            old_chain = self._walk(e["start"])
            need = (len(content) + C.DATA_PER_BLOCK - 1) // C.DATA_PER_BLOCK
            extra = []
            if need > len(old_chain):
                for _ in range(need - len(old_chain)):
                    b = self.alloc_block()
                    if b is None:
                        for x in extra:
                            self._bit_set(x, False)
                        raise RuntimeError("Disk is full")
                    extra.append(b)
                new_chain = old_chain + extra
                freed = []
            else:
                new_chain = old_chain[:need]
                freed = old_chain[need:]
            self._write_chain(new_chain, content)
            for b in freed:
                self._bit_set(b, False)
                self.owner.pop(b, None)
            for b in new_chain:
                self.owner[b] = name
            slot, _ = self._find(name)
            e["start"] = new_chain[0] if new_chain else C.END_PTR
            e["count"] = len(new_chain)
            e["size"] = len(content)
            self._write_entry(slot, e)
            self._save_bitmap()
            return dict(e)

    def delete_file(self, name):
        """删除文件：沿链释放位图块、清 owner、清空目录项盘块，并保存位图。"""
        with self.lock:
            slot, e = self._find(name)
            if e is None:
                raise FileNotFoundError("File not found: " + name)
            for b in self._walk(e["start"]):
                self._bit_set(b, False)
                self.owner.pop(b, None)
            self.dir[slot] = None
            self.io.write_block(C.DIR_START + slot, b"\x00" * C.BLOCK_SIZE)
            self._save_bitmap()

    def free_data_blocks(self):
        """统计文件区 35–959 中空闲数据块的个数。"""
        with self.lock:
            n = 0
            for b in range(C.DATA_START, C.DATA_END + 1):
                if not self._bit_get(b):
                    n += 1
            return n

    def used_metadata_blocks(self):
        """返回元数据区与交换区合计占用的块数（DATA_START + SWAP_BLOCKS = 99）。"""
        return C.DATA_START + C.SWAP_BLOCKS

    def used_block_count(self):
        """统计位图中已占用块的总数。"""
        with self.lock:
            return sum(1 for i in range(C.TOTAL_BLOCKS) if self._bit_get(i))
