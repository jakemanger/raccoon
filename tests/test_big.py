"""The deep look: what counts as big, what is offered, and what is only pointed at."""
import os
import pathlib
import tempfile
import threading
import unittest

from raccoon import big
from raccoon.rules import ALL, DEEP, RunningApps
from raccoon.scan import Scanner, measure

from helpers import L, MAC, WINDOWS, age, blob, mac_only, make_home, rel, unix_only, write

N = os.path.normpath

MB = 1_000_000


def deep(home, running=None, floor=3 * MB):
    """Run the deepest level with "big" shrunk to a few MB so a test home can have big things."""
    s = Scanner(home, DEEP, running=running or RunningApps([]), workers=2, min_big=floor, min_elsewhere=floor)
    items, held = s.collect()
    r = lambda i: rel(i.path, home)  # noqa: E731
    return s, {r(i): i for i in items}, {r(i): i for i in s.offers}, {r(i): i for i in s.elsewhere}


class DeepLookTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = make_home(self.tmp.name)
        self.h = self.home

    def tearDown(self):
        self.tmp.cleanup()

    def test_big_personal_things_are_offered_never_put_in_the_can(self):
        blob(f"{self.h}/Movies/Recordings/take-1.mov", 4, age_days=20)
        for n in range(5):
            blob(f"{self.h}/Documents/Scans/page-{n}.tiff", 1, age_days=100)
        blob(f"{self.h}/models/llama.gguf", 5, age_days=50)
        s, items, offers, _ = deep(self.h)
        everything, _ = Scanner(self.h, ALL, workers=2).collect()
        self.assertEqual(set(items), {rel(i.path, self.h) for i in everything},
                         "the deep look adds nothing to the can by itself")
        self.assertEqual(set(offers), {"Movies/Recordings/take-1.mov", "Documents/Scans", "models/llama.gguf"})
        for o in offers.values():
            self.assertTrue(o.taken_out and o.trash and not o.locked, o.label)
            self.assertEqual(o.category, "big")
            self.assertGreaterEqual(o.size, 3 * MB)
            self.assertEqual((o.dev, o.ino), (os.lstat(o.path).st_dev, os.lstat(o.path).st_ino))
        self.assertIn("AI model file", offers["models/llama.gguf"].reason)
        self.assertIn("A video", offers["Movies/Recordings/take-1.mov"].reason)
        self.assertIn("5 files", offers["Documents/Scans"].reason)
        self.assertFalse(offers["models/llama.gguf"].is_dir)
        self.assertAlmostEqual(offers["models/llama.gguf"].idle_days, 50, delta=1)

    def test_protected_and_top_level_folders_are_never_offered_whole(self):
        for n in range(6):
            blob(f"{self.h}/Downloads/thing-{n}.bin", 1)       # lots of small things
            blob(f"{self.h}/Desktop/shot-{n}.png", 1)
        _, _, offers, elsewhere = deep(self.h)
        for rel in ("Downloads", "Desktop", "Documents", "Movies", "projects"):
            self.assertNotIn(rel, offers)
        rest = elsewhere["Desktop"]
        self.assertTrue(rest.locked and not rest.trash)
        self.assertIn("(the rest)", rest.label)

    def test_what_the_rules_found_is_not_counted_twice(self):
        # oldsite is nothing but a 3 MB node_modules, which is already in the can.
        blob(f"{self.h}/{L.app_cache}/more.bin", 4)
        s, items, offers, elsewhere = deep(self.h)
        self.assertIn("projects/oldsite/node_modules", items)
        every = list(offers) + list(elsewhere)
        self.assertFalse([p for p in every if p.startswith("projects/oldsite")], every)
        self.assertFalse([p for p in every if p.startswith(os.path.dirname(L.app_cache))], every)

    def test_a_whole_project_is_offered_only_once_it_has_gone_stale(self):
        old = f"{self.h}/projects/abandoned"
        write(f"{old}/.git/HEAD", "ref: refs/heads/main")
        blob(f"{old}/data/readings.csv", 5)
        age(old, 200)
        live = f"{self.h}/projects/live"
        write(f"{live}/.git/HEAD", "ref: refs/heads/main")
        blob(f"{live}/.git/objects/pack/history.pack", 6)
        blob(f"{live}/assets/intro.mp4", 5)
        _, _, offers, elsewhere = deep(self.h)
        self.assertIn("whole project", offers["projects/abandoned"].reason)
        self.assertNotIn("projects/live", offers)
        self.assertIn("projects/live/assets/intro.mp4", offers, "a big file inside a live project is your call")
        self.assertFalse([p for p in offers if "/.git" in p], "git history is never offered")
        self.assertNotIn("projects/abandoned/data/readings.csv", offers, "not offered twice")

    def test_a_folder_with_a_project_or_library_inside_is_never_offered_whole(self):
        # Three repositories edited today, kept somewhere other than ~/projects.
        for name in ("alpha", "beta", "gamma"):
            write(f"{self.h}/Documents/code/{name}/.git/HEAD", "ref: refs/heads/main")
            blob(f"{self.h}/Documents/code/{name}/src/main.bin", 1.2)
        # Sites with only a package.json to say they are projects.
        for name in ("shop", "blog", "portfolio"):
            write(f"{self.h}/Sites/{name}/package.json", "{}")
            blob(f"{self.h}/Sites/{name}/public/hero.bin", 1.2)
        # A year of pictures with a Photos library among the loose files.
        blob(f"{self.h}/Pictures/2019/Trip.photoslibrary/originals/a.heic", 2)
        for n in range(3):
            blob(f"{self.h}/Pictures/2019/loose-{n}.jpg", 1)
        # A client folder holding live repositories.
        write(f"{self.h}/projects/acme/site/.git/HEAD", "ref: refs/heads/main")
        blob(f"{self.h}/projects/acme/site/assets/a.bin", 2)
        blob(f"{self.h}/projects/acme/api/assets/b.bin", 2)
        write(f"{self.h}/projects/acme/api/.git/HEAD", "ref: refs/heads/main")
        _, _, offers, elsewhere = deep(self.h)
        for whole in ("Documents/code", "Sites", "Pictures/2019", "projects/acme",
                      "Documents/code/alpha", "Sites/shop", "projects/acme/site"):
            self.assertNotIn(whole, offers, f"{whole} must not be offered in one piece")
        self.assertFalse([o for o in offers if "photoslibrary" in o], list(offers))
        self.assertFalse(any(os.path.exists(os.path.join(o.path, ".git")) for o in offers.values() if o.is_dir))

    def test_a_folder_inside_a_live_repository_is_not_called_a_stale_project(self):
        mono = f"{self.h}/projects/mono"
        write(f"{mono}/.git/HEAD", "ref: refs/heads/main")
        quiet = f"{mono}/packages/quiet"
        write(f"{quiet}/package.json", "{}")
        blob(f"{quiet}/node_modules/dep/index.js", 4)
        blob(f"{quiet}/src/lib.bin", 4)
        age(quiet, 100)
        write(f"{mono}/README.md", "committed to today")
        s, items, offers, _ = deep(self.h)
        self.assertIn(N(f"{quiet}/node_modules"), s.ctx.spared, "the repo is live, so its dependencies stay")
        self.assertNotIn("projects/mono/packages/quiet", offers)
        self.assertFalse([o for o in offers.values() if "whole project" in o.reason], list(offers))
        self.assertFalse([o for o in offers if "node_modules" in o], list(offers))

    def test_documents_apps_treat_as_one_thing_are_never_opened_up(self):
        blob(f"{self.h}/VMs/dev.utm/Data/disk.qcow2", 6)
        write(f"{self.h}/VMs/dev.utm/config.plist", "<plist/>")
        blob(f"{self.h}/Documents/Novel.scriv/Files/Data/big-research.pdf", 5)
        _, _, offers, _ = deep(self.h)
        self.assertIn("virtual machine", offers["VMs/dev.utm"].reason)
        self.assertIn("Documents/Novel.scriv", offers)
        self.assertFalse([o for o in offers if o.endswith((".qcow2", ".pdf"))], list(offers))

    def test_synced_folders_app_libraries_and_vaults_are_listed_not_offered(self):
        blob(f"{self.h}/Dropbox/Camera Uploads/2019/clip.mov", 5)
        blob(f"{self.h}/OneDrive - Uni/Thesis/data.bin", 5)
        blob(f"{self.h}/Music/Music/Media.localized/Artist/Album/track.m4a", 5)
        vault = blob(f"{self.h}/Downloads/secret.dmg", 5)
        with open(vault, "r+b") as fh:
            fh.write(b"encrcdsa")
        _, _, offers, elsewhere = deep(self.h)
        self.assertEqual(offers, {})
        self.assertIn("deletes it everywhere", elsewhere["Dropbox"].reason)
        self.assertIn("OneDrive - Uni", elsewhere)
        self.assertIn("Music app's library", elsewhere["Music/Music"].reason)
        self.assertIn("encrypted", elsewhere["Downloads/secret.dmg"].reason)
        self.assertTrue(all(e.locked for e in elsewhere.values()))

    def test_things_in_icloud_desktop_and_documents_say_so(self):
        import plistlib
        os.makedirs(f"{self.h}/Library/Preferences")
        with open(f"{self.h}/Library/Preferences/com.apple.finder.plist", "wb") as fh:
            plistlib.dump({"FXICloudDriveDesktop": True, "FXICloudDriveDocuments": False}, fh)
        blob(f"{self.h}/Desktop/render.mov", 5)
        blob(f"{self.h}/Documents/archive.zip", 5)
        _, _, offers, _ = deep(self.h)
        self.assertIn("iCloud", offers["Desktop/render.mov"].reason)
        self.assertNotIn("iCloud", offers["Documents/archive.zip"].reason)

    def test_a_cut_list_says_how_much_it_left_out(self):
        for n in range(6):
            blob(f"{self.h}/Movies/clip-{n}.mov", 4 + n * 0.2)
        s = big.survey(self.h, threading.Event(), workers=2, floor=3 * MB)
        import time
        offers, elsewhere = big.find_big(s, now=time.time(), floor=3 * MB, elsewhere_floor=3 * MB, max_offers=4)
        self.assertEqual(len(offers), 4)
        more = [e for e in elsewhere if "more big thing" in e.label]
        self.assertEqual(len(more), 1)
        self.assertIn("2 more big things", more[0].label)
        self.assertTrue(more[0].locked)
        self.assertAlmostEqual(more[0].size, 8.2 * MB, delta=0.1 * MB)

    def test_a_project_installed_tools_run_from_is_never_offered(self):
        tool = f"{self.h}/projects/mytool"
        write(f"{tool}/.git/HEAD", "ref: refs/heads/main")
        write(f"{tool}/pyproject.toml", "[project]")
        for n in range(5):
            blob(f"{tool}/src/part-{n}.bin", 1)
        age(tool, 400)
        venv = "pipx/venvs/mytool/Lib" if WINDOWS else ".local/pipx/venvs/mytool/lib/python3.12"
        sp = f"{self.h}/{venv}/site-packages/mytool-1.0.dist-info"
        url = pathlib.Path(N(tool)).as_uri()          # file:///C:/... on Windows
        write(f"{sp}/direct_url.json", f'{{"url": "{url}", "dir_info": {{"editable": true}}}}')
        _, _, offers, _ = deep(self.h)
        self.assertNotIn("projects/mytool", offers)

    def test_build_folders_the_rules_spared_are_not_offered_either(self):
        p = f"{self.h}/projects/busy"                          # has a fresh Rust target from make_home
        blob(f"{p}/target/debug/big-binary", 6)
        _, items, offers, _ = deep(self.h)
        self.assertNotIn("projects/busy/target", items)
        self.assertFalse([o for o in offers if o.startswith("projects/busy")], list(offers))

    def test_app_data_is_pointed_at_not_offered(self):
        where = ("Library/Application Support" if MAC else "AppData/Roaming" if WINDOWS else ".local/share")
        blob(f"{self.h}/{where}/BigApp/data/store.bin", 5)
        _, _, offers, elsewhere = deep(self.h)
        self.assertEqual(offers, {})
        self.assertIn("BigApp", elsewhere[f"{where}/BigApp"].reason)
        self.assertTrue(elsewhere[f"{where}/BigApp"].locked)

    @mac_only
    def test_hidden_folders_and_library_are_pointed_at_not_offered(self):
        blob(f"{self.h}/.sometool/state/big.db", 5)
        blob(f"{self.h}/.codex/sessions/2026/chat.jsonl", 5)
        blob(f"{self.h}/Library/Application Support/BigApp/data/store.bin", 5)
        blob(f"{self.h}/Pictures/Photos Library.photoslibrary/originals/a.heic", 5)
        _, _, offers, elsewhere = deep(self.h)
        self.assertEqual(offers, {})
        self.assertIn("only copy", elsewhere[".codex/sessions"].reason)
        self.assertIn("BigApp", elsewhere["Library/Application Support/BigApp"].reason)
        self.assertIn("Photos library", elsewhere["Pictures/Photos Library.photoslibrary"].reason)
        self.assertIn(".sometool", elsewhere)
        for e in elsewhere.values():
            self.assertTrue(e.locked and e.taken_out and not e.trash, e.label)
            self.assertEqual(e.category, "elsewhere")

    def test_known_model_stores_are_offered_unless_their_app_is_open(self):
        blob(f"{self.h}/.ollama/models/blobs/sha256-abc", 5, age_days=30)
        _, _, offers, elsewhere = deep(self.h)
        self.assertEqual(offers[".ollama/models"].label, "Ollama models")
        self.assertNotIn(".ollama", elsewhere)
        _, _, offers, elsewhere = deep(self.h, RunningApps([], processes=["ollama"]))
        self.assertNotIn(".ollama/models", offers)
        self.assertEqual(elsewhere[".ollama/models"].held_by, "ollama")
        self.assertTrue(elsewhere[".ollama/models"].locked)

    @unix_only      # Windows allows no folder named with a single space
    def test_packages_are_one_thing_and_odd_names_stay_readable(self):
        blob(f"{self.h}/Documents/Backup.sparsebundle/bands/0", 5)
        blob(f"{self.h}/Desktop/ /clips/a.mov", 5)              # a folder named with a single space
        blob(f"{self.h}/Documents/old.zip", 4)
        os.utime(f"{self.h}/Documents/old.zip", (315532800, 315532800))   # 1980, as zips often carry
        _, _, offers, _ = deep(self.h)
        self.assertIn("disk image", offers["Documents/Backup.sparsebundle"].reason)
        self.assertNotIn("Documents/Backup.sparsebundle/bands/0", offers)
        self.assertIn("“ ”", offers["Desktop/ /clips/a.mov"].label)
        self.assertIsNone(offers["Documents/old.zip"].idle_days)
        self.assertNotIn("years", offers["Documents/old.zip"].reason)

    def test_links_and_other_folders_are_not_followed_or_double_counted(self):
        blob(f"{self.h}/Documents/huge.bin", 8)
        os.makedirs(f"{self.h}/Movies")
        os.symlink(f"{self.h}/Documents", f"{self.h}/Movies/docs-link", target_is_directory=True)
        s = big.survey(self.h, threading.Event(), workers=2, floor=3 * MB)
        self.assertAlmostEqual(s.total, measure(self.h)[0], delta=64 * 1024)
        self.assertEqual([p for p, _, _ in s.big_files if p.endswith("huge.bin")],
                         [N(f"{self.h}/Documents/huge.bin")], "seen once, not again through the link")

    def test_sharing_out_a_huge_folder_changes_no_totals(self):
        # A deep, wide tree; with a tiny budget every walk hands most of its folder back.
        for a in range(4):
            for b in range(4):
                for c in range(3):
                    blob(f"{self.h}/Library/Group Containers/sync/store/d{a}/e{b}/f{c}/file.bin", 0.3)
                blob(f"{self.h}/projects/mono/pkg{a}/src{b}/code.bin", 0.2)
        # A repository and a Photos library deep inside: every folder above must know.
        write(f"{self.h}/Library/Group Containers/sync/store/d3/e3/f2/checkout/.git/HEAD", "ref")
        blob(f"{self.h}/projects/mono/pkg3/src3/Trip.photoslibrary/a.heic", 0.2)
        whole = big.survey(self.h, threading.Event(), workers=3, floor=0, budget=0)
        threads = big.survey(self.h, threading.Event(), workers=3, floor=0, processes=False)

        # The walk really does hand folders back, and the worker processes really are used.
        dev = os.lstat(self.h).st_dev
        store = N(f"{self.h}/Library/Group Containers")
        partial = big._walk(store, 2, dev, 0, 6, threading.Event(), budget=5)
        self.assertTrue(partial[7], "a small budget leaves folders for other workers")
        self.assertIn(store, partial[6], "and the folder itself waits on them")
        self.assertLess(partial[1], whole.nodes[store][1])
        fallback = big._in_threads
        big._in_threads = lambda *a, **k: self.fail("fell back to threads; worker processes didn't run")
        try:
            for budget in (1, 5, 40):
                shared = big.survey(self.h, threading.Event(), workers=3, floor=0, budget=budget)
                self.assertEqual(set(shared.nodes), set(whole.nodes), budget)
                for path, node in whole.nodes.items():
                    self.assertEqual(shared.nodes[path], node, f"{path} with budget {budget}")
                self.assertEqual(sorted(shared.big_files), sorted(whole.big_files))
        finally:
            big._in_threads = fallback
        self.assertEqual({p: v[:2] for p, v in threads.nodes.items()}, {p: v[:2] for p, v in whole.nodes.items()})
        self.assertAlmostEqual(whole.total, measure(self.h)[0], delta=64 * 1024)
        deepest = N(f"{self.h}/Library/Group Containers/sync/store/d0/e0")
        self.assertIn(deepest, whole.nodes, "six levels down still has its own total")
        self.assertEqual(whole.nodes[deepest][1], 3)
        self.assertEqual(whole.nodes[deepest][3], 0)
        self.assertTrue(whole.nodes[store][3] & big.HAS_PROJECT)
        self.assertTrue(whole.nodes[N(f"{self.h}/projects/mono")][3] & big.HAS_PRECIOUS)
        self.assertEqual(threads.nodes[N(f"{self.h}/projects")][3], whole.nodes[N(f"{self.h}/projects")][3])

    def test_stopping_the_look_returns_nothing(self):
        stop = threading.Event()
        stop.set()
        self.assertIsNone(big.survey(self.h, stop, workers=2, floor=3 * MB))
        s = Scanner(self.h, DEEP, workers=2, min_big=3 * MB, min_elsewhere=3 * MB)
        s.stop()
        s.collect()
        self.assertEqual(s.offers, [])

    def test_lower_levels_never_size_up_the_home_folder(self):
        blob(f"{self.h}/models/llama.gguf", 5)
        s = Scanner(self.h, ALL, workers=2, min_big=3 * MB, min_elsewhere=3 * MB)
        s.collect()
        self.assertIsNone(s.survey)
        self.assertEqual((s.offers, s.elsewhere), ([], []))


