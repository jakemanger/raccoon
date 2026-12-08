"""The rules that keep private names out of a filmed take (tools/film_hide.py)."""
import os
import sys
import unittest

if sys.platform == "win32":
    raise unittest.SkipTest("the filming tools run on macOS and Linux")

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools"))

import film_hide  # noqa: E402
from raccoon.rules import Item  # noqa: E402

HOME = "/Users/someone"
RULES = {
    "project_dirs": ["~/projects"],
    "show_projects": ["shop", "site"],
    "hide": ["(?i)client"],
    "show_big": ["^~/Movies/Recordings/"],
    "show_apps": ["Safari"],
}


def policy() -> film_hide.Policy:
    return film_hide.Policy(RULES, HOME)


def item(rel: str, category: str = "deps", label: str = "", held_by=None) -> Item:
    return Item(HOME + "/" + rel, category, label or rel, "", held_by=held_by)


class PolicyTest(unittest.TestCase):
    def test_only_listed_projects_show(self):
        p = policy()
        self.assertFalse(p.hidden("item", item("projects/shop/node_modules")))
        self.assertTrue(p.hidden("item", item("projects/secret-app/node_modules")))
        # The folder of projects itself is not a project.
        self.assertFalse(p.hidden("info", item("projects", "elsewhere")))

    def test_agent_copies_follow_their_project(self):
        p = policy()
        self.assertFalse(p.hidden("item", item(".codex/worktrees/ab12/shop/node_modules")))
        self.assertTrue(p.hidden("item", item(".codex/worktrees/ab12/secret-app/node_modules")))
        self.assertFalse(p.hidden("item", item(".claude-worktrees/site/.next")))
        self.assertTrue(p.hidden("item", item(".claude-worktrees/secret-app/.next")))

    def test_patterns_hide_by_path_or_label(self):
        p = policy()
        self.assertTrue(p.hidden("item", item("Library/Caches/com.Client.app", "app-caches")))
        self.assertTrue(p.hidden("item", item("Library/Caches/x", "app-caches", label="Client portal")))
        self.assertTrue(p.hidden("item", item("projects/shop/.claude/worktrees/client-work/node_modules")))
        self.assertFalse(p.hidden("item", item("Library/Caches/Homebrew", "dev-caches")))

    def test_big_things_show_only_when_listed(self):
        p = policy()
        self.assertFalse(p.hidden("offer", item("Movies/Recordings/2025", "big")))
        self.assertTrue(p.hidden("offer", item("Documents/Tax", "big")))
        # Things listed for information are not offers, so they only need to pass the rest.
        self.assertFalse(p.hidden("info", item("Library/Metadata", "elsewhere")))

    def test_open_apps_show_only_when_listed(self):
        p = policy()
        self.assertFalse(p.hidden("held", item("Library/Caches/Safari", "app-caches", held_by="Safari")))
        self.assertTrue(p.hidden("held", item("Library/Caches/Odd", "app-caches", held_by="Odd App")))

    def test_the_looking_in_line_is_cut_short(self):
        p = policy()
        self.assertEqual(p.safe_where("~/projects/shop/src/deep/er"), "~/projects/shop/src")
        self.assertEqual(p.safe_where("~/projects/secret-app/src"), "~/projects")
        self.assertEqual(p.safe_where("~/Library/Caches/com.odd.app/x"), "~/Library/Caches")
        self.assertEqual(p.safe_where("~/Documents/Tax/2025"), "~/Documents")
        self.assertEqual(p.safe_where("~/.codex/worktrees/ab12/secret-app"), "~/.codex/worktrees")
        self.assertEqual(p.safe_where(""), "")

    def test_a_hidden_place_repeats_the_last_safe_one(self):
        p = policy()
        self.assertEqual(p.safe_where("~/Movies/x"), "~/Movies")
        self.assertEqual(p.safe_where("~/Client files/x"), "~/Movies")
        self.assertEqual(p.safe_where("/private/var/folders/zz"), "~/Movies")


class EventsTest(unittest.TestCase):
    def test_hidden_events_never_reach_the_queue(self):
        q = film_hide._Events(policy())
        q.put(("item", item("projects/secret-app/node_modules")))
        q.put(("item", item("projects/shop/node_modules")))
        q.put(("done", None))
        self.assertEqual(q.get_nowait()[1].path, HOME + "/projects/shop/node_modules")
        self.assertEqual(q.get_nowait(), ("done", None))


if __name__ == "__main__":
    unittest.main()
