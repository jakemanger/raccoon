"""Run the real `raccoon` in a pseudo-terminal and press keys like a person."""
from __future__ import annotations

import fcntl
import os
import pty
import re
import select
import struct
import sys
import termios
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
KEYS = {"up": "\x1b[A", "down": "\x1b[B", "enter": "\r", "space": " ", "esc": "\x1b", "q": "q"}


class Screen:
    """Just enough of a terminal to replay Raccoon's output into a grid."""

    def __init__(self, cols: int, rows: int):
        self.cols, self.rows = cols, rows
        self.grid = [[" "] * cols for _ in range(rows)]
        self.x = self.y = 0
        self.pending = ""

    CSI = re.compile(r"\x1b\[([0-9;?]*)([@-~])")
    OSC = re.compile(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")

    def feed(self, text: str) -> None:
        text = self.pending + text
        self.pending = ""
        i, n = 0, len(text)
        while i < n:
            ch = text[i]
            if ch == "\x1b":
                if i + 1 >= n:
                    self.pending = text[i:]
                    return
                nxt = text[i + 1]
                pat = self.CSI if nxt == "[" else self.OSC if nxt == "]" else None
                if pat is None:
                    i += 2
                    continue
                m = pat.match(text, i)
                if not m:
                    self.pending = text[i:]  # incomplete: wait for the rest
                    return
                if nxt == "[" and m.group(2) == "H":
                    parts = (m.group(1) or "1;1").split(";")
                    self.y = int(parts[0] or 1) - 1
                    self.x = int(parts[1] or 1) - 1 if len(parts) > 1 else 0
                elif nxt == "[" and m.group(2) == "J" and m.group(1) == "2":
                    self.grid = [[" "] * self.cols for _ in range(self.rows)]
                i = m.end()
                continue
            if ch == "\r":
                self.x = 0
            elif ch == "\n":
                self.y = min(self.rows - 1, self.y + 1)
            elif 0 <= self.y < self.rows and 0 <= self.x < self.cols:
                self.grid[self.y][self.x] = ch
                self.x += 1
            i += 1

    def text(self) -> str:
        return "\n".join("".join(r) for r in self.grid)


class Session:
    def __init__(self, args: list[str], cols: int = 100, rows: int = 34, env: dict | None = None):
        self.pid, self.fd = pty.fork()
        if self.pid == 0:
            os.chdir(ROOT)
            e = dict(os.environ, TERM="xterm-256color", COLORTERM="truecolor", PYTHONPATH=ROOT)
            e.update(env or {})
            os.execvpe(sys.executable, [sys.executable, "-m", "raccoon", *args], e)
        fcntl.ioctl(self.fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))
        self.out = b""
        self.screen = Screen(cols, rows)
        self._decoded = 0

    def read(self, secs: float) -> None:
        end = time.monotonic() + secs
        while time.monotonic() < end:
            r, _, _ = select.select([self.fd], [], [], max(0.0, end - time.monotonic()))
            if not r:
                continue
            try:
                chunk = os.read(self.fd, 65536)
            except OSError:
                return
            if not chunk:
                return
            self.out += chunk
            # Answer the background-colour query like a dark terminal would.
            if b"\x1b]11;?" in chunk:
                os.write(self.fd, b"\x1b]11;rgb:1212/1212/1616\x1b\\\x1b[?62;22c")

    def text(self) -> str:
        """Everything printed, escape sequences removed (for the final summary)."""
        s = self.out.decode("utf-8", "replace")
        return re.sub(r"\x1b\[[0-9;?]*[A-Za-z]|\x1b\][^\x07\x1b]*(\x07|\x1b\\)", "", s)

    def screen_text(self) -> str:
        """What the screen shows right now."""
        new = self.out[self._decoded:]
        cut = len(new)
        while cut and (new[cut - 1] & 0xC0) == 0x80:  # don't split a UTF-8 character
            cut -= 1
        if cut and new[cut - 1] >= 0xC0:
            cut -= 1
        self.screen.feed(new[:cut].decode("utf-8", "replace"))
        self._decoded += cut
        return self.screen.text()

    def wait_for(self, needle: str, timeout: float = 30.0) -> bool:
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if needle in self.screen_text():
                return True
            self.read(0.1)
        return False

    def press(self, key: str, pause: float = 0.15) -> None:
        os.write(self.fd, KEYS.get(key, key).encode())
        self.read(pause)

    def finish(self, timeout: float = 15.0) -> int:
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            self.read(0.1)
            pid, status = os.waitpid(self.pid, os.WNOHANG)
            if pid:
                self.read(0.2)
                return os.waitstatus_to_exitcode(status)
        last = self.screen_text()
        os.kill(self.pid, 9)
        os.waitpid(self.pid, 0)
        raise TimeoutError(f"raccoon did not exit. The screen showed:\n{last}")
