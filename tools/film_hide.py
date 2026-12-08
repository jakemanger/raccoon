"""Keep private names out of a filmed take.

Filming runs the real scan on a real Mac, and a real Mac holds names nobody else
should read on screen: unreleased projects, client work, personal files. This
module is loaded only by tools/film-bin/raccoon, never by the installed program.
Given a rules file it drops those things from what the scan reports, so they
never reach the screen, the totals or the recording. What is left is exactly
what Raccoon found; nothing is renamed or invented.

The rules file is JSON, named by RACCOON_FILM_HIDE. It lists private names, so
it lives outside this repository. Every key is optional:

  project_dirs   folders whose children are projects, e.g. ["~/projects"]
  show_projects  the only children of those folders that may appear
  hide           regular expressions; anything whose ~/path or label matches is dropped
  show_big       regular expressions; a big thing from the deep look appears only
                 if one of them matches its ~/path (none listed: none appear)
  show_apps      open apps that may be named in "left alone" notes
  words          strings that must never be on screen; film.py checks every frame
"""
from __future__ import annotations

import json
import os
import queue
import re

AGENT_DIRS = (".codex/worktrees", ".claude-worktrees", ".cursor/worktrees")
# How much of a path the "looking in" line may show under each place.
LIBRARY_DEPTH = 2


class Policy:
    def __init__(self, cfg: dict, home: str):
        self.home = home
        self.project_dirs = [self._rel(home + p[1:] if p.startswith("~") else p).rstrip("/")
                             for p in cfg.get("project_dirs", [])]
        self.show_projects = set(cfg.get("show_projects", []))
        self.hide = [re.compile(p) for p in cfg.get("hide", [])]
        self.show_big = [re.compile(p) for p in cfg.get("show_big", [])]
        self.show_apps = {a.lower() for a in cfg.get("show_apps", [])}
        self.last_where = "~"

    def _rel(self, path: str) -> str:
        if path == self.home:
            return ""
        if path.startswith(self.home + "/"):
            return path[len(self.home) + 1:]
        return path

    def _project(self, rel: str):
        """(project folder, project name, rest of the path) when rel is inside a project."""
        for base in self.project_dirs:
            if rel.startswith(base + "/"):
                name, _, rest = rel[len(base) + 1:].partition("/")
                return base, name, rest
        for base in AGENT_DIRS:
            if rel.startswith(base + "/"):
                parts = rel[len(base) + 1:].split("/")
                # ~/.codex/worktrees/<id>/<project>/…; the others hold the project directly.
                at = 1 if base == ".codex/worktrees" else 0
                if len(parts) > at:
                    return base, parts[at], "/".join(parts[at + 1:])
                return base, "", ""
        return None

    def _matches(self, *texts: str) -> bool:
        return any(rx.search(t) for rx in self.hide for t in texts if t)

    def hidden_path(self, path: str, label: str = "") -> bool:
        rel = self._rel(path)
        proj = self._project(rel)
        if proj is not None and proj[1] and proj[1] not in self.show_projects:
            return True
        return self._matches("~/" + rel if not rel.startswith("/") else rel, label)

    def hidden(self, kind: str, item) -> bool:
        if item is None:
            return False
        if self.hidden_path(item.path, item.label):
            return True
        if kind == "held" or item.held_by:
            if (item.held_by or "").lower() not in self.show_apps:
                return True
        if item.category == "big":
            rel = "~/" + self._rel(item.path)
            if not any(rx.search(rel) for rx in self.show_big):
                return True
        return False

    def safe_where(self, shown: str) -> str:
        """The folder the scan says it is in, cut short enough to give nothing away."""
        if not shown:
            return shown
        out = self._where(shown)
        if out is None or self._matches(out):
            return self.last_where
        self.last_where = out
        return out

    def _where(self, shown: str):
        if shown == "~":
            return shown
        if not shown.startswith("~/"):
            return None
        rel = shown[2:]
        proj = self._project(rel)
        if proj is not None:
            base, name, rest = proj
            if not name:
                return "~/" + base
            if name not in self.show_projects or base in AGENT_DIRS:
                return "~/" + base
            keep = [p for p in rest.split("/") if p][:1]
            return "~/" + "/".join([base, name] + keep)
        parts = rel.split("/")
        if parts[0] == "Library":
            return "~/" + "/".join(parts[:LIBRARY_DEPTH])
        return "~/" + parts[0]


class _Events(queue.Queue):
    """The scanner's event queue, minus anything the rules hide."""

    def __init__(self, policy: Policy):
        super().__init__()
        self.policy = policy

    def put(self, event, *args, **kwargs):
        kind, item = event
        if kind != "done" and self.policy.hidden(kind, item):
            return
        super().put(event, *args, **kwargs)


def install(path: str) -> Policy:
    """Patch the scanner in this process. Call before raccoon.cli.main()."""
    from raccoon import big, scan

    with open(path) as fh:
        cfg = json.load(fh)
    state: dict = {}

    def policy_for(home: str) -> Policy:
        if state.get("home") != home:
            state["home"], state["policy"] = home, Policy(cfg, home)
        return state["policy"]

    init = scan.Scanner.__init__

    def __init__(self, home, *args, **kwargs):
        init(self, home, *args, **kwargs)
        self._film = policy_for(self.ctx.home)
        self.events = _Events(self._film)

    scan.Scanner.__init__ = __init__

    where = scan.Scanner.where.fget
    scan.Scanner.where = property(lambda self: self._film.safe_where(where(self)))

    find_big = big.find_big

    def filtered(s, *args, **kwargs):
        offers, elsewhere = find_big(s, *args, **kwargs)
        p = policy_for(s.home)
        return ([i for i in offers if not p.hidden("offer", i)],
                [i for i in elsewhere if not p.hidden("info", i)])

    big.find_big = filtered

    survey = big.survey

    def gentle(home, stop=None, *, workers=8, **kwargs):
        # RACCOON_FILM_WORKERS caps the deep look's worker processes, which is easier
        # on a Mac that is doing other work while the take is filmed.
        try:
            cap = int(os.environ.get("RACCOON_FILM_WORKERS", "0"))
        except ValueError:
            cap = 0
        return survey(home, stop, workers=min(workers, cap) if cap > 0 else workers, **kwargs)

    big.survey = gentle
    return policy_for(os.path.realpath(os.path.expanduser("~")))
