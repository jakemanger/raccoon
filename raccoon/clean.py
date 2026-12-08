"""Emptying the can: careful, fd-based deletion with live progress."""
from __future__ import annotations

import errno
import os
import shutil
import stat
import sys
import threading
from concurrent.futures import ThreadPoolExecutor

from .rules import DAY, Item
from .system import LINUX, MAC, WINDOWS, is_link, share, walk_into

_DIR_FLAGS = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
_NOFOLLOW_CHMOD = os.chmod in os.supports_follow_symlinks and os.chmod in os.supports_dir_fd
MAX_OPEN = 48  # directory handles held per item while descending; deeper levels are reopened
_READONLY = 0x1          # Windows: the read-only attribute
_IN_USE = (32, 33)       # Windows: another program has the file open, or part of it locked


class Refused(Exception):
    """The item no longer looks like what was scanned, so it was kept."""


def free_space(path: str) -> int:
    try:
        return shutil.disk_usage(path).free
    except OSError:
        return 0


def disk_used(path: str) -> int:
    """Bytes in use on the disk that holds `path` (everything, not just this folder)."""
    try:
        return shutil.disk_usage(path).used
    except OSError:
        return 0


# Folders that must survive no matter what a rule says (relative to home, written with /).
PROTECTED = (
    "", "Library", "Library/Caches", "Library/Logs", "Library/Application Support",
    "Library/Developer", "Library/Mobile Documents", "Library/CloudStorage", "Library/Containers",
    "Desktop", "Documents", "Downloads", "Pictures", "Movies", "Music", "Public", "Applications",
    ".cache", ".Trash", ".ssh", ".gnupg", ".config", ".local",
    # Linux
    ".local/share", ".local/share/Trash", ".local/state", "Videos", "Templates", "snap",
    # Windows
    "AppData", "AppData/Local", "AppData/Roaming", "AppData/LocalLow", "AppData/Local/Temp",
    "AppData/Local/Microsoft", "AppData/Roaming/Microsoft", "OneDrive", "Favorites", "Links",
    "Saved Games", "Searches", "Contacts", "3D Objects",
)
# Protected folders whose old files may go, the folder itself staying: Windows' temporary
# files. Only an item that keeps the folder and asks for a minimum age gets past.
EMPTY_OLD = ("AppData/Local/Temp",)
# Synced folders, where a delete reaches every device.
_SYNCED = ("Library/Mobile Documents/", "Library/CloudStorage/", "OneDrive/", "OneDrive - ", "Dropbox/",
           "Google Drive/", "iCloudDrive/")


def _same_path(a: str, b: str) -> bool:
    return os.path.normcase(a) == os.path.normcase(b)


def validate(item: Item, home: str) -> os.stat_result:
    """Refuse anything that moved, was swapped for a link, left home, or is a mount point."""
    path = item.path
    home = home.rstrip("/\\")
    if item.locked:
        raise Refused("only listed for information")
    if not os.path.isabs(path) or os.path.normpath(path) != path:
        raise Refused("not a clean absolute path")
    if not os.path.normcase(path).startswith(os.path.normcase(home + os.sep)):
        raise Refused("outside your home folder")
    rel = path[len(home) + 1:].replace(os.sep, "/")
    folded = rel.casefold() if WINDOWS else rel
    emptied_only = (item.keep_root and item.min_age_days
                    and folded in ((p.casefold() for p in EMPTY_OLD) if WINDOWS else EMPTY_OLD))
    if (folded in ((p.casefold() for p in PROTECTED) if WINDOWS else PROTECTED) and not emptied_only) \
            or folded.startswith(tuple(s.casefold() for s in _SYNCED) if WINDOWS else _SYNCED):
        raise Refused("a protected folder")
    if not _same_path(os.path.realpath(path), path):
        raise Refused("path now goes through a link")
    try:
        st = os.lstat(path)
        parent = os.stat(os.path.dirname(path))
    except FileNotFoundError:
        raise Refused("already gone")
    if is_link(st):
        raise Refused("replaced by a link")
    if (st.st_dev, st.st_ino) != (item.dev, item.ino):
        raise Refused("replaced since it was scanned")
    if stat.S_ISDIR(st.st_mode) != item.is_dir:
        raise Refused("changed type since it was scanned")
    if st.st_dev != parent.st_dev:
        raise Refused("a separate disk is mounted there")
    return st


