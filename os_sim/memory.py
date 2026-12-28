"""模拟内存：可变分配 + LRU 局部置换 + 交换区。"""
import threading

from . import config as C


class MemoryFullError(RuntimeError):
    pass


class Frame:
    __slots__ = ("data", "dirty", "index", "last_access", "page_no", "pid")

    def __init__(self, index):
        self.index = index
        self.pid = None
        self.page_no = None
        self.data = None
        self.dirty = False
        self.last_access = 0


class MemoryManager:
    def __init__(self, disk, log=None):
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
        self.clock += 1
        frame.last_access = self.clock

    def allocated_frames(self, pid):
        with self.lock:
            return len(self.page_tables.get(pid, {}))

    def _evict(self, pid, page_no):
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
        with self.lock:
            pt = self.page_tables.get(pid, {})
            if page_no in pt:
                self.frames[pt[page_no]].dirty = True

    def release_process(self, pid):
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
