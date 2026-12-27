"""内核门面：把磁盘、内存、处理机、调度器和消息总线组装起来。"""
import threading
import time

from . import config as C
from .disk import DiskFileSystem
from .disk_io import DiskIO
from .ipc import Message, MessageBus
from .memory import MemoryManager
from .process import SimProcessor, SimScheduler, Task

ACTIVE_STATES = ("加载中", "就绪", "调度中", "运行", "暂停")


class Kernel:
    def __init__(self, disk_path, delay=C.DEFAULT_DELAY):
        self.delay = delay
        self.lock = threading.RLock()
        self.log_lock = threading.Lock()
        self.logs = []
        self.bus = MessageBus()
        self.io = DiskIO(disk_path, C.BLOCK_SIZE)
        self.disk = DiskFileSystem(self.io)
        self.memory = MemoryManager(self.disk, log=self.log)
        self.tasks = {}
        self.task_order = []
        self.next_pid = 1
        self.arrival_seq = 0
        self.execution_order = []
        self.display_text = ""
        self.display_task = ""
        self.scheduler = SimScheduler(self)
        self.processor = SimProcessor(self)
        self.scheduler.start()
        self.processor.start()
        self.log("系统启动：%s，%d 块 × %d 字节；模拟内存 %d 页 × %d 字节" % (disk_path, C.TOTAL_BLOCKS, C.BLOCK_SIZE, C.MEM_FRAMES, C.BLOCK_SIZE))
        self.log("磁盘布局：超级块 0，位图 1-2，目录 3-34，文件区 35-959，交换区 960-1023")

    # ---------- 日志 ----------
    def log(self, msg):
        line = "[%s] %s" % (time.strftime("%H:%M:%S"), msg)
        with self.log_lock:
            self.logs.append(line)
            if len(self.logs) > 500:
                del self.logs[:-500]

    # ---------- 任务辅助 ----------
    def get_task(self, pid):
        with self.lock:
            return self.tasks.get(pid)

    def transition(self, task, old, new):
        with self.lock:
            if task.state != old:
                return False
            task.state = new
            return True

    def _file_in_memory(self, name):
        with self.lock:
            return any(t.name == name and t.state in ACTIVE_STATES for t in self.tasks.values())

    def mark_running(self, task):
        with self.lock:
            task.state = "运行"
            task.remaining = task.total_pages
            self.execution_order.append(task.name)
            self.display_text = ""
            self.display_task = task.name
            self.log("处理机: 开始执行 %s (#%d)" % (task.name, task.pid))

    def update_remaining(self, task, remaining):
        with self.lock:
            task.remaining = remaining

    def append_display(self, task, chunk):
        text = chunk.decode("utf-8", errors="replace")
        with self.lock:
            if self.display_task == task.name:
                self.display_text += text

    def finish_task(self, task, state, result, error=""):
        text = result.decode("utf-8", errors="replace")
        with self.lock:
            task.state = state
            task.result_text = text
            task.error = error
            if state == "完成":
                task.remaining = 0
                if self.display_task == task.name:
                    self.display_text = text
            self.memory.release_process(task.pid)
            suffix = ("：" + error) if error else ""
            self.log("处理机: %s %s (#%d)%s" % (state, task.name, task.pid, suffix))

    # ---------- 文件操作 ----------
    def create_file(self, name, content):
        with self.lock:
            try:
                e = self.disk.create_file(name, content)
            except Exception as exc:
                self.log("创建文件失败：%s" % exc)
                return False, str(exc)
            self.log("创建文件 %s：占用 %d 块，大小 %d 字节" % (e["name"], e["count"], e["size"]))
            return True, e

    def delete_file(self, name):
        with self.lock:
            if self._file_in_memory(name):
                msg = "文件 %s 正在内存中或处理机正在使用，禁止删除（文件保护）" % name
                self.log(msg)
                return False, msg
            try:
                self.disk.delete_file(name)
            except Exception as exc:
                self.log("删除文件失败：%s" % exc)
                return False, str(exc)
            self.log("删除文件 %s，回收其盘块并清除目录项" % name)
            return True, ""

    def write_file(self, name, content):
        with self.lock:
            if self._file_in_memory(name):
                msg = "文件 %s 正在内存中或处理机正在使用，禁止修改" % name
                self.log(msg)
                return False, msg
            try:
                self.disk.write_file(name, content)
            except Exception as exc:
                self.log("写入文件失败：%s" % exc)
                return False, str(exc)
            e = self.disk.get_entry(name)
            self.log("写入文件 %s：占用 %d 块，大小 %d 字节" % (name, e["count"], e["size"]))
            return True, ""

    def read_file(self, name):
        try:
            entry = self.disk.get_entry(name)
            chain = self.disk.chain(name)
        except Exception as exc:
            self.log("读取文件失败：%s" % exc)
            return False, str(exc)
        with self.lock:
            pid = self.next_pid
            self.next_pid += 1
            self.arrival_seq += 1
            task = Task(pid, name, len(chain), entry["size"], self.arrival_seq)
            task.state = "加载中"
            self.tasks[pid] = task
            self.task_order.append(pid)
        self.log("读取文件 %s：开始装入模拟内存（%d 页）" % (name, len(chain)))
        for i, block in enumerate(chain):
            try:
                self.memory.demand_page(pid, i, block)
            except Exception as exc:
                with self.lock:
                    task.state = "失败"
                    task.error = str(exc)
                    self.memory.release_process(pid)
                self.log("装入失败：%s" % exc)
                return False, str(exc)
            if self.delay:
                time.sleep(self.delay)
        with self.lock:
            task.state = "就绪"
            self.bus.send("scheduler", Message("NEW_TASK", "kernel", {"pid": pid}))
            self.scheduler.task_sem.release()
            self.log("文件 %s 已装入内存，创建任务 #%d（%d 块，占用 %d 页框），提交调度器" % (name, pid, len(chain), self.memory.allocated_frames(pid)))
        return True, pid

    # ---------- 控制信号 ----------
    def pause_scheduler(self):
        self.scheduler.enabled.clear()
        self.log("调度器: 收到暂停调度信号")

    def resume_scheduler(self):
        self.scheduler.enabled.set()
        self.log("调度器: 收到恢复调度信号")

    def pause_processor(self):
        self.processor.pause()
        self.log("处理机: 收到暂停信号")

    def resume_processor(self):
        self.processor.resume()
        self.log("处理机: 收到继续信号")

    def abort_current_task(self):
        self.processor.abort_current()
        self.log("处理机: 收到中止信号")

    # ---------- 快照 ----------
    def get_snapshot(self):
        with self.lock:
            files = self.disk.list_files()
            tasks = []
            for pid in self.task_order:
                task = self.tasks.get(pid)
                if task is None:
                    continue
                item = task.snapshot()
                item["frames"] = self.memory.allocated_frames(pid)
                tasks.append(item)
            mem = self.memory.snapshot()
            owner = self.disk.owner_snapshot()
            with self.log_lock:
                logs = list(self.logs)
            return {
                "files": files,
                "tasks": tasks,
                "memory": mem,
                "owner": owner,
                "logs": logs,
                "display_text": self.display_text,
                "display_task": self.display_task,
                "processor": {
                    "state": self.processor.state,
                    "current": self.processor.current_task.name if self.processor.current_task else "",
                    "paused": not self.processor.allow_event.is_set(),
                },
                "scheduler": {
                    "ready": len(self.scheduler.ready),
                    "current": self.scheduler.current.name if self.scheduler.current else "",
                    "enabled": self.scheduler.enabled.is_set(),
                },
                "disk": {"free_data": self.disk.free_data_blocks()},
                "stats": dict(self.memory.stats),
            }

    # ---------- 退出 ----------
    def shutdown(self):
        self.processor.stop_event.set()
        self.processor.abort_current()
        self.processor.allow_event.set()
        self.scheduler.stop_event.set()
        self.scheduler.task_sem.release()
        self.scheduler.done_sem.release()
        self.processor.run_sem.release()
        self.processor.join(timeout=2)
        self.scheduler.join(timeout=2)
        self.io.close()
