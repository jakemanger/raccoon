"""The deep look: size up the whole home folder and point at what's big.

The rules in rules.py only know about things that rebuild themselves. Most of a
full disk is something else: recordings, model files, old projects, app data.
Raccoon can't know whether you need those, so this module never puts anything
in the can. It finds the biggest things the rules don't explain and hands back
two lists:

  offers     things in your own folders. They start outside the can; you pick
             them one at a time, and picked ones are moved to the Trash.
  elsewhere  big things in hidden folders and ~/Library. Shown so you know
             where the space went, never touched.
"""
from __future__ import annotations

import os
import stat
import threading
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

from .clean import PROTECTED
from .fmt import ago, human, plural
from .rules import (BUNDLES, DAY, GRADLE, PY_MARKERS, Item, RunningApps, _encrypted_image, _in_use,
                    friendly, repo_root)
from .system import FILE_MANAGER, LINUX, WINDOWS, is_link, share, walk_into
from .system import rel as home_rel

MIN_BIG = 500_000_000          # smallest thing worth asking you about
MIN_ELSEWHERE = 1_000_000_000  # smallest thing worth mentioning in places Raccoon leaves alone
MAX_OFFERS = 40
MAX_ELSEWHERE = 24
TRACK_DEPTH = 6                # folders this many levels under home keep their own totals
STALE_PROJECT_DAYS = 90        # a whole project is only offered after this long untouched
DESCEND_SHARE = 0.6            # look inside a folder when a few big things explain this much of it
SPILL_AFTER = 40_000           # entries one worker sizes before handing the rest of a folder back
SPILL_BATCH = 24               # handed-back folders per new task

# Cloud placeholders. Listing them can make macOS start downloading, and they aren't on this disk anyway.
SKIP_WALK = {"Library/Mobile Documents", "Library/CloudStorage"}
# Part of something else; never a thing to offer by itself.
NEVER_OFFER = {".git", ".hg", ".svn", "node_modules"}
# Libraries people can't get back. Shown, never offered.
PRECIOUS = {
    ".photoslibrary": "Your Photos library. Raccoon never touches it; trim it inside Photos.",
    ".musiclibrary": "Your Music library. Raccoon never touches it.",
    ".tvlibrary": "Your TV library. Raccoon never touches it.",
    ".imovielibrary": "An iMovie library. Raccoon never touches it; delete events inside iMovie.",
    ".fcpbundle": "A Final Cut library. Raccoon never touches it.",
    ".logicx": "A Logic project. Raccoon never touches it.",
    ".band": "A GarageBand project. Raccoon never touches it.",
    ".aplibrary": "An Aperture library. Raccoon never touches it.",
    ".lrlibrary": "A Lightroom library. Raccoon never touches it.",
    ".lrdata": "Lightroom previews and data. Raccoon never touches it.",
}
PACKAGES = {".app": "An app", ".sparsebundle": "A disk image", ".xcarchive": "An Xcode archive",
            ".dSYM": "Debug symbols", ".pkg": "An installer", ".mpkg": "An installer",
            ".utm": "A virtual machine", ".vmwarevm": "A virtual machine", ".pvm": "A virtual machine",
            ".scriv": "A Scrivener project", ".dtBase2": "A DEVONthink database"}
# Folders in your own folders that an app runs as its library. Listed, never offered.
APP_LIBRARIES = {
    "Music/Music": "The Music app's library. Raccoon never touches it; remove songs inside Music.",
    "Music/iTunes": "An iTunes library. Raccoon never touches it.",
    "Movies/TV": "The TV app's library. Raccoon never touches it; remove downloads inside TV.",
    "Pictures/Photo Booth Library": "Your Photo Booth pictures. Raccoon never touches them.",
}
FILE_KINDS = (
    ((".gguf", ".safetensors", ".ckpt", ".pt", ".pth", ".onnx", ".mlmodel", ".mlpackage"), "An AI model file"),
    ((".mov", ".mp4", ".mkv", ".avi", ".m4v", ".webm", ".mxf"), "A video"),
    ((".dmg", ".iso", ".img", ".qcow2", ".vmdk", ".vdi", ".sparseimage", ".raw"), "A disk image"),
    ((".zip", ".tar", ".gz", ".tgz", ".7z", ".rar", ".xz", ".zst", ".bz2"), "An archive"),
    ((".wav", ".aif", ".aiff", ".flac"), "An audio file"),
    ((".sqlite", ".db", ".sqlite3"), "A database file"),
)
PROJECT_MARKERS = (PY_MARKERS | GRADLE | {"package.json", "Cargo.toml", "go.mod", "Package.swift"})

