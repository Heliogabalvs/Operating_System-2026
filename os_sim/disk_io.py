"""模拟磁盘的非阻塞 I/O 封装。"""
import os
import queue
import threading


class DiskIO:
    """把块读写提交给独立的 I/O 线程，调用方立即返回，完成后通过回调通知。"""

    def __init__(self, path, block_size):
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
            except Exception as exc:
                if cb is not None:
                    cb(exc)
                if ev is not None:
                    ev.set()

    def _read_raw(self, block):
        with self._file_lock:
            os.lseek(self._fd, block * self.block_size, os.SEEK_SET)
            raw = os.read(self._fd, self.block_size)
        if len(raw) < self.block_size:
            raw = raw + b"\x00" * (self.block_size - len(raw))
        return raw

    def _write_raw(self, block, data):
        data = bytes(data)
        if len(data) != self.block_size:
            data = data[: self.block_size].ljust(self.block_size, b"\x00")
        with self._file_lock:
            os.lseek(self._fd, block * self.block_size, os.SEEK_SET)
            os.write(self._fd, data)

    def submit_read(self, block, callback=None, event=None):
        self._q.put(("read", block, None, callback, event))

    def submit_write(self, block, data, callback=None, event=None):
        self._q.put(("write", block, bytes(data), callback, event))

    def read_block(self, block):
        ev = threading.Event()
        box = {}
        self.submit_read(block, callback=lambda res: box.setdefault("res", res), event=ev)
        ev.wait()
        res = box.get("res")
        if isinstance(res, Exception):
            raise res
        return res

    def write_block(self, block, data):
        ev = threading.Event()
        box = {}
        self.submit_write(block, data, callback=lambda res: box.setdefault("res", res), event=ev)
        ev.wait()
        res = box.get("res")
        if isinstance(res, Exception):
            raise res

    def flush(self):
        ev = threading.Event()
        self._q.put(("flush", None, None, None, ev))
        ev.wait()

    def preallocate(self, total_bytes):
        self.flush()
        with self._file_lock:
            os.ftruncate(self._fd, total_bytes)

    def close(self):
        try:
            self.flush()
        except Exception:
            pass
        self._q.put(None)
        self._thread.join(timeout=2)
        try:
            os.close(self._fd)
        except OSError:
            pass
