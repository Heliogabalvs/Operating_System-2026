"""Terminal-style GUI: disk, memory, CPU, task queue, and file directory."""
import os
import threading
import time
import tkinter as tk
import tkinter.font as tkfont
from tkinter import ttk

from . import config as C

BG = "#000000"
PANEL = "#020904"
TEXT = "#39ff14"
BRIGHT = "#b6ff9b"
DIM = "#1b7a2f"
GRID = "#07200d"
SELECT_BG = "#000000"
SELECT_FG = "#ffffff"
HEADING_HOVER_BG = "#ffffff"
HEADING_HOVER_FG = "#8a2be2"
CURSOR_BLINK_MS = 250
FREE_CELL = "#03120a"
META_CELL = "#12351c"
SWAP_USED = "#9dff5a"
SWAP_FREE = "#07200d"
MEM_USED = "#1f6b2a"
MEM_DIRTY = "#4fc35c"
FILE_COLORS = [
    "#0d3d1c", "#115a27", "#177031", "#1f8a3b",
    "#2aa84b", "#3fc45c", "#176b3d", "#1e874d",
]
ACTIVE_STATES = ("加载中", "就绪", "调度中", "运行", "暂停")
STATE_TEXT = {
    "新建": "NEW",
    "加载中": "LOADING",
    "就绪": "READY",
    "调度中": "SCHEDULED",
    "运行": "RUNNING",
    "暂停": "PAUSED",
    "完成": "DONE",
    "中止": "ABORTED",
    "失败": "FAILED",
    "空闲": "IDLE",
}
FONT_FAMILY = "Terminal"
SCALE = 1.0
FONT_POINTS = 10
_DPI_READY = False


def _enable_dpi_awareness():
    global _DPI_READY
    if _DPI_READY or os.name != "nt":
        return
    _DPI_READY = True
    try:
        import ctypes

        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except (AttributeError, OSError):
        try:
            import ctypes

            ctypes.windll.user32.SetProcessDPIAware()
        except (AttributeError, OSError):
            pass


def _detect_font():
    global FONT_FAMILY
    try:
        families = tkfont.families()
    except (tk.TclError, RuntimeError):
        return
    for candidate in ("Terminal", "Fixedsys", "OCR A Extended", "Courier"):
        if candidate in families:
            FONT_FAMILY = candidate
            return


def _init_scale(root):
    global SCALE, FONT_POINTS
    SCALE = max(1.0, root.winfo_fpixels("1i") / 96.0)
    target_width = 72.0 * SCALE
    target_height = 12.0 * SCALE
    best_score = None
    best_size = 10
    for size in range(8, 31):
        probe = tkfont.Font(root=root, family=FONT_FAMILY, size=size)
        score = abs(probe.measure("SCHEDULED") - target_width) * 10
        score += abs(probe.metrics("linespace") - target_height)
        if best_score is None or score < best_score:
            best_score = score
            best_size = size
    FONT_POINTS = best_size


def _px(value):
    return max(1, round(value * SCALE))


def _font(size=10, weight="normal"):
    return (FONT_FAMILY, FONT_POINTS, weight)


def _cursor_width():
    """Width of one ASCII character cell in the current terminal font."""
    return max(1, tkfont.Font(family=FONT_FAMILY, size=FONT_POINTS).measure("M"))


def _button(parent, text, command, width=9):
    return tk.Button(
        parent, text=text, command=command, width=width,
        bg=BG, fg=TEXT, activebackground=DIM, activeforeground=BRIGHT,
        relief="flat", bd=0, highlightthickness=_px(1),
        highlightbackground=GRID, highlightcolor=DIM,
        font=_font(10), padx=_px(2), pady=_px(1),
    )


def _text(parent, **kwargs):
    opts = {
        "relief": "flat",
        "bd": 0,
        "highlightthickness": _px(1),
        "highlightbackground": GRID,
        "highlightcolor": TEXT,
        "bg": BG,
        "fg": TEXT,
        "insertbackground": TEXT,
        "selectbackground": SELECT_BG,
        "selectforeground": SELECT_FG,
        "inactiveselectbackground": SELECT_BG,
        "font": _font(10),
        "wrap": "word",
        "blockcursor": True,
        "insertborderwidth": 0,
        "insertofftime": CURSOR_BLINK_MS,
        "insertontime": CURSOR_BLINK_MS,
        "insertwidth": 0,
    }
    opts.update(kwargs)
    return tk.Text(parent, **opts)


