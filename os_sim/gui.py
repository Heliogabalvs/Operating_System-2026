"""可视化界面：磁盘、内存、处理机、任务队列、文件目录。"""
import threading
import time
import tkinter as tk
from tkinter import messagebox, ttk

from . import config as C

BG = "#fbf7f8"
ACCENT = "#8b3a55"
TEXT = "#3b2b30"
FREE_CELL = "#f3eaed"
META_CELL = "#6f5a62"
SWAP_USED = "#c98a72"
SWAP_FREE = "#f5ecef"
MEM_USED = "#f0c9d2"
MEM_DIRTY = "#df9aa8"
FILE_COLORS = [
    "#efc3cd", "#c9d8ef", "#cfe6d5", "#f3e2b3",
    "#ddcbea", "#f4cfb3", "#bfe0e6", "#e6c8c8",
]
ACTIVE_STATES = ("加载中", "就绪", "调度中", "运行", "暂停")


class NewFileDialog(tk.Toplevel):
    def __init__(self, parent):
        super().__init__(parent)
        self.title("新建文件")
        self.configure(bg=BG)
        self.resizable(False, False)
        self.result = None
        tk.Label(self, text="文件名", bg=BG, fg=TEXT).grid(row=0, column=0, sticky="w", padx=10, pady=(10, 2))
        self.name_var = tk.StringVar()
        tk.Entry(self, textvariable=self.name_var, width=46, relief="flat", bg="#ffffff", fg=TEXT).grid(row=1, column=0, padx=10, sticky="ew")
        tk.Label(self, text="文件内容", bg=BG, fg=TEXT).grid(row=2, column=0, sticky="w", padx=10, pady=(10, 2))
        self.text = tk.Text(self, width=48, height=9, relief="flat", bg="#ffffff", fg=TEXT, wrap="word")
        self.text.grid(row=3, column=0, padx=10)
        self.text.insert("1.0", "Hello OS 课程设计")
        bar = ttk.Frame(self)
        bar.grid(row=4, column=0, pady=10)
        ttk.Button(bar, text="确定", command=self._ok).pack(side="left", padx=4)
        ttk.Button(bar, text="取消", command=self.destroy).pack(side="left", padx=4)
        self.transient(parent)
        self.grab_set()
        self.wait_window()

    def _ok(self):
        name = self.name_var.get().strip()
        if not name:
            messagebox.showwarning("提示", "文件名不能为空", parent=self)
            return
        self.result = (name, self.text.get("1.0", "end-1c"))
        self.destroy()


class ContentDialog(tk.Toplevel):
    def __init__(self, parent, title, initial=""):
        super().__init__(parent)
        self.title(title)
        self.configure(bg=BG)
        self.resizable(False, False)
        self.result = None
        tk.Label(self, text="新内容", bg=BG, fg=TEXT).grid(row=0, column=0, sticky="w", padx=10, pady=(10, 2))
        self.text = tk.Text(self, width=48, height=9, relief="flat", bg="#ffffff", fg=TEXT, wrap="word")
        self.text.grid(row=1, column=0, padx=10)
        self.text.insert("1.0", initial)
        bar = ttk.Frame(self)
        bar.grid(row=2, column=0, pady=10)
        ttk.Button(bar, text="确定", command=self._ok).pack(side="left", padx=4)
        ttk.Button(bar, text="取消", command=self.destroy).pack(side="left", padx=4)
        self.transient(parent)
        self.grab_set()
        self.wait_window()

    def _ok(self):
        self.result = self.text.get("1.0", "end-1c")
        self.destroy()


