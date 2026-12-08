"""A fake home folder with the kinds of things Raccoon must find, and must not touch."""
from __future__ import annotations

import os
import queue
import subprocess
import threading
import time

DAY = 86400


def write(path: str, text: str) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as fh:
        fh.write(text)


def blob(path: str, mb: float, age_days: float | None = None) -> str:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(b"\1" * int(mb * 1_000_000))
    if age_days is not None:
        age(path, age_days)
    return path


def age(path: str, days: float) -> None:
    t = time.time() - days * DAY
    for root, dirs, files in os.walk(path, topdown=False):
        for n in files + dirs:
            os.utime(os.path.join(root, n), (t, t), follow_symlinks=False)
    os.utime(path, (t, t))


def quarantine(path: str) -> str:
    """Mark a file the way macOS marks downloads."""
    subprocess.run(["/usr/bin/xattr", "-w", "com.apple.quarantine", "0083;6720a000;Safari;", path], check=True)
    return path


def make_home(h: str) -> str:
    """Populate `h`; returns it. Sizes are in MB so they clear the 1 MB floor."""
    h = os.path.realpath(h)
    # things to clean
    blob(f"{h}/Library/Caches/com.example.Notes/blob.bin", 3)
    blob(f"{h}/Library/Caches/pip/http/x.bin", 2)
    blob(f"{h}/Library/Logs/SomeApp/old.log", 2)
    blob(f"{h}/Library/Application Support/Slack/Cache/data.bin", 2)
    os.makedirs(f"{h}/projects/oldsite/src", exist_ok=True)
    write(f"{h}/projects/oldsite/package.json", "{}")
    blob(f"{h}/projects/oldsite/src/index.js", 0.01)
    blob(f"{h}/projects/oldsite/node_modules/left-pad/index.js", 3)
    os.makedirs(f"{h}/Documents", exist_ok=True)
    os.symlink(f"{h}/Documents", f"{h}/projects/oldsite/node_modules/evil-link")
    age(f"{h}/projects/oldsite", 60)
    quarantine(blob(f"{h}/Downloads/old-installer.dmg", 2, age_days=40))
    # things to leave alone
    blob(f"{h}/Library/Caches/com.apple.Safari/keep.bin", 2)
    blob(f"{h}/Library/Application Support/Slack/storage/keep.bin", 2)
    os.makedirs(f"{h}/projects/busy", exist_ok=True)
    write(f"{h}/projects/busy/Cargo.toml", "[package]")
    blob(f"{h}/projects/busy/target/debug/app", 2)
    blob(f"{h}/Documents/thesis.pdf", 2, age_days=400)
    blob(f"{h}/Downloads/new-installer.dmg", 2, age_days=1)
    blob(f"{h}/Downloads/movie.mp4", 2, age_days=400)
    write(f"{h}/.vscode-ext-package.json", "{}")
    os.makedirs(f"{h}/.vscode/extensions/ext", exist_ok=True)
    write(f"{h}/.vscode/extensions/ext/package.json", "{}")
    blob(f"{h}/.vscode/extensions/ext/node_modules/dep/index.js", 2, age_days=90)
    return h


KEEP = [
    "Library/Caches/com.apple.Safari/keep.bin",
    "Library/Application Support/Slack/storage/keep.bin",
    "projects/busy/target/debug/app",
    "projects/oldsite/package.json",
    "projects/oldsite/src/index.js",
    "Documents/thesis.pdf",
    "Downloads/new-installer.dmg",
    "Downloads/movie.mp4",
    ".vscode/extensions/ext/node_modules/dep/index.js",
]


class FakeScanner:
    """Feeds items to the UI on a schedule, like the real Scanner."""

    def __init__(self, items, held=(), per_tick=1, active_skipped=0, offers=()):
        self.events = queue.Queue()
        self.todo = list(items)
        self.held = list(held)
        self.offers = list(offers)   # big things from a deep look: ("offer" or "info", Item)
        self.per_tick = per_tick
        self.where = "~/Library/Caches"
        self.active_skipped = active_skipped
        self.stopped = False
        self.sent_done = False

    def tick(self):
        for _ in range(self.per_tick):
            if self.todo:
                self.events.put(("item", self.todo.pop(0)))
        if not self.todo and not self.sent_done:
            for h in self.held:
                self.events.put(("held", h))
            for o in self.offers:
                self.events.put(("info" if o.locked else "offer", o))
            self.events.put(("done", None))
            self.sent_done = True

    def stop(self):
        self.stopped = True


class FakeRemover:
    def __init__(self, items, rate=5e8):
        self.items = list(items)
        self.total = sum(i.size for i in items)
        self.removed_bytes = 0.0
        self.trashed_bytes = 0.0
        self.trashed_items = []
        self.landed = []
        self.done_items, self.failed, self.current = [], [], []
        self.stop = threading.Event()
        self.finished = threading.Event()
        self.free_before = self.free_after = 100e9
        self.rate = rate
        self.queue = list(self.items)

    def tick(self, dt):
        budget = self.rate * dt
        while self.queue and budget > 0 and not self.stop.is_set():
            it = self.queue.pop(0)
            self.removed_bytes += it.size
            budget -= it.size
            self.done_items.append(it)
            if it.trash:
                self.trashed_bytes += it.size
                self.trashed_items.append(it)
                self.landed.append((it, "/Users/x/.Trash/" + os.path.basename(it.path)))
        if (not self.queue or self.stop.is_set()) and not self.finished.is_set():
            self.free_after = self.free_before + self.removed_bytes
            self.finished.set()