class Remover:
    """Removes items on a few worker threads, reporting bytes as they go.

    Items marked `trash` can't be rebuilt, so they are moved to the Trash instead
    of erased. `removed_bytes` counts both; `trashed_bytes` is the part that is
    still on disk until the Trash is emptied.
    """

    def __init__(self, items: list[Item], home: str, workers: int = 4):
        self.items = list(items)
        self.home = home
        self.workers = workers
        self.lock = threading.Lock()
        self.removed_bytes = 0.0
        self.trashed_bytes = 0.0
        self.trashed_items: list[Item] = []
        self.landed: list[tuple[Item, str]] = []    # (item, where it is in the Trash now)
        self.done_items: list[Item] = []
        self.failed: list[tuple[Item, str]] = []
        self.current: list[Item] = []
        self.stop = threading.Event()
        self.finished = threading.Event()
        self.free_before = free_space(home)
        self.free_after = self.free_before
        self.thread = threading.Thread(target=self._run, daemon=True, name="raccoon-empty")

    def start(self) -> "Remover":
        self.thread.start()
        return self

    @property
    def total(self) -> int:
        return sum(i.size for i in self.items)

    def _progress(self, nbytes: float) -> None:
        with self.lock:
            self.removed_bytes += nbytes

    def _one(self, item: Item) -> None:
        if self.stop.is_set():
            return
        with self.lock:
            self.current.append(item)
        try:
            if item.trash:
                where = trash_item(item, self.home)
                with self.lock:
                    self.removed_bytes += item.size
                    self.trashed_bytes += item.size
                    self.trashed_items.append(item)
                    self.landed.append((item, where))
                    self.done_items.append(item)
            else:
                remove_item(item, self.home, self._progress)
                with self.lock:
                    self.done_items.append(item)
        except Refused as e:
            with self.lock:
                self.failed.append((item, str(e)))
        except OSError as e:
            with self.lock:
                self.failed.append((item, e.strerror or str(e)))
        except Exception as e:  # never let one item vanish from the report
            with self.lock:
                self.failed.append((item, f"unexpected error: {e!r}"))
        finally:
            with self.lock:
                self.current.remove(item)

    def _run(self) -> None:
        try:
            # Big things first so the progress feels steady rather than back-loaded.
            ordered = sorted((i for i in self.items if not i.trash), key=lambda i: -i.size)
            with ThreadPoolExecutor(max_workers=self.workers, thread_name_prefix="raccoon-rm") as pool:
                list(pool.map(self._one, ordered))
            # Moves to the Trash come last and one at a time: anything rebuildable inside
            # them is already gone, and the deepest go first so a folder never carries off
            # something that was picked separately.
            for item in sorted((i for i in self.items if i.trash), key=lambda i: -i.path.count(os.sep)):
                self._one(item)
        finally:
            self.free_after = free_space(self.home)
            self.finished.set()


def _same(st: os.stat_result, ident: tuple) -> bool:
    return (st.st_dev, st.st_ino) == ident


# -------------------------------------------------------------- the Trash

_RENAME_EXCL = 0x4      # macOS renameatx_np: fail instead of replacing what's already there
_AT_FDCWD = -2          # macOS: "the path is absolute, not relative to a folder handle"
_RENAME_NOREPLACE = 1   # Linux renameat2: the same promise
_LINUX_AT_FDCWD = -100