class App(tk.Tk):
    def __init__(self, kernel):
        super().__init__()
        self.kernel = kernel
        self.title("操作系统模拟器 · 202410982 陶子扬")
        self.geometry("1260x860")
        self.minsize(1120, 760)
        self.configure(bg=BG)
        self._disk_last = {}
        self._last_log_count = 0
        self._last_log_last = ""
        self._last_output = None
        self._style()
        self._build()
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.after(200, self._refresh)

    def _style(self):
        style = ttk.Style(self)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure(".", background=BG, foreground=TEXT, font=("Microsoft YaHei UI", 9))
        style.configure("TFrame", background=BG)
        style.configure("TLabelframe", background=BG, bordercolor="#eadde1", relief="solid", borderwidth=1)
        style.configure("TLabelframe.Label", background=BG, foreground=ACCENT, font=("Microsoft YaHei UI", 9, "bold"))
        style.configure("TLabel", background=BG, foreground=TEXT)
        style.configure("TButton", padding=(8, 3), background="#f0e2e6", foreground=TEXT, bordercolor="#e0ccd2", focuscolor=ACCENT)
        style.map("TButton", background=[("active", "#e6cbd3")])
        style.configure("Treeview", background="#ffffff", fieldbackground="#ffffff", foreground=TEXT, rowheight=22, bordercolor="#efe5e8")
        style.configure("Treeview.Heading", background="#f3e7ea", foreground=ACCENT, relief="flat")
        style.map("Treeview", background=[("selected", "#d9a7b4")], foreground=[("selected", "#ffffff")])

    def _build(self):
        self.status_var = tk.StringVar(value="等待操作")
        top = ttk.Frame(self)
        top.pack(fill="x", padx=10, pady=(8, 2))
        ttk.Label(top, textvariable=self.status_var, style="TLabel").pack(anchor="w")

        main = ttk.Frame(self)
        main.pack(fill="both", expand=True, padx=10, pady=4)

        # 文件目录
        self.file_panel = ttk.LabelFrame(main, text=" 文件目录 ", padding=8)
        self.file_panel.pack(side="left", fill="y")
        self.file_tree = ttk.Treeview(
            self.file_panel,
            columns=("size", "blocks", "created", "state"),
            show="tree headings",
            height=15,
        )
        self.file_tree.heading("#0", text="文件名")
        self.file_tree.heading("size", text="字节")
        self.file_tree.heading("blocks", text="块数")
        self.file_tree.heading("created", text="创建时间")
        self.file_tree.heading("state", text="状态")
        self.file_tree.column("#0", width=120, anchor="w")
        self.file_tree.column("size", width=52, anchor="center")
        self.file_tree.column("blocks", width=46, anchor="center")
        self.file_tree.column("created", width=92, anchor="center")
        self.file_tree.column("state", width=64, anchor="center")
        self.file_tree.grid(row=0, column=0, sticky="nsew")
        fsb = ttk.Scrollbar(self.file_panel, orient="vertical", command=self.file_tree.yview)
        fsb.grid(row=0, column=1, sticky="ns")
        self.file_tree.configure(yscrollcommand=fsb.set)
        self.file_panel.rowconfigure(0, weight=1)
        fb = ttk.Frame(self.file_panel)
        fb.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(8, 0))
        for text, cmd in (("新建", self._on_new), ("删除", self._on_delete), ("读取/运行", self._on_read), ("写入", self._on_write)):
            ttk.Button(fb, text=text, command=cmd, width=10).pack(side="left", padx=2)

        # 模拟磁盘
        self.disk_panel = ttk.LabelFrame(main, text=" 模拟磁盘 · 1024 块 × 64 字节 ", padding=6)
        self.disk_panel.pack(side="left", fill="both", expand=True, padx=8)
        self.disk_canvas = tk.Canvas(self.disk_panel, width=448, height=448, bg="#ffffff", highlightthickness=0)
        self.disk_canvas.pack()
        self.disk_items = []
        for block in range(C.TOTAL_BLOCKS):
            row, col = divmod(block, 32)
            x = col * 14
            y = row * 14
            item = self.disk_canvas.create_rectangle(x + 1, y + 1, x + 13, y + 12, outline="", fill=FREE_CELL)
            self.disk_items.append(item)
        ttk.Label(self.disk_panel, text="深色=元数据  粉色系=文件数据  暖橙=交换区已用  浅灰=空闲").pack(pady=(4, 0))

        # 右侧：处理机/任务 + 内存
        right = ttk.Frame(main)
        right.pack(side="left", fill="y")
        self.proc_panel = ttk.LabelFrame(right, text=" 处理机 / 任务队列 ", padding=6)
        self.proc_panel.pack(fill="x")
        self.proc_var = tk.StringVar(value="处理机：空闲")
        self.sched_var = tk.StringVar(value="调度器：就绪")
        ttk.Label(self.proc_panel, textvariable=self.proc_var).pack(anchor="w")
        ttk.Label(self.proc_panel, textvariable=self.sched_var).pack(anchor="w", pady=(0, 4))
        self.task_tree = ttk.Treeview(
            self.proc_panel,
            columns=("pid", "name", "total", "remain", "frames", "state"),
            show="headings",
            height=7,
        )
        for col, title, width in (
            ("pid", "PID", 36), ("name", "文件", 92), ("total", "总块", 42),
            ("remain", "剩余", 42), ("frames", "页框", 42), ("state", "状态", 56),
        ):
            self.task_tree.heading(col, text=title)
            self.task_tree.column(col, width=width, anchor="center")
        self.task_tree.pack(fill="x")
        controls = ttk.Frame(self.proc_panel)
        controls.pack(fill="x", pady=(6, 0))
        ttk.Button(controls, text="暂停调度", command=self._pause_sched, width=8).pack(side="left", padx=1)
        ttk.Button(controls, text="恢复调度", command=self._resume_sched, width=8).pack(side="left", padx=1)
        ttk.Button(controls, text="暂停处理机", command=self._pause_proc, width=9).pack(side="left", padx=1)
        ttk.Button(controls, text="继续", command=self._resume_proc, width=6).pack(side="left", padx=1)
        ttk.Button(controls, text="中止任务", command=self._abort_task, width=8).pack(side="left", padx=1)

        self.mem_panel = ttk.LabelFrame(right, text=" 模拟内存 · 16 页框 × 64 字节 ", padding=6)
        self.mem_panel.pack(fill="x", pady=(8, 0))
        self.mem_canvas = tk.Canvas(self.mem_panel, width=400, height=260, bg=BG, highlightthickness=0)
        self.mem_canvas.pack()
        self.mem_cells = []
        for i in range(C.MEM_FRAMES):
            row, col = divmod(i, 4)
            x = col * 100
            y = row * 65
            rect = self.mem_canvas.create_rectangle(x + 3, y + 3, x + 97, y + 62, outline="#eadde1", fill=FREE_CELL)
            txt = self.mem_canvas.create_text(x + 50, y + 32, text="空闲", fill=TEXT, font=("Microsoft YaHei UI", 9))
            self.mem_cells.append((rect, txt))

        # 底部：输出 + 日志
        bottom = ttk.Frame(self)
        bottom.pack(fill="both", expand=False, padx=10, pady=(2, 8))
        out_panel = ttk.LabelFrame(bottom, text=" 处理机输出（当前任务的文件内容） ", padding=4)
        out_panel.pack(side="left", fill="both", expand=True)
        self.out_text = tk.Text(out_panel, height=11, wrap="word", relief="flat", bg="#ffffff", fg=TEXT)
        self.out_text.pack(side="left", fill="both", expand=True)
        osb = ttk.Scrollbar(out_panel, orient="vertical", command=self.out_text.yview)
        osb.pack(side="right", fill="y")
        self.out_text.configure(yscrollcommand=osb.set)
        log_panel = ttk.LabelFrame(bottom, text=" 日志 ", padding=4)
        log_panel.pack(side="left", fill="both", expand=True, padx=(8, 0))
        self.log_text = tk.Text(log_panel, height=11, wrap="word", relief="flat", bg="#ffffff", fg=TEXT)
        self.log_text.pack(side="left", fill="both", expand=True)
        lsb = ttk.Scrollbar(log_panel, orient="vertical", command=self.log_text.yview)
        lsb.pack(side="right", fill="y")
        self.log_text.configure(yscrollcommand=lsb.set)

    # ---------- 事件 ----------
    def _selected_file(self):
        sel = self.file_tree.selection()
        if not sel:
            messagebox.showinfo("提示", "请先在文件目录中选中一个文件")
            return None
        return sel[0]

    def _run_bg(self, fn, *args):
        t = threading.Thread(target=fn, args=args, daemon=True)
        t.start()

    def _on_new(self):
        dlg = NewFileDialog(self)
        if dlg.result is not None:
            name, content = dlg.result
            self._run_bg(self.kernel.create_file, name, content)

    def _on_delete(self):
        name = self._selected_file()
        if not name:
            return
        if messagebox.askyesno("确认删除", f"确定删除文件 {name} 并回收其盘块吗？"):
            self._run_bg(self.kernel.delete_file, name)

    def _on_read(self):
        name = self._selected_file()
        if not name:
            return
        self._run_bg(self.kernel.read_file, name)

    def _on_write(self):
        name = self._selected_file()
        if not name:
            return
        try:
            initial = self.kernel.disk.read_all(name).decode("utf-8", errors="replace")
        # 文件可能已损坏或读不出来，此时退回空内容，仍允许用户重写。
        except Exception:  # noqa: BLE001
            initial = ""
        dlg = ContentDialog(self, "写入文件：" + name, initial)
        if dlg.result is not None:
            self._run_bg(self.kernel.write_file, name, dlg.result)

    def _pause_sched(self):
        self.kernel.pause_scheduler()

    def _resume_sched(self):
        self.kernel.resume_scheduler()

    def _pause_proc(self):
        self.kernel.pause_processor()

    def _resume_proc(self):
        self.kernel.resume_processor()

    def _abort_task(self):
        self.kernel.abort_current_task()

    # ---------- 刷新 ----------
    def _refresh(self):
        try:
            self._apply(self.kernel.get_snapshot())
        # 定时刷新不能因一次异常中断，否则界面会停止更新。
        except Exception as exc:  # noqa: BLE001
            self.status_var.set("刷新异常：" + str(exc))
        self.after(200, self._refresh)

    def _apply(self, snap):
        busy = {t["name"] for t in snap["tasks"] if t["state"] in ACTIVE_STATES}
        sel = self.file_tree.selection()
        self.file_tree.delete(*self.file_tree.get_children())
        for f in snap["files"]:
            created = time.strftime("%m-%d %H:%M", time.localtime(f["created"]))
            st = "内存中" if f["name"] in busy else "空闲"
            self.file_tree.insert("", "end", iid=f["name"], text=f["name"], values=(f["size"], f["count"], created, st))
        if sel and self.file_tree.exists(sel[0]):
            self.file_tree.selection_set(sel[0])

        self.task_tree.delete(*self.task_tree.get_children())
        for t in snap["tasks"]:
            self.task_tree.insert("", "end", values=(t["pid"], t["name"], t["total_pages"], t["remaining"], t["frames"], t["state"]))

        owner = snap["owner"]
        names = sorted(set(owner.values()))
        palette = {n: FILE_COLORS[i % len(FILE_COLORS)] for i, n in enumerate(names)}
        swap_used = set(snap["memory"]["swap_used"])
        for b in range(C.TOTAL_BLOCKS):
            if b < C.DATA_START:
                color = META_CELL
            elif b >= C.SWAP_START:
                color = SWAP_USED if (b - C.SWAP_START) in swap_used else SWAP_FREE
            else:
                n = owner.get(b)
                color = palette.get(n, FREE_CELL) if n else FREE_CELL
            if self._disk_last.get(b) != color:
                self.disk_canvas.itemconfig(self.disk_items[b], fill=color)
                self._disk_last[b] = color

        for f in snap["memory"]["frames"]:
            rect, txt = self.mem_cells[f["index"]]
            if f["pid"] is None:
                fill = FREE_CELL
                label = "空闲"
            else:
                fill = MEM_DIRTY if f["dirty"] else MEM_USED
                label = f"P{f['pid']}\n页{f['page_no']}"
            self.mem_canvas.itemconfig(rect, fill=fill)
            self.mem_canvas.itemconfig(txt, text=label)

        proc = snap["processor"]
        self.proc_var.set(f"处理机：{proc['state']}    当前任务：{proc['current'] or '无'}")
        sch = snap["scheduler"]
        self.sched_var.set(f"调度器：{'运行' if sch['enabled'] else '暂停'}    等待队列：{sch['ready']} 个")
        stats = snap["stats"]
        self.status_var.set(
            f"磁盘空闲 {snap['disk']['free_data']} 块 · 内存空闲 {snap['memory']['free_frames']} 页 · "
            f"交换区占用 {snap['memory']['swap_used_count']}/{C.SWAP_BLOCKS} · "
            f"缺页 {stats['faults']} · 置换 {stats['evictions']} · 换出写回 {stats['swap_writes']}"
        )

        text = snap["display_text"]
        if text != self._last_output:
            self._last_output = text
            self.out_text.delete("1.0", "end")
            self.out_text.insert("1.0", text)
            self.out_text.see("end")

        logs = snap["logs"]
        if len(logs) < self._last_log_count or (len(logs) == self._last_log_count and logs and logs[-1] != self._last_log_last):
            self.log_text.delete("1.0", "end")
            self._last_log_count = 0
        if len(logs) > self._last_log_count:
            for line in logs[self._last_log_count:]:
                self.log_text.insert("end", line + "\n")
            self._last_log_count = len(logs)
            self._last_log_last = logs[-1]
            self.log_text.see("end")

    def _on_close(self):
        try:
            self.kernel.shutdown()
        finally:
            self.destroy()


def run_gui(kernel):
    app = App(kernel)
    app.mainloop()
