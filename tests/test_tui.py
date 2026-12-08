import unittest

from raccoon import tui
from raccoon.canvas import Canvas
from raccoon.rules import DEEP, DEV, Item

from helpers import MAC, FakeRemover, FakeScanner

T = tui.THE_TRASH       # the Trash, or the Recycle Bin on Windows

DT = 1 / 30


def items():
    out = []
    for i, (cat, size) in enumerate([("app-caches", 1.2e9), ("logs", 5e6), ("deps", 3e9), ("builds", 7e8),
                                     ("dev-caches", 4e8), ("deps", 2e8), ("downloads", 9e7)]):
        it = Item(f"/Users/x/thing{i}", cat, f"thing {i}", "because", size=int(size))
        out.append(it)
    return out


def big_things():
    """What a deep look hands over: two things to judge, one only pointed at."""
    return [
        Item("/Users/x/Movies/Recordings", "big", "Movies/Recordings", "40 files.", size=int(16e9),
             idle_days=30.0, taken_out=True, trash=True),
        Item("/Users/x/models/llama.gguf", "big", "models/llama.gguf", "An AI model file.", size=int(6e9),
             idle_days=51.0, taken_out=True, trash=True, is_dir=False),
        Item("/Users/x/.codex/sessions", "elsewhere", "~/.codex/sessions", "Codex history.", size=int(5e9),
             taken_out=True, locked=True),
    ]


class Harness:
    def __init__(self, level=None, size=(100, 34), stock=None, offers=()):
        self.scanners, self.removers = [], []
        self.stock = items() if stock is None else stock
        self.offers = list(offers)

        def make_scanner(lvl):
            self.scanners.append(FakeScanner(self.stock, held=[Item("/Users/x/c", "app-caches", "Big App", "",
                                                                    held_by="Big App", size=int(9e9))],
                                             active_skipped=3, offers=self.offers))
            return self.scanners[-1]

        def make_remover(its):
            self.removers.append(FakeRemover(its))
            return self.removers[-1]

        self.app = tui.App("/Users/x", tui.Theme((18, 18, 22)), level, make_scanner=make_scanner,
                           make_remover=make_remover)
        self.app.size = size

    def run(self, secs):
        for _ in range(round(secs * 30)):
            for s in self.scanners:
                s.tick()
            for r in self.removers:
                r.tick(DT)
            self.app.update(DT)
            c = Canvas(*self.app.size)
            self.app.draw(c)
        return self

    def until(self, phase, limit=30):
        for _ in range(limit * 30):
            if self.app.done:
                raise AssertionError(f"app finished before {phase}: {self.app.summary}")
            st = self.app.stage
            if st is not None and self.app.screen is st and st.phase == phase:
                return self
            self.run(DT)
        raise AssertionError(f"never reached {phase}; at {self.app.stage and self.app.stage.phase}")

    def screen(self):
        c = Canvas(*self.app.size)
        self.app.draw(c)
        return "\n".join(c.plain())


class FlowTest(unittest.TestCase):
    def test_question_then_can_then_empty(self):
        h = Harness().run(1.0)
        self.assertIn("How much should I clean up?", h.screen())
        h.app.key("enter")
        h.until("ready")
        self.assertIn("Empty the can?", h.screen())
        self.assertIn("Big App", h.screen(), "explains what was left alone for open apps")
        h.run(0.7)
        h.app.key("enter")
        h.until("done")
        self.assertEqual(len(h.removers), 1)
        self.assertEqual(len(h.removers[0].items), len(h.stock))
        h.run(1.0)
        h.app.key("x")
        self.assertTrue(h.app.done)
        self.assertIn("emptied the can", h.app.summary[0])

    def test_taking_things_out_keeps_them(self):
        h = Harness(level=DEV).until("ready").run(0.7)
        h.app.key("down")
        h.app.key("enter")                 # look inside
        self.assertIsInstance(h.app.screen, tui.Inside)
        h.app.key("down")                  # first item under the first group
        h.app.key("space")
        h.app.key("enter")                 # back; selection resets to "Yes"
        h.run(0.7)                         # a moment must pass before Enter can empty the can
        h.app.key("enter")
        h.until("done")
        emptied = h.removers[0].items
        self.assertEqual(len(emptied), len(h.stock) - 1)
        self.assertTrue(all(not i.taken_out for i in emptied))

    def test_not_now_deletes_nothing(self):
        h = Harness(level=DEV).until("ready").run(0.7)
        h.app.key("down")
        h.app.key("down")
        h.app.key("enter")
        self.assertTrue(h.app.done)
        self.assertEqual(h.removers, [])
        self.assertIn("Nothing was deleted", h.app.summary[0])

    def test_enter_during_collection_or_right_as_the_prompt_appears_is_ignored(self):
        h = Harness(level=DEV)
        for _ in range(200):
            h.app.key("enter")
            h.run(DT)
            if h.app.stage.phase == "ready":
                break
        h.app.key("enter")
        self.assertEqual(h.removers, [], "a stray Enter must not empty the can")

    def test_quit_during_the_transition_out_of_the_question(self):
        h = Harness().run(1.0)
        h.app.key("enter")
        h.run(0.2)                         # mid-fade, before the raccoon arrives
        h.app.key("ctrl-c")
        self.assertTrue(h.app.done)
        self.assertTrue(h.scanners[0].stopped)

    def test_quitting_while_looking(self):
        h = Harness(level=DEV).run(0.5)
        h.app.key("q")
        self.assertTrue(h.app.done)
        self.assertTrue(h.scanners[0].stopped)
        self.assertEqual(h.removers, [])

    def test_stop_during_emptying(self):
        h = Harness(level=DEV).until("ready").run(0.7)
        h.app.key("enter")
        h.app.key("q")
        h.until("done")
        self.assertTrue(h.removers[0].stop.is_set())

    def test_nothing_found(self):
        h = Harness(level=DEV, stock=[]).until("nothing").run(0.6)
        self.assertIn("already tidy", h.screen())

    def test_every_phase_draws_at_every_size(self):
        for size in [(20, 8), (50, 16), (64, 22), (80, 24), (100, 34), (140, 50), (250, 70)]:
            h = Harness(size=size).run(0.5)
            h.app.key("enter")
            h.until("ready").run(0.7)
            h.app.key("down")
            h.app.key("enter")
            h.run(0.3)
            h.app.key("enter")             # back from the list, "Yes" selected
            h.run(0.7)
            h.app.key("enter")
            h.until("done").run(1.0)
            if size[1] >= 24:
                self.assertIn("All clean", h.screen())