def _move_no_replace(src_fd: int, name: str, dest: str) -> None:
    """Rename `name` in an open folder to the absolute path `dest`, never overwriting."""
    f = None
    try:
        import ctypes
        libc = ctypes.CDLL(None, use_errno=True)
        f = getattr(libc, "renameatx_np" if MAC else "renameat2", None)
    except (ImportError, OSError):
        pass
    if f is not None:
        f.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
        f.restype = ctypes.c_int
        flags, cwd = (_RENAME_EXCL, _AT_FDCWD) if MAC else (_RENAME_NOREPLACE, _LINUX_AT_FDCWD)
        if f(src_fd, os.fsencode(name), cwd, os.fsencode(dest), flags) == 0:
            return
        err = ctypes.get_errno()
        if not (LINUX and err in (errno.EINVAL, errno.ENOSYS)):
            raise OSError(err, os.strerror(err))
        # A Linux filesystem that can't promise not to replace: fall back to checking first.
    if os.path.lexists(dest):
        raise FileExistsError(errno.EEXIST, os.strerror(errno.EEXIST))
    os.rename(name, dest, src_dir_fd=src_fd)


def _trash_names(name: str):
    """The name itself, then the way Finder dodges a clash: a time, then a counter."""
    import time
    yield name
    stem, ext = os.path.splitext(name)
    if not stem:
        stem, ext = name, ""
    stamp = time.strftime("%H.%M.%S")
    yield f"{stem} {stamp}{ext}"
    for n in range(2, 200):
        yield f"{stem} {stamp} {n}{ext}"


def trash_folder(home: str) -> str:
    """Where things sent to the Trash end up (Windows' Recycle Bin has no plain folder)."""
    return _trash_paths(home)[0]


def _trash_paths(home: str) -> tuple[str, str | None]:
    """(where things go, where Linux keeps the note of where each came from)."""
    if not LINUX:
        return os.path.join(home.rstrip("/"), ".Trash"), None
    data = os.environ.get("XDG_DATA_HOME") or ""
    if not os.path.isabs(data) or not data.startswith(home.rstrip("/") + "/"):
        data = os.path.join(home, ".local", "share")
    trash = os.path.join(data, "Trash")
    return os.path.join(trash, "files"), os.path.join(trash, "info")


