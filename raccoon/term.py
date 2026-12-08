"""Terminal setup, restore, key input and background detection."""
from __future__ import annotations

import os
import re
import select
import shutil
import signal
import sys
import termios
import time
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


def detect_truecolor() -> bool:
    env = os.environ
    if env.get("COLORTERM", "").lower() in ("truecolor", "24bit"):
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
        self.buf = ""
        self.bg: tuple | None = None
        self.truecolor = detect_truecolor()
        self.redraw = True
        self._old_handlers: dict = {}

    # ---- lifecycle
    def _enter_modes(self) -> None:
        tty.setcbreak(self.fd, termios.TCSANOW)
        attrs = termios.tcgetattr(self.fd)
        attrs[3] &= ~termios.ECHO
        termios.tcsetattr(self.fd, termios.TCSANOW, attrs)
        self.write("\033[?1049h\033[?25l\033[?7l\033[2J")
        self.redraw = True

    def _leave_modes(self) -> None:
        self.write("\033[0m\033[?7h\033[?25h\033[?1049l")
        if self.saved is not None:
            termios.tcsetattr(self.fd, termios.TCSADRAIN, self.saved)

    def __enter__(self) -> "Terminal":
        self.saved = termios.tcgetattr(self.fd)
        self._enter_modes()
        self.bg = self._query_background()
        for sig in (signal.SIGTERM, signal.SIGHUP):
            self._old_handlers[sig] = signal.signal(sig, self._on_exit_signal)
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
        ignore OSC 11 don't make us wait for a timeout.
        """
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