class TerminalDialog(tk.Toplevel):
    def __init__(self, parent, title):
        super().__init__(parent)
        self.title(title)
        self.configure(bg=BG)
        self.resizable(False, False)
        self.result = None
        self.transient(parent)


class AlertDialog(TerminalDialog):
    def __init__(self, parent, title, message):
        super().__init__(parent, title)
        tk.Label(
            self, text=message, bg=BG, fg=TEXT, font=_font(10),
            wraplength=_px(420), justify="left",
        ).pack(padx=_px(18), pady=(_px(18), _px(10)))
        _button(self, "OK", self.destroy, width=12).pack(pady=(0, _px(14)))
        self.grab_set()
        self.wait_window()


class ConfirmDialog(TerminalDialog):
    def __init__(self, parent, title, message):
        super().__init__(parent, title)
        tk.Label(
            self, text=message, bg=BG, fg=TEXT, font=_font(10),
            wraplength=_px(420), justify="left",
        ).pack(padx=_px(18), pady=(_px(18), _px(10)))
        bar = tk.Frame(self, bg=BG)
        bar.pack(pady=(0, _px(14)))
        _button(bar, "YES", self._yes, width=10).pack(side="left", padx=_px(6))
        _button(bar, "NO", self.destroy, width=10).pack(side="left", padx=_px(6))
        self.grab_set()
        self.wait_window()

    def _yes(self):
        self.result = True
        self.destroy()


class NewFileDialog(TerminalDialog):
    def __init__(self, parent):
        super().__init__(parent, "NEW FILE")
        tk.Label(self, text="FILE NAME", bg=BG, fg=TEXT, font=_font(10)).grid(
            row=0, column=0, sticky="w", padx=_px(10), pady=(_px(10), _px(2))
        )
        self.name_var = tk.StringVar()
        tk.Entry(
            self, textvariable=self.name_var, width=46,
            relief="flat", bg=PANEL, fg=TEXT, insertbackground=TEXT,
            highlightthickness=_px(1), highlightbackground=GRID,
            highlightcolor=TEXT, selectbackground=SELECT_BG,
            selectforeground=SELECT_FG,
            insertofftime=CURSOR_BLINK_MS, insertontime=CURSOR_BLINK_MS,
            insertwidth=_cursor_width(), insertborderwidth=0,
            font=_font(10),
        ).grid(row=1, column=0, padx=_px(10), sticky="ew")
        tk.Label(self, text="CONTENT", bg=BG, fg=TEXT, font=_font(10)).grid(
            row=2, column=0, sticky="w", padx=_px(10), pady=(_px(10), _px(2))
        )
        self.text = _text(self, width=48, height=10)
        self.text.grid(row=3, column=0, padx=_px(10))
        self.text.insert("1.0", "Hello OS")
        bar = tk.Frame(self, bg=BG)
        bar.grid(row=4, column=0, pady=_px(10))
        _button(bar, "OK", self._ok, width=10).pack(side="left", padx=_px(4))
        _button(bar, "CANCEL", self.destroy, width=10).pack(side="left", padx=_px(4))
        self.grab_set()
        self.wait_window()

    def _ok(self):
        name = self.name_var.get().strip()
        if not name:
            AlertDialog(self, "NOTICE", "FILE NAME CANNOT BE EMPTY")
            return
        self.result = (name, self.text.get("1.0", "end-1c"))
        self.destroy()


class ContentDialog(TerminalDialog):
    def __init__(self, parent, title, initial=""):
        super().__init__(parent, title)
        tk.Label(self, text="NEW CONTENT", bg=BG, fg=TEXT, font=_font(10)).grid(
            row=0, column=0, sticky="w", padx=_px(10), pady=(_px(10), _px(2))
        )
        self.text = _text(self, width=48, height=10)
        self.text.grid(row=1, column=0, padx=_px(10))
        self.text.insert("1.0", initial)
        bar = tk.Frame(self, bg=BG)
        bar.grid(row=2, column=0, pady=_px(10))
        _button(bar, "OK", self._ok, width=10).pack(side="left", padx=_px(4))
        _button(bar, "CANCEL", self.destroy, width=10).pack(side="left", padx=_px(4))
        self.grab_set()
        self.wait_window()

    def _ok(self):
        self.result = self.text.get("1.0", "end-1c")
        self.destroy()


