"""What differs between macOS, Linux and Windows, kept in one place."""
from __future__ import annotations

import os
import stat
import subprocess
import sys

MAC = sys.platform == "darwin"
LINUX = sys.platform.startswith("linux")
WINDOWS = sys.platform == "win32"
SUPPORTED = MAC or LINUX or WINDOWS

# Words the screens use for this system's own things.
COMPUTER = "Mac" if MAC else "PC" if WINDOWS else "computer"
OS_NAME = "macOS" if MAC else "Windows" if WINDOWS else "Linux"
TRASH = "Recycle Bin" if WINDOWS else "Trash"
FILE_MANAGER = "Finder" if MAC else "File Explorer" if WINDOWS else "your file manager"
SHOW = "show in Finder" if MAC else "show in Explorer" if WINDOWS else "open its folder"

_REPARSE_POINT = 0x400      # Windows: a link, a junction, a mounted folder, or another redirect


def is_link(st: os.stat_result) -> bool:
    """A symlink anywhere, and on Windows any junction or other redirect as well."""
    return stat.S_ISLNK(st.st_mode) or bool(getattr(st, "st_file_attributes", 0) & _REPARSE_POINT)


def disk_size(st: os.stat_result) -> int:
    """Space a file takes on disk. Windows reports no blocks, so there it is the length."""
    blocks = getattr(st, "st_blocks", None)
    return blocks * 512 if blocks is not None else st.st_size


def share(st: os.stat_result) -> float:
    """A file's part of the disk: hard-linked files count a share each, so trees that share
    files (Cargo, pnpm) aren't counted twice. Windows listings give no link count (0)."""
    size = disk_size(st)
    return size / st.st_nlink if st.st_nlink > 1 else size


def walk_into(st: os.stat_result, dev: int) -> bool:
    """Whether a walk may go into this folder: a real folder on the same disk, never a link.

    Folder listings on Windows give no disk number (0), but every way of reaching another
    disk from inside a folder there is a redirect, which is_link already refuses.
    """
    if not stat.S_ISDIR(st.st_mode) or is_link(st):
        return False
    return st.st_dev == dev or (WINDOWS and st.st_dev == 0)


def rel(path: str, home: str) -> str:
    """`path` relative to home, always written with forward slashes."""
    r = os.path.relpath(path, home)
    return "" if r == "." else r.replace(os.sep, "/")


def reveal(path: str) -> None:
    """Show a file in the system's file manager, selected where the system allows it."""
    try:
        if MAC:
            subprocess.Popen(["/usr/bin/open", "-R", path], stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL)
        elif WINDOWS:
            subprocess.Popen(["explorer", "/select,", path])
        else:
            subprocess.Popen(["xdg-open", os.path.dirname(path)], stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, start_new_session=True)
    except OSError:
        pass


def process_names() -> set[str]:
    """Lower-case names of the programs running now, for Linux and Windows.

    macOS asks Launch Services instead (rules.RunningApps), which knows app bundles.
    """
    names: set[str] = set()
    if LINUX:
        try:
            pids = [p for p in os.listdir("/proc") if p.isdigit()]
        except OSError:
            return names
        for pid in pids:
            try:
                with open(f"/proc/{pid}/comm", encoding="utf-8", errors="replace") as fh:
                    names.add(fh.read().strip().lower())
                exe = os.readlink(f"/proc/{pid}/exe")
                names.add(os.path.basename(exe).lower())
            except OSError:
                continue
    elif WINDOWS:
        try:
            out = subprocess.run(["tasklist", "/fo", "csv", "/nh"], capture_output=True, text=True,
                                 timeout=10, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
        except (OSError, subprocess.SubprocessError):
            return names
        for row in out.splitlines():
            name = row.split('","')[0].strip('"').lower()
            if name:
                names.add(name[:-4] if name.endswith(".exe") else name)
    return names
