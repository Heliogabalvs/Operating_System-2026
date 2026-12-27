"""程序入口。"""
import argparse
import os

from . import config as C
from .kernel import Kernel


def main(argv=None):
    parser = argparse.ArgumentParser(description="操作系统模拟器")
    parser.add_argument("--delay", type=float, default=C.DEFAULT_DELAY, help="每块操作延时（秒）")
    parser.add_argument("--disk", default=None, help="模拟磁盘文件路径")
    args = parser.parse_args(argv)
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    disk_path = args.disk or os.path.join(root, "disk.img")
    kernel = Kernel(disk_path=disk_path, delay=args.delay)
    try:
        from .gui import run_gui
        run_gui(kernel)
    finally:
        kernel.shutdown()


if __name__ == "__main__":
    main()
