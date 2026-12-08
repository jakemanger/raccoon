"""Demo mode pretends to empty the can; what it reports must match what the real one would."""
import os
import tempfile
import time
import unittest

from raccoon.clean import trash_folder
from raccoon.demo import DemoRemover
from raccoon.rules import Item


class DemoRemoverTest(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp(prefix="raccoon-demo-test-")
        self.addCleanup(os.rmdir, self.home)

    def item(self, name: str, size: int, trash: bool = False) -> Item:
        return Item(path=os.path.join(self.home, name), category="big" if trash else "dev",
                    label=name, reason="", size=size, trash=trash)

    def test_nothing_on_disk_changes(self):
        path = os.path.join(self.home, "keep-me")
        os.mkdir(path)
        self.addCleanup(os.rmdir, path)
        r = DemoRemover([self.item("keep-me", 5_000_000)], self.home, seconds=0.2).start()
        self.assertTrue(r.finished.wait(5))
        self.assertTrue(os.path.isdir(path))

    def test_the_trash_is_never_counted_as_freed(self):
        erased = self.item("node_modules", 2_000_000_000)
        trashed = self.item("Old footage", 6_000_000_000, trash=True)
        r = DemoRemover([erased, trashed], self.home, seconds=0.6).start()
        most = 0.0
        while not r.finished.is_set():
            with r.lock:
                most = max(most, r.removed_bytes - r.trashed_bytes)
            time.sleep(0.005)
        # Mid-way and at the end, only the erased thing counts towards free space.
        self.assertLessEqual(most, erased.size + 1)
        self.assertEqual(r.removed_bytes, erased.size + trashed.size)
        self.assertEqual(r.trashed_bytes, trashed.size)
        self.assertEqual(r.free_after - r.free_before, erased.size)
        self.assertEqual(r.landed, [(trashed, os.path.join(trash_folder(self.home), "Old footage"))])


if __name__ == "__main__":
    unittest.main()
