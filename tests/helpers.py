"""A fake home folder with the kinds of things Raccoon must find, and must not touch.

The same story on every system, laid out where that system keeps things: `L` says where.
"""
from __future__ import annotations

import os
import queue
import subprocess
import sys
import threading
import time
import unittest
from types import SimpleNamespace

DAY = 86400
MAC = sys.platform == "darwin"
LINUX = sys.platform.startswith("linux")
WINDOWS = sys.platform == "win32"

mac_only = unittest.skipUnless(MAC, "macOS layout")
linux_only = unittest.skipUnless(LINUX, "Linux layout")
windows_only = unittest.skipUnless(WINDOWS, "Windows layout")
unix_only = unittest.skipIf(WINDOWS, "needs Unix permissions or a pty")

if MAC:
    L = SimpleNamespace(
        app_cache="Library/Caches/com.example.Notes",       # an app's cache: the quick level
        logs="Library/Logs/SomeApp",
        web_cache="Library/Application Support/Slack/Cache",
        web_keep="Library/Application Support/Slack/storage",
        system_cache="Library/Caches/com.apple.Safari",     # the system's own: never
        pip="Library/Caches/pip",
        installer=".dmg",
        running=dict(apps=[("Notes Pro", "com.example.Notes"), ("Slack", "com.tinyspeck.slackmacgap")]),
        held_by=("Notes Pro", "Slack"),
        trash=".Trash",
    )
elif WINDOWS:
    L = SimpleNamespace(
        app_cache="AppData/Local/Google/Chrome/User Data/Default/Cache",
        logs="AppData/Local/CrashDumps",
        web_cache="AppData/Roaming/Slack/Cache",
        web_keep="AppData/Roaming/Slack/storage",
        system_cache="AppData/Local/Microsoft/Windows/INetCache",
        pip="AppData/Local/pip/Cache",
        installer=".msi",
        running=dict(apps=[], processes=["chrome", "slack"]),
        held_by=("chrome", "slack"),
        trash=None,
    )
else:
    L = SimpleNamespace(
        app_cache=".cache/notes-pro",
        logs=None,                                          # Linux apps log to the journal
        web_cache=".config/Slack/Cache",
        web_keep=".config/Slack/storage",
        system_cache=".cache/evolution",                    # offline mail: never
        pip=".cache/pip",
        installer=".deb",
        running=dict(apps=[], processes=["notes-pro", "slack"]),
        held_by=("notes-pro", "slack"),
        trash=".local/share/Trash/files",
    )
QUICK_FOUND = {p for p in (L.app_cache, L.logs, L.web_cache) if p}


def rel(path: str, home: str) -> str:
    """`path` under `home`, written with forward slashes on every system."""
    return os.path.relpath(path, home).replace(os.sep, "/")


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


def _date_windows(path: str, t: float) -> None:
    """Windows: set when a file (or a link itself) was made and last changed. Python can't
    date a link there, and since 3.12 it reports the creation time, which raccoon reads."""
    import ctypes
    from ctypes import wintypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateFileW.restype = wintypes.HANDLE
    k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
                                wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    write_attributes, share_all, open_existing = 0x100, 7, 3
    folders_and_links = 0x02000000 | 0x00200000       # BACKUP_SEMANTICS | OPEN_REPARSE_POINT
    h = k32.CreateFileW(path, write_attributes, share_all, None, open_existing, folders_and_links, None)
    if h in (None, ctypes.c_void_p(-1).value):
        raise ctypes.WinError(ctypes.get_last_error())
    ticks = int(t * 10_000_000) + 116444736000000000
    when = wintypes.FILETIME(ticks & 0xFFFFFFFF, ticks >> 32)
    try:
        if not k32.SetFileTime(h, ctypes.byref(when), ctypes.byref(when), ctypes.byref(when)):
            raise ctypes.WinError(ctypes.get_last_error())
    finally:
        k32.CloseHandle(h)


def age(path: str, days: float) -> None:
    t = time.time() - days * DAY

    def touch(p: str) -> None:
        if WINDOWS:
            _date_windows(p, t)
        else:
            os.utime(p, (t, t), follow_symlinks=False)

    for root, dirs, files in os.walk(path, topdown=False):
        for n in files + dirs:
            touch(os.path.join(root, n))
    touch(path)


def quarantine(path: str) -> str:
    """Mark a file the way this system marks downloads from the internet."""
    if MAC:
        subprocess.run(["/usr/bin/xattr", "-w", "com.apple.quarantine", "0083;6720a000;Safari;", path],
                       check=True)
    elif WINDOWS:
        st = os.stat(path)
        with open(path + ":Zone.Identifier", "w") as fh:
            fh.write("[ZoneTransfer]\nZoneId=3\nHostUrl=https://example.com/setup\n")
        os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns))     # writing the mark changes the date
    else:
        os.setxattr(path, "user.xdg.origin.url", b"https://example.com/old-installer.deb")
    return path


def make_home(h: str) -> str:
    """Populate `h`; returns it. Sizes are in MB so they clear the 1 MB floor."""
    h = os.path.realpath(h)
    # things to clean
    blob(f"{h}/{L.app_cache}/blob.bin", 3)
    blob(f"{h}/{L.pip}/http/x.bin", 2)
    if L.logs:
        blob(f"{h}/{L.logs}/old.log", 2)
    blob(f"{h}/{L.web_cache}/data.bin", 2)
    os.makedirs(f"{h}/projects/oldsite/src", exist_ok=True)
    write(f"{h}/projects/oldsite/package.json", "{}")
    blob(f"{h}/projects/oldsite/src/index.js", 0.01)
    blob(f"{h}/projects/oldsite/node_modules/left-pad/index.js", 3)
    os.makedirs(f"{h}/Documents", exist_ok=True)
    os.symlink(f"{h}/Documents", f"{h}/projects/oldsite/node_modules/evil-link", target_is_directory=True)
    age(f"{h}/projects/oldsite", 60)
    quarantine(blob(f"{h}/Downloads/old-installer{L.installer}", 2, age_days=40))
    # things to leave alone
    blob(f"{h}/{L.system_cache}/keep.bin", 2)
    blob(f"{h}/{L.web_keep}/keep.bin", 2)
    os.makedirs(f"{h}/projects/busy", exist_ok=True)
    write(f"{h}/projects/busy/Cargo.toml", "[package]")
    blob(f"{h}/projects/busy/target/debug/app", 2)
    blob(f"{h}/Documents/thesis.pdf", 2, age_days=400)
    blob(f"{h}/Downloads/new-installer{L.installer}", 2, age_days=1)
    blob(f"{h}/Downloads/movie.mp4", 2, age_days=400)
    write(f"{h}/.vscode-ext-package.json", "{}")
    os.makedirs(f"{h}/.vscode/extensions/ext", exist_ok=True)
    write(f"{h}/.vscode/extensions/ext/package.json", "{}")
    blob(f"{h}/.vscode/extensions/ext/node_modules/dep/index.js", 2, age_days=90)
    return h


KEEP = [
    f"{L.system_cache}/keep.bin",
    f"{L.web_keep}/keep.bin",
    "projects/busy/target/debug/app",
    "projects/oldsite/package.json",
    "projects/oldsite/src/index.js",
    "Documents/thesis.pdf",
    f"Downloads/new-installer{L.installer}",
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
