"""处理机与调度器：任务队列、短作业优先、消息机制、信号量、信号启停。"""
import threading
import time

from . import config as C
from .ipc import Message


class Task:
    def __init__(self, pid, name, total_pages, size_bytes, arrival_seq):
        """创建一个任务：记录 pid、文件名、总页数、字节数、到达序号；剩余页数=总页数，状态=新建。"""
        self.pid = pid
        self.name = name
        self.total_pages = total_pages
        self.size_bytes = size_bytes
        self.arrival_seq = arrival_seq
        self.remaining = total_pages
        self.state = "新建"
        self.error = ""
        self.result_text = ""

    def snapshot(self):
        """返回任务快照 dict（pid、name、total_pages、remaining、state、size_bytes、error）。"""
        return {
            "pid": self.pid,
            "name": self.name,
            "total_pages": self.total_pages,
            "remaining": self.remaining,
            "state": self.state,
            "size_bytes": self.size_bytes,
            "error": self.error,
        }


class SimScheduler(threading.Thread):
    def __init__(self, kernel):
        """初始化调度器线程：建立 scheduler 邮箱、三个信号量、就绪队列和启停事件。"""
        super().__init__(name="sim-scheduler", daemon=True)
        self.kernel = kernel
        self.mailbox = kernel.bus.create("scheduler")
        self.task_sem = threading.Semaphore(0)
        self.done_sem = threading.Semaphore(0)
        self.enabled = threading.Event()
        self.enabled.set()
        self.ready = []
        self.current = None
        self.stop_event = threading.Event()

    def _drain_new_tasks(self):
        """从 scheduler 邮箱取出 NEW_TASK 消息，把对应且就绪的任务加入 ready 队列（去重）。"""
        for msg in self.mailbox.drain():
            if msg.kind != "NEW_TASK":
                continue
            task = self.kernel.get_task(msg.payload.get("pid"))
            if task is not None and task.state == "就绪" and task not in self.ready:
                self.ready.append(task)

    def run(self):
        """调度器主循环：等 task_sem，收新任务；暂停检查；按 (total_pages, arrival_seq) 取最小任务，发 RUN 给处理机并等 done_sem。"""
        while not self.stop_event.is_set():
            self.task_sem.acquire(timeout=0.2)
            self._drain_new_tasks()
            if not self.ready:
                continue
            if not self.enabled.wait(timeout=0.2):
                continue
            self._drain_new_tasks()
            task = min(self.ready, key=lambda t: (t.total_pages, t.arrival_seq))
            self.ready.remove(task)
            if not self.kernel.transition(task, "就绪", "调度中"):
                continue
            self.current = task
            self.kernel.log(
                f"SCHEDULER: SJF pick {task.name} (#{task.pid}) // "
                f"size={task.total_pages} blocks queue={len(self.ready)}"
            )
            self.kernel.bus.send("processor", Message("RUN", "scheduler", {"pid": task.pid}))
            self.kernel.processor.run_sem.release()
            self.done_sem.acquire()
            self.current = None


class SimProcessor(threading.Thread):
    def __init__(self, kernel):
        """初始化处理机线程：建立 processor 邮箱、信号量与启停事件。"""
        super().__init__(name="sim-processor", daemon=True)
        self.kernel = kernel
        self.mailbox = kernel.bus.create("processor")
        self.run_sem = threading.Semaphore(0)
        self.allow_event = threading.Event()
        self.allow_event.set()
        self.abort_event = threading.Event()
        self.stop_event = threading.Event()
        self.current_task = None
        self.state = "空闲"

    def pause(self):
        """清 allow_event，暂停当前任务。"""
        self.allow_event.clear()

    def resume(self):
        """置 allow_event，恢复执行。"""
        self.allow_event.set()

    def abort_current(self):
        """置 abort_event 并解除暂停，让当前任务中止。"""
        self.abort_event.set()
        self.allow_event.set()

    def run(self):
        """处理机主循环：等 run_sem，收 RUN 消息，调用 _execute 执行任务，结束后 done_sem.release()。"""
        while not self.stop_event.is_set():
            if not self.run_sem.acquire(timeout=0.2):
                continue
            msg = self.mailbox.receive(timeout=0.5)
            if msg is None or msg.kind != "RUN":
                continue
            task = self.kernel.get_task(msg.payload.get("pid"))
            if task is None:
                self.kernel.scheduler.done_sem.release()
                continue
            self.abort_event.clear()
            self._execute(task)
            self.kernel.scheduler.done_sem.release()

    def _execute(self, task):
        """逐页执行任务：暂停检查、demand_page、截取有效字节、追加显示、更剩余页数、延时；最后 finish_task 并释放内存。"""
        self.current_task = task
        self.state = "运行"
        parts = []
        self.kernel.mark_running(task)
        try:
            chain = self.kernel.disk.chain(task.name)
        # 处理机线程不能因取链失败退出，转为任务失败并交回调度器。
        except Exception as exc:  # noqa: BLE001
            self.kernel.finish_task(task, "失败", b"".join(parts), str(exc))
            self.current_task = None
            self.state = "空闲"
            return
        aborted = False
        stopped = False
        for page_no in range(task.total_pages):
            while not self.allow_event.is_set():
                if self.stop_event.is_set():
                    stopped = True
                    break
                self.state = "暂停"
                time.sleep(0.03)
            if stopped:
                aborted = True
                break
            if self.abort_event.is_set():
                aborted = True
                break
            self.state = "运行"
            try:
                raw = self.kernel.memory.demand_page(task.pid, page_no, chain[page_no])
            # 缺页或置换失败同样转为任务失败，避免处理机线程退出。
            except Exception as exc:  # noqa: BLE001
                self.kernel.finish_task(task, "失败", b"".join(parts), str(exc))
                self.current_task = None
                self.state = "空闲"
                return
            allowed = min(C.DATA_PER_BLOCK, task.size_bytes - page_no * C.DATA_PER_BLOCK)
            allowed = max(allowed, 0)
            chunk = raw[:allowed]
            parts.append(chunk)
            self.kernel.append_display(task, chunk)
            self.kernel.update_remaining(task, task.total_pages - page_no - 1)
            time.sleep(self.kernel.delay)
        if aborted:
            self.kernel.finish_task(task, "中止", b"".join(parts), "")
        else:
            self.kernel.finish_task(task, "完成", b"".join(parts), "")
        self.current_task = None
        self.state = "空闲"
