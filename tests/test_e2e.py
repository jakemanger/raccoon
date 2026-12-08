"""The real program, in a real pseudo-terminal, deleting real files in a fake home."""
import os
import sys
import tempfile
import unittest

if sys.platform == "win32":
    raise unittest.SkipTest("Windows has no pseudo-terminals for Python to drive")

from helpers import KEEP, MAC, L, make_home  # noqa: E402
from pty_driver import Session  # noqa: E402


class EndToEndTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = make_home(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def start(self, *args):
        s = Session(["--home", self.home, *args])
        self.assertTrue(s.wait_for("How much should I clean up?", 10), s.screen_text())
        s.read(1.0)
        return s

    def test_empty_the_can(self):
        s = self.start()
        s.press("down")                      # Developer clutter -> Everything
        s.press("enter")
        self.assertTrue(s.wait_for("Empty the can?", 30), s.screen_text())
        s.read(1.0)
        s.press("enter")                     # Yes, empty it
        self.assertTrue(s.wait_for("press any key to leave", 30), s.screen_text())
        s.read(0.7)
        s.press("x")
        self.assertEqual(s.finish(), 0)
        self.assertIn("Raccoon emptied the can", s.text())
        out = s.out
        self.assertGreater(out.rfind(b"\x1b[?1049l"), out.rfind(b"\x1b[?1049h"), "screen restored")
        for rel in KEEP:
            self.assertTrue(os.path.exists(os.path.join(self.home, rel)), f"{rel} must survive")
        for rel in ("projects/oldsite/node_modules", f"Downloads/old-installer{L.installer}"):
            self.assertFalse(os.path.lexists(os.path.join(self.home, rel)), f"{rel} should be gone")
        for rel in filter(None, (L.app_cache, L.logs)):
            path = os.path.join(self.home, rel)
            self.assertTrue(os.path.isdir(path) and not os.listdir(path), f"{rel} emptied, kept")

    def test_not_now_touches_nothing(self):
        before = sorted(os.path.relpath(os.path.join(r, f), self.home)
                        for r, _, fs in os.walk(self.home) for f in fs)
        s = self.start()
        s.press("enter")
        self.assertTrue(s.wait_for("Empty the can?", 30), s.screen_text())
        s.read(1.0)
        s.press("q")
        self.assertEqual(s.finish(), 0)
        self.assertIn("Nothing was deleted", s.text())
        after = sorted(os.path.relpath(os.path.join(r, f), self.home)
                       for r, _, fs in os.walk(self.home) for f in fs)
        self.assertEqual(before, after)

    def test_ctrl_c_while_looking_restores_the_terminal(self):
        s = self.start()
        s.press("enter")
        s.read(0.4)
        s.press("\x03")
        self.assertEqual(s.finish(), 0)
        self.assertIn(b"\x1b[?25h", s.out[-300:])



class DeepLookEndToEndTest(unittest.TestCase):
    """The fourth answer, for real: a picked recording lands in the Trash, intact."""

    SMALL = {"RACCOON_BIG_MB": "3", "RACCOON_ELSEWHERE_MB": "3"}   # so a test home can hold "big" things

    def setUp(self):
        from helpers import blob
        self.tmp = tempfile.TemporaryDirectory()
        self.home = make_home(self.tmp.name)
        self.trash = os.path.join(self.home, L.trash)
        os.makedirs(self.trash)
        blob(f"{self.home}/Movies/Recordings/take-1.mov", 4, age_days=20)
        blob(f"{self.home}/.sometool/state/big.db", 5)

    def tearDown(self):
        self.tmp.cleanup()

    def start(self, *args):
        s = Session(["--home", self.home, *args], env=self.SMALL)
        self.assertTrue(s.wait_for("How much should I clean up?", 10), s.screen_text())
        s.read(1.0)
        s.press("down")
        s.press("down")                      # Everything, and show me what's big
        s.press("enter")
        self.assertTrue(s.wait_for("Empty the can?", 30), s.screen_text())
        s.read(1.0)
        return s

    def test_picked_thing_goes_to_the_trash_and_clutter_is_erased(self):
        s = self.start()
        self.assertIn("1 big thing", s.screen_text())
        s.press("down")                      # Look inside first
        s.press("enter")
        self.assertTrue(s.wait_for("what's in the can", 10), s.screen_text())
        s.press("b")                         # jump to the big things
        s.read(0.3)
        self.assertIn("take-1.mov", s.screen_text())
        s.press("space")
        s.read(0.3)
        self.assertIn("to the Trash", s.screen_text())
        s.press("enter")                     # back to the can, "Yes" selected
        self.assertTrue(s.wait_for("go to the Trash", 10), s.screen_text())
        s.read(0.8)
        s.press("enter")
        self.assertTrue(s.wait_for("press any key to leave", 30), s.screen_text())
        s.read(0.7)
        s.press("x")
        self.assertEqual(s.finish(), 0)
        self.assertIn("Moved 1 big thing", s.text())
        self.assertIn("Empty the Trash", s.text())
        if MAC:     # elsewhere the Trash itself remembers where things came from
            self.assertIn("~/Movies/Recordings/take-1.mov  ->  take-1.mov in the Trash", s.text())
        moved = os.path.join(self.trash, "take-1.mov")
        self.assertEqual(os.path.getsize(moved), 4_000_000, "moved whole, not erased")
        self.assertFalse(os.path.lexists(os.path.join(self.home, "Movies/Recordings/take-1.mov")))
        self.assertFalse(os.path.lexists(os.path.join(self.home, "projects/oldsite/node_modules")))
        for rel in KEEP + [".sometool/state/big.db"]:
            self.assertTrue(os.path.exists(os.path.join(self.home, rel)), f"{rel} must survive")

    def test_saying_yes_without_picking_leaves_big_things_alone(self):
        s = self.start()
        s.press("enter")                     # Yes, empty it
        self.assertTrue(s.wait_for("press any key to leave", 30), s.screen_text())
        s.read(0.7)
        s.press("x")
        self.assertEqual(s.finish(), 0)
        self.assertNotIn("Trash", s.text().split("Raccoon emptied the can")[-1])
        self.assertTrue(os.path.exists(os.path.join(self.home, "Movies/Recordings/take-1.mov")))
        self.assertEqual(os.listdir(self.trash), [])
        self.assertFalse(os.path.lexists(os.path.join(self.home, "projects/oldsite/node_modules")))

    def test_demo_mode_moves_nothing_to_the_trash(self):
        s = self.start("--demo")
        s.press("down")
        s.press("enter")
        self.assertTrue(s.wait_for("what's in the can", 10), s.screen_text())
        s.press("b")
        s.press("space")
        s.press("enter")
        self.assertTrue(s.wait_for("go to the Trash", 10), s.screen_text())
        s.read(0.8)
        s.press("enter")
        self.assertTrue(s.wait_for("press any key to leave", 30), s.screen_text())
        s.read(0.6)
        s.press("x")
        self.assertEqual(s.finish(), 0)
        self.assertTrue(os.path.exists(os.path.join(self.home, "Movies/Recordings/take-1.mov")))
        self.assertEqual(os.listdir(self.trash), [])
        self.assertTrue(os.path.exists(os.path.join(self.home, "projects/oldsite/node_modules")))


class DemoModeTest(unittest.TestCase):
    """--demo (or RACCOON_DEMO=1) looks identical but must never delete anything."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = make_home(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def files(self):
        return sorted(os.path.relpath(os.path.join(r, f), self.home)
                      for r, _, fs in os.walk(self.home) for f in fs)

    def run_empty(self, args, env=None):
        before = self.files()
        s = Session(["--home", self.home, *args], env=env)
        self.assertTrue(s.wait_for("How much should I clean up?", 10), s.screen_text())
        s.read(1.0)
        s.press("down")
        s.press("enter")
        self.assertTrue(s.wait_for("Empty the can?", 30), s.screen_text())
        s.read(1.0)
        s.press("enter")
        self.assertTrue(s.wait_for("press any key to leave", 30), s.screen_text())
        self.assertIn("All clean.", s.screen_text())
        s.read(0.6)
        s.press("x")
        self.assertEqual(s.finish(), 0)
        self.assertIn("Raccoon emptied the can", s.text())
        self.assertEqual(before, self.files(), "demo mode must not delete anything")
        self.assertNotIn("demo", s.screen_text().lower())

    def test_demo_flag(self):
        self.run_empty(["--demo"])

    def test_demo_environment_variable(self):
        self.run_empty([], env={"RACCOON_DEMO": "1"})


if __name__ == "__main__":
    unittest.main()
