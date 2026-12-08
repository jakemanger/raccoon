import os
import shutil
import stat
import tempfile
import unittest

from raccoon.clean import Refused, Remover, remove_item, validate
from raccoon.rules import Item

from helpers import blob


def item_for(path, keep_root=False, category="builds"):
    st = os.lstat(path)
    return Item(path, category, os.path.basename(path), "", keep_root=keep_root, dev=st.st_dev,
                ino=st.st_ino, is_dir=stat.S_ISDIR(st.st_mode), size=1)


class RemoveTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = os.path.realpath(self.tmp.name)

    def tearDown(self):
        for root, dirs, _ in os.walk(self.home):
            for d in dirs:
                os.chmod(os.path.join(root, d), 0o755)
        self.tmp.cleanup()

    def test_removes_a_folder_and_reports_bytes(self):
        d = f"{self.home}/p/node_modules"
        blob(f"{d}/a/b/c.js", 2)
        blob(f"{d}/d.js", 1)
        seen = []
        remove_item(item_for(d), self.home, seen.append)
        self.assertFalse(os.path.exists(d))
        self.assertGreater(sum(seen), 2_900_000)

    def test_keep_root_empties_but_keeps_the_folder(self):
        d = f"{self.home}/Library/Caches/com.example"
        blob(f"{d}/x/y.bin", 1)
        remove_item(item_for(d, keep_root=True), self.home)
        self.assertTrue(os.path.isdir(d))
        self.assertEqual(os.listdir(d), [])

    def test_links_inside_are_removed_not_followed(self):
        precious = blob(f"{self.home}/Documents/thesis.pdf", 1)
        d = f"{self.home}/p/node_modules"
        blob(f"{d}/x.js", 1)
        os.symlink(f"{self.home}/Documents", f"{d}/docs-link")
        os.symlink(precious, f"{d}/file-link")
        remove_item(item_for(d), self.home)
        self.assertTrue(os.path.exists(precious))
        self.assertFalse(os.path.lexists(d))

    def test_refuses_a_folder_swapped_after_scanning(self):
        d = f"{self.home}/p/target"
        blob(f"{d}/x", 1)
        item = item_for(d)
        shutil.rmtree(d)
        blob(f"{d}/y", 1)  # same path, different folder
        with self.assertRaises(Refused):
            remove_item(item, self.home)
        self.assertTrue(os.path.exists(f"{d}/y"))

    def test_refuses_a_folder_swapped_for_a_link(self):
        precious = blob(f"{self.home}/Documents/thesis.pdf", 1)
        d = f"{self.home}/p/target"
        blob(f"{d}/x", 1)
        item = item_for(d)
        shutil.rmtree(d)
        os.symlink(f"{self.home}/Documents", d)
        with self.assertRaises(Refused):
            remove_item(item, self.home)
        self.assertTrue(os.path.exists(precious))

    def test_refuses_paths_outside_home_and_protected_folders(self):
        outside = tempfile.mkdtemp()
        try:
            with self.assertRaises(Refused):
                validate(item_for(outside), self.home)
        finally:
            os.rmdir(outside)
        for rel in ("Documents", "Library/Caches", "Downloads"):
            os.makedirs(f"{self.home}/{rel}", exist_ok=True)
            with self.assertRaises(Refused):
                validate(item_for(f"{self.home}/{rel}"), self.home)

    def test_read_only_trees_are_removed(self):
        d = f"{self.home}/go/pkg/mod/example.com/m@v1"
        blob(f"{d}/sub/f.go", 1)
        for p in (f"{d}/sub", d):
            os.chmod(p, 0o555)
        top = f"{self.home}/go/pkg/mod"
        remove_item(item_for(top, keep_root=True), self.home)
        self.assertEqual(os.listdir(top), [])

    def test_remover_keeps_going_past_failures(self):
        good = f"{self.home}/p/node_modules"
        blob(f"{good}/x.js", 1)
        ok = item_for(good)
        gone = item_for(blob(f"{self.home}/p/stale.dmg", 1))
        os.unlink(gone.path)
        r = Remover([ok, gone], self.home, workers=2).start()
        r.finished.wait(10)
        self.assertEqual(r.done_items, [ok])
        self.assertEqual(len(r.failed), 1)
        self.assertIn("already gone", r.failed[0][1])



