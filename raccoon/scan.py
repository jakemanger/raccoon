"""Find candidates and measure how much space each really takes."""
from __future__ import annotations

import os
import queue
import stat
import threading
from concurrent.futures import ThreadPoolExecutor

from . import big, rules
from .fmt import tilde
from .rules import DAY, DEEP, Context, Item, RunningApps
from .system import is_link, share, walk_into

MIN_SIZE = 1_000_000  # ignore anything under 1 MB; it isn't worth a line in the can


def measure(path: str, dev: int | None = None, older_than: float | None = None) -> tuple[int, int]:
    """Bytes on disk and file count, without following links or leaving the volume.

    Uses allocated blocks rather than logical size, so sparse, compressed and
    iCloud-evicted files count for what they actually occupy. Hard-linked files
    count a 1/nlink share, so trees that share files (Cargo, pnpm) aren't
    double counted. With `older_than` (a time), only files last changed before it count.
    """
    try:
        st = os.lstat(path)
    except OSError:
        return 0, 0
    if dev is None:
        dev = st.st_dev
    if not stat.S_ISDIR(st.st_mode):
        if stat.S_ISREG(st.st_mode):
            return _share(st), 1
        return 0, 0
    total, files = 0, 0
    stack = [path]
    while stack:
        folder = stack.pop()
        try:
            it = os.scandir(folder)
        except OSError:
            continue
        with it:
            for e in it:
                try:
                    s = e.stat(follow_symlinks=False)
                except OSError:
                    continue
                if stat.S_ISDIR(s.st_mode) and not is_link(s):
                    if walk_into(s, dev):
                        stack.append(e.path)
                elif older_than is None or s.st_mtime < older_than:
                    total += _share(s)
                    files += 1
    return int(total), files


_share = share


def _floor(env: str, default: float) -> float:
    """How big "big" is, in MB. Only the tests change it, to run the deep look on a tiny home."""
    try:
        return max(1.0, float(os.environ[env])) * 1_000_000
    except (KeyError, ValueError):
        return default


class Scanner:
    """Discovery runs on one thread; sizing fans out across a small pool.

    Results arrive on `events` as ("item", Item), ("held", Item) for things an
    open app is using, and finally ("done", None). At the deepest level the whole
    home folder is sized up as well (see big.py), and two more kinds arrive before
    "done": ("offer", Item) for big things only you can judge, which never start
    in the can, and ("info", Item) for big things Raccoon leaves alone.
    """

    def __init__(self, home: str, level: int, *, running: RunningApps | None = None,
                 workers: int = 8, min_size: int = MIN_SIZE, now: float | None = None,
                 min_big: float | None = None, min_elsewhere: float | None = None):
        self.ctx = Context(home=home, level=level, running=running or RunningApps([]))
        if now is not None:
            self.ctx.now = now
        self.events: queue.Queue = queue.Queue()
        self.min_size = min_size
        self.min_big = _floor("RACCOON_BIG_MB", big.MIN_BIG) if min_big is None else min_big
        self.min_elsewhere = (_floor("RACCOON_ELSEWHERE_MB", big.MIN_ELSEWHERE)
                              if min_elsewhere is None else min_elsewhere)
        self.workers = workers
        self.found = 0
        self.offers: list[Item] = []         # big things, your call
        self.elsewhere: list[Item] = []      # big things, left alone
        self.survey: big.Survey | None = None
        self.verb = "looking in"             # what the screen says Raccoon is doing
        self._measured: dict[str, int] = {}
        self._sizing = ""
        self.finished = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True, name="raccoon-scan")

    def start(self) -> "Scanner":
        self.thread.start()
        return self

    def stop(self) -> None:
        self.ctx.stop.set()

    @property
    def where(self) -> str:
        if self.verb != "looking in":
            return tilde(self._sizing, self.ctx.home)
        return rules.describe_where(self.ctx)

    @property
    def active_skipped(self) -> int:
        return self.ctx.active_skipped

    @property
    def errors(self) -> list:
        return list(self.ctx.errors)

    def _measure(self, item: Item) -> None:
        try:
            self._measure_one(item)
        except Exception as e:
            self.ctx.errors.append(f"measuring {item.path}: {e!r}")

    def _measure_one(self, item: Item) -> None:
        if self.ctx.stop.is_set():
            return
        try:
            st = os.lstat(item.path)
            parent = os.stat(os.path.dirname(item.path))
        except OSError:
            return
        if is_link(st) or st.st_dev != parent.st_dev:
            return  # links and mount points are never candidates
        item.dev, item.ino = st.st_dev, st.st_ino
        item.is_dir = stat.S_ISDIR(st.st_mode)
        older = self.ctx.now - item.min_age_days * DAY if item.min_age_days else None
        item.size, item.files = measure(item.path, st.st_dev, older)
        self._measured[item.path] = item.size   # the deep look takes this off the folders above it
        if item.size >= self.min_size and not self.ctx.stop.is_set():
            self.events.put(("held" if item.held_by else "item", item))

    def _run(self) -> None:
        seen: set[str] = set()
        deep: threading.Thread | None = None
        try:
            if self.ctx.level >= DEEP:
                # Sizing the whole home folder is the slow part, so it starts right away
                # and runs alongside the rules.
                deep = threading.Thread(target=self._survey, daemon=True, name="raccoon-deep")
                deep.start()
            with ThreadPoolExecutor(max_workers=self.workers, thread_name_prefix="raccoon-size") as pool:
                for item in rules.discover(self.ctx):
                    if self.ctx.stop.is_set():
                        break
                    if item.path in seen:
                        continue
                    seen.add(item.path)
                    self.found += 1
                    pool.submit(self._measure, item)
                self.ctx.where = ""
            if deep is not None:
                self.verb = "sizing up"
                deep.join()
                self._offer_big()
        except Exception as e:
            self.ctx.errors.append(f"scan: {e!r}")
        finally:
            self.verb = "looking in"
            self.finished.set()
            self.events.put(("done", None))

    def _survey(self) -> None:
        def where(path: str) -> None:
            self._sizing = path
        try:
            # One worker per core: sizing millions of files is the slow part of a deep look.
            workers = max(self.workers, min(12, os.cpu_count() or self.workers))
            self.survey = big.survey(self.ctx.home, self.ctx.stop, workers=workers,
                                     floor=min(self.min_big, self.min_elsewhere), on_where=where)
        except Exception as e:
            self.ctx.errors.append(f"sizing up your home folder: {e!r}")

    def _offer_big(self) -> None:
        if self.survey is None or self.ctx.stop.is_set():
            return
        self.offers, self.elsewhere = big.find_big(
            self.survey, now=self.ctx.now, covered=dict(self._measured), spared=set(self.ctx.spared),
            linked=set(self.ctx.linked), running=self.ctx.running, floor=self.min_big,
            elsewhere_floor=self.min_elsewhere)
        for item in self.offers:
            self.events.put(("offer", item))
        for item in self.elsewhere:
            self.events.put(("info", item))

    def collect(self) -> tuple[list[Item], list[Item]]:
        """Block until finished: (items for the can, items left alone).

        Big things from the deep look are not part of either list; read them from
        `offers` and `elsewhere` afterwards.
        """
        if not self.thread.is_alive() and not self.finished.is_set():
            self.start()
        items, held = [], []
        while True:
            kind, item = self.events.get()
            if kind == "done":
                return items, held
            if kind == "item":
                items.append(item)
            elif kind == "held":
                held.append(item)