def _reserve_note(info: str, name: str, original: str) -> str | None:
    """Linux: write the Trash's note for `name` first, so two programs can't pick the same
    name (the freedesktop rule). None if the name is taken."""
    import time
    from urllib.parse import quote
    note = os.path.join(info, name + ".trashinfo")
    try:
        fd = os.open(note, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
    except FileExistsError:
        return None
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(f"[Trash Info]\nPath={quote(original)}\nDeletionDate={time.strftime('%Y-%m-%dT%H:%M:%S')}\n")
    return note


def trash_item(item: Item, home: str) -> str:
    """Move one scanned item to the Trash (the Recycle Bin on Windows) and return where it
    landed.

    Same checks as deleting: it must still be the exact thing that was scanned, and
    it is picked up through its folder's handle. Nothing is erased, and nothing
    already in the Trash is replaced.

    On macOS the Trash itself is never opened or listed: macOS only lets programs with
    Full Disk Access read it, but any program may move things in. It is checked with
    one lstat (a real folder, on the same disk) and made if it is missing. On Linux the
    Trash is the freedesktop one that file managers show, with a note of where each
    thing came from so Restore works.
    """
    validate(item, home)
    if WINDOWS:
        return _recycle(item)
    ident = (item.dev, item.ino)
    name = os.path.basename(item.path)
    trash, info = _trash_paths(home)
    try:
        ts = os.lstat(trash)
    except FileNotFoundError:
        try:
            # A new account has no Trash until something is thrown away.
            if info:
                os.makedirs(trash, 0o700, exist_ok=True)
            else:
                os.mkdir(trash, 0o700)
            ts = os.lstat(trash)
        except OSError as e:
            raise Refused(f"there is no Trash to move it to ({e.strerror or e})")
    except OSError as e:
        raise Refused(f"can't reach the Trash ({e.strerror or e})")
    if not stat.S_ISDIR(ts.st_mode):
        raise Refused("the Trash is not a real folder")
    if ts.st_dev != item.dev:
        raise Refused("the Trash is on a different disk")
    if info:
        try:
            os.makedirs(info, 0o700, exist_ok=True)
            ist = os.lstat(info)
        except OSError as e:
            raise Refused(f"can't reach the Trash ({e.strerror or e})")
        if not stat.S_ISDIR(ist.st_mode):
            raise Refused("the Trash is not a real folder")
    pfd = os.open(os.path.dirname(item.path), _DIR_FLAGS)
    try:
        st = os.stat(name, dir_fd=pfd, follow_symlinks=False)
        if stat.S_ISLNK(st.st_mode) or not _same(st, ident):
            raise Refused("replaced since it was scanned")
        for candidate in _trash_names(name):
            dest = os.path.join(trash, candidate)
            note = None
            if info:
                note = _reserve_note(info, candidate, item.path)
                if note is None:
                    continue
            try:
                _move_no_replace(pfd, name, dest)
            except OSError as e:
                if note:
                    os.unlink(note)
                if e.errno in (errno.EEXIST, errno.ENOTEMPTY):
                    continue
                if e.errno in (errno.EPERM, errno.EACCES):
                    raise Refused("the system wouldn't let this terminal move it to the Trash")
                raise
            return dest
        raise Refused("couldn't find a free name in the Trash")
    finally:
        os.close(pfd)


def _recycle(item: Item) -> str:
    """Windows: hand the item to the shell's Recycle Bin, which notes where it came from.

    Something too big for the Recycle Bin would otherwise be erased without a word, so
    Windows is asked to warn first; saying no leaves it where it was.
    """
    import ctypes
    from ctypes import wintypes

    st = os.lstat(item.path)
    if is_link(st) or (st.st_dev, st.st_ino) != (item.dev, item.ino):
        raise Refused("replaced since it was scanned")

    class SHFILEOPSTRUCTW(ctypes.Structure):
        _fields_ = [("hwnd", wintypes.HWND), ("wFunc", wintypes.UINT), ("pFrom", wintypes.LPCWSTR),
                    ("pTo", wintypes.LPCWSTR), ("fFlags", ctypes.c_ushort),
                    ("fAnyOperationsAborted", wintypes.BOOL), ("hNameMappings", ctypes.c_void_p),
                    ("lpszProgressTitle", wintypes.LPCWSTR)]

    fo_delete = 3
    # Undo-able, no questions, no progress window, no error boxes, but warn before erasing.
    flags = 0x40 | 0x10 | 0x4 | 0x400 | 0x4000
    op = SHFILEOPSTRUCTW(None, fo_delete, item.path + "\0", None, flags, False, None, None)
    rc = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
    if op.fAnyOperationsAborted:
        raise Refused("left where it was: too big for the Recycle Bin")
    if rc != 0:
        raise Refused(f"Windows wouldn't move it to the Recycle Bin (error {rc:#x})")
    if os.path.lexists(item.path):
        raise Refused("Windows kept it where it was")
    return "the Recycle Bin"


def remove_item(item: Item, home: str, progress=lambda n: None) -> None:
    """Delete one scanned item. Everything happens relative to its parent's handle,
    and the item must still be the exact inode that was scanned."""
    if item.trash:
        raise Refused("can't be rebuilt, so it is never erased (it goes to the Trash)")
    validate(item, home)
    older = _cutoff(item)
    if WINDOWS:
        _remove_windows(item, progress, older)
        return
    ident = (item.dev, item.ino)
    name = os.path.basename(item.path)
    pfd = os.open(os.path.dirname(item.path), _DIR_FLAGS)
    try:
        st = os.stat(name, dir_fd=pfd, follow_symlinks=False)
        if stat.S_ISLNK(st.st_mode) or not _same(st, ident):
            raise Refused("replaced since it was scanned")
        if not item.is_dir:
            if older is None or st.st_mtime < older:
                os.unlink(name, dir_fd=pfd)
                progress(share(st))
            return
        fd = os.open(name, _DIR_FLAGS, dir_fd=pfd)
        try:
            fst = os.fstat(fd)
            if not _same(fst, ident):
                raise Refused("replaced since it was scanned")
            mode = stat.S_IMODE(fst.st_mode)
            try:
                _empty(fd, fst.st_dev, progress, older)
            finally:
                if item.keep_root and stat.S_IMODE(os.fstat(fd).st_mode) != mode:
                    os.fchmod(fd, mode)  # the folder stays, so put its permissions back
        finally:
            os.close(fd)
        if not item.keep_root:
            st = os.stat(name, dir_fd=pfd, follow_symlinks=False)
            if not _same(st, ident):
                raise Refused("replaced while it was being emptied")
            try:
                os.rmdir(name, dir_fd=pfd)
            except OSError as e:
                if older is None or e.errno not in (errno.ENOTEMPTY, errno.EEXIST):
                    raise
    finally:
        os.close(pfd)


def _cutoff(item: Item) -> float | None:
    """For items that only take old files: the time a file must be older than."""
    import time
    return time.time() - item.min_age_days * DAY if item.min_age_days else None


# ------------------------------------------------------------ Windows

def _long(path: str) -> str:
    """The extended form of a Windows path, which isn't cut off at 260 characters
    (deep node_modules trees go well past that)."""
    return path if path.startswith("\\\\?\\") else "\\\\?\\" + os.path.normpath(path)


def _leave_be(e: OSError) -> bool:
    """Open in another program, another account's, or a folder something is still in: it stays."""
    return getattr(e, "winerror", None) in (*_IN_USE, 5, 145) or e.errno in (errno.ENOTEMPTY, errno.EEXIST)


def _remove_windows(item: Item, progress, older: float | None) -> None:
    """Delete by path: Python has no folder handles on Windows. Each folder is checked again
    right before it is listed (a real folder on the same disk, not a junction), links and
    junctions are removed as links and never followed, and files another program has open
    are left where they are."""
    ident = (item.dev, item.ino)
    root = _long(item.path)
    st = os.lstat(root)
    if is_link(st) or (st.st_dev, st.st_ino) != ident:
        raise Refused("replaced since it was scanned")
    if not item.is_dir:
        if older is None or st.st_mtime < older:
            _unlink_windows(root, st)
            progress(share(st))
        return
    dev = st.st_dev
    todo = [(root, False)]
    while todo:
        folder, listed = todo.pop()
        if listed:
            if folder == root and item.keep_root:
                continue
            if folder == root:
                now = os.lstat(root)
                if is_link(now) or (now.st_dev, now.st_ino) != ident:
                    raise Refused("replaced while it was being emptied")
            try:
                _rmdir_windows(folder)
            except OSError as e:
                if not _leave_be(e):
                    raise
            continue
        fst = os.lstat(folder)
        if is_link(fst) or not stat.S_ISDIR(fst.st_mode) or fst.st_dev != dev:
            if folder == root:
                raise Refused("replaced since it was scanned")
            continue    # changed while we worked: leave it
        todo.append((folder, True))
        try:
            with os.scandir(folder) as it:
                entries = list(it)
        except OSError as e:
            if folder == root or not _leave_be(e):
                raise
            continue        # a folder this account may not open: left as it is
        for e in entries:
            child = os.path.join(folder, e.name)
            try:
                s = e.stat(follow_symlinks=False)
                if is_link(s):
                    # Remove the link itself, never what it points to.
                    if s.st_file_attributes & stat.FILE_ATTRIBUTE_DIRECTORY:
                        os.rmdir(child)
                    else:
                        os.unlink(child)
                    continue
                if stat.S_ISDIR(s.st_mode):
                    todo.append((child, False))
                    continue
                if older is not None and s.st_mtime >= older:
                    continue
                _unlink_windows(child, s)
                progress(share(s))
            except OSError as err:
                if not _leave_be(err):
                    raise


def _unlink_windows(path: str, st: os.stat_result) -> None:
    if getattr(st, "st_file_attributes", 0) & _READONLY:
        os.chmod(path, stat.S_IWRITE)      # read-only files can't be deleted until cleared
    os.unlink(path)


def _rmdir_windows(path: str) -> None:
    try:
        os.rmdir(path)
    except PermissionError:
        os.chmod(path, stat.S_IWRITE)
        os.rmdir(path)


def _retry_writable(dfd: int, op) -> None:
    """Read-only folders (Go's module cache, some installers) need u+w first."""
    try:
        op()
    except PermissionError:
        mode = os.fstat(dfd).st_mode
        os.fchmod(dfd, stat.S_IMODE(mode) | stat.S_IWUSR | stat.S_IXUSR)
        op()


def _list(fd: int) -> list:
    def read():
        with os.scandir(fd) as it:
            return [(e.name, e.stat(follow_symlinks=False)) for e in it]
    try:
        return read()
    except PermissionError:
        os.fchmod(fd, stat.S_IMODE(os.fstat(fd).st_mode) | stat.S_IRWXU)
        return read()


class _Frame:
    __slots__ = ("name", "ident", "fd", "entries")

    def __init__(self, name, ident, fd, entries):
        self.name, self.ident, self.fd, self.entries = name, ident, fd, entries


def _empty(root_fd: int, dev: int, progress, older: float | None = None) -> None:
    """Delete everything inside the open directory `root_fd`.

    Iterative, so deep trees can't exhaust the Python stack. At most MAX_OPEN
    directory handles stay open; deeper ancestors are closed and reopened by
    name (with identity checks) when the walk climbs back up. Links are
    removed, never followed, and other volumes are never entered. With `older`,
    files changed since then stay, and so do the folders that hold them.
    """
    stack = [_Frame(None, None, root_fd, _list(root_fd))]
    opened = 0

    def fd_of(i: int) -> int:
        if stack[i].fd is not None:
            return stack[i].fd
        j = i - 1
        while stack[j].fd is None:
            j -= 1
        cur, k = stack[j].fd, j
        while k < i:
            # Hop several levels per open; each hop's end must be the exact folder we
            # walked through before, so a swapped-in link can't redirect us.
            names, length, m = [], 0, k + 1
            while m <= i and (not names or length + len(stack[m].name) + 1 < 900):
                names.append(stack[m].name)
                length += len(stack[m].name) + 1
                m += 1
            nfd = os.open("/".join(names), _DIR_FLAGS, dir_fd=cur)
            if k > j:
                os.close(cur)
            k = m - 1
            if not _same(os.fstat(nfd), stack[k].ident):
                os.close(nfd)
                raise Refused("a folder changed while it was being emptied")
            cur = nfd
        stack[i].fd = cur
        nonlocal opened
        opened += 1
        return cur

    try:
        while len(stack) > 0:
            top = stack[-1]
            if top.entries:
                name, st = top.entries.pop()
                fd = fd_of(len(stack) - 1)
                if stat.S_ISDIR(st.st_mode):
                    if st.st_dev != dev:
                        continue  # a mount point: never cross into another volume
                    try:
                        child = os.open(name, _DIR_FLAGS, dir_fd=fd)
                    except PermissionError:
                        if not _NOFOLLOW_CHMOD:
                            raise
                        os.chmod(name, stat.S_IMODE(st.st_mode) | stat.S_IRWXU, dir_fd=fd,
                                 follow_symlinks=False)
                        child = os.open(name, _DIR_FLAGS, dir_fd=fd)
                    if not _same(os.fstat(child), (st.st_dev, st.st_ino)):
                        os.close(child)
                        continue  # swapped while we were working; leave it
                    stack.append(_Frame(name, (st.st_dev, st.st_ino), child, _list(child)))
                    opened += 1
                    if opened > MAX_OPEN:
                        for fr in stack[1:-1]:
                            if fr.fd is not None:
                                os.close(fr.fd)
                                fr.fd = None
                                opened -= 1
                                if opened <= MAX_OPEN // 2:
                                    break
                else:
                    if older is not None and st.st_mtime >= older:
                        continue
                    _retry_writable(fd, lambda: os.unlink(name, dir_fd=fd))
                    progress(share(st))
                continue
            if len(stack) == 1:
                break  # the root itself is the caller's business
            stack.pop()
            if top.fd is not None:
                os.close(top.fd)
                top.fd = None
                opened -= 1
            pfd = fd_of(len(stack) - 1)
            try:
                _retry_writable(pfd, lambda: os.rmdir(top.name, dir_fd=pfd))
            except OSError as e:
                if e.errno not in (errno.ENOTEMPTY, errno.EEXIST):
                    raise
    finally:
        for fr in stack[1:]:
            if fr.fd is not None:
                os.close(fr.fd)
