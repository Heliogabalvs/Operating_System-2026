"""内核门面：把磁盘、内存、处理机、调度器和消息总线组装起来。"""
import os
import threading
import time

from . import config as C
from .disk import DiskFileSystem
from .disk_io import DiskIO
from .ipc import Message, MessageBus
from .memory import MemoryManager
from .process import SimProcessor, SimScheduler, Task

ACTIVE_STATES = ("加载中", "就绪", "调度中", "运行", "暂停")
STATE_LABELS = {
    "新建": "NEW",
    "加载中": "LOADING",
    "就绪": "READY",
    "调度中": "SCHEDULED",
    "运行": "RUNNING",
    "暂停": "PAUSED",
    "完成": "DONE",
    "中止": "ABORTED",
    "失败": "FAILED",
}


class Kernel:
    def __init__(self, disk_path, delay=C.DEFAULT_DELAY):
        """创建 Kernel：建 DiskIO、磁盘、内存、调度器、处理机并启动两个线程，写启动日志。参数 disk_path 镜像路径，delay 每块延时。"""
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
        self.log(
            f"BOOT // {os.path.basename(disk_path)} // blocks={C.TOTAL_BLOCKS} "
            f"block_size={C.BLOCK_SIZE} // frames={C.MEM_FRAMES} "
            f"frame_size={C.BLOCK_SIZE}"
        )
        self.log("LAYOUT // super=0 bitmap=1-2 dir=3-34 data=35-959 swap=960-1023")

    # ---------- 日志 ----------
    def log(self, msg):
        """追加一条带时间戳 [HH:MM:SS] 的日志；日志最多保留 500 条。"""
        line = f"[{time.strftime('%H:%M:%S')}] {msg}"
        with self.log_lock:
            self.logs.append(line)
            if len(self.logs) > 500:
                del self.logs[:-500]

    # ---------- 任务辅助 ----------
    def get_task(self, pid):
        """按 pid 取 Task，不存在返回 None。"""
        with self.lock:
            return self.tasks.get(pid)

    def transition(self, task, old, new):
        """仅当 task.state 等于 old 时把它改成 new 并返回 True，否则返回 False。"""
        with self.lock:
            if task.state != old:
                return False
            task.state = new
            return True

    def _file_in_memory(self, name):
        """判断文件名是否有处于活动状态（加载中/就绪/调度中/运行/暂停）的任务。"""
        with self.lock:
            return any(t.name == name and t.state in ACTIVE_STATES for t in self.tasks.values())

    def mark_running(self, task):
        """把任务置为运行：重置剩余页数、清空输出、记录执行顺序并写日志。"""
        with self.lock:
            task.state = "运行"
            task.remaining = task.total_pages
            self.execution_order.append(task.name)
            self.display_text = ""
            self.display_task = task.name
            self.log(f"CPU: START {task.name} (#{task.pid})")

    def update_remaining(self, task, remaining):
        """更新任务的剩余页数。"""
        with self.lock:
            task.remaining = remaining

    def append_display(self, task, chunk):
        """把当前任务读出的字节片段追加到 CPU OUTPUT 的显示文本。"""
        text = chunk.decode("utf-8", errors="replace")
        with self.lock:
            if self.display_task == task.name:
                self.display_text += text

    def finish_task(self, task, state, result, error=""):
        """结束任务：置状态/结果/错误，释放该进程的页框与交换槽，写日志。"""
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
            suffix = (" // " + error) if error else ""
            label = STATE_LABELS.get(state, state)
            self.log(f"CPU: {label} {task.name} (#{task.pid}){suffix}")

    # ---------- 文件操作 ----------
    def create_file(self, name, content):
        """内核入口：新建文件；异常转日志并返回 (False, 消息)，成功返回 (True, 目录项)。"""
        with self.lock:
            try:
                e = self.disk.create_file(name, content)
            # 磁盘层异常统一转成界面可读的失败信息，避免后台线程崩溃。
            except Exception as exc:  # noqa: BLE001
                self.log(f"CREATE FAILED: {exc}")
                return False, str(exc)
            self.log(f"CREATE {e['name']} // blocks={e['count']} bytes={e['size']}")
            return True, e

    def delete_file(self, name):
        """内核入口：删除文件；文件有活动任务时拒绝（文件保护），成功返回 (True, 空串)。"""
        with self.lock:
            if self._file_in_memory(name):
                msg = f"File {name} is loaded or in use; delete protected"
                self.log(msg)
                return False, msg
            try:
                self.disk.delete_file(name)
            # 磁盘层异常统一转成界面可读的失败信息，避免后台线程崩溃。
            except Exception as exc:  # noqa: BLE001
                self.log(f"DELETE FAILED: {exc}")
                return False, str(exc)
            self.log(f"DELETE {name} // blocks freed, directory entry cleared")
            return True, ""

    def write_file(self, name, content):
        """内核入口：覆盖写文件；文件有活动任务时拒绝（写保护），成功返回 (True, 空串)。"""
        with self.lock:
            if self._file_in_memory(name):
                msg = f"File {name} is loaded or in use; write protected"
                self.log(msg)
                return False, msg
            try:
                self.disk.write_file(name, content)
            # 磁盘层异常统一转成界面可读的失败信息，避免后台线程崩溃。
            except Exception as exc:  # noqa: BLE001
                self.log(f"WRITE FAILED: {exc}")
                return False, str(exc)
            e = self.disk.get_entry(name)
            self.log(f"WRITE {name} // blocks={e['count']} bytes={e['size']}")
            return True, ""

    def read_file(self, name):
        """内核入口：读文件并建立 Task，逐页 demand_page 装入内存（每页延时），最后发 NEW_TASK 消息并唤醒调度器。返回 (True, pid)。"""
        try:
            entry = self.disk.get_entry(name)
            chain = self.disk.chain(name)
        # 目录项或盘块链读取失败时返回失败信息，不让调用方拿到半截状态。
        except Exception as exc:  # noqa: BLE001
            self.log(f"READ FAILED: {exc}")
            return False, str(exc)
        with self.lock:
            pid = self.next_pid
            self.next_pid += 1
            self.arrival_seq += 1
            task = Task(pid, name, len(chain), entry["size"], self.arrival_seq)
            task.state = "加载中"
            self.tasks[pid] = task
            self.task_order.append(pid)
        self.log(f"READ {name} // loading {len(chain)} pages into memory")
        for i, block in enumerate(chain):
            try:
                self.memory.demand_page(pid, i, block)
            # 装入阶段任何失败都要释放已占页框并标记任务失败。
            except Exception as exc:  # noqa: BLE001
                with self.lock:
                    task.state = "失败"
                    task.error = str(exc)
                    self.memory.release_process(pid)
                self.log(f"LOAD FAILED: {exc}")
                return False, str(exc)
            if self.delay:
                time.sleep(self.delay)
        with self.lock:
            task.state = "就绪"
            self.bus.send("scheduler", Message("NEW_TASK", "kernel", {"pid": pid}))
            self.scheduler.task_sem.release()
            self.log(
                f"LOADED {name} // task #{pid} pages={len(chain)} "
                f"frames={self.memory.allocated_frames(pid)} // queued to scheduler"
            )
        return True, pid

    # ---------- 控制信号 ----------
    def pause_scheduler(self):
        """清 scheduler.enabled 信号，暂停调度器发任务。"""
        self.scheduler.enabled.clear()
        self.log("SCHEDULER: PAUSED BY SIGNAL")

    def resume_scheduler(self):
        """置 scheduler.enabled 信号，恢复调度器。"""
        self.scheduler.enabled.set()
        self.log("SCHEDULER: RESUMED BY SIGNAL")

    def pause_processor(self):
        """清 allow_event 信号，暂停处理机当前任务。"""
        self.processor.pause()
        self.log("CPU: PAUSE SIGNAL")

    def resume_processor(self):
        """置 allow_event 信号，恢复处理机。"""
        self.processor.resume()
        self.log("CPU: RESUME SIGNAL")

    def abort_current_task(self):
        """置 abort_event 并解除暂停，让当前任务中止。"""
        self.processor.abort_current()
        self.log("CPU: ABORT SIGNAL")

    # ---------- 快照 ----------
    def get_snapshot(self):
        """汇总磁盘文件表、任务表、内存页框、owner、日志、显示文本、CPU 与调度器状态，返回给界面刷新用。"""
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
        """退出：置 stop_event、发中止，释放三个信号量，join 两个线程，最后关闭 I/O。"""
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