# Big things outside your own folders that are still yours to keep or drop:
# (path under home, label, why, bundle id or tool name that must not be running).
KNOWN_OFFERS = (
    ("Library/Application Support/Claude/vm_bundles", "Claude desktop's virtual machine",
     "The Linux machine Claude's desktop app runs Cowork in. The app sets up a fresh one when it "
     "next needs it; anything saved inside the machine goes with it.", "com.anthropic.claudefordesktop"),
    (".ollama/models", "Ollama models",
     "Models pulled with Ollama. `ollama pull` downloads any of them again.", "ollama"),
    (".lmstudio/models", "LM Studio models",
     "Models downloaded in LM Studio. It can download them again.", "LM Studio"),
    (".cache/lm-studio/models", "LM Studio models",
     "Models downloaded in LM Studio. It can download them again.", "LM Studio"),
)
# Folders in ~/Library that only ever hold other apps' folders: always look inside.
HIDDEN_CONTAINERS = {"Library", "Library/Application Support", "Library/Containers",
                     "Library/Group Containers", "Library/Developer", "Library/Caches",
                     # The same on Windows and Linux.
                     *(("AppData", "AppData/Local", "AppData/Roaming", "AppData/LocalLow") if WINDOWS else ()),
                     *((".local", ".local/share", ".config") if LINUX else ())}
# Where each app keeps its own folder, one level in.
APP_DATA = ("Library/", "AppData/Local/", "AppData/Roaming/", "AppData/LocalLow/", ".local/share/",
            ".config/")
NOTES = {
    ".Trash": "Your Trash. Empty it in Finder to get this space back.",
    ".local/share/Trash": "Your Trash. Empty it in your file manager to get this space back.",
    ".codex/sessions": "Codex conversation history and the images it generated. Often the only copy.",
    ".codex/worktrees": "Checkouts Codex made of your projects. Unmerged work can live only here.",
    ".codex/generated_images": "Images Codex generated. Often the only copy.",
    ".claude/projects": "Claude Code conversation history.",
    ".claude/jobs": "Working files from Claude Code background jobs.",
    ".rustup": "Rust toolchains. `rustup toolchain list` shows them; `rustup toolchain uninstall` drops one.",
    ".nvm": "Node versions installed with nvm. `nvm ls` shows them; `nvm uninstall` drops one.",
    ".vscode": "VS Code extensions.",
    ".docker": "Docker's settings and data.",
    "Library/Metadata": "Spotlight's search index. macOS looks after it.",
    "Library/Metadata/CoreSpotlight": "Spotlight's search index. macOS looks after it.",
    "Library/Mail": "Apple Mail's messages and attachments.",
    "Library/Messages": "Messages history and attachments.",
    "Library/Group Containers/UBF8T346G9.Office": "Outlook's mail and attachments, and other Office data.",
    "Library/Containers/com.microsoft.OneDrive-mac": "OneDrive's files and sync data.",
    "Library/Containers/com.docker.docker": "Docker's disk image. Shrink it from Docker's settings.",
    "Library/Developer/CoreSimulator": "iOS simulators. `xcrun simctl delete unavailable` clears old ones.",
    "Library/Application Support/MobileSync": "iPhone and iPad backups. Manage them in Finder.",
    "Library/Application Support/Steam": "Steam and the games installed with it.",
}


@dataclass
class Survey:
    home: str
    nodes: dict = field(default_factory=dict)      # folder -> [bytes, files, newest change, marks]
    big_files: list = field(default_factory=list)  # (path, bytes, last changed)
    unreadable: int = 0                            # folders and files that couldn't be read

    @property
    def total(self) -> float:
        node = self.nodes.get(self.home)
        return node[0] if node else 0.0


# ------------------------------------------------------------------ sizing

HAS_PROJECT = 1    # this folder is, or holds somewhere inside it, a project
HAS_PRECIOUS = 2   # it holds a library people can't get back
_PRECIOUS_EXTS = tuple(PRECIOUS)