class BigThingsTest(unittest.TestCase):
    """After a deep look: big things wait beside the can until they are picked."""

    def look_inside(self, h):
        h.app.stage.prompt.selected = 1
        h.app.key("enter")
        self.assertIsInstance(h.app.screen, tui.Inside)
        return h.app.screen

    def go_to(self, inside, label):
        for n, (kind, obj, _) in enumerate(inside.rows):
            if getattr(obj, "label", None) == label or getattr(obj, "key", None) == label:
                inside.cursor = n
                return
        raise AssertionError(f"no row {label}")

    def test_the_question_has_a_fourth_answer(self):
        h = Harness().run(1.5)
        self.assertIn("Everything, and show me what's big", h.screen())
        h.app.key("down")                  # from "Developer clutter too" to "Everything"
        h.app.key("down")                  # and on to the new one
        h.run(0.6)
        self.assertIn(f"go to {T}", h.screen())
        h.app.key("enter")
        self.assertEqual(h.app.level, DEEP)

    def test_big_things_are_announced_but_stay_out_of_the_can(self):
        h = Harness(level=DEEP, offers=big_things()).until("ready").run(0.7)
        text = h.screen()
        self.assertIn("2 big things", text)
        self.assertIn("22.0 GB", text)
        self.assertIn("pick from", text)
        self.assertEqual(h.app.stage.total(), sum(i.size for i in h.stock))
        h.app.key("enter")                 # Yes, empty it: without picking anything
        h.until("done")
        self.assertEqual(len(h.removers[0].items), len(h.stock))
        self.assertFalse([i for i in h.removers[0].items if i.trash or i.locked])
        h.run(1.0)
        h.app.key("x")
        self.assertEqual(len(h.app.summary), 1, h.app.summary)
        self.assertNotIn(tui.TRASH, " ".join(h.app.summary))

    def test_picking_one_sends_it_to_the_trash(self):
        h = Harness(level=DEEP, offers=big_things()).until("ready").run(0.7)
        inside = self.look_inside(h)
        h.run(0.3)
        self.assertIn("Big things · your call", h.screen())
        self.assertIn("none picked", h.screen())
        self.go_to(inside, "models/llama.gguf")
        h.run(0.1)
        self.assertIn("Space puts it in the can", h.screen())
        h.app.key("space")
        h.run(0.1)
        self.assertIn(f"to {T}", h.screen())
        self.assertIn("1 of 2 picked", h.screen())
        h.app.key("enter")                 # back to the can
        h.run(0.7)
        self.assertIn(f"go to {T}", h.screen())
        h.app.key("enter")                 # Yes, empty it
        h.until("done").run(1.0)
        emptied = h.removers[0].items
        self.assertEqual(len(emptied), len(h.stock) + 1)
        self.assertEqual([i.label for i in emptied if i.trash], ["models/llama.gguf"])
        done = h.screen()
        self.assertIn("5.6 GB gone", done, "only what was erased counts as gone")
        self.assertIn(f"6.0 GB more is in {T}", done)
        self.assertIn("cleared out", done)
        self.assertNotIn("removed", done)
        h.app.key("x")
        self.assertIn("emptied the can", h.app.summary[0])
        self.assertIn(f"Moved 1 big thing (6.0 GB) to {T}", h.app.summary[1])

    def test_keys_still_on_their_way_from_the_list_cannot_empty_the_can(self):
        h = Harness(level=DEEP, offers=big_things()).until("ready").run(0.7)
        inside = self.look_inside(h)
        self.go_to(inside, "models/llama.gguf")
        h.app.key("space")                 # picked
        h.app.key("enter")                 # done: back at the can, "Yes, empty it" highlighted
        h.app.key("enter")                 # a double press
        h.app.key("space")                 # and a Space meant for the list
        h.run(0.3)
        h.app.key("enter")
        self.assertEqual(h.removers, [], "too soon after the list to count as a decision")
        h.run(1.0)
        for _ in range(3):
            h.app.key("space")             # Space never empties the can, however long you wait
            h.run(0.3)
        self.assertEqual(h.removers, [])
        self.assertEqual(h.app.stage.phase, "ready")
        h.app.key("enter")
        h.until("done")
        self.assertEqual(len(h.removers), 1)

    def test_leaving_says_where_each_moved_thing_came_from(self):
        h = Harness(level=DEEP, offers=big_things()).until("ready").run(0.7)
        inside = self.look_inside(h)
        for label in ("models/llama.gguf", "Movies/Recordings"):
            self.go_to(inside, label)
            h.app.key("space")
        h.app.key("enter")
        h.run(0.7)
        h.app.key("enter")
        h.until("done").run(1.0)
        h.app.key("x")
        text = "\n".join(h.app.summary)
        self.assertIn(f"Moved 2 big things (22.0 GB) to {T}", text)
        if MAC:     # elsewhere the Trash itself remembers where things came from
            self.assertIn("~/models/llama.gguf  ->  llama.gguf in the Trash", text)
            self.assertIn("~/Movies/Recordings  ->  Recordings in the Trash", text)

    def test_b_jumps_to_the_big_things(self):
        h = Harness(level=DEEP, offers=big_things(), size=(100, 16)).until("ready").run(0.7)
        inside = self.look_inside(h)
        h.run(0.2)
        self.assertNotIn("Movies/Recordings", h.screen(), "below the fold in a short window")
        self.assertIn("b big things", h.screen())
        h.app.key("b")
        h.run(0.2)
        self.assertEqual(inside.rows[inside.cursor][1].label, "Movies/Recordings")
        self.assertIn("Movies/Recordings", h.screen())

    def test_listed_things_and_whole_groups_cannot_be_picked(self):
        h = Harness(level=DEEP, offers=big_things()).until("ready").run(0.7)
        inside = self.look_inside(h)
        self.go_to(inside, "~/.codex/sessions")
        h.app.key("space")
        h.run(0.1)
        self.assertIn("can't go in the can", h.screen())
        self.go_to(inside, "big")          # the group heading
        h.app.key("space")
        self.go_to(inside, "elsewhere")
        h.app.key("space")
        h.run(0.1)
        self.assertTrue(all(i.taken_out for i in h.app.stage.offers), "nothing was picked")
        self.assertEqual(h.app.stage.to_trash(), [])
        h.app.key("enter")
        h.run(0.7)
        h.app.key("enter")
        h.until("done")
        self.assertFalse([i for i in h.removers[0].items if i.trash or i.locked])

    def test_only_big_things_found_still_reaches_the_can(self):
        h = Harness(level=DEEP, stock=[], offers=big_things()).until("ready").run(0.7)
        self.assertEqual(h.app.stage.prompt.selected, 1, "starts on Look inside: the can is empty")
        h.app.key("enter")
        inside = h.app.screen
        self.assertIsInstance(inside, tui.Inside)
        self.go_to(inside, "Movies/Recordings")
        h.app.key("space")
        h.app.key("enter")
        h.run(0.7)
        h.app.key("enter")
        h.until("done").run(1.0)
        self.assertEqual([i.label for i in h.removers[0].items], ["Movies/Recordings"])
        self.assertIn(f"moved to {T}", h.screen())
        h.app.key("x")
        self.assertEqual(len(h.app.summary), 2 if MAC else 1, h.app.summary)
        self.assertIn(f"Moved 1 big thing (16.0 GB) to {T}", h.app.summary[0])
        if MAC:
            self.assertIn("~/Movies/Recordings  ->  Recordings in the Trash", h.app.summary[1])

    def test_draws_at_every_size_with_big_things(self):
        for size in [(20, 8), (50, 16), (64, 22), (80, 24), (100, 34), (140, 50), (250, 70)]:
            h = Harness(size=size, offers=big_things()).run(0.5)
            for _ in range(3):
                h.app.key("down")
            h.app.key("enter")
            h.until("ready").run(0.7)
            inside = self.look_inside(h)
            for _ in range(len(inside.rows) + 2):
                h.app.key("down")
                h.app.key("space")
                h.run(0.05)
            h.app.key("enter")
            h.run(0.7)
            h.app.key("enter")
            h.until("done").run(1.0)


if __name__ == "__main__":
    unittest.main()
