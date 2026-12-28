"""Full-screen ANSI terminal UI for the OS simulator."""
import os
import queue
import sys
import threading
import time
import unicodedata

from . import config as C

SGR_BG = "\x1b[40m"
SGR_RESET = "\x1b[0m"
SGR_FG_RESET = "\x1b[39m"
SGR_BRIGHT = "\x1b[38;5;118m"
SGR_TEXT = "\x1b[38;5;46m"
SGR_DIM = "\x1b[38;5;34m"
SGR_DARK = "\x1b[38;5;22m"
SGR_REVERSE = "\x1b[7m"
SGR_NO_REVERSE = "\x1b[27m"

FILE_PALETTE = (28, 40, 46, 64, 70, 76, 112, 154)
STATE_TEXT = {
    "新建": "NEW",
    "加载中": "LOAD",
    "就绪": "READY",
    "调度中": "SCHED",
    "运行": "RUN",
    "暂停": "PAUSE",
    "完成": "DONE",
    "中止": "ABORT",
    "失败": "FAIL",
    "空闲": "IDLE",
}
ACTIVE_STATES = ("加载中", "就绪", "调度中", "运行", "暂停")


def _char_width(ch):
    return 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1


def _disp_width(text):
    return sum(_char_width(ch) for ch in text)


def _truncate(text, width):
    out = []
    used = 0
    for ch in text:
        cw = _char_width(ch)
        if used + cw > width:
            break
        out.append(ch)
        used += cw
    return "".join(out)


def _fit(text, width):
    text = _truncate(text, width)
    return text + " " * (width - _disp_width(text))


def _rjust(text, width):
    text = _truncate(text, width)
    return " " * (width - _disp_width(text)) + text


def _one_line(text):
    return "".join(" " if ord(ch) < 32 or ord(ch) == 127 else ch for ch in text)


def _sanitize(text):
    out = []
    for ch in text:
        code = ord(ch)
        if ch == "\n":
            out.append(ch)
        elif ch == "\t":
            out.append("    ")
        elif code < 32 or code == 127:
            out.append(" ")
        else:
            out.append(ch)
    return "".join(out)


def _wrap(text, width):
    lines = []
    for raw in text.split("\n"):
        raw = raw.rstrip("\r")
        if raw == "":
            lines.append("")
            continue
        line = []
        used = 0
        for ch in raw:
            cw = _char_width(ch)
            if used + cw > width and line:
                lines.append("".join(line))
                line = []
                used = 0
            line.append(ch)
            used += cw
        lines.append("".join(line))
    return lines or [""]


def _tail_wrapped(text, width, count):
    if count <= 0:
        return []
    if not text:
        return [""] * count
    wrapped = _wrap(_sanitize(text), max(1, width))
    return ([""] * max(0, count - len(wrapped)) + wrapped)[-count:]


def _fg(text, color=SGR_TEXT, reverse=False):
    if reverse:
        return SGR_REVERSE + color + text + SGR_NO_REVERSE + SGR_FG_RESET
    return color + text + SGR_FG_RESET


def _screen_line(fragment):
    return SGR_BG + fragment + SGR_RESET


def _enable_vt_mode():
    if os.name != "nt":
        return True
    import ctypes

    kernel32 = ctypes.windll.kernel32
    kernel32.GetStdHandle.restype = ctypes.c_void_p
    kernel32.GetConsoleMode.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint)]
    kernel32.SetConsoleMode.argtypes = [ctypes.c_void_p, ctypes.c_uint]
    handle = kernel32.GetStdHandle(-11)
    mode = ctypes.c_uint()
    if not kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
        return False
    return bool(kernel32.SetConsoleMode(handle, mode.value | 0x0004))


