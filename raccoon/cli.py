"""Command line entry point."""
from __future__ import annotations

import argparse
import os
import sys
import time

from . import __version__
from .fmt import human, plural, tilde
from .clean import disk_used
from .rules import ALL, CATEGORIES, CATEGORY, DEEP, DEV, ORDER, QUICK, RunningApps, preload_app_names
from .scan import Scanner
from .system import COMPUTER, OS_NAME, TRASH, WINDOWS
from .term import enable_windows_colours

LEVELS = {"quick": QUICK, "dev": DEV, "all": ALL, "deep": DEEP}


def _paint(text: str, rgb: tuple | None, enabled: bool, bold: bool = False) -> str:
    if not enabled:
        return text
    codes = []
    if bold:
        codes.append("1")
    if rgb:
        codes.append("38;2;%d;%d;%d" % rgb)
    return f"\033[{';'.join(codes)}m{text}\033[0m" if codes else text


def list_mode(home: str, level: int) -> int:
    """Print what would go in the can. Read-only: nothing is touched."""
    color = sys.stdout.isatty() and not os.environ.get("NO_COLOR")
    if color:
        enable_windows_colours()
    dim = (130, 136, 146)
    started = time.monotonic()
    scanner = Scanner(home, level, running=RunningApps()).start()
    items, held = scanner.collect()
    took = time.monotonic() - started
    items.sort(key=lambda i: (ORDER[i.category], -i.size))
    total = sum(i.size for i in items)
    name = {QUICK: "the obvious stuff", DEV: "developer clutter too", ALL: "everything",
            DEEP: "everything, and the big stuff"}[level]
    print(_paint(f"Raccoon would put {human(total)} in the can", None, color, True)
          + _paint(f"  ({name}, {plural(len(items), 'thing')}, looked for {took:.1f}s)", dim, color))
    for cat in CATEGORIES:
        group = [i for i in items if i.category == cat.key]
        if not group:
            continue
        print()
        print(_paint(f"{cat.title:<40}{human(sum(i.size for i in group)):>10}", cat.color, color, True))
        for i in group:
            print(f"  {human(i.size):>9}  {i.label[:38]:<38}  " + _paint(tilde(i.path, home), dim, color))
    if scanner.offers:
        cat = CATEGORY["big"]
        print()
        print(_paint(f"{cat.title:<40}{human(sum(i.size for i in scanner.offers)):>10}", cat.color, color, True))
        print(_paint("  Not in the can. Pick any of these on the 'Look inside' screen; picked ones go to "
                     f"the {TRASH}.", dim, color))
        for i in scanner.offers:
            age = (f"untouched {plural(int(i.idle_days), 'day')}"
                   if i.idle_days is not None and i.idle_days >= 1 else "")
            print(f"  {human(i.size):>9}  {i.label[:46]:<46}  " + _paint(age, dim, color))
    if scanner.elsewhere:
        cat = CATEGORY["elsewhere"]
        print()
        print(_paint(f"{cat.title:<40}{human(sum(i.size for i in scanner.elsewhere)):>10}", cat.color, color, True))
        for i in scanner.elsewhere:
            print(f"  {human(i.size):>9}  {i.label[:46]:<46}  " + _paint(i.reason, dim, color))
    if scanner.survey is not None:
        s = scanner.survey
        used = disk_used(home)
        print()
        line = f"Your home folder holds {human(s.total)}"
        if used > s.total:
            line += (f" of the {human(used)} in use on this disk. The other {human(used - s.total)} is "
                     f"{OS_NAME}, apps and tools outside your home folder, which Raccoon doesn't touch.")
        else:
            line += "."
        print(_paint(line, None, color, True))
        if s.unreadable:
            print(_paint(f"{plural(s.unreadable, 'folder or file', 'folders or files')} couldn't be read "
                         f"(kept private by {OS_NAME}, or a path too long), so their sizes aren't counted.",
                         dim, color))
    if held:
        print()
        print(_paint("Left alone because the app is open:", None, color, True))
        for i in sorted(held, key=lambda i: -i.size):
            print(f"  {human(i.size):>9}  {i.label[:38]:<38}  " + _paint(f"{i.held_by} is open", dim, color))
    if scanner.active_skipped:
        print()
        print(_paint(f"Also left alone: {plural(scanner.active_skipped, 'build folder')} in projects "
                     "you've worked on recently or that installed tools run from.", dim, color))
    for err in scanner.errors:
        print(_paint(f"Couldn't check everything: {err}", (230, 170, 90), color))
    return 0


def _raise_open_file_limit() -> None:
    """macOS defaults to 256 open files; parallel deletes of deep trees want more."""
    try:
        import resource
        soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
        want = 4096 if hard == resource.RLIM_INFINITY else min(4096, hard)
        if soft < want:
            resource.setrlimit(resource.RLIMIT_NOFILE, (want, hard))
    except (ImportError, ValueError, OSError):
        pass


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="raccoon",
        description=f"A trash panda that cleans up your {COMPUTER}. Asks one question, gathers caches "
                    "and build clutter into its can, and deletes nothing until you say so.",
    )
    parser.add_argument("--list", action="store_true",
                        help="print what Raccoon would gather, then exit without deleting anything")
    parser.add_argument("--level", choices=list(LEVELS), default=None,
                        help="skip the question: quick (caches and logs), dev (plus build clutter "
                             "and dev caches), all (plus installers and models), deep (plus a look "
                             "through your whole home folder for big things only you can judge)")
    parser.add_argument("--home", default=None, help=argparse.SUPPRESS)
    # Films safely: real scan, simulated emptying. Also RACCOON_DEMO=1, so it never shows on screen.
    parser.add_argument("--demo", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--version", action="version", version=f"raccoon {__version__}")
    args = parser.parse_args(argv)
    if WINDOWS:
        # Piped output on Windows uses an old code page that lacks some of the symbols.
        for stream in (sys.stdout, sys.stderr):
            try:
                stream.reconfigure(errors="replace")
            except (AttributeError, ValueError):
                pass

    home = os.path.realpath(os.path.expanduser(args.home or "~"))
    _raise_open_file_limit()
    if not os.path.isdir(home):
        parser.error(f"{home} is not a folder")
    preload_app_names()

    if args.list:
        sys.exit(list_mode(home, LEVELS[args.level or "dev"]))

    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        parser.error("run raccoon in an interactive terminal (or use --list)")
    from . import demo
    from .tui import run
    sys.exit(run(home, LEVELS[args.level] if args.level else None, demo=demo.enabled(args.demo)))