def _list(path: str, dev: int, floor: float):
    """One folder: (bytes of its own files, their count, newest change, big files,
    subfolders, marks, entries that couldn't be read), or None if it can't be listed."""
    total, files, newest = 0.0, 0, 0.0
    bigs, subs = [], []
    mark = skipped = 0
    try:
        it = os.scandir(path)
    except OSError:
        return None
    with it:
        for e in it:
            name = e.name
            if name == ".git" or name in PROJECT_MARKERS:
                mark |= HAS_PROJECT
            try:
                st = e.stat(follow_symlinks=False)
            except OSError:
                skipped += 1                  # a path too long to stat, say: not counted, but said so
                continue
            mode = st.st_mode
            if stat.S_ISDIR(mode) and not is_link(st):
                if name.lower().endswith(_PRECIOUS_EXTS):
                    mark |= HAS_PRECIOUS
                if walk_into(st, dev):        # never cross onto another disk
                    subs.append(e.path)
            elif stat.S_ISREG(mode):
                b = share(st)                 # what it occupies, not what it claims
                total += b
                files += 1
                if st.st_mtime > newest:
                    newest = st.st_mtime
                if b >= floor:
                    bigs.append((e.path, int(b), st.st_mtime))
    return total, files, newest, bigs, subs, mark, skipped


def _walk(root: str, depth: int, dev: int, floor: float, track: int, stop, budget: int = 0):
    """Totals for one subtree, children before parents, without recursion or held-open folders.

    Returns (bytes, files, newest, nodes, big files, unreadable, open, leftover, marks).
    A node is [bytes, files, newest change, marks]; marks say whether a project or
    an irreplaceable library sits anywhere inside.

    With a `budget`, a walk that has sized that many entries stops going into new
    folders and hands them back as `leftover` [(path, depth)], so one enormous
    folder is shared out between workers instead of being a single long task.
    `open` then holds the running totals of every tracked folder above a
    leftover; they aren't final until the leftovers have been sized too.
    """
    nodes: dict = {}
    open_: dict = {}
    leftover: list = []
    bigs: list = []
    unreadable = 0
    first = _list(root, dev, floor)
    if first is None:
        return 0.0, 0, 0.0, nodes, bigs, 1, open_, leftover, 0
    bigs += first[3]
    unreadable += first[6]
    seen = first[1] + len(first[4])
    # frame: [path, depth, folders still to enter, bytes, files, newest, waiting on leftovers, marks]
    stack = [[root, depth, first[4], first[0], first[1], first[2], False, first[5]]]
    while True:
        if stop.is_set():
            return None
        frame = stack[-1]
        if frame[2]:
            if budget and seen >= budget:
                # Enough for one task. Everything we're inside is now waiting on what we hand back.
                for fr in stack:
                    leftover += [(p, fr[1] + 1) for p in fr[2]]
                    fr[2] = []
                    fr[6] = True
                continue
            child = frame[2].pop()
            got = _list(child, dev, floor)
            if got is None:
                unreadable += 1
                continue
            bigs += got[3]
            unreadable += got[6]
            seen += got[1] + len(got[4])
            stack.append([child, frame[1] + 1, got[4], got[0], got[1], got[2], False, got[5]])
            continue
        stack.pop()
        path, d, _, total, files, newest, waiting, mark = frame
        if d <= track:
            if waiting:
                open_[path] = [total, files, newest, mark]
            elif total >= floor:
                nodes[path] = [total, files, newest, mark]
        if not stack:
            return total, files, newest, nodes, bigs, unreadable, open_, leftover, mark
        parent = stack[-1]
        parent[3] += total
        parent[4] += files
        if newest > parent[5]:
            parent[5] = newest
        parent[7] |= mark