class TrashTest(unittest.TestCase):
    """Things that can't be rebuilt are moved to the Trash, never erased."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = os.path.realpath(self.tmp.name)
        os.makedirs(f"{self.home}/.Trash")

    def tearDown(self):
        self.tmp.cleanup()

    def big(self, path):
        item = item_for(path, category="big")
        item.trash = True
        item.size = 5_000_000
        return item

    def test_moves_a_folder_into_the_trash_intact(self):
        from raccoon.clean import trash_item
        d = f"{self.home}/Movies/Recordings"
        blob(f"{d}/take-1.mov", 2)
        blob(f"{d}/notes/readme.txt", 0.01)
        where = trash_item(self.big(d), self.home)
        self.assertEqual(where, f"{self.home}/.Trash/Recordings")
        self.assertFalse(os.path.lexists(d))
        self.assertEqual(os.path.getsize(f"{where}/take-1.mov"), 2_000_000)
        self.assertTrue(os.path.exists(f"{where}/notes/readme.txt"))

    def test_never_replaces_something_already_in_the_trash(self):
        from raccoon.clean import trash_item
        earlier = blob(f"{self.home}/.Trash/model.gguf", 1)
        with open(earlier, "wb") as fh:
            fh.write(b"the one trashed earlier")
        new = blob(f"{self.home}/models/model.gguf", 2)
        where = trash_item(self.big(new), self.home)
        self.assertNotEqual(where, earlier)
        self.assertTrue(where.endswith(".gguf") and os.path.dirname(where) == f"{self.home}/.Trash")
        with open(earlier, "rb") as fh:
            self.assertEqual(fh.read(), b"the one trashed earlier")
        self.assertEqual(os.path.getsize(where), 2_000_000)
        self.assertFalse(os.path.lexists(new))

    def test_refuses_what_changed_since_the_scan_or_has_no_trash(self):
        from raccoon.clean import trash_item
        d = f"{self.home}/Movies/Recordings"
        blob(f"{d}/take-1.mov", 1)
        item = self.big(d)
        shutil.rmtree(d)
        blob(f"{d}/a-different-folder.mov", 1)
        with self.assertRaises(Refused):
            trash_item(item, self.home)
        self.assertTrue(os.path.exists(f"{d}/a-different-folder.mov"))
        shutil.rmtree(f"{self.home}/.Trash")
        os.symlink(f"{self.home}/Movies", f"{self.home}/.Trash")       # a Trash that is really a link
        with self.assertRaises(Refused):
            trash_item(self.big(d), self.home)
        self.assertTrue(os.path.exists(f"{d}/a-different-folder.mov"))
        os.unlink(f"{self.home}/.Trash")
        write_file = f"{self.home}/.Trash"
        with open(write_file, "w") as fh:                               # or a plain file
            fh.write("not a folder")
        with self.assertRaises(Refused):
            trash_item(self.big(d), self.home)
        self.assertTrue(os.path.exists(f"{d}/a-different-folder.mov"))

    def test_a_missing_trash_is_made_and_an_unreadable_one_still_works(self):
        from raccoon.clean import trash_item
        shutil.rmtree(f"{self.home}/.Trash")                            # a new account has none yet
        first = blob(f"{self.home}/models/a.gguf", 1)
        where = trash_item(self.big(first), self.home)
        self.assertEqual(where, f"{self.home}/.Trash/a.gguf")
        self.assertEqual(stat.S_IMODE(os.stat(f"{self.home}/.Trash").st_mode), 0o700)
        # macOS lets any program move things into the Trash but only some read it.
        os.chmod(f"{self.home}/.Trash", 0o300)
        try:
            second = blob(f"{self.home}/models/b.gguf", 1)
            where = trash_item(self.big(second), self.home)
        finally:
            os.chmod(f"{self.home}/.Trash", 0o700)
        self.assertEqual(os.path.getsize(where), 1_000_000)
        self.assertFalse(os.path.lexists(second))

    def test_things_for_the_trash_can_never_be_erased_and_listed_things_never_touched(self):
        from raccoon.clean import trash_item
        d = f"{self.home}/Movies/Recordings"
        blob(f"{d}/take-1.mov", 1)
        with self.assertRaises(Refused):
            remove_item(self.big(d), self.home)
        info = self.big(d)
        info.trash, info.locked = False, True
        for act in (remove_item, trash_item):
            with self.assertRaises(Refused):
                act(info, self.home)
        for rel in ("Documents", "Movies"):
            os.makedirs(f"{self.home}/{rel}", exist_ok=True)
            with self.assertRaises(Refused):
                trash_item(self.big(f"{self.home}/{rel}"), self.home)
        self.assertTrue(os.path.exists(f"{d}/take-1.mov"))

    def test_remover_erases_clutter_first_then_moves_what_was_picked(self):
        project = f"{self.home}/projects/abandoned"
        blob(f"{project}/data/readings.csv", 2)
        blob(f"{project}/node_modules/dep/index.js", 1)
        clutter = item_for(f"{project}/node_modules", category="deps")
        clutter.size = 1_000_000
        picked = self.big(project)
        model = self.big(blob(f"{self.home}/models/llama.gguf", 1))
        r = Remover([picked, clutter, model], self.home, workers=2).start()
        r.finished.wait(10)
        self.assertEqual(r.failed, [])
        self.assertEqual(set(map(id, r.done_items)), {id(picked), id(clutter), id(model)})
        self.assertEqual(r.trashed_bytes, 10_000_000)
        self.assertEqual(set(map(id, r.trashed_items)), {id(picked), id(model)})
        self.assertEqual({item.path: where for item, where in r.landed},
                         {project: f"{self.home}/.Trash/abandoned", model.path: f"{self.home}/.Trash/llama.gguf"},
                         "where each one came from and where it is now")
        self.assertGreaterEqual(r.removed_bytes, 10_900_000)
        self.assertFalse(os.path.lexists(project))
        self.assertTrue(os.path.exists(f"{self.home}/.Trash/abandoned/data/readings.csv"))
        self.assertFalse(os.path.exists(f"{self.home}/.Trash/abandoned/node_modules"),
                         "rebuildable clutter is erased before its folder is moved")
        self.assertTrue(os.path.exists(f"{self.home}/.Trash/llama.gguf"))


class DeepAndOddTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = os.path.realpath(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def _deep(self, root, depth):
        os.makedirs(root)
        fd = os.open(root, os.O_RDONLY)
        for _ in range(depth):
            os.mkdir("d", dir_fd=fd)
            nfd = os.open("d", os.O_RDONLY, dir_fd=fd)
            os.close(fd)
            fd = nfd
        with open(os.open("leaf", os.O_WRONLY | os.O_CREAT, 0o644, dir_fd=fd), "wb") as fh:
            fh.write(b"x" * 10000)
        os.close(fd)

    def test_very_deep_trees_are_removed_completely(self):
        d = f"{self.home}/p/node_modules"
        self._deep(d, 1500)  # deeper than both the recursion limit and the open-file limit
        remove_item(item_for(d), self.home)
        self.assertFalse(os.path.lexists(d))

    def test_kept_folders_get_their_permissions_back(self):
        d = f"{self.home}/Library/Caches/com.example"
        blob(f"{d}/x.bin", 1)
        os.chmod(d, 0o555)
        try:
            remove_item(item_for(d, keep_root=True), self.home)
            self.assertEqual(os.listdir(d), [])
            self.assertEqual(stat.S_IMODE(os.stat(d).st_mode), 0o555)
        finally:
            os.chmod(d, 0o755)

    def test_unexpected_errors_are_reported_not_lost(self):
        import raccoon.clean as clean
        d = f"{self.home}/p/target"
        blob(f"{d}/x", 1)
        item = item_for(d)
        real = clean.remove_item
        clean.remove_item = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom"))
        try:
            r = Remover([item], self.home, workers=1).start()
            r.finished.wait(10)
        finally:
            clean.remove_item = real
        self.assertEqual(len(r.failed), 1)
        self.assertIn("boom", r.failed[0][1])


if __name__ == "__main__":
    unittest.main()
