import os
import sys
import time
import unittest
import uuid

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from os_sim import config as C
from os_sim.disk import link_unpack
from os_sim.kernel import Kernel


class BaseCase(unittest.TestCase):
    def setUp(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        self.disk_path = os.path.join(root, f"_test_disk_{uuid.uuid4().hex[:8]}.img")
        self.kernel = Kernel(self.disk_path, delay=0)

    def tearDown(self):
        self.kernel.shutdown()
        try:
            os.remove(self.disk_path)
        except OSError:
            pass

    def wait_until(self, cond, timeout=8):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if cond():
                return True
            time.sleep(0.02)
        return False


class TestLayout(BaseCase):
    def test_bitmap_and_regions(self):
        d = self.kernel.disk
        self.assertEqual(C.BLOCK_SIZE, 64)
        self.assertEqual(C.TOTAL_BLOCKS, 1024)
        self.assertEqual(C.DATA_BLOCKS, 925)
        self.assertEqual(d.free_data_blocks(), C.DATA_BLOCKS)
        self.assertEqual(d.used_block_count(), C.DATA_START + C.SWAP_BLOCKS)
        for b in range(C.DATA_START, C.SWAP_START):
            self.assertFalse(d._bit_get(b))
        for b in range(C.SWAP_START, C.TOTAL_BLOCKS):
            self.assertTrue(d._bit_get(b))


class TestFiles(BaseCase):
    def test_create_read_link_write_delete(self):
        content = "操作系统课设-" * 30
        ok, e = self.kernel.create_file("a.txt", content)
        self.assertTrue(ok, e)
        blocks = self.kernel.disk.chain("a.txt")
        self.assertEqual(len(blocks), e["count"])
        self.assertEqual(e["count"], (len(content.encode("utf-8")) + C.DATA_PER_BLOCK - 1) // C.DATA_PER_BLOCK)
        for i, b in enumerate(blocks):
            _data, nxt = link_unpack(self.kernel.io.read_block(b))
            if i + 1 < len(blocks):
                self.assertEqual(nxt, blocks[i + 1])
            else:
                self.assertEqual(nxt, C.END_PTR)
        self.assertEqual(self.kernel.disk.read_all("a.txt").decode("utf-8"), content)
        ok, msg = self.kernel.write_file("a.txt", "short")
        self.assertTrue(ok, msg)
        self.assertEqual(self.kernel.disk.read_all("a.txt"), b"short")
        self.assertEqual(len(self.kernel.disk.chain("a.txt")), 1)
        ok, msg = self.kernel.write_file("a.txt", "x" * 200)
        self.assertTrue(ok, msg)
        self.assertEqual(self.kernel.disk.read_all("a.txt"), b"x" * 200)
        self.assertEqual(len(self.kernel.disk.chain("a.txt")), 4)
        ok, msg = self.kernel.delete_file("a.txt")
        self.assertTrue(ok, msg)
        self.assertEqual(self.kernel.disk.free_data_blocks(), C.DATA_BLOCKS)
        self.assertEqual(self.kernel.disk.list_files(), [])

    def test_bad_name_and_duplicate(self):
        ok, msg = self.kernel.create_file("", "x")
        self.assertFalse(ok)
        ok, msg = self.kernel.create_file("a/b", "x")
        self.assertFalse(ok)
        ok, msg = self.kernel.create_file("dup.txt", "x")
        self.assertTrue(ok, msg)
        ok, msg = self.kernel.create_file("dup.txt", "y")
        self.assertFalse(ok)


class TestMemory(BaseCase):
    def test_variable_allocation_and_local_lru_with_swap(self):
        content = "".join(chr(65 + (i % 26)) for i in range(2400))
        ok, e = self.kernel.create_file("big.txt", content)
        self.assertTrue(ok, e)
        chain = self.kernel.disk.chain("big.txt")
        self.assertEqual(len(chain), 40)
        mem = self.kernel.memory
        for i in range(16):
            mem.demand_page(1, i, chain[i])
        self.assertEqual(mem.allocated_frames(1), 16)
        raw0 = self.kernel.io.read_block(chain[0])
        # 没有空闲页框：在进程 1 内部做局部 LRU 置换
        mem.demand_page(1, 16, chain[16])
        self.assertEqual(mem.allocated_frames(1), 16)
        self.assertIn(0, mem.swapped.get(1, {}))
        self.assertGreaterEqual(mem.stats["evictions"], 1)
        # 新进程 2 需要页框：从进程 1 多出的页框里回收（可变分配）
        mem.demand_page(2, 0, chain[0])
        self.assertEqual(mem.allocated_frames(2), 1)
        self.assertEqual(mem.allocated_frames(1), 15)
        # 进程 1 再取已被换出的页 0：从交换区读回，且不抢进程 2 的页框
        again = mem.demand_page(1, 0, chain[0])
        self.assertEqual(again, raw0)
        self.assertEqual(mem.allocated_frames(2), 1)
        self.assertGreaterEqual(mem.stats["swap_reads"], 1)


class TestScheduling(BaseCase):
    def test_sjf_and_processor_output(self):
        k = self.kernel
        k.pause_scheduler()
        sizes = {"A.txt": 5, "B.txt": 2, "C.txt": 3}
        for name, n in sizes.items():
            ok, e = k.create_file(name, name[0] * (n * C.DATA_PER_BLOCK))
            self.assertTrue(ok, e)
        for name in ("A.txt", "B.txt", "C.txt"):
            ok, pid = k.read_file(name)
            self.assertTrue(ok, pid)
        with k.lock:
            states = [k.tasks[p].state for p in k.task_order]
        self.assertTrue(all(s == "就绪" for s in states), states)
        k.resume_scheduler()
        self.assertTrue(self.wait_until(lambda: all(t.state == "完成" for t in k.tasks.values()), 10))
        self.assertEqual(k.execution_order, ["B.txt", "C.txt", "A.txt"])
        for name, n in sizes.items():
            task = next(t for t in k.tasks.values() if t.name == name)
            self.assertEqual(task.result_text, name[0] * (n * C.DATA_PER_BLOCK))

    def test_delete_protection_while_loaded(self):
        k = self.kernel
        k.pause_scheduler()
        ok, e = k.create_file("p.txt", "protect me")
        self.assertTrue(ok, e)
        ok, pid = k.read_file("p.txt")
        self.assertTrue(ok, pid)
        ok, msg = k.delete_file("p.txt")
        self.assertFalse(ok)
        self.assertIn("protected", msg)
        k.resume_scheduler()
        self.assertTrue(self.wait_until(lambda: [t.state for t in k.tasks.values()] == ["完成"], 8))
        ok, msg = k.delete_file("p.txt")
        self.assertTrue(ok, msg)


if __name__ == "__main__":
    unittest.main()