class _Tally:
    """Adds up what the walks send back, including folders handed back half-sized."""

    def __init__(self) -> None:
        self.nodes: dict = {}
        self.open: dict = {}       # tracked folders still waiting on leftovers
        self.roots: dict = {}      # each task folder two levels under home -> [bytes, files, newest, marks]
        self.bigs: list = []
        self.unreadable = 0

    def add(self, root: str, path: str, r) -> list:
        """Take the result of walking `path` (inside task folder `root`); returns its leftovers."""
        total, files, newest, nodes, bigs, unreadable, open_, leftover, mark = r
        self.nodes.update(nodes)
        self.open.update(open_)
        self.bigs += bigs
        self.unreadable += unreadable
        if path == root:
            self.roots[root] = [total, files, newest, mark]
            return leftover
        # A handed-back folder: what's in it belongs to every folder above it, up to the task folder.
        a = os.path.dirname(path)
        while True:
            node = self.open.get(a)
            if node is not None:
                node[0] += total
                node[1] += files
                node[2] = max(node[2], newest)
                node[3] |= mark
            if a == root or len(a) <= len(root):
                break
            a = os.path.dirname(a)
        top = self.roots[root]
        top[0] += total
        top[1] += files
        top[2] = max(top[2], newest)
        top[3] |= mark
        return leftover

    def settle(self, floor: float) -> None:
        """Every leftover is in: folders that were waiting now have their real totals."""
        for path, node in self.open.items():
            if node[0] >= floor:
                self.nodes[path] = node
        self.open = {}


class _Never:
    """A stop flag that is never set. Worker processes are stopped by ending the pool."""

    @staticmethod
    def is_set() -> bool:
        return False


def _job(task):
    """A batch of folders from one task folder, sized in a worker process."""
    root, paths, dev, floor, track, budget = task
    return root, [(path, _walk(path, depth, dev, floor, track, _Never, budget)) for path, depth in paths]


def _quiet() -> None:
    """Workers ignore Ctrl-C; the main program hears it and shuts them down cleanly."""
    import signal
    signal.signal(signal.SIGINT, signal.SIG_IGN)


def _in_processes(roots: list, workers: int, stop: threading.Event, on_where, tally: _Tally,
                  dev: int, floor: float, track: int, budget: int) -> bool:
    """Size the task folders in worker processes. False if stopped or stuck (the caller falls back)."""
    import multiprocessing as mp
    import queue
    import signal
    import time
    ctx = mp.get_context("spawn")
    done: queue.Queue = queue.Queue()
    # Workers (and the pool's own helper threads, which start replacements) inherit the
    # signal mask of the thread that creates them. With Ctrl-C blocked while the pool is
    # made, no worker ever sees it, not even in the moment before _quiet runs.
    before = None
    try:
        before = signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGINT})
    except (AttributeError, ValueError, OSError):
        pass
    try:
        made = ctx.Pool(processes=max(1, min(workers, len(roots))), initializer=_quiet)
    finally:
        if before is not None:
            signal.pthread_sigmask(signal.SIG_SETMASK, before)
    with made as pool:
        def submit(root: str, paths: list) -> None:
            pool.apply_async(_job, ((root, paths, dev, floor, track, budget),),
                             callback=done.put, error_callback=done.put)

        for root in roots:
            submit(root, [(root, 2)])
        left = len(roots)
        heard = time.monotonic()
        while left:
            if stop.is_set():
                return False            # leaving the block ends the workers at once
            try:
                got = done.get(timeout=0.2)
            except queue.Empty:
                if time.monotonic() - heard > 300:
                    return False        # a worker died with its folder: don't wait forever
                continue
            heard = time.monotonic()
            if isinstance(got, BaseException):
                raise got
            root, sized = got
            left -= 1
            for path, r in sized:
                leftover = tally.add(root, path, r)
                # Folders a walk handed back go out again in small batches, to any free worker.
                for i in range(0, len(leftover), SPILL_BATCH):
                    submit(root, leftover[i:i + SPILL_BATCH])
                    left += 1
                if on_where is not None:
                    on_where(path)
    return True


def _in_threads(roots: list, workers: int, stop: threading.Event, on_where, tally: _Tally,
                dev: int, floor: float, track: int) -> None:
    def job(root: str):
        if on_where is not None:
            on_where(root)
        return root, _walk(root, 2, dev, floor, track, stop)

    with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="raccoon-deep") as pool:
        for root, r in pool.map(job, roots):
            if r is not None:
                tally.add(root, root, r)


