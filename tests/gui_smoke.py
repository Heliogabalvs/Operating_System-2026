"""GUI 冒烟测试：打开窗口 1.5 秒后自动关闭。"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from os_sim.gui import App
from os_sim.kernel import Kernel


def main():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    disk = os.path.join(root, "_gui_smoke_disk.img")
    kernel = Kernel(disk, delay=0.05)
    app = App(kernel)
    app.after(1500, app._on_close)
    app.mainloop()
    try:
        os.remove(disk)
    except OSError:
        pass
    print("GUI_SMOKE_OK")


if __name__ == "__main__":
    main()
