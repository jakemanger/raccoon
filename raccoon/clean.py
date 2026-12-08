"""Emptying the can: careful, fd-based deletion with live progress."""
from __future__ import annotations

import errno
import os
import shutil
import stat
import threading
from concurrent.futures import ThreadPoolExecutor

from .rules import Item

_DIR_FLAGS = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
_NOFOLLOW_CHMOD = os.chmod in os.supports_follow_symlinks and os.chmod in os.supports_dir_fd
MAX_OPEN = 48  # directory handles held per item while descending; deeper levels are reopened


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


# Folders that must survive no matter what a rule says.
PROTECTED = (
    "", "Library", "Library/Caches", "Library/Logs", "Library/Application Support",
    "Library/Developer", "Library/Mobile Documents", "Library/CloudStorage", "Library/Containers",
    "Desktop", "Documents", "Downloads", "Pictures", "Movies", "Music", "Public", "Applications",
    ".cache", ".Trash", ".ssh", ".gnupg", ".config", ".local",
)


def validate(item: Item, home: str) -> os.stat_result:
    """Refuse anything that moved, was swapped for a link, left home, or is a mount point."""
    path = item.path
    home = home.rstrip("/")
    if item.locked:
        raise Refused("only listed for information")
    if not os.path.isabs(path) or os.path.normpath(path) != path:
        raise Refused("not a clean absolute path")
    if not path.startswith(home + "/"):
        raise Refused("outside your home folder")
    rel = path[len(home) + 1:]
    if rel in PROTECTED or rel.startswith(("Library/Mobile Documents/", "Library/CloudStorage/")):
        raise Refused("a protected folder")
    if os.path.realpath(path) != path:
        raise Refused("path now goes through a link")
    try:
        st = os.lstat(path)
        parent = os.stat(os.path.dirname(path))
    except FileNotFoundError:
        raise Refused("already gone")
    if stat.S_ISLNK(st.st_mode):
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
            for item in sorted((i for i in self.items if i.trash), key=lambda i: -i.path.count("/")):
                self._one(item)
        finally:
            self.free_after = free_space(self.home)
            self.finished.set()


def _same(st: os.stat_result, ident: tuple) -> bool:
    return (st.st_dev, st.st_ino) == ident


# -------------------------------------------------------------- the Trash

_RENAME_EXCL = 0x4  # macOS renameatx_np: fail instead of replacing what's already there


_AT_FDCWD = -2      # macOS: "the path is absolute, not relative to a folder handle"


def _move_no_replace(src_fd: int, name: str, dest: str) -> None:
    """Rename `name` in an open folder to the absolute path `dest`, never overwriting."""
    try:
        import ctypes
        libc = ctypes.CDLL(None, use_errno=True)
        f = libc.renameatx_np
    except (ImportError, OSError, AttributeError):
        f = None
    if f is not None:
        f.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
        f.restype = ctypes.c_int
        if f(src_fd, os.fsencode(name), _AT_FDCWD, os.fsencode(dest), _RENAME_EXCL) != 0:
            err = ctypes.get_errno()
            raise OSError(err, os.strerror(err))
        return
    # Not macOS: check first. Only reachable in tests on other systems.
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


def trash_item(item: Item, home: str) -> str:
    """Move one scanned item into ~/.Trash and return where it landed.

    Same checks as deleting: it must still be the exact thing that was scanned, and
    it is picked up through its folder's handle. Nothing is erased, and nothing
    already in the Trash is replaced.

    The Trash itself is never opened or listed: macOS only lets programs with Full
    Disk Access read it, but any program may move things in. It is checked with
    one lstat (a real folder, on the same disk) and made if it is missing.
    """
    validate(item, home)
    ident = (item.dev, item.ino)
    name = os.path.basename(item.path)
    trash = os.path.join(home.rstrip("/"), ".Trash")
    try:
        ts = os.lstat(trash)
    except FileNotFoundError:
        try:
            os.mkdir(trash, 0o700)      # a new account has no Trash until something is thrown away
            ts = os.lstat(trash)
        except OSError as e:
            raise Refused(f"there is no Trash to move it to ({e.strerror or e})")
    except OSError as e:
        raise Refused(f"can't reach the Trash ({e.strerror or e})")
    if not stat.S_ISDIR(ts.st_mode):
        raise Refused("the Trash is not a real folder")
    if ts.st_dev != item.dev:
        raise Refused("the Trash is on a different disk")
    pfd = os.open(os.path.dirname(item.path), _DIR_FLAGS)
    try:
        st = os.stat(name, dir_fd=pfd, follow_symlinks=False)
        if stat.S_ISLNK(st.st_mode) or not _same(st, ident):
            raise Refused("replaced since it was scanned")
        for candidate in _trash_names(name):
            dest = os.path.join(trash, candidate)
            try:
                _move_no_replace(pfd, name, dest)
            except OSError as e:
                if e.errno in (errno.EEXIST, errno.ENOTEMPTY):
                    continue
                if e.errno in (errno.EPERM, errno.EACCES):
                    raise Refused("macOS wouldn't let this terminal move it to the Trash")
                raise
            return dest
        raise Refused("couldn't find a free name in the Trash")
    finally:
        os.close(pfd)


def remove_item(item: Item, home: str, progress=lambda n: None) -> None:
    """Delete one scanned item. Everything happens relative to its parent's handle,
    and the item must still be the exact inode that was scanned."""
    if item.trash:
        raise Refused("can't be rebuilt, so it is never erased (it goes to the Trash)")
    validate(item, home)
    ident = (item.dev, item.ino)
    name = os.path.basename(item.path)
    pfd = os.open(os.path.dirname(item.path), _DIR_FLAGS)
    try:
        st = os.stat(name, dir_fd=pfd, follow_symlinks=False)
        if stat.S_ISLNK(st.st_mode) or not _same(st, ident):
            raise Refused("replaced since it was scanned")
        if not item.is_dir:
            os.unlink(name, dir_fd=pfd)
            progress(_share(st))
            return
        fd = os.open(name, _DIR_FLAGS, dir_fd=pfd)
        try:
            fst = os.fstat(fd)
            if not _same(fst, ident):
                raise Refused("replaced since it was scanned")
            mode = stat.S_IMODE(fst.st_mode)
            try:
                _empty(fd, fst.st_dev, progress)
            finally:
                if item.keep_root and stat.S_IMODE(os.fstat(fd).st_mode) != mode:
                    os.fchmod(fd, mode)  # the folder stays, so put its permissions back
        finally:
            os.close(fd)
        if not item.keep_root:
            st = os.stat(name, dir_fd=pfd, follow_symlinks=False)
            if not _same(st, ident):
                raise Refused("replaced while it was being emptied")
            os.rmdir(name, dir_fd=pfd)
    finally:
        os.close(pfd)


def _share(st: os.stat_result) -> float:
    blocks = st.st_blocks * 512
    return blocks / st.st_nlink if st.st_nlink > 1 else blocks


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


def _empty(root_fd: int, dev: int, progress) -> None:
    """Delete everything inside the open directory `root_fd`.

    Iterative, so deep trees can't exhaust the Python stack. At most MAX_OPEN
    directory handles stay open; deeper ancestors are closed and reopened by
    name (with identity checks) when the walk climbs back up. Links are
    removed, never followed, and other volumes are never entered.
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
                    _retry_writable(fd, lambda: os.unlink(name, dir_fd=fd))
                    progress(_share(st))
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