def survey(home: str, stop: threading.Event | None = None, *, workers: int = 8, floor: float = MIN_BIG,
           track: int = TRACK_DEPTH, on_where=None, processes: bool = True,
           budget: int = SPILL_AFTER) -> Survey | None:
    """Size everything under home. Read-only. Returns None if stopped.

    Statting millions of files is limited by Python's interpreter lock, not the disk,
    so the work goes to worker processes, and a worker that lands on an enormous
    folder hands most of it back for the others (see _walk). Threads remain as the
    fallback where processes can't start.
    """
    stop = stop or threading.Event()
    try:
        dev = os.lstat(home).st_dev
    except OSError:
        return None
    top = _list(home, dev, floor)
    if top is None:
        return None
    s = Survey(home=home)
    s.big_files += top[3]
    s.unreadable += top[6]

    # The top two levels are listed here so each folder below them is its own task;
    # otherwise ~/Library and ~/projects would each be one long walk.
    level1 = []
    roots: list = []
    for child in top[4]:
        if stop.is_set():
            return None
        got = _list(child, dev, floor)
        if got is None:
            s.unreadable += 1
            continue
        s.big_files += got[3]
        s.unreadable += got[6]
        subs = [sub for sub in got[4] if home_rel(sub, home) not in SKIP_WALK]
        roots += subs
        level1.append((child, got, subs))

    tally = _Tally()
    finished = False
    if processes and len(roots) > 1:
        try:
            finished = _in_processes(roots, workers, stop, on_where, tally, dev, floor, track, budget)
        except Exception:
            finished = False            # no worker processes here (a sandbox, say): use threads
        if not finished:
            tally = _Tally()
    if not finished and not stop.is_set():
        _in_threads(roots, workers, stop, on_where, tally, dev, floor, track)
    if stop.is_set():
        return None
    tally.settle(floor)
    s.nodes.update(tally.nodes)
    s.big_files += tally.bigs
    s.unreadable += tally.unreadable

    total, files, newest = top[0], top[1], top[2]
    for child, got, subs in level1:
        t, n, nw, mark = got[0], got[1], got[2], got[5]
        for sub in subs:
            r = tally.roots.get(sub)
            if r is None:
                continue
            t += r[0]
            n += r[1]
            nw = max(nw, r[2])
            mark |= r[3]
        if t >= floor:
            s.nodes[child] = [t, n, nw, mark]
        total += t
        files += n
        newest = max(newest, nw)
    s.nodes[home] = [total, files, newest, top[5]]
    return s


# ----------------------------------------------------------------- choosing

def _label(rel: str) -> str:
    # A name that is blank, or starts or ends with a space, is invisible unless quoted.
    parts = [f"“{p}”" if p != p.strip() else p for p in rel.split("/")]
    rel = "/".join(parts)
    if len(rel) <= 46 or len(parts) <= 3:
        return rel
    return parts[0] + "/…/" + "/".join(parts[-2:])


def _since(d: float | None, verb: str = "last changed") -> str:
    """'last changed 3 months ago', or nothing when the date on disk is nonsense."""
    return f", {verb} {ago(d)}" if d is not None else ""


def _file_kind(name: str) -> str:
    low = name.lower()
    for exts, kind in FILE_KINDS:
        if low.endswith(exts):
            return kind
    return "A file"


def _dotted(name: str) -> bool:
    """A folder with a file-style extension (`dev.utm`, `Book.scriv`, `site.bak`).

    Apps treat such folders as one document, so Raccoon does too: it is offered
    whole or not at all, never one file from inside it.
    """
    stem, ext = os.path.splitext(name)
    ext = ext[1:]
    return bool(stem) and 2 <= len(ext) <= 12 and ext.isalnum() and not ext.isdigit()


def _synced(name: str) -> bool:
    """A top-level folder a sync app mirrors to the cloud: deleting here deletes everywhere."""
    low = name.lower()
    return (low in ("box", "mega", "sync")
            or low.startswith(("dropbox", "onedrive", "google drive", "googledrive", "icloud drive",
                               "nextcloud", "pcloud", "megasync", "creative cloud files")))


def _icloud_folders(home: str) -> tuple:
    """Desktop and Documents, when macOS keeps them in iCloud (so a delete reaches every device)."""
    import plistlib
    try:
        with open(os.path.join(home, "Library", "Preferences", "com.apple.finder.plist"), "rb") as fh:
            prefs = plistlib.load(fh)
    except Exception:
        return ()
    return tuple(name + "/" for name, key in (("Desktop", "FXICloudDriveDesktop"),
                                              ("Documents", "FXICloudDriveDocuments")) if prefs.get(key))