class ListModeTest(unittest.TestCase):
    def test_list_prints_big_things_and_where_the_rest_is(self):
        import contextlib
        import io
        from raccoon import cli
        with tempfile.TemporaryDirectory() as tmp:
            home = make_home(tmp)
            blob(f"{home}/models/llama.gguf", 5, age_days=50)
            blob(f"{home}/.sometool/state/big.db", 5)
            out = io.StringIO()
            old = {k: os.environ.get(k) for k in ("RACCOON_BIG_MB", "RACCOON_ELSEWHERE_MB")}
            os.environ.update(RACCOON_BIG_MB="3", RACCOON_ELSEWHERE_MB="3")
            try:
                with contextlib.redirect_stdout(out):
                    self.assertEqual(cli.list_mode(home, DEEP), 0)
            finally:
                for k, v in old.items():
                    os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
            text = out.getvalue()
            self.assertIn("Big things · your call", text)
            self.assertIn("models/llama.gguf", text)
            self.assertIn("Not in the can", text)
            self.assertIn("Also big · left alone", text)
            self.assertIn("~/.sometool", text)
            self.assertIn("Your home folder holds", text)
            self.assertTrue(os.path.exists(f"{home}/models/llama.gguf"), "listing never touches anything")


if __name__ == "__main__":
    unittest.main()