class Tui:
    def __init__(self, kernel, delay=0.15):
        self.kernel = kernel
        self.delay = delay
        self.running = True
        self.selected = 0
        self.scroll = 0
        self.message = "READY // WAITING FOR COMMAND"
        self._messages = queue.Queue()
        self._pending_confirm = None
        self._last_screen = None
        self._size = (0, 0)
        self._old_term = None

    # ---------- terminal lifecycle ----------
    def _enter(self):
        if not _enable_vt_mode():
            raise SystemExit("ANSI VT mode is not available in this console")
        if os.name != "nt":
            import termios
            import tty

            self._old_term = termios.tcgetattr(sys.stdin.fileno())
            tty.setcbreak(sys.stdin.fileno())
        sys.stdout.write("\x1b[?1049h\x1b[?25l\x1b[?7l\x1b[2J\x1b[H")
        sys.stdout.flush()

    def _leave(self):
        if self._old_term is not None:
            import termios

            termios.tcsetattr(sys.stdin.fileno(), termios.TCSADRAIN, self._old_term)
            self._old_term = None
        sys.stdout.write("\x1b[0m\x1b[?7h\x1b[?25h\x1b[?1049l")
        sys.stdout.flush()

    def _term_size(self):
        try:
            size = os.get_terminal_size()
            return max(1, size.columns), max(1, size.lines)
        except OSError:
            return 120, 30

    def _show_cursor(self):
        sys.stdout.write("\x1b[?25h")
        sys.stdout.flush()

    def _hide_cursor(self):
        sys.stdout.write("\x1b[0m\x1b[?25l")
        sys.stdout.flush()

    # ---------- input ----------
    def _read_key(self):
        if os.name == "nt":
            import msvcrt

            if not msvcrt.kbhit():
                return None
            ch = msvcrt.getwch()
            if ch in ("\x00", "\xe0"):
                code = msvcrt.getwch()
                return {
                    "H": "UP",
                    "P": "DOWN",
                    "K": "LEFT",
                    "M": "RIGHT",
                    "I": "PGUP",
                    "Q": "PGDN",
                }.get(code, "")
            if ch == "\x1b":
                return "ESC"
            return ch
        import select

        if not select.select([sys.stdin], [], [], 0)[0]:
            return None
        ch = sys.stdin.read(1)
        if ch == "\x1b":
            seq = sys.stdin.read(2) if select.select([sys.stdin], [], [], 0.01)[0] else ""
            return {"[A": "UP", "[B": "DOWN", "[C": "RIGHT", "[D": "LEFT"}.get(seq, "ESC")
        return ch

    def _read_key_blocking(self):
        if os.name == "nt":
            import msvcrt

            ch = msvcrt.getwch()
            if ch in ("\x00", "\xe0"):
                code = msvcrt.getwch()
                return {"H": "UP", "P": "DOWN", "K": "LEFT", "M": "RIGHT"}.get(code, "")
            if ch == "\x1b":
                return "ESC"
            return ch
        ch = sys.stdin.read(1)
        if ch == "\x1b":
            import select

            seq = ""
            if select.select([sys.stdin], [], [], 0.02)[0]:
                seq = sys.stdin.read(1)
                if select.select([sys.stdin], [], [], 0.02)[0]:
                    seq += sys.stdin.read(1)
            return {"[A": "UP", "[B": "DOWN", "[C": "RIGHT", "[D": "LEFT"}.get(seq, "ESC")
        return ch

    def _draw_prompt(self, label, buf):
        cols, rows = self._term_size()
        text = "".join(buf)
        room = max(8, cols - _disp_width(label) - 1)
        if _disp_width(text) > room:
            while text and _disp_width("<" + text) > room:
                text = text[1:]
            text = "<" + text
        line = _truncate(label + text, max(1, cols - 1))
        sys.stdout.write(f"\x1b[{rows};1H\x1b[2K" + SGR_BG + SGR_TEXT + line + SGR_RESET)
        sys.stdout.flush()

    def _line_input(self, label, initial=""):
        buf = list(initial)
        self._show_cursor()
        self._draw_prompt(label, buf)
        try:
            while True:
                key = self._read_key_blocking()
                if key in ("\r", "\n", "ENTER"):
                    break
                if key in ("ESC", "\x1b"):
                    return None
                if key in ("\b", "\x08", "\x7f", "BACKSPACE"):
                    if buf:
                        buf.pop()
                elif key in ("UP", "DOWN", "LEFT", "RIGHT", "PGUP", "PGDN"):
                    pass
                elif key == "\x03":
                    raise KeyboardInterrupt
                elif key and key.isprintable():
                    buf.append(key)
                self._draw_prompt(label, buf)
        finally:
            self._hide_cursor()
        return "".join(buf)

    # ---------- helpers ----------
    def _files(self):
        return self.kernel.disk.list_files()

    def _current_file(self):
        files = self._files()
        if not files or self.selected >= len(files):
            self.message = "NO FILE SELECTED"
            return None
        return files[self.selected]["name"]

    def _move_selection(self, delta):
        files = self._files()
        if not files:
            self.selected = 0
            self.scroll = 0
            self.message = "NO FILES"
            return
        self.selected = max(0, min(len(files) - 1, self.selected + delta))

    def _run_bg(self, label, fn, *args):
        def worker():
            try:
                result = fn(*args)
            except Exception as exc:  # noqa: BLE001
                result = exc
            self._messages.put((label, result))

        threading.Thread(target=worker, daemon=True).start()

    def _drain_messages(self):
        while True:
            try:
                label, result = self._messages.get_nowait()
            except queue.Empty:
                break
            if isinstance(result, Exception):
                self.message = f"ERROR: {label} // {result}"
            elif isinstance(result, tuple) and result and result[0] is False:
                self.message = f"ERROR: {label} // {result[1]}"
            else:
                self.message = f"OK: {label}"

    # ---------- commands ----------
    def _do_new(self):
        name = self._line_input("NEW FILE NAME: ")
        if name is None or not name.strip():
            self.message = "CANCELLED"
            return
        name = name.strip()
        content = self._line_input("CONTENT (\\n = newline): ")
        if content is None:
            self.message = "CANCELLED"
            return
        if content == "":
            content = "Hello OS"
        content = content.replace("\\n", "\n")
        self.message = f"CREATE {name}"
        self._run_bg(f"CREATE {name}", self.kernel.create_file, name, content)

    def _do_delete_prompt(self):
        name = self._current_file()
        if name is None:
            return
        self._pending_confirm = name
        self.message = f"DELETE FILE {_one_line(name)} AND FREE ITS BLOCKS? [y/N]"

    def _handle_confirm(self, key):
        name = self._pending_confirm
        self._pending_confirm = None
        if key in ("y", "Y"):
            self.message = f"DELETE {name}"
            self._run_bg(f"DELETE {name}", self.kernel.delete_file, name)
        else:
            self.message = "CANCELLED"

    def _do_read(self):
        name = self._current_file()
        if name is None:
            return
        self.message = f"READ {name}"
        self._run_bg(f"READ {name}", self.kernel.read_file, name)

    def _do_write(self):
        name = self._current_file()
        if name is None:
            return
        try:
            raw = self.kernel.disk.read_all(name)
            initial = raw.decode("utf-8", errors="replace").replace("\n", "\\n")
        # 文件可能已损坏或读不出来，此时让用户从空内容开始重写。
        except Exception as exc:  # noqa: BLE001
            self.message = f"READ ERROR: {exc}"
            return
        self.message = f"WRITE {name}"
        content = self._line_input("NEW CONTENT (\\n = newline, ESC = cancel): ", initial)
        if content is None:
            self.message = "CANCELLED"
            return
        content = content.replace("\\n", "\n")
        self._run_bg(f"WRITE {name}", self.kernel.write_file, name, content)

    def _handle_key(self):
        key = self._read_key()
        if key is None:
            return
        if key == "\x03":
            self.running = False
            return
        if self._pending_confirm is not None:
            self._handle_confirm(key)
            return
        if key in ("q", "Q"):
            self.running = False
        elif key in ("UP", "k"):
            self._move_selection(-1)
        elif key in ("DOWN", "j"):
            self._move_selection(1)
        elif key in ("\r", "\n", "ENTER", "r", "R"):
            self._do_read()
        elif key in ("n", "N"):
            self._do_new()
        elif key in ("d", "D"):
            self._do_delete_prompt()
        elif key in ("w", "W"):
            self._do_write()
        elif key in ("p", "P"):
            if self.kernel.scheduler.enabled.is_set():
                self.kernel.pause_scheduler()
                self.message = "SCHEDULER PAUSED"
            else:
                self.kernel.resume_scheduler()
                self.message = "SCHEDULER RESUMED"
        elif key in ("c", "C"):
            if self.kernel.processor.allow_event.is_set():
                self.kernel.pause_processor()
                self.message = "CPU PAUSED"
            else:
                self.kernel.resume_processor()
                self.message = "CPU RESUMED"
        elif key in ("a", "A"):
            self.kernel.abort_current_task()
            self.message = "ABORT SIGNAL SENT"

    # ---------- screen ----------
    def _disk_row(self, owner, palette, swap_used, row):
        parts = []
        chars = []
        prev_code = None
        for col in range(64):
            b = row * 64 + col
            if b < C.DATA_START:
                ch, code = "M", 34
            elif b >= C.SWAP_START:
                if (b - C.SWAP_START) in swap_used:
                    ch, code = "S", 118
                else:
                    ch, code = ".", 22
            else:
                name = owner.get(b)
                if name:
                    ch, code = "#", palette.get(name, 46)
                else:
                    ch, code = ".", 22
            if code != prev_code:
                if chars:
                    parts.append(f"\x1b[38;5;{prev_code}m" + "".join(chars))
                    chars = []
                prev_code = code
            chars.append(ch)
        if chars:
            parts.append(f"\x1b[38;5;{prev_code}m" + "".join(chars))
        return "".join(parts) + SGR_FG_RESET

    def compose_screen(self, snap, cols, rows):
        if cols < 120 or rows < 30:
            msg = f"TERMINAL TOO SMALL // NEED 120x30, GOT {cols}x{rows}"
            lines = [
                _screen_line(_fg(_fit(msg, cols), SGR_BRIGHT)),
                _screen_line(_fg(_fit("RESIZE THE WINDOW OR PRESS Q TO QUIT", cols), SGR_DIM)),
            ]
            lines.extend([_screen_line(_fg(" " * cols, SGR_DIM)) for _ in range(max(0, rows - 2))])
            return lines[:rows]

        files = snap["files"]
        tasks = snap["tasks"]
        if self.selected >= len(files):
            self.selected = max(0, len(files) - 1)
        self.selected = max(self.selected, 0)
        if self.selected >= self.scroll + 8:
            self.scroll = self.selected - 7
        self.scroll = min(self.scroll, max(0, len(files) - 8))

        busy = {t["name"] for t in tasks if t["state"] in ACTIVE_STATES}
        left = []
        left.append((_fit(f"FILES ({len(files)})", 34), SGR_BRIGHT, False))
        left.append((_fit(f"  {'NAME':<14} {'SIZE':>5} {'BLK':>3} {'STATE':<6} ", 34), SGR_DIM, False))
        visible = files[self.scroll:self.scroll + 8]
        for i, f in enumerate(visible):
            idx = self.scroll + i
            marker = ">" if idx == self.selected else " "
            state = "LOADED" if f["name"] in busy else "IDLE"
            row_text = (
                f"{marker} {_fit(_one_line(f['name']), 14)} {_rjust(str(f['size']), 5)} "
                f"{_rjust(str(f['count']), 3)} {_fit(state, 6)} "
            )
            left.append((_fit(row_text, 34), SGR_TEXT, idx == self.selected))
        while len(left) < 10:
            left.append((_fit("", 34), SGR_TEXT, False))
        left.append((_fit(f"TASKS ({len(tasks)})", 34), SGR_BRIGHT, False))
        left.append((_fit(f"{'PID':>3} {'FILE':<12} {'P':>2} {'L':>2} {'F':>2} {'STATE':<7} ", 34), SGR_DIM, False))
        for t in tasks[:5]:
            state = STATE_TEXT.get(t["state"], t["state"])
            row_text = (
                f"{_rjust(str(t['pid']), 3)} {_fit(_one_line(t['name']), 12)} "
                f"{_rjust(str(t['total_pages']), 2)} {_rjust(str(t['remaining']), 2)} "
                f"{_rjust(str(t['frames']), 2)} {_fit(state, 7)} "
            )
            left.append((_fit(row_text, 34), SGR_TEXT, False))
        while len(left) < 17:
            left.append((_fit("", 34), SGR_TEXT, False))

        owner = snap["owner"]
        names = sorted(set(owner.values()))
        palette = {name: FILE_PALETTE[i % len(FILE_PALETTE)] for i, name in enumerate(names)}
        swap_used = set(snap["memory"]["swap_used"])
        center = [_fg(_fit("DISK 1024 BLOCKS // M=META #=FILE S=SWAP .=FREE", 64), SGR_BRIGHT)]
        for row in range(16):
            center.append(self._disk_row(owner, palette, swap_used, row))

        frames = snap["memory"]["frames"]
        right = [_fg(_fit("MEMORY 16 FRAMES", 20), SGR_BRIGHT)]
        for row in range(4):
            for line_no in range(3):
                cells = []
                for col in range(4):
                    frame = frames[row * 4 + col]
                    if frame["pid"] is None:
                        text = ("IDLE", "-", ".")[line_no]
                        color = SGR_DARK
                    else:
                        text = (f"P{frame['pid']}", f"F{frame['page_no']}", "D" if frame["dirty"] else ".")[line_no]
                        color = SGR_BRIGHT if frame["dirty"] and line_no == 2 else SGR_TEXT
                    cells.append(_fg(_fit(text, 5), color))
                right.append("".join(cells))
        right.append(_fg(_fit("P=PID F=PAGE", 20), SGR_DIM))
        right.append(_fg(_fit("D=DIRTY  IDLE=FREE", 20), SGR_DIM))
        while len(right) < 17:
            right.append(_fg(_fit("", 20), SGR_DIM))

        proc = snap["processor"]
        cpu_state = STATE_TEXT.get(proc["state"], proc["state"])
        current = proc["current"] or "-"
        sch = snap["scheduler"]
        sched = "RUN" if sch["enabled"] else "PAUSED"
        title = "OS SIMULATOR // 202410982"
        status = f"CPU: {cpu_state}  TASK: {_truncate(_one_line(current), 12)}  SCHED: {sched}  Q: {sch['ready']}"
        status = _truncate(status, max(0, cols - _disp_width(title) - 1))
        gap = max(1, cols - _disp_width(title) - _disp_width(status))
        header1 = _fg(title, SGR_BRIGHT) + _fg(" " * gap, SGR_TEXT) + _fg(status, SGR_TEXT)

        stats = snap["stats"]
        stat_text = (
            f"FREE {snap['disk']['free_data']} BLK // FREE {snap['memory']['free_frames']} FRM // "
            f"SWAP {snap['memory']['swap_used_count']}/{C.SWAP_BLOCKS} // FAULTS {stats['faults']} // "
            f"EVICTIONS {stats['evictions']} // SWAP WRITES {stats['swap_writes']}"
        )
        header2 = _fg(_fit(stat_text, cols), SGR_DIM)

        top = []
        extra = max(0, cols - 120)
        for i in range(17):
            lf = _fg(left[i][0], left[i][1], left[i][2])
            top.append(_screen_line(lf + " " + center[i] + " " + right[i] + " " * extra))

        bottom_h = rows - 21
        left_w = (cols - 1) // 2
        right_w = cols - 1 - left_w
        out_lines = _tail_wrapped(snap["display_text"], left_w, bottom_h - 1)
        log_lines = _tail_wrapped("\n".join(snap["logs"]), right_w, bottom_h - 1)
        bottom = [
            _screen_line(
                _fg(_fit("CPU OUTPUT", left_w), SGR_BRIGHT)
                + " "
                + _fg(_fit("SYSTEM LOG", right_w), SGR_BRIGHT)
            )
        ]
        for i in range(bottom_h - 1):
            bottom.append(
                _screen_line(
                    _fg(_fit(out_lines[i], left_w), SGR_TEXT)
                    + " "
                    + _fg(_fit(log_lines[i], right_w), SGR_DIM)
                )
            )

        keys = "n NEW  d DEL  r/Enter RUN  w WRITE  p SCHED  c CPU  a ABORT  UP/DOWN SELECT  q QUIT"
        footer = [
            _screen_line(_fg(_fit(keys, cols), SGR_DIM)),
            _screen_line(
                _fg(
                    _fit("> " + _one_line(self.message), cols),
                    SGR_BRIGHT if self.message.startswith("ERROR") else SGR_TEXT,
                )
            ),
        ]

        lines = [_screen_line(header1), _screen_line(header2)]
        lines.extend(top)
        lines.extend(bottom)
        lines.extend(footer)
        return lines[:rows]

    def _render(self, snap):
        cols, rows = self._term_size()
        if (cols, rows) != self._size:
            self._size = (cols, rows)
            self._last_screen = None
            sys.stdout.write("\x1b[2J")
        lines = self.compose_screen(snap, cols, rows)
        if lines == self._last_screen:
            return
        self._last_screen = lines
        sys.stdout.write("\x1b[H" + "\r\n".join(lines))
        sys.stdout.flush()

    def run(self):
        if not sys.stdout.isatty() or not sys.stdin.isatty():
            raise SystemExit("TUI requires an interactive terminal; run it from cmd or Windows Terminal")
        self._enter()
        try:
            while self.running:
                self._drain_messages()
                snap = self.kernel.get_snapshot()
                self._render(snap)
                self._handle_key()
                time.sleep(self.delay)
        except KeyboardInterrupt:
            pass
        finally:
            self._leave()


def run_tui(kernel):
    Tui(kernel).run()
