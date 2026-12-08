"""Terminal setup, restore, key input and background detection."""
from __future__ import annotations

import os
import re
import shutil
import signal
import sys
import time

WINDOWS = sys.platform == "win32"
if WINDOWS:
    import msvcrt
else:
    import select
    import termios
    import tty

KEYS = {
    "\x1b[A": "up", "\x1b[B": "down", "\x1b[C": "right", "\x1b[D": "left",
    "\x1bOA": "up", "\x1bOB": "down", "\x1bOC": "right", "\x1bOD": "left",
    "\x1b[5~": "pgup", "\x1b[6~": "pgdn", "\x1b[H": "home", "\x1b[F": "end",
    "\x1b[1~": "home", "\x1b[4~": "end", "\x1bOH": "home", "\x1bOF": "end",
    "\r": "enter", "\n": "enter", " ": "space", "\x7f": "backspace", "\t": "tab",
    "\x03": "ctrl-c", "\x04": "ctrl-d", "\x1b": "esc",
}

_SEQ = re.compile(r"\x1b(\[[0-9;?<>=]*[ -/]*[@-~]|O[@-~]|\][^\x07\x1b]*(\x07|\x1b\\))")


def parse_keys(buf: str) -> tuple[list[str], str]:
    """Split raw input into key names; returns (keys, unparsed remainder)."""
    keys = []
    i = 0
    while i < len(buf):
        c = buf[i]
        if c == "\x1b":
            if i + 1 >= len(buf):
                break  # maybe the start of a sequence; wait for more
            m = _SEQ.match(buf, i)
            if m:
                seq = m.group(0)
                if seq in KEYS:
                    keys.append(KEYS[seq])
                # Unknown sequences and terminal replies (OSC, DA) are dropped.
                i = m.end()
                continue
            if buf[i + 1] in "[O]":
                # An incomplete sequence: wait for the rest unless it's clearly junk.
                if len(buf) - i < 32:
                    break
                i += 2
                continue
            keys.append("esc")
            i += 1
            continue
        keys.append(KEYS.get(c, c))
        i += 1
    return keys, buf[i:]


# Windows consoles hand over arrow keys and the like as a prefix and a scan code.
_WIN_SCAN = {"H": "\x1b[A", "P": "\x1b[B", "M": "\x1b[C", "K": "\x1b[D", "I": "\x1b[5~",
             "Q": "\x1b[6~", "G": "\x1b[H", "O": "\x1b[F"}


class _WinConsole:
    """Console modes for a full-screen session on Windows: escape sequences in both
    directions, keys one at a time, no echo. Ctrl-C still interrupts."""

    IN_ECHO, IN_LINE, IN_VT = 0x0004, 0x0002, 0x0200
    OUT_VT, OUT_NO_AUTO_RETURN = 0x0004, 0x0008

    def __init__(self):
        import ctypes
        from ctypes import wintypes
        self.k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self.k32.GetStdHandle.restype = wintypes.HANDLE
        self.mode_t = wintypes.DWORD
        self.byref = ctypes.byref
        self.hin = self.k32.GetStdHandle(-10)
        self.hout = self.k32.GetStdHandle(-11)
        self.saved = (self._get(self.hin), self._get(self.hout), self.k32.GetConsoleOutputCP())

    def _get(self, handle):
        mode = self.mode_t()
        return mode.value if self.k32.GetConsoleMode(handle, self.byref(mode)) else None

    def enter(self) -> None:
        mode_in, mode_out, _ = self.saved
        if mode_in is not None:
            self.k32.SetConsoleMode(self.hin, (mode_in & ~(self.IN_ECHO | self.IN_LINE)) | self.IN_VT)
        if mode_out is not None:
            self.k32.SetConsoleMode(self.hout, mode_out | self.OUT_VT)
        self.k32.SetConsoleOutputCP(65001)

    def leave(self) -> None:
        mode_in, mode_out, cp = self.saved
        if mode_in is not None:
            self.k32.SetConsoleMode(self.hin, mode_in)
        if mode_out is not None:
            self.k32.SetConsoleMode(self.hout, mode_out)
        if cp:
            self.k32.SetConsoleOutputCP(cp)


def enable_windows_colours() -> None:
    """Let escape sequences through to the console, for output that isn't full-screen."""
    if WINDOWS:
        try:
            console = _WinConsole()
            if console.saved[1] is not None:
                console.k32.SetConsoleMode(console.hout, console.saved[1] | console.OUT_VT)
        except OSError:
            pass


def detect_truecolor() -> bool:
    env = os.environ
    if env.get("COLORTERM", "").lower() in ("truecolor", "24bit"):
        return True
    if WINDOWS:
        # Windows Terminal and the console host since Windows 10 1703 both take 24-bit colour.
        return True
    term = env.get("TERM", "")
    if any(t in term for t in ("kitty", "ghostty", "wezterm", "direct", "alacritty", "foot")):
        return True
    return env.get("TERM_PROGRAM", "") in ("iTerm.app", "WezTerm", "ghostty", "vscode", "Hyper",
                                             "Tabby", "rio", "WarpTerminal")


