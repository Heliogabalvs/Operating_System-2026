"""模拟内存：可变分配 + LRU 局部置换 + 交换区。"""
import threading

from . import config as C


class MemoryFullError(RuntimeError):
    pass


class Frame:
    __slots__ = ("data", "dirty", "index", "last_access", "page_no", "pid")

    def __init__(self, index):
        """创建一个空页框：记录页框号，pid/page_no/data/dirty/last_access 都取初始值。"""
        self.index = index
        self.pid = None
        self.page_no = None
        self.data = None
        self.dirty = False
        self.last_access = 0


class MemoryManager:
    def __init__(self, disk, log=None):
        """初始化内存管理：16 个页框、空闲列表、页表/交换表、交换槽集合与统计计数。"""
        self.disk = disk
        self.log = log or (lambda *a, **k: None)
        self.lock = threading.RLock()
        self.frames = [Frame(i) for i in range(C.MEM_FRAMES)]
        self.free = list(range(C.MEM_FRAMES))
        self.page_tables = {}   # pid -> {逻辑页号: 页框号}
        self.swapped = {}       # pid -> {逻辑页号: 交换区槽号}
        self.swap_free = set(range(C.SWAP_BLOCKS))
        self.swap_used = {}     # 槽号 -> (pid, 逻辑页号)
        self.clock = 0
        self.stats = {"faults": 0, "evictions": 0, "swap_writes": 0, "swap_reads": 0}

    def _touch(self, frame):
        """把访问时钟加 1，并把 frame.last_access 记为当前时钟值（LRU 依据）。"""
        self.clock += 1
        frame.last_access = self.clock

    def allocated_frames(self, pid):
        """返回 pid 当前占用的页框数。"""
        with self.lock:
            return len(self.page_tables.get(pid, {}))

    def _evict(self, pid, page_no):
        """换出 pid 的第 page_no 页：占一个交换槽、把页面数据写到交换区并记录槽号，清空原页框。返回腾出来的页框。"""
        pt = self.page_tables.get(pid, {})
        if page_no not in pt:
            return None
        if not self.swap_free:
            raise MemoryFullError("Swap area is full")
        fi = pt.pop(page_no)
        frame = self.frames[fi]
        slot = self.swap_free.pop()
        self.disk.io.write_block(C.SWAP_START + slot, frame.data)
        self.swapped.setdefault(pid, {})[page_no] = slot
        self.swap_used[slot] = (pid, page_no)
        self.stats["evictions"] += 1
        self.stats["swap_writes"] += 1
        frame.pid = None
        frame.page_no = None
        frame.data = None
        frame.dirty = False
        return frame

    def _choose_frame(self, pid):
        """为 pid 找一个可用页框：有空闲直接给；否则在自己页中选 last_access 最小者换出；新进程无页可换时，从别的进程超过 1 页的页里回收最久未用的。"""
        if self.free:
            fi = self.free.pop()
            return self.frames[fi]
        pt = self.page_tables.get(pid, {})
        if pt:
            victim_page = min(pt.keys(), key=lambda p: self.frames[pt[p]].last_access)
            return self._evict(pid, victim_page)
        best = None
        for other_pid, other_pt in self.page_tables.items():
            if other_pid == pid or len(other_pt) <= 1:
                continue
            page = min(other_pt.keys(), key=lambda p: self.frames[other_pt[p]].last_access)
            ts = self.frames[other_pt[page]].last_access
            if best is None or ts < best[0]:
                best = (ts, other_pid, page)
        if best is None:
            return None
        return self._evict(best[1], best[2])

    def demand_page(self, pid, page_no, disk_block):
        """取一页：命中直接返回；未命中则按可变分配 + 局部 LRU 处理。"""
        with self.lock:
            pt = self.page_tables.setdefault(pid, {})
            if page_no in pt:
                frame = self.frames[pt[page_no]]
                self._touch(frame)
                return frame.data
            self.stats["faults"] += 1
            swapped_pt = self.swapped.get(pid, {})
            from_swap = page_no in swapped_pt
            if from_swap:
                slot = swapped_pt[page_no]
                data = self.disk.io.read_block(C.SWAP_START + slot)
                self.stats["swap_reads"] += 1
            else:
                data = self.disk.io.read_block(disk_block)
            frame = self._choose_frame(pid)
            if frame is None:
                raise MemoryFullError("Out of memory and no frame can be reclaimed")
            frame.pid = pid
            frame.page_no = page_no
            frame.data = data
            frame.dirty = False
            self._touch(frame)
            pt[page_no] = frame.index
            if from_swap:
                slot = swapped_pt.pop(page_no)
                if not swapped_pt:
                    self.swapped.pop(pid, None)
                self.swap_free.add(slot)
                self.swap_used.pop(slot, None)
            return data

    def mark_dirty(self, pid, page_no):
        """把 pid 的第 page_no 页标记为已修改（换出时据此决定是否写回）。"""
        with self.lock:
            pt = self.page_tables.get(pid, {})
            if page_no in pt:
                self.frames[pt[page_no]].dirty = True

    def release_process(self, pid):
        """释放进程 pid 的全部页框与交换槽，归还空闲池。"""
        with self.lock:
            pt = self.page_tables.pop(pid, {})
            for fi in pt.values():
                frame = self.frames[fi]
                frame.pid = None
                frame.page_no = None
                frame.data = None
                frame.dirty = False
                frame.last_access = 0
                self.free.append(fi)
            swapped_pt = self.swapped.pop(pid, {})
            for slot in swapped_pt.values():
                self.swap_free.add(slot)
                self.swap_used.pop(slot, None)

    def snapshot(self):
        """返回内存状态的快照：各页框、每进程占用、空闲数、交换槽、统计。"""
        with self.lock:
            frames = [
                {"index": f.index, "pid": f.pid, "page_no": f.page_no, "dirty": f.dirty}
                for f in self.frames
            ]
            alloc = {str(pid): len(pt) for pid, pt in self.page_tables.items()}
            return {
                "frames": frames,
                "allocated": alloc,
                "free_frames": len(self.free),
                "swap_used": sorted(self.swap_used.keys()),
                "swap_used_count": len(self.swap_used),
                "stats": dict(self.stats),
            }