def find_big(s: Survey, *, now: float, covered: dict[str, int] | None = None, spared: set | None = None,
             linked: set | None = None, running: RunningApps | None = None, floor: float = MIN_BIG,
             elsewhere_floor: float = MIN_ELSEWHERE, stale_days: float = STALE_PROJECT_DAYS,
             max_offers: int = MAX_OFFERS, max_elsewhere: int = MAX_ELSEWHERE) -> tuple[list[Item], list[Item]]:
    """(offers, elsewhere) from a finished survey.

    `covered` is what the rules already found (path -> bytes): its space is taken off
    every folder above it, so nothing is counted twice and a project isn't called big
    for holding a build folder that's already in the can. `spared` is what the rules
    recognised and chose to leave: never offered either.
    """
    home = s.home
    covered = dict(covered or {})
    hands_off = set(covered) | set(spared or ())
    linked = linked or set()
    kept = set(spared or ()) | linked     # recognised and deliberately left: never inside an offer
    icloud = _icloud_folders(home)
    running = running or RunningApps([])
    net = {p: v[0] for p, v in s.nodes.items()}

    def holds_kept(path: str) -> bool:
        prefix = path + os.sep
        return any(k == path or k.startswith(prefix) for k in kept)

    def mixed(path: str, node) -> bool:
        """Not one thing: a project, an irreplaceable library, or something the rules chose
        to leave sits somewhere inside. Such a folder is looked into, never offered whole."""
        return bool(node[3] & (HAS_PROJECT | HAS_PRECIOUS)) or holds_kept(path)

    def take_off(path: str, size: float) -> None:
        a = os.path.dirname(path)
        while a.startswith(home):
            if a in net:
                net[a] -= size
            if a == home:
                break
            a = os.path.dirname(a)

    def explained(path: str) -> bool:
        a = path
        while a.startswith(home) and a != home:
            if a in hands_off:
                return True
            a = os.path.dirname(a)
        return False

    for path, size in covered.items():
        if path.startswith(home + os.sep):
            take_off(path, size)

    kids: dict[str, list] = defaultdict(list)
    for p in s.nodes:
        if p != home:
            kids[os.path.dirname(p)].append(p)
    files_in: dict[str, list] = defaultdict(list)
    for p, b, m in s.big_files:
        files_in[os.path.dirname(p)].append((p, b, m))

    offers: list[Item] = []
    elsewhere: list[Item] = []

    def days(mtime: float) -> float | None:
        # Archives often unpack with dates from 1980 or 1970; that's not an age worth quoting.
        return max(0.0, (now - mtime) / DAY) if mtime > 978307200 else None

    def rel_of(path: str) -> str:
        return home_rel(path, home)      # always with "/", whatever the system

    def add(path: str, label: str, reason: str, size: float, *, idle, files: int = 0, locked: bool = False,
            held_by: str | None = None) -> None:
        try:
            st = os.lstat(path)
            parent = os.stat(os.path.dirname(path))
        except OSError:
            return
        if is_link(st) or st.st_dev != parent.st_dev:
            return  # links and other disks are never candidates
        rel = rel_of(path)
        if rel in PROTECTED or rel.startswith(("Library/Mobile Documents/", "Library/CloudStorage/")):
            locked = True  # clean.validate would refuse it anyway; don't offer what can't be done
        if not locked and rel.startswith(icloud):
            reason += " It is kept in iCloud, so removing it here removes it from your other devices too."
        item = Item(path, "elsewhere" if locked else "big", label, reason, size=int(size), files=files,
                    dev=st.st_dev, ino=st.st_ino, is_dir=stat.S_ISDIR(st.st_mode), idle_days=idle,
                    taken_out=True, trash=not locked, locked=locked, held_by=held_by)
        (elsewhere if locked else offers).append(item)

    def add_file(entry) -> None:
        p, b, m = entry
        if b < floor or explained(p):
            return
        d = days(m)
        if p.lower().endswith((".dmg", ".sparseimage")) and _encrypted_image(p):
            add(p, "~/" + _label(rel_of(p)), "An encrypted disk image. Those are usually a vault of your "
                "own, so Raccoon lists it and leaves it alone.", b, idle=d, files=1, locked=True)
            return
        add(p, _label(rel_of(p)), f"{_file_kind(os.path.basename(p))}{_since(d)}. "
            "Raccoon can't tell whether you still need it.", b, idle=d, files=1)

    # Things in hidden places that are plainly yours to keep or drop.
    for rel, label, why, app in KNOWN_OFFERS:
        path = os.path.join(home, *rel.split("/"))
        size = net.get(path, 0.0)
        if size < floor or explained(path):
            continue
        node = s.nodes[path]
        owner = running.owner(app)
        if owner:
            add(path, label, f"{why} Left alone because {owner} is open.", size, idle=days(node[2]),
                files=node[1], locked=True, held_by=owner)
        else:
            add(path, label, why, size, idle=days(node[2]), files=node[1])
        hands_off.add(path)
        take_off(path, size)

    def explore(path: str, depth: int) -> None:
        """Your own folders: find the natural units worth asking about."""
        size = net.get(path, 0.0)
        if size < floor or explained(path):
            return
        name = os.path.basename(path)
        if name in NEVER_OFFER:
            return
        node = s.nodes[path]
        idle = days(node[2])
        rel = rel_of(path)
        low = name.lower()
        for ext, why in PRECIOUS.items():
            if low.endswith(ext):
                add(path, "~/" + _label(rel), why, size, idle=idle, files=node[1], locked=True)
                return
        if rel in APP_LIBRARIES:
            add(path, "~/" + _label(rel), APP_LIBRARIES[rel], size, idle=idle, files=node[1], locked=True)
            return
        # A package is one thing: offered whole or not at all, never a file from inside it.
        what = next((w for ext, w in PACKAGES.items() if low.endswith(ext.lower())), None)
        if what is None and name.endswith(BUNDLES):
            what = "A package (a folder Finder shows as one file)"
        if what is not None:
            if not holds_kept(path):
                add(path, _label(rel), f"{what}{_since(idle)}.", size, idle=idle, files=node[1])
            return
        if _dotted(name) and not mixed(path, node):
            add(path, _label(rel), f"A folder apps treat as one document{_since(idle)}. "
                "Raccoon can't tell whether you still need it.", size, idle=idle, files=node[1])
            return
        # A whole project is offered only when it is a repository of its own (not a folder
        # inside a bigger one), nothing in it has changed for months, no installed tool
        # runs from it, and nothing inside was deliberately left alone by the rules.
        repo = os.path.lexists(os.path.join(path, ".git"))
        if (repo and idle is not None and idle >= stale_days and not _in_use(path, linked, home)
                and repo_root(os.path.dirname(path), home) is None
                and not node[3] & HAS_PRECIOUS and not holds_kept(path)):
            add(path, _label(rel), f"A whole project, untouched for {int(idle)} days. Nothing in it has "
                "changed since, including its git history.", size, idle=idle, files=node[1])
            return
        big_kids = [k for k in kids.get(path, ()) if net.get(k, 0.0) >= floor and not explained(k)
                    and os.path.basename(k) not in NEVER_OFFER]
        big_files = [f for f in files_in.get(path, ()) if not explained(f[0])]
        share = sum(net[k] for k in big_kids) + sum(f[1] for f in big_files)
        # Protected folders, projects, and folders with a project or a library anywhere
        # inside are never offered whole: Raccoon looks inside them instead.
        if (rel in PROTECTED or mixed(path, node)
                or (depth < TRACK_DEPTH and share >= DESCEND_SHARE * size)):
            seen = (len(offers), len(elsewhere))
            for k in big_kids:
                explore(k, depth + 1)
            for f in big_files:
                add_file(f)
            if depth <= 1:
                # Say what the rest of a top-level folder is, so the sizes add up.
                shown = (sum(i.size for i in offers[seen[0]:]) + sum(i.size for i in elsewhere[seen[1]:]))
                rest = size - shown
                if rest >= elsewhere_floor:
                    why = ("Your projects themselves: source code, git history, assets, and build "
                           "folders still in use." if node[3] & HAS_PROJECT else
                           f"What's left here is lots of smaller things. Open it in {FILE_MANAGER} to sort through them.")
                    add(path, f"~/{rel} (the rest)", why, rest, idle=idle, files=node[1], locked=True)
            return
        add(path, _label(rel), f"{plural(node[1], 'file')}{_since(idle, 'newest from')}. "
            "Raccoon can't tell whether you still need them.", size, idle=idle, files=node[1])

    def generic_note(rel: str) -> str:
        if rel == "Library":
            return "Settings and data from all your apps, in lots of small pieces."
        if rel.startswith("Library/"):
            parts = rel.split("/")
            app = friendly(parts[2] if len(parts) > 2 else parts[-1])
            return f"App data kept by {app}. The app decides what's safe to remove, not Raccoon."
        if rel in ("AppData", ".local", ".config"):
            return "Settings and data your programs keep. Each program decides what's safe to remove."
        for top in APP_DATA[1:]:
            if rel.startswith(top):
                app = friendly(rel[len(top):].split("/")[0])
                return f"App data kept by {app}. The app decides what's safe to remove, not Raccoon."
        if rel in ("Applications", "Public"):
            return "Apps and shared files in your home folder. Raccoon leaves them alone."
        return "A hidden folder a tool keeps for itself. Raccoon can't tell what's safe in here."

    def note_elsewhere(path: str, depth: int) -> None:
        """Hidden folders and ~/Library: say where the space is, offer nothing."""
        size = net.get(path, 0.0)
        if size < elsewhere_floor or explained(path):
            return
        rel = rel_of(path)
        node = s.nodes[path]
        note = NOTES.get(rel)
        big_kids = [k for k in kids.get(path, ()) if net.get(k, 0.0) >= elsewhere_floor and not explained(k)]
        share = sum(net[k] for k in big_kids)
        # Break a folder down when that says more than its name does: always in ~/Library's
        # containers, and elsewhere when several big things sit inside (they must explain
        # most of it below the top level) or one of them is something we can put a name
        # to. A single big child would only make the path longer.
        several = len(big_kids) >= 2 and (depth == 1 or share >= DESCEND_SHARE * size)
        named = depth == 1 and any(rel_of(k) in NOTES for k in big_kids)
        split = big_kids and (rel in HIDDEN_CONTAINERS or (depth < 3 and (several or named)))
        if note is None and split:
            seen = len(elsewhere)
            for k in big_kids:
                note_elsewhere(k, depth + 1)
            if depth == 1:
                rest = size - sum(i.size for i in elsewhere[seen:])
                if rest >= elsewhere_floor:
                    add(path, f"~/{_label(rel)} (the rest)", generic_note(rel), rest, idle=days(node[2]),
                        files=node[1], locked=True)
            return
        if note is None and rel in HIDDEN_CONTAINERS and depth > 1:
            return  # nothing big inside: it shows up as part of "~/Library (the rest)"
        add(path, "~/" + _label(rel), note or generic_note(rel), size, idle=days(node[2]), files=node[1],
            locked=True)

    for child in sorted(kids.get(home, ())):
        name = os.path.basename(child)
        if name.startswith(".") or name in ("Library", "Applications", "Public", "AppData"):
            note_elsewhere(child, 1)
        elif _synced(name):
            node = s.nodes[child]
            if net.get(child, 0.0) >= elsewhere_floor:
                add(child, "~/" + _label(name), "A cloud-synced folder. Deleting here deletes it everywhere, "
                    "so Raccoon leaves it alone; tidy it in the app that syncs it.", net[child],
                    idle=days(node[2]), files=node[1], locked=True)
        else:
            explore(child, 1)
    for f in files_in.get(home, ()):
        if not os.path.basename(f[0]).startswith("."):
            add_file(f)

    offers.sort(key=lambda i: -i.size)
    elsewhere.sort(key=lambda i: -i.size)
    # Say so when a list is cut, so the sizes still add up.
    shown, more = offers[:max_offers], offers[max_offers:]
    listed, unlisted = elsewhere[:max_elsewhere], elsewhere[max_elsewhere:]
    for extra, what, why in (
            (more, "more big thing", "Smaller than the ones listed, and yours to judge too. "
             "Deal with those and run Raccoon again to see these."),
            (unlisted, "more place", "Smaller hidden folders and app data, left alone like the ones above.")):
        if extra:
            listed.append(Item(home, "elsewhere", f"{plural(len(extra), what)} under "
                               f"{human(extra[0].size)} each", why, size=sum(i.size for i in extra),
                               taken_out=True, locked=True))
    return shown, listed