class Terminal:
    """Full-screen session: alternate screen, hidden cursor, no echo.

    Restores the terminal on exit, on errors, on SIGTERM/SIGHUP, and around
    Ctrl-Z suspends.
    """

    def __init__(self):
        self.fd = sys.stdin.fileno()
        self.out = sys.stdout
        self.saved = None
        self.console = _WinConsole() if WINDOWS else None
        self.buf = ""
        self.bg: tuple | None = None
        self.truecolor = detect_truecolor()
        self.redraw = True
        self._old_handlers: dict = {}

    # ---- lifecycle
    def _enter_modes(self) -> None:
        if self.console:
            self.console.enter()
        else:
            tty.setcbreak(self.fd, termios.TCSANOW)
            attrs = termios.tcgetattr(self.fd)
            attrs[3] &= ~termios.ECHO
            termios.tcsetattr(self.fd, termios.TCSANOW, attrs)
        self.write("\033[?1049h\033[?25l\033[?7l\033[2J")
        self.redraw = True

    def _leave_modes(self) -> None:
        self.write("\033[0m\033[?7h\033[?25h\033[?1049l")
        if self.console:
            self.console.leave()
        elif self.saved is not None:
            termios.tcsetattr(self.fd, termios.TCSADRAIN, self.saved)

    def __enter__(self) -> "Terminal":
        if not self.console:
            self.saved = termios.tcgetattr(self.fd)
        self._enter_modes()
        self.bg = self._query_background()
        for name in ("SIGTERM", "SIGHUP", "SIGBREAK"):
            if hasattr(signal, name):
                sig = getattr(signal, name)
                self._old_handlers[sig] = signal.signal(sig, self._on_exit_signal)
        if hasattr(signal, "SIGTSTP"):
            self._old_handlers[signal.SIGTSTP] = signal.signal(signal.SIGTSTP, self._on_suspend)
            self._old_handlers[signal.SIGCONT] = signal.signal(signal.SIGCONT, self._on_resume)
        return self

    def __exit__(self, *exc) -> None:
        for sig, handler in self._old_handlers.items():
            try:
                signal.signal(sig, handler)
            except (TypeError, ValueError):
                pass
        self._leave_modes()

    def _on_exit_signal(self, signum, frame) -> None:
        raise SystemExit(128 + signum)

    def _on_suspend(self, signum, frame) -> None:
        self._leave_modes()
        signal.signal(signal.SIGTSTP, signal.SIG_DFL)
        os.kill(os.getpid(), signal.SIGTSTP)

    def _on_resume(self, signum, frame) -> None:
        signal.signal(signal.SIGTSTP, self._on_suspend)
        self._enter_modes()

    # ---- io
    def write(self, s: str) -> None:
        try:
            self.out.write(s)
            self.out.flush()
        except (BlockingIOError, InterruptedError):
            pass

    def size(self) -> tuple[int, int]:
        sz = shutil.get_terminal_size((80, 24))
        return max(1, sz.columns), max(1, sz.lines)

    def _read_raw(self, timeout: float) -> str:
        if WINDOWS:
            return self._read_windows(timeout)
        try:
            r, _, _ = select.select([self.fd], [], [], max(0.0, timeout))
        except InterruptedError:
            return ""
        if not r:
            return ""
        try:
            return os.read(self.fd, 4096).decode("utf-8", errors="ignore")
        except (BlockingIOError, InterruptedError):
            return ""

    def _read_windows(self, timeout: float) -> str:
        """What has been typed, waiting up to timeout for the first key."""
        end = time.monotonic() + max(0.0, timeout)
        while not msvcrt.kbhit():
            if time.monotonic() >= end:
                return ""
            time.sleep(0.01)
        got = []
        while msvcrt.kbhit():
            ch = msvcrt.getwch()
            if ch in ("\x00", "\xe0"):
                # A key with no character of its own: the next one says which.
                got.append(_WIN_SCAN.get(msvcrt.getwch(), ""))
            else:
                got.append(ch)
        return "".join(got)

    def keys(self, timeout: float) -> list[str]:
        self.buf += self._read_raw(timeout)
        keys, self.buf = parse_keys(self.buf)
        if self.buf == "\x1b":
            # A lone Escape: give a sequence 30ms to finish arriving.
            more = self._read_raw(0.03)
            if more:
                self.buf += more
                k2, self.buf = parse_keys(self.buf)
                keys += k2
            else:
                keys.append("esc")
                self.buf = ""
        return keys

    def _query_background(self) -> tuple | None:
        """Ask the terminal for its background colour (OSC 11).

        A DA1 query follows, which every terminal answers, so terminals that
        ignore OSC 11 don't make us wait for a timeout. Windows consoles are taken as dark.
        """
        if WINDOWS:
            return None
        self.write("\033]11;?\033\\\033[c")
        got = ""
        deadline = time.monotonic() + 0.35
        while time.monotonic() < deadline:
            got += self._read_raw(deadline - time.monotonic())
            if re.search(r"\x1b\[\?[0-9;]*c", got):
                break
        m = re.search(r"\]11;rgba?:([0-9a-fA-F]+)/([0-9a-fA-F]+)/([0-9a-fA-F]+)", got)
        # Keep anything the user typed meanwhile.
        rest = re.sub(r"\x1b\]11;[^\x07\x1b]*(\x07|\x1b\\)?", "", got)
        rest = re.sub(r"\x1b\[\?[0-9;]*c", "", rest)
        self.buf += rest
        if not m:
            return None
        return tuple(int(int(v, 16) * 255 / (16 ** len(v) - 1)) for v in m.groups())
