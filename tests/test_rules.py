import os
import tempfile
import unittest

from raccoon import rules
from raccoon.rules import ALL, DEV, QUICK, RunningApps
from raccoon.scan import Scanner, measure

from helpers import (L, QUICK_FOUND, WINDOWS, age, blob, mac_only, make_home, quarantine, rel, unix_only,
                     write)
from raccoon.system import disk_size


def scan(home, level, running=None):
    items, held = Scanner(home, level, running=running or RunningApps([]), workers=2).collect()
    return {rel(i.path, home): i for i in items}, {rel(i.path, home): i for i in held}


class RulesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = make_home(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_quick_level_is_only_caches_and_logs(self):
        found, _ = scan(self.home, QUICK)
        self.assertEqual(set(found), QUICK_FOUND)
        self.assertTrue(all(i.keep_root for i in found.values()), "cache folders are emptied, not removed")

    def test_dev_level_adds_idle_project_clutter_and_dev_caches(self):
        found, _ = scan(self.home, DEV)
        self.assertIn("projects/oldsite/node_modules", found)
        self.assertIn(L.pip, found)
        self.assertNotIn(f"Downloads/old-installer{L.installer}", found)
        nm = found["projects/oldsite/node_modules"]
        self.assertEqual(nm.category, "deps")
        self.assertGreater(nm.idle_days, 50)
        self.assertFalse(nm.keep_root)

    def test_all_level_adds_old_installers_only(self):
        found, _ = scan(self.home, ALL)
        self.assertIn(f"Downloads/old-installer{L.installer}", found)
        self.assertNotIn(f"Downloads/new-installer{L.installer}", found)
        self.assertNotIn("Downloads/movie.mp4", found)

    def test_never_proposes_personal_files_apple_caches_or_app_data(self):
        found, _ = scan(self.home, ALL)
        for path in found:
            self.assertFalse(path.startswith(("Documents", L.system_cache)), path)
            self.assertNotIn("storage", path)
            self.assertFalse(path.startswith(".vscode"), "dot folders at home are never walked")

    def test_active_projects_keep_their_build_output(self):
        found, _ = scan(self.home, ALL)
        self.assertNotIn("projects/busy/target", found)
        scanner = Scanner(self.home, ALL, workers=1)
        scanner.collect()
        self.assertEqual(scanner.active_skipped, 1)

    def test_idle_threshold_depends_on_level(self):
        age(f"{self.home}/projects/busy", 7)
        dev, _ = scan(self.home, DEV)
        everything, _ = scan(self.home, ALL)
        self.assertNotIn("projects/busy/target", dev)       # 14 days at the dev level
        self.assertIn("projects/busy/target", everything)   # 3 days at the everything level

    def test_open_apps_keep_their_caches(self):
        running = RunningApps(**L.running)
        found, held = scan(self.home, QUICK, running)
        self.assertNotIn(L.app_cache, found)
        self.assertEqual(held[L.app_cache].held_by, L.held_by[0])
        self.assertEqual(held[L.web_cache].held_by, L.held_by[1])

    def test_symlinks_are_never_followed_when_sizing(self):
        blob(f"{self.home}/Documents/huge.bin", 20)
        found, _ = scan(self.home, DEV)
        self.assertLess(found["projects/oldsite/node_modules"].size, 5_000_000)

    def test_node_modules_needs_a_package_json(self):
        blob(f"{self.home}/projects/loose/node_modules/x/index.js", 2)
        age(f"{self.home}/projects/loose", 60)
        found, _ = scan(self.home, DEV)
        self.assertNotIn("projects/loose/node_modules", found)

    def test_virtualenv_needs_pyvenv_cfg_and_a_project(self):
        blob(f"{self.home}/projects/py/.venv/lib/site.bin", 2)
        write(f"{self.home}/projects/py/requirements.txt", "requests\n")
        blob(f"{self.home}/projects/notvenv/.venv/lib/site.bin", 2)
        write(f"{self.home}/projects/notvenv/requirements.txt", "x\n")
        write(f"{self.home}/projects/py/.venv/pyvenv.cfg", "home = /usr\n")
        age(f"{self.home}/projects/py", 60)
        age(f"{self.home}/projects/notvenv", 60)
        found, _ = scan(self.home, DEV)
        self.assertIn("projects/py/.venv", found)
        self.assertNotIn("projects/notvenv/.venv", found)

    def test_cachedir_tags_are_classified_by_their_tool(self):
        for tool, name in (("cargo", "custom-target"), ("huggingface_hub", "model-cache")):
            d = f"{self.home}/projects/tagged/{name}"
            blob(f"{d}/data.bin", 2)
            with open(f"{d}/CACHEDIR.TAG", "w") as fh:
                fh.write(f"Signature: 8a477f597d28d172789f06886806bc55\n# created by {tool}.\n")
        age(f"{self.home}/projects/tagged", 60)
        dev, _ = scan(self.home, DEV)
        everything, _ = scan(self.home, ALL)
        self.assertEqual(dev["projects/tagged/custom-target"].category, "builds")
        self.assertNotIn("projects/tagged/model-cache", dev, "models only at the everything level")
        self.assertEqual(everything["projects/tagged/model-cache"].category, "models")

    @unittest.skipIf(WINDOWS, "Windows folder listings give no link count")
    def test_hard_links_are_shared_not_double_counted(self):
        d = f"{self.home}/hl"
        blob(f"{d}/a.bin", 4)
        os.link(f"{d}/a.bin", f"{d}/b.bin")
        size, files = measure(d)
        self.assertEqual(files, 2)
        self.assertAlmostEqual(size, disk_size(os.lstat(f"{d}/a.bin")), delta=4096)


class RunningAppsTest(unittest.TestCase):
    def test_owner_matching(self):
        r = RunningApps([("Brave Browser", "com.brave.Browser"), ("ChatGPT", "com.openai.codex"),
                         ("Finder", "com.apple.finder"), ("Code", "com.microsoft.VSCode")])
        self.assertEqual(r.owner("com.brave.Browser"), "Brave Browser")
        self.assertEqual(r.owner("BraveSoftware"), "Brave Browser")
        self.assertEqual(r.owner("Codex"), "ChatGPT")
        self.assertEqual(r.owner("Code"), "Code")
        self.assertIsNone(r.owner("com.openai.atlas"))
        self.assertIsNone(r.owner("app"))
        self.assertEqual(r.owner("com.apple.finder"), "Finder", "Apple apps match by exact id")
        self.assertIsNone(r.owner("Finder"), "but never by fuzzy name")


class FriendlyNamesTest(unittest.TestCase):
    def test_bundle_ids_become_readable(self):
        self.assertEqual(rules.friendly("com.westbridge.stremio5-mac"), "Stremio5-mac")
        self.assertEqual(rules.friendly("org.R-project.R"), "R")
        self.assertEqual(rules.friendly("Homebrew"), "Homebrew")


if __name__ == "__main__":
    unittest.main()


class ReviewFindingsTest(unittest.TestCase):
    """Regressions for things an adversarial review found."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = make_home(self.tmp.name)
        self.h = self.home

    def tearDown(self):
        self.tmp.cleanup()

    @mac_only
    def test_renv_package_store_is_left_alone(self):
        store = blob(f"{self.h}/Library/Caches/org.R-project.R/R/renv/cache/v5/pkg/x.so", 2)
        os.makedirs(f"{self.h}/projects/rstats/renv/library", exist_ok=True)
        os.symlink(os.path.dirname(store), f"{self.h}/projects/rstats/renv/library/pkg")
        found, _ = scan(self.h, ALL)
        self.assertFalse(any("org.R-project.R" in p for p in found))

    @mac_only
    def test_poetry_virtualenvs_survive_but_its_cache_goes(self):
        blob(f"{self.h}/Library/Caches/pypoetry/virtualenvs/app-py3.12/lib/x.so", 2)
        blob(f"{self.h}/Library/Caches/pypoetry/cache/repositories/pypi/x", 2)
        found, _ = scan(self.h, DEV)
        self.assertIn("Library/Caches/pypoetry/cache", found)
        self.assertFalse(any("virtualenvs" in p for p in found))
        self.assertNotIn("Library/Caches/pypoetry", found)

    @mac_only
    def test_test_browsers_only_at_everything_level_with_honest_reason(self):
        blob(f"{self.h}/Library/Caches/ms-playwright/chromium-1/chrome", 2)
        dev, _ = scan(self.h, DEV)
        everything, _ = scan(self.h, ALL)
        self.assertNotIn("Library/Caches/ms-playwright", dev)
        self.assertIn("playwright install", everything["Library/Caches/ms-playwright"].reason)

    @mac_only
    def test_jetbrains_local_history_is_left_alone(self):
        blob(f"{self.h}/Library/Caches/JetBrains/PyCharm2025.1/LocalHistory/changes.storageData", 2)
        found, _ = scan(self.h, ALL)
        self.assertFalse(any("JetBrains" in p for p in found))

    def test_hand_written_and_unknown_cache_tags_are_ignored(self):
        for name, body in (("research-data", "Signature: 8a477f597d28d172789f06886806bc55\n"),
                           ("backup-skip", "Signature: 8a477f597d28d172789f06886806bc55\n# created by restic.\n")):
            blob(f"{self.h}/Archive/{name}/data.bin", 2)
            write(f"{self.h}/Archive/{name}/CACHEDIR.TAG", body)
        age(f"{self.h}/Archive", 90)
        found, _ = scan(self.h, ALL)
        self.assertFalse(any(p.startswith("Archive") for p in found))

    @unix_only
    def test_a_fifo_named_cachedir_tag_does_not_hang_the_scan(self):
        os.makedirs(f"{self.h}/projects/odd/thing", exist_ok=True)
        os.mkfifo(f"{self.h}/projects/odd/thing/CACHEDIR.TAG")
        scanner = Scanner(self.h, ALL, workers=1)
        scanner.start()
        self.assertTrue(scanner.finished.wait(20), "scan must finish")

    @mac_only
    def test_own_disk_images_are_not_installers(self):
        blob(f"{self.h}/Downloads/Backups/tax-records-2023.dmg", 2, age_days=300)   # no quarantine
        enc = quarantine(blob(f"{self.h}/Downloads/secret.dmg", 2, age_days=300))
        with open(enc, "r+b") as fh:
            fh.write(b"encrcdsa")
        found, _ = scan(self.h, ALL)
        self.assertIn("Downloads/old-installer.dmg", found)
        self.assertNotIn("Downloads/Backups/tax-records-2023.dmg", found)
        self.assertNotIn("Downloads/secret.dmg", found)

    @unix_only
    def test_projects_that_tools_run_from_keep_their_dependencies(self):
        for name in ("mycli", "mcp-server", "pytool"):
            write(f"{self.h}/tools/{name}/package.json", "{}")
            blob(f"{self.h}/tools/{name}/node_modules/dep/index.js", 2)
            age(f"{self.h}/tools/{name}", 120)
        gl = f"{self.h}/.nvm/versions/node/v22.0.0/lib/node_modules"
        os.makedirs(gl)
        os.symlink(f"{self.h}/tools/mycli", f"{gl}/mycli")
        import json
        write(f"{self.h}/.claude.json", json.dumps({"projects": {"/x": {"mcpServers": {"s": {
            "command": "node", "args": [f"{self.h}/tools/mcp-server/dist/index.js"]}}}}}))
        sp = f"{self.h}/.local/pipx/venvs/pytool/lib/python3.12/site-packages/pytool-1.0.dist-info"
        write(f"{sp}/direct_url.json",
              f'{{"url": "file://{self.h}/tools/pytool", "dir_info": {{"editable": true}}}}')
        found, _ = scan(self.h, DEV)
        self.assertFalse(any(p.startswith("tools/") for p in found), sorted(found))

    @mac_only
    def test_running_xcode_and_cli_tools_hold_their_caches(self):
        blob(f"{self.h}/Library/Developer/Xcode/DerivedData/App-abcdefghijklmnopqrstuv/x", 2)
        blob(f"{self.h}/.cache/codex-runtimes/runtime/bin", 2)
        running = RunningApps([("Xcode", "com.apple.dt.Xcode")], processes=["codex"])
        found, held = scan(self.h, ALL, running)
        self.assertEqual(held["Library/Developer/Xcode/DerivedData/App-abcdefghijklmnopqrstuv"].held_by, "Xcode")
        self.assertEqual(held[".cache/codex-runtimes"].held_by, "codex")

    def test_undecodable_git_file_does_not_stop_the_project_scan(self):
        write(f"{self.h}/projects/oldsite/.git", "")
        with open(f"{self.h}/projects/oldsite/.git", "wb") as fh:
            fh.write(b"gitdir: \xff\xfe\x00bad")
        age(f"{self.h}/projects/oldsite", 60)
        scanner = Scanner(self.h, DEV, workers=1)
        items, _ = scanner.collect()
        self.assertEqual(scanner.errors, [])
        self.assertTrue(any(rel(i.path, self.h).endswith("oldsite/node_modules") for i in items))

    @unittest.skipUnless(os.path.exists("/usr/bin/hdiutil"), "needs hdiutil")
    def test_a_disk_mounted_at_a_candidate_is_never_touched(self):
        import subprocess
        target = f"{self.h}/projects/busy/target"
        write(f"{self.h}/projects/mounted/Cargo.toml", "[package]")
        mnt = f"{self.h}/projects/mounted/target"
        os.makedirs(mnt)
        age(f"{self.h}/projects/mounted", 60)
        img = os.path.join(self.tmp.name, "vol.dmg")
        made = subprocess.run(["/usr/bin/hdiutil", "create", "-size", "4m", "-fs", "HFS+", "-volname", "t",
                               img], capture_output=True)
        if made.returncode:
            self.skipTest("hdiutil create failed")
        att = subprocess.run(["/usr/bin/hdiutil", "attach", img, "-mountpoint", mnt, "-nobrowse"],
                             capture_output=True)
        if att.returncode:
            self.skipTest("hdiutil attach failed")
        try:
            blob(f"{mnt}/precious.bin", 2)
            found, _ = scan(self.h, ALL)
            self.assertNotIn("projects/mounted/target", found)
            from raccoon.clean import Refused, validate
            from raccoon.rules import Item
            st = os.lstat(mnt)
            with self.assertRaises(Refused):
                validate(Item(mnt, "builds", "t", "", dev=st.st_dev, ino=st.st_ino), self.h)
            self.assertTrue(os.path.exists(f"{mnt}/precious.bin"))
        finally:
            subprocess.run(["/usr/bin/hdiutil", "detach", mnt, "-force"], capture_output=True)
        del target


class FindMoreTest(unittest.TestCase):
    """Clutter the first rules walked straight past on a real, full disk."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = make_home(self.tmp.name)
        self.h = self.home

    def tearDown(self):
        self.tmp.cleanup()

    def busy_project(self, name):
        """A project edited a moment ago: its dependencies must stay."""
        p = f"{self.h}/projects/{name}"
        write(f"{p}/package.json", "{}")
        write(f"{p}/src/index.js", "x")
        return p

    def test_stale_build_output_goes_even_when_the_project_is_busy(self):
        p = self.busy_project("app")
        write(f"{p}/Cargo.toml", "[package]")
        blob(f"{p}/target/debug/app", 2)
        blob(f"{p}/.next/cache/x.pack", 2)
        blob(f"{p}/node_modules/dep/index.js", 2)
        for old in ("target", ".next", "node_modules"):
            age(f"{p}/{old}", 30)
        write(f"{p}/src/index.js", "edited just now")
        found, _ = scan(self.h, DEV)
        self.assertEqual(found["projects/app/target"].category, "builds")
        self.assertIn("projects/app/.next", found)
        self.assertIn("Not written to for 30 days", found["projects/app/target"].reason)
        self.assertNotIn("projects/app/node_modules", found, "dependencies of a busy project stay")

    def test_a_build_folders_own_date_does_not_count_as_a_build(self):
        p = self.busy_project("app")
        write(f"{p}/Cargo.toml", "[package]")
        blob(f"{p}/target/debug/app", 2)
        age(f"{p}/target", 30)
        os.utime(f"{p}/target")              # a sibling folder was deleted today: not a build
        found, _ = scan(self.h, DEV)
        self.assertIn("projects/app/target", found)
        blob(f"{p}/target/debug/app2", 2)    # an actual build today
        found, _ = scan(self.h, DEV)
        self.assertNotIn("projects/app/target", found)

    def test_rust_build_folder_is_recognised_without_a_cargo_toml_beside_it(self):
        p = self.busy_project("desktop")
        d = f"{p}/.desktop-dev/target"
        blob(f"{d}/debug/app", 3)
        write(f"{d}/.rustc_info.json", "{}")
        age(d, 10)
        everything, _ = scan(self.h, ALL)
        dev, _ = scan(self.h, DEV)
        self.assertEqual(everything["projects/desktop/.desktop-dev/target"].category, "builds")
        self.assertNotIn("projects/desktop/.desktop-dev/target", dev, "two weeks at the dev level")
        blob(f"{p}/elsewhere/target/debug/app", 3)                # same name, no cargo marker
        age(f"{p}/elsewhere", 10)
        everything, _ = scan(self.h, ALL)
        self.assertNotIn("projects/desktop/elsewhere/target", everything)

    def playwright_run(self, project, days):
        """What Playwright leaves: result folders, then .last-run.json written as the run ends."""
        blob(f"{project}/test-results/checkout-chromium/video.webm", 2)
        write(f"{project}/test-results/.last-run.json", '{"status": "passed"}')
        age(f"{project}/test-results", days)

    def test_test_run_output_goes_after_a_day(self):
        p = self.busy_project("site")
        write(f"{p}/playwright.config.ts", "export default {}")
        self.playwright_run(p, 3)
        blob(f"{p}/playwright-report/index.html", 2)
        blob(f"{p}/playwright-report/data/abc.zip", 0.1)
        age(f"{p}/playwright-report", 3)
        found, _ = scan(self.h, DEV)
        self.assertIn("Test run output", found["projects/site/test-results"].reason)
        self.assertIn("projects/site/playwright-report", found)
        self.playwright_run(p, 0)                                 # a run from a minute ago
        found, _ = scan(self.h, DEV)
        self.assertNotIn("projects/site/test-results", found)

    def test_a_test_results_folder_holding_someones_work_is_never_touched(self):
        # Found on a real Mac: git-ignored test-results folders, right beside a Playwright
        # config, full of plans, scripts and audit notes written long after the last run.
        p = self.busy_project("app")
        write(f"{p}/playwright.config.mjs", "export default {}")
        write(f"{p}/.gitignore", "node_modules\n/test-results/\n")
        self.playwright_run(p, 120)
        blob(f"{p}/test-results/overnight-audit/plan.md", 2)
        write(f"{p}/test-results/live-setup/make-test-room.py", "print('mine')")
        age(f"{p}/test-results/overnight-audit", 8)               # newer than the last run
        age(f"{p}/test-results/live-setup", 8)
        report = f"{p}/playwright-report"
        blob(f"{report}/index.html", 2)
        write(f"{report}/notes-for-release.md", "mine too")
        age(report, 30)
        no_marker = self.busy_project("other")
        write(f"{no_marker}/playwright.config.ts", "export default {}")
        write(f"{no_marker}/.gitignore", "/test-results/\n")
        blob(f"{no_marker}/test-results/review/screens.png", 2)
        age(f"{no_marker}/test-results", 30)
        for level in (DEV, ALL):
            found, _ = scan(self.h, level)
            self.assertFalse([path for path in found if "test-results" in path or "playwright-report" in path],
                             sorted(found))

    def test_a_stray_cargo_marker_does_not_condemn_a_folder_with_other_files(self):
        # `cargo build --target-dir out` drops its marker into a folder that already had work in it.
        p = self.busy_project("handy")
        out = f"{p}/out"
        blob(f"{out}/debug/tool", 2)
        write(f"{out}/.rustc_info.json", "{}")
        write(f"{out}/notes.txt", "mine")
        blob(f"{out}/figures/fig1.psd", 2)
        age(out, 30)
        clean = f"{p}/cargo-out"
        blob(f"{clean}/aarch64-apple-darwin/debug/tool", 2)       # a target triple, laid out like cargo's
        blob(f"{clean}/release/tool", 2)
        write(f"{clean}/.rustc_info.json", "{}")
        write(f"{clean}/CACHEDIR.TAG", "not the real signature")
        age(clean, 30)
        found, _ = scan(self.h, ALL)
        self.assertNotIn("projects/handy/out", found)
        self.assertIn("projects/handy/cargo-out", found)

    def test_a_build_written_deep_inside_still_counts_as_in_use(self):
        # cargo check --target …: everything it rewrites sits four or five levels down.
        p = self.busy_project("live")
        write(f"{p}/Cargo.toml", "[package]")
        t = f"{p}/target"
        for n in range(30):
            blob(f"{t}/aarch64-apple-darwin/debug/deps/lib{n}.rmeta", 0.05)
        blob(f"{t}/aarch64-apple-darwin/debug/incremental/live-abc/s-old/dep-graph.bin", 1)
        age(t, 30)
        found, _ = scan(self.h, DEV)
        self.assertIn("projects/live/target", found)
        blob(f"{t}/aarch64-apple-darwin/debug/incremental/live-abc/s-new/dep-graph.bin", 1)   # a check just now
        found, _ = scan(self.h, DEV)
        self.assertNotIn("projects/live/target", found)

    @mac_only
    def test_caches_an_app_named_as_caches_in_application_support(self):
        sup = f"{self.h}/Library/Application Support"
        blob(f"{sup}/stremio-server/stremio-cache/abc/piece", 2)
        blob(f"{sup}/Steam/appcache/x.bin", 2)
        blob(f"{sup}/Spotify/PersistentCache/song.file", 2)     # music saved for offline: yours
        blob(f"{sup}/Maps/OfflineCache/tiles.bin", 2)
        blob(f"{sup}/Maps/MapsOfflineTileCache/tiles.bin", 2)
        blob(f"{sup}/FieldNotes/SyncCache/unsent.db", 2)        # waiting to be sent: not yet anywhere else
        blob(f"{sup}/MusicBox/DownloadCache/album.flac", 2)
        blob(f"{sup}/Camera/UploadCache/clip.mov", 2)
        blob(f"{sup}/Notes/attachments/photo.jpg", 2)
        found, _ = scan(self.h, QUICK)
        self.assertIn("Library/Application Support/stremio-server/stremio-cache", found)
        self.assertIn("Library/Application Support/Steam/appcache", found)
        self.assertTrue(found["Library/Application Support/Steam/appcache"].keep_root)
        for kept in ("Spotify/PersistentCache", "Maps/OfflineCache", "Maps/MapsOfflineTileCache",
                     "FieldNotes/SyncCache", "MusicBox/DownloadCache", "Camera/UploadCache", "Notes/attachments"):
            self.assertNotIn(f"Library/Application Support/{kept}", found)
        running = RunningApps([("Steam", "com.valvesoftware.steam")])
        found, held = scan(self.h, QUICK, running)
        self.assertEqual(held["Library/Application Support/Steam/appcache"].held_by, "Steam")

    def test_agent_checkouts_in_hidden_folders_are_walked_for_clutter_only(self):
        wt = f"{self.h}/.codex/worktrees/f412/site"
        write(f"{wt}/package.json", "{}")
        blob(f"{wt}/node_modules/dep/index.js", 2)
        blob(f"{wt}/src/unmerged-work.js", 2)
        age(wt, 60)
        blob(f"{self.h}/.codex/sessions/2026/chat.jsonl", 2, age_days=60)
        blob(f"{self.h}/.codex/generated_images/only-copy.png", 2, age_days=60)
        found, _ = scan(self.h, DEV)
        nm = found[".codex/worktrees/f412/site/node_modules"]
        self.assertEqual(nm.category, "deps")
        self.assertIn("agent copy", nm.label)
        self.assertEqual([p for p in found if p.startswith(".codex")], [".codex/worktrees/f412/site/node_modules"])

    def test_more_package_manager_caches(self):
        blob(f"{self.h}/.pkg-cache/v3.4/fetched-node", 2)
        blob(f"{self.h}/.m2/repository/org/x/x.jar", 2)
        blob(f"{self.h}/.m2/settings.xml", 2)
        found, _ = scan(self.h, DEV)
        quick, _ = scan(self.h, QUICK)
        self.assertEqual(found[".pkg-cache"].category, "dev-caches")
        self.assertIn(".m2/repository", found)
        self.assertNotIn(".m2", found)
        self.assertNotIn(".pkg-cache", quick)
