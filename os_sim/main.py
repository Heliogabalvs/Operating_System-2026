"""程序入口。"""
import argparse
import os

from . import config as C
from .kernel import Kernel


def main(argv=None):
    """命令行入口：解析 --delay / --disk / --tui，创建 Kernel，进入 GUI 或 TUI，最后在 finally 里 shutdown。"""
    parser = argparse.ArgumentParser(description="OS simulator")
    parser.add_argument("--delay", type=float, default=C.DEFAULT_DELAY, help="delay per block operation (seconds)")
    parser.add_argument("--disk", default=None, help="simulated disk image path")
    parser.add_argument("--tui", action="store_true", help="use the full-screen terminal UI instead of the Tkinter window")
    args = parser.parse_args(argv)
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    disk_path = args.disk or os.path.join(root, "disk.img")
    kernel = Kernel(disk_path=disk_path, delay=args.delay)
    try:
        if args.tui:
            from .tui import run_tui
            run_tui(kernel)
        else:
            from .gui import run_gui
            run_gui(kernel)
    finally:
        kernel.shutdown()


if __name__ == "__main__":
    main()
