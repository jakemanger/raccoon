"""Demo mode: everything is real except the deletion.

The scan is the real, read-only scan. Emptying the can is simulated with
realistic pacing, and free space is reported as if the bytes were gone, so a
take can be filmed again and again. Nothing on disk is modified.
"""
from __future__ import annotations

import os
import threading
import time

from .clean import free_space
from .clean import trash_folder
from .rules import Item


def enabled(flag: bool) -> bool:
    return flag or os.environ.get("RACCOON_DEMO", "").lower() in ("1", "true", "yes", "on")


class DemoRemover:
    """Same interface as clean.Remover, but only pretends."""

    LANES = 4

    def __init__(self, items: list[Item], home: str, seconds: float | None = None):
        self.items = list(items)
        self.home = home
        self.lock = threading.Lock()
        self.removed_bytes = 0.0
        self.trashed_bytes = 0.0
        self.trashed_items: list[Item] = []
        self.landed: list[tuple[Item, str]] = []    # (item, where it would be in the Trash)
        self.done_items: list[Item] = []
        self.failed: list[tuple[Item, str]] = []
        self.current: list[Item] = []
        self.stop = threading.Event()
        self.finished = threading.Event()
        self.free_before = free_space(home)
        self.free_after = self.free_before
        total = self.total
        # Long enough to enjoy, short enough to keep a video moving.
        self.seconds = seconds if seconds is not None else min(9.0, max(4.0, 3.0 + total / 4e9))
        self.thread = threading.Thread(target=self._run, daemon=True, name="raccoon-demo-empty")

    def start(self) -> "DemoRemover":
        self.thread.start()
        return self

    @property
    def total(self) -> int:
        return sum(i.size for i in self.items)

    def _plan(self) -> list[list[tuple[Item, float]]]:
        """Spread items over lanes; bigger things take longer, small ones still register."""
        weights = {id(i): max(1.0, i.size) ** 0.55 for i in self.items}
        lanes: list[list[tuple[Item, float]]] = [[] for _ in range(self.LANES)]
        loads = [0.0] * self.LANES
        for item in sorted(self.items, key=lambda i: -i.size):
            k = loads.index(min(loads))
            lanes[k].append((item, weights[id(item)]))
            loads[k] += weights[id(item)]
        scale = self.seconds / max(max(loads), 1e-9)
        return [[(item, w * scale) for item, w in lane] for lane in lanes]

    def _run(self) -> None:
        try:
            plan = self._plan()
            pos = [0] * len(plan)          # index of the current item in each lane
            spent = [0.0] * len(plan)      # seconds spent on that item so far
            last = time.monotonic()
            while not self.stop.is_set():
                time.sleep(0.03)
                now = time.monotonic()
                dt, last = now - last, now
                current, partial, to_trash = [], 0.0, 0.0
                for k, lane in enumerate(plan):
                    if pos[k] >= len(lane):
                        continue
                    item, dur = lane[pos[k]]
                    spent[k] += dt
                    if spent[k] >= dur:
                        with self.lock:
                            self.done_items.append(item)
                        pos[k] += 1
                        spent[k] = 0.0
                        if pos[k] < len(lane):
                            current.append(lane[pos[k]][0])
                    else:
                        current.append(item)
                        partial += item.size * (spent[k] / dur)
                        if item.trash:
                            to_trash += item.size * (spent[k] / dur)
                with self.lock:
                    self.current = current
                    self.removed_bytes = sum(i.size for i in self.done_items) + partial
                    # Kept in step, so the free-space reading never counts the Trash as freed.
                    self.trashed_bytes = sum(i.size for i in self.done_items if i.trash) + to_trash
                if all(pos[k] >= len(lane) for k, lane in enumerate(plan)):
                    break
        finally:
            with self.lock:
                self.current = []
                self.removed_bytes = float(sum(i.size for i in self.done_items))
                self.trashed_items = [i for i in self.done_items if i.trash]
                self.trashed_bytes = float(sum(i.size for i in self.trashed_items))
                # The real remover says where each one landed, so the take shows that too.
                trash = trash_folder(self.home)
                self.landed = [(i, os.path.join(trash, os.path.basename(i.path)))
                               for i in self.trashed_items]
            # Things sent to the Trash still take up space until it is emptied.
            self.free_after = self.free_before + self.removed_bytes - self.trashed_bytes
            self.finished.set()
