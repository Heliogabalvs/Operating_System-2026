"""模拟磁盘的非阻塞 I/O 封装。"""
import contextlib
import os
import queue
import threading


class DiskIO:
    """把块读写提交给独立的 I/O 线程，调用方立即返回，完成后通过回调通知。"""

    def __init__(self, path, block_size):
        """打开磁盘镜像文件并启动名 disk-io 的守护线程；用队列接收提交的读写任务。"""
        self.path = path
        self.block_size = block_size
        self._file_lock = threading.Lock()
        flags = os.O_RDWR | os.O_CREAT
        if hasattr(os, "O_BINARY"):
            flags |= os.O_BINARY
        self._fd = os.open(path, flags)
        try:
            os.set_blocking(self._fd, False)
        except (AttributeError, OSError):
            pass
        self._q = queue.Queue()
        self._thread = threading.Thread(target=self._worker, name="disk-io", daemon=True)
        self._thread.start()

    def _worker(self):
        """I/O 线程主循环：从队列取任务，执行读/写，调用回调并置 Event；异常交给回调，线程不退出。"""
        while True:
            item = self._q.get()
            if item is None:
                return
            op, block, data, cb, ev = item
            try:
                if op == "read":
                    res = self._read_raw(block)
                elif op == "write":
                    self._write_raw(block, data)
                    res = None
                else:
                    res = None
                if cb is not None:
                    cb(res)
                if ev is not None:
                    ev.set()
            # I/O 线程是常驻线程，任何一次读写异常都必须兜住并转交回调，
            # 否则线程退出后所有后续块读写都会无人处理。
            except Exception as exc:  # noqa: BLE001
                if cb is not None:
                    cb(exc)
                if ev is not None:
                    ev.set()

    def _read_raw(self, block):
        """在文件锁内定位并读一个盘块；读到末尾不足一块时用 0 补齐。"""
        with self._file_lock:
            os.lseek(self._fd, block * self.block_size, os.SEEK_SET)
            raw = os.read(self._fd, self.block_size)
        if len(raw) < self.block_size:
            raw = raw + b"\x00" * (self.block_size - len(raw))
        return raw

    def _write_raw(self, block, data):
        """在文件锁内定位并写一个盘块；数据不符块大小时截断或补零。"""
        data = bytes(data)
        if len(data) != self.block_size:
            data = data[: self.block_size].ljust(self.block_size, b"\x00")
        with self._file_lock:
            os.lseek(self._fd, block * self.block_size, os.SEEK_SET)
            os.write(self._fd, data)

    def submit_read(self, block, callback=None, event=None):
        """提交读块请求到队列后立即返回（非阻塞）；可选 callback(res) 与 event。"""
        self._q.put(("read", block, None, callback, event))

    def submit_write(self, block, data, callback=None, event=None):
        """提交写块请求到队列后立即返回（非阻塞）。"""
        self._q.put(("write", block, bytes(data), callback, event))

    def read_block(self, block):
        """同步读一块：提交请求并等待 Event，返回块数据；回调带回异常时抛出。"""
        ev = threading.Event()
        box = {}
        self.submit_read(block, callback=lambda res: box.setdefault("res", res), event=ev)
        ev.wait()
        res = box.get("res")
        if isinstance(res, Exception):
            raise res
        return res

    def write_block(self, block, data):
        """同步写一块：提交请求并等待 Event 完成；异常时抛出。"""
        ev = threading.Event()
        box = {}
        self.submit_write(block, data, callback=lambda res: box.setdefault("res", res), event=ev)
        ev.wait()
        res = box.get("res")
        if isinstance(res, Exception):
            raise res

    def flush(self):
        """在队列末尾放入 flush 标记并等它执行完，保证之前的读写都已完成。"""
        ev = threading.Event()
        self._q.put(("flush", None, None, None, ev))
        ev.wait()

    def preallocate(self, total_bytes):
        """把镜像文件截断/扩展到 total_bytes 字节（格式化时用）。"""
        self.flush()
        with self._file_lock:
            os.ftruncate(self._fd, total_bytes)

    def close(self):
        # 关闭阶段尽力刷新队列，刷新失败不阻塞后续的线程与文件资源回收。
        """关闭：尝试 flush，往队列放 None 结束 I/O 线程，等待线程退出并关闭文件描述符。"""
        with contextlib.suppress(Exception):
            self.flush()
        self._q.put(None)
        self._thread.join(timeout=2)
        try:
            os.close(self._fd)
        except OSError:
            pass
