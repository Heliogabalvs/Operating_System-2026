import os
import re
import sys
import unittest
import uuid

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from os_sim.kernel import Kernel
from os_sim.tui import Tui

ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")


class TestTui(unittest.TestCase):
    def setUp(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        self.disk_path = os.path.join(root, f"_tui_test_{uuid.uuid4().hex[:8]}.img")
        self.kernel = Kernel(self.disk_path, delay=0)

    def tearDown(self):
        self.kernel.shutdown()
        try:
            os.remove(self.disk_path)
        except OSError:
            pass

    def test_compose_screen_layout_and_no_cjk(self):
        self.kernel.pause_scheduler()
        ok, e = self.kernel.create_file("hello.txt", "Hello OS")
        self.assertTrue(ok, e)
        ok, pid = self.kernel.read_file("hello.txt")
        self.assertTrue(ok, pid)
        tui = Tui(self.kernel)
        lines = tui.compose_screen(self.kernel.get_snapshot(), 120, 30)
        plain = [ANSI_RE.sub("", line) for line in lines]
        self.assertEqual(len(plain), 30)
        self.assertTrue(all(len(line) == 120 for line in plain))
        text = "\n".join(plain)
        self.assertIn("OS SIMULATOR", text)
        self.assertIn("hello.txt", text)
        self.assertIn("CPU OUTPUT", text)
        self.assertIn("SYSTEM LOG", text)
        self.assertFalse(any("\u4e00" <= ch <= "\u9fff" for ch in text))

    def test_compose_screen_too_small(self):
        tui = Tui(self.kernel)
        lines = tui.compose_screen(self.kernel.get_snapshot(), 80, 20)
        plain = [ANSI_RE.sub("", line) for line in lines]
        self.assertEqual(len(plain), 20)
        self.assertIn("TERMINAL TOO SMALL", plain[0])


if __name__ == "__main__":
    unittest.main()