class App(tk.Tk):
    def __init__(self, kernel):
        _enable_dpi_awareness()
        super().__init__()
        _detect_font()
        _init_scale(self)
        self.kernel = kernel
        self.option_add("*selectBackground", SELECT_BG)
        self.option_add("*selectForeground", SELECT_FG)
        self.option_add("*insertOffTime", CURSOR_BLINK_MS)
        self.option_add("*insertOnTime", CURSOR_BLINK_MS)
        self.option_add("*Text.insertWidth", 0)
        self.option_add("*Entry.insertWidth", _cursor_width())
        self.option_add("*insertBorderWidth", 0)
        self.option_add("*blockCursor", True)
        self.title("OS SIMULATOR // 202410982")
        self.geometry(f"{_px(1400)}x{_px(880)}")
        self.minsize(_px(1280), _px(780))
        self.configure(bg=BG)
        self._disk_last = {}
        self._last_log_count = 0
        self._last_log_last = ""
        self._last_output = None
        self._style()
        self._build()
        self.update_idletasks()
        width = max(_px(1400), self.winfo_reqwidth())
        height = max(_px(880), self.winfo_reqheight())
        self.geometry(f"{width}x{height}")
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.after(200, self._refresh)

    def _style(self):
        style = ttk.Style(self)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure(".", background=BG, foreground=TEXT, font=_font(10))
        style.configure("TFrame", background=BG)
        style.configure(
            "Treeview", background=BG, fieldbackground=BG, foreground=TEXT,
            rowheight=_px(20), bordercolor=GRID,
            lightcolor=GRID, darkcolor=GRID, troughcolor=BG, focuscolor=GRID,
            borderwidth=0, font=_font(10),
        )
        style.configure(
            "Treeview.Heading", background=PANEL, foreground=BRIGHT,
            relief="flat", bordercolor=GRID, lightcolor=GRID, darkcolor=GRID,
            troughcolor=BG, borderwidth=0, font=_font(10),
        )
        style.map(
            "Treeview.Heading",
            background=[("active", HEADING_HOVER_BG)],
            foreground=[("active", HEADING_HOVER_FG)],
        )
        style.map(
            "Treeview", background=[("selected", SELECT_BG)],
            foreground=[("selected", SELECT_FG)],
        )
        style.configure(
            "Vertical.TScrollbar", background=BG, troughcolor=BG,
            bordercolor=GRID, arrowcolor=TEXT, darkcolor=GRID, lightcolor=GRID,
            relief="flat",
        )

    def _panel(self, parent, title):
        return tk.LabelFrame(
            parent, text=title, bg=BG, fg=BRIGHT, font=_font(10),
            bd=0, highlightthickness=_px(1), highlightbackground=GRID,
            highlightcolor=TEXT, labelanchor="nw", padx=_px(6), pady=_px(4),
        )

    def _build(self):
        self.status_var = tk.StringVar(value="> READY // WAITING FOR COMMAND")
        top = tk.Frame(self, bg=BG)
        top.pack(fill="x", padx=_px(10), pady=(_px(8), _px(2)))
        tk.Label(
            top, textvariable=self.status_var, bg=BG, fg=TEXT,
            font=_font(10), anchor="w",
        ).pack(fill="x")

        main = tk.Frame(self, bg=BG)
        main.pack(fill="both", expand=True, padx=_px(10), pady=_px(4))

        self.file_panel = self._panel(main, " FILES ")
        self.file_panel.pack(side="left", fill="y")
        self.file_tree = ttk.Treeview(
            self.file_panel,
            columns=("size", "blocks", "created", "state"),
            show="tree headings",
            height=15,
        )
        self.file_tree.heading("#0", text="FILE")
        self.file_tree.heading("size", text="BYTES")
        self.file_tree.heading("blocks", text="BLOCKS")
        self.file_tree.heading("created", text="CREATED")
        self.file_tree.heading("state", text="STATE")
        self.file_tree.column("#0", width=_px(130), anchor="w")
        self.file_tree.column("size", width=_px(52), anchor="center")
        self.file_tree.column("blocks", width=_px(56), anchor="center")
        self.file_tree.column("created", width=_px(92), anchor="center")
        self.file_tree.column("state", width=_px(60), anchor="center")
        self.file_tree.grid(row=0, column=0, sticky="nsew")
        self.file_panel.rowconfigure(0, weight=1)
        fb = tk.Frame(self.file_panel, bg=BG)
        fb.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(_px(8), 0))
        for text, cmd, width in (
            ("NEW", self._on_new, 7),
            ("DELETE", self._on_delete, 8),
            ("READ/RUN", self._on_read, 10),
            ("WRITE", self._on_write, 8),
        ):
            _button(fb, text, cmd, width=width).pack(side="left", padx=_px(2))

        self.disk_panel = self._panel(main, " SIMULATED DISK // 1024 BLOCKS x 64 BYTES ")
        self.disk_panel.pack(side="left", fill="both", expand=True, padx=_px(8))
        cell = _px(14)
        self.disk_canvas = tk.Canvas(
            self.disk_panel, width=32 * cell, height=32 * cell, bg=BG,
            highlightthickness=0,
        )
        self.disk_canvas.pack()
        self.disk_items = []
        for block in range(C.TOTAL_BLOCKS):
            row, col = divmod(block, 32)
            x = col * cell
            y = row * cell
            item = self.disk_canvas.create_rectangle(
                x + _px(1), y + _px(1), x + cell - _px(1), y + cell - _px(2),
                outline="", fill=FREE_CELL,
            )
            self.disk_items.append(item)
        tk.Label(
            self.disk_panel, text="META | FILE DATA | SWAP USED | FREE",
            bg=BG, fg=DIM, font=_font(9),
        ).pack(pady=(_px(4), 0))

        right = tk.Frame(main, bg=BG)
        right.pack(side="left", fill="y")
        self.proc_panel = self._panel(right, " CPU / TASK QUEUE ")
        self.proc_panel.pack(fill="x")
        self.proc_var = tk.StringVar(value="CPU: IDLE    TASK: -")
        self.sched_var = tk.StringVar(value="SCHEDULER: RUN    READY QUEUE: 0")
        tk.Label(
            self.proc_panel, textvariable=self.proc_var, bg=BG, fg=TEXT,
            font=_font(10), anchor="w",
        ).pack(fill="x")
        tk.Label(
            self.proc_panel, textvariable=self.sched_var, bg=BG, fg=TEXT,
            font=_font(10), anchor="w",
        ).pack(fill="x", pady=(0, _px(4)))
        self.task_tree = ttk.Treeview(
            self.proc_panel,
            columns=("pid", "name", "total", "remain", "frames", "state"),
            show="headings",
            height=7,
        )
        for col, title, width in (
            ("pid", "PID", _px(36)),
            ("name", "FILE", _px(96)),
            ("total", "PAGES", _px(46)),
            ("remain", "LEFT", _px(42)),
            ("frames", "FRAMES", _px(52)),
            ("state", "STATE", _px(88)),
        ):
            self.task_tree.heading(col, text=title)
            self.task_tree.column(col, width=width, anchor="center")
        self.task_tree.pack(fill="x")
        controls = tk.Frame(self.proc_panel, bg=BG)
        controls.pack(fill="x", pady=(_px(6), 0))
        row1 = tk.Frame(controls, bg=BG)
        row1.pack(fill="x")
        row2 = tk.Frame(controls, bg=BG)
        row2.pack(fill="x", pady=(_px(2), 0))
        _button(row1, "PAUSE SCHED", self._pause_sched, width=13).pack(side="left", padx=_px(1))
        _button(row1, "RESUME SCHED", self._resume_sched, width=13).pack(side="left", padx=_px(1))
        _button(row2, "PAUSE CPU", self._pause_proc, width=11).pack(side="left", padx=_px(1))
        _button(row2, "RESUME", self._resume_proc, width=9).pack(side="left", padx=_px(1))
        _button(row2, "ABORT TASK", self._abort_task, width=12).pack(side="left", padx=_px(1))

        self.mem_panel = self._panel(right, " SIMULATED MEMORY // 16 FRAMES x 64 BYTES ")
        self.mem_panel.pack(fill="x", pady=(_px(8), 0))
        cell_w = _px(100)
        cell_h = _px(65)
        self.mem_canvas = tk.Canvas(
            self.mem_panel, width=4 * cell_w, height=4 * cell_h, bg=BG,
            highlightthickness=0,
        )
        self.mem_canvas.pack()
        self.mem_cells = []
        for i in range(C.MEM_FRAMES):
            row, col = divmod(i, 4)
            x = col * cell_w
            y = row * cell_h
            rect = self.mem_canvas.create_rectangle(
                x + _px(3), y + _px(3), x + cell_w - _px(3),
                y + cell_h - _px(3), outline=GRID, fill=FREE_CELL,
            )
            txt = self.mem_canvas.create_text(
                x + cell_w // 2, y + cell_h // 2, text="IDLE", fill=TEXT,
                font=_font(9),
            )
            self.mem_cells.append((rect, txt))

        bottom = tk.Frame(self, bg=BG)
        bottom.pack(fill="both", expand=False, padx=_px(10), pady=(_px(2), _px(8)))
        out_panel = self._panel(bottom, " CPU OUTPUT ")
        out_panel.pack(side="left", fill="both", expand=True)
        self.out_text = _text(
            out_panel, height=11,
            selectbackground=HEADING_HOVER_BG,
            selectforeground=HEADING_HOVER_FG,
            inactiveselectbackground=HEADING_HOVER_BG,
        )
        self.out_text.pack(side="left", fill="both", expand=True)
        log_panel = self._panel(bottom, " SYSTEM LOG ")
        log_panel.pack(side="left", fill="both", expand=True, padx=(_px(8), 0))
        self.log_text = _text(
            log_panel, height=11,
            selectbackground=HEADING_HOVER_BG,
            selectforeground=HEADING_HOVER_FG,
            inactiveselectbackground=HEADING_HOVER_BG,
        )
        self.log_text.pack(side="left", fill="both", expand=True)

    # ---------- events ----------
    def _selected_file(self):
        sel = self.file_tree.selection()
        if not sel:
            AlertDialog(self, "NOTICE", "SELECT A FILE FIRST")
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
        dlg = ConfirmDialog(self, "CONFIRM DELETE", f"DELETE FILE {name} AND FREE ITS BLOCKS?")
        if dlg.result:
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
        dlg = ContentDialog(self, "WRITE FILE: " + name, initial)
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

    # ---------- refresh ----------
    def _refresh(self):
        try:
            self._apply(self.kernel.get_snapshot())
        # 定时刷新不能因一次异常中断，否则界面会停止更新。
        except Exception as exc:  # noqa: BLE001
            self.status_var.set("> REFRESH ERROR: " + str(exc))
        self.after(200, self._refresh)

    def _apply(self, snap):
        busy = {t["name"] for t in snap["tasks"] if t["state"] in ACTIVE_STATES}
        sel = self.file_tree.selection()
        self.file_tree.delete(*self.file_tree.get_children())
        for f in snap["files"]:
            created = time.strftime("%m-%d %H:%M", time.localtime(f["created"]))
            st = "LOADED" if f["name"] in busy else "IDLE"
            self.file_tree.insert(
                "", "end", iid=f["name"], text=f["name"],
                values=(f["size"], f["count"], created, st),
            )
        if sel and self.file_tree.exists(sel[0]):
            self.file_tree.selection_set(sel[0])

        self.task_tree.delete(*self.task_tree.get_children())
        for t in snap["tasks"]:
            state = STATE_TEXT.get(t["state"], t["state"])
            self.task_tree.insert(
                "", "end",
                values=(
                    t["pid"], t["name"], t["total_pages"],
                    t["remaining"], t["frames"], state,
                ),
            )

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
                label = "IDLE"
            else:
                fill = MEM_DIRTY if f["dirty"] else MEM_USED
                label = f"P{f['pid']} F{f['page_no']}"
            self.mem_canvas.itemconfig(rect, fill=fill)
            self.mem_canvas.itemconfig(txt, text=label)

        proc = snap["processor"]
        proc_state = STATE_TEXT.get(proc["state"], proc["state"])
        self.proc_var.set(f"CPU: {proc_state}    TASK: {proc['current'] or '-'}")
        sch = snap["scheduler"]
        self.sched_var.set(
            f"SCHEDULER: {'RUN' if sch['enabled'] else 'PAUSED'}    READY QUEUE: {sch['ready']}"
        )
        stats = snap["stats"]
        self.status_var.set(
            f"> FREE BLOCKS {snap['disk']['free_data']} // "
            f"FREE FRAMES {snap['memory']['free_frames']} // "
            f"SWAP {snap['memory']['swap_used_count']}/{C.SWAP_BLOCKS} // "
            f"FAULTS {stats['faults']} // EVICTIONS {stats['evictions']} // "
            f"SWAP WRITES {stats['swap_writes']}"
        )

        text = snap["display_text"]
        if text != self._last_output:
            self._last_output = text
            self.out_text.delete("1.0", "end")
            self.out_text.insert("1.0", text)
            self.out_text.see("end")

        logs = snap["logs"]
        if len(logs) < self._last_log_count or (
            len(logs) == self._last_log_count and logs and logs[-1] != self._last_log_last
        ):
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
