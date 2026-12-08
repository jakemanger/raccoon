#!/usr/bin/env python3
"""Film Raccoon demo videos.

Drives the real, installed `raccoon` in a pseudo-terminal (demo mode: the scan
is real, emptying is simulated, nothing is deleted), records every byte with
its timestamp, then renders the session with a small terminal emulator into
crisp 60 fps MP4s at exact 16:9 or 9:16 sizes, inside a macOS-style window,
with the keys being pressed shown in the title bar.

    python3 tools/film.py                          # every take, both shapes
    python3 tools/film.py --take quick --aspect 9:16
    python3 tools/film.py --out ~/Desktop/racoon-demo

Re-film any take as often as you like: demo mode never deletes anything.

Filming a real Mac shows real names. `--hide rules.json` drops the private ones
from the scan before they reach the screen (see tools/film_hide.py), and every
frame's text is then checked against the rules and saved beside the video as
`<take>.screen.txt`, so what was shown can be read through before it is posted.
`--takes file.json` adds takes of your own, `--look light` films a light
terminal, and `--sheet` also saves a contact sheet of stills for a quick look.

`--real` films a real clean-up with the installed `raccoon`, deleting for real. It
only runs on a CI machine (GitHub Actions sets CI), never on a computer of yours.
Recording needs no Pillow, so a CI machine records with `--no-video --keep-recording`
(on macOS and Linux; on Windows through ConPTY, with `pip install pywinpty`) and
the saved session is rendered later with `--render`.
"""
from __future__ import annotations

import argparse
import base64
import codecs
import json
import os
import queue
import random
import re
import shutil
import signal
import struct
import subprocess
import sys
import threading
import time
from dataclasses import dataclass

try:
    from PIL import Image, ImageDraw, ImageFilter, ImageFont
except ImportError:          # recording alone needs no Pillow; rendering does
    Image = ImageDraw = ImageFilter = ImageFont = None

WINDOWS = sys.platform == "win32"

FPS = 60
HERE = os.path.dirname(os.path.abspath(__file__))
MONO = "/System/Library/Fonts/SFNSMono.ttf"
SANS = "/System/Library/Fonts/SFNS.ttf"
FALLBACKS = ["/System/Library/Fonts/Apple Symbols.ttf", "/System/Library/Fonts/Menlo.ttc", SANS]


# ------------------------------------------------------------------- shapes

@dataclass
class Look:
    """Colours of the terminal window and what is behind it."""
    name: str
    term_bg: tuple
    term_fg: tuple
    accent: tuple
    bar: tuple
    bar_line: tuple
    title: tuple
    back_top: tuple
    back_bottom: tuple
    glow: tuple
    shadow: int
    border: tuple
    key_fill: tuple
    key_edge: tuple
    key_text: tuple
    caption: tuple


LOOKS = {
    "dark": Look("dark", (17, 17, 22), (222, 225, 232), (118, 224, 170), (30, 31, 38), (44, 45, 54),
                 (150, 154, 166), (34, 40, 58), (10, 11, 16), (60, 120, 100), 150, (255, 255, 255, 28),
                 (58, 62, 76), (96, 102, 120), (240, 242, 246), (236, 239, 244)),
    "light": Look("light", (250, 249, 246), (38, 40, 46), (22, 140, 96), (233, 231, 227), (214, 212, 208),
                  (112, 114, 122), (222, 230, 238), (190, 202, 216), (150, 214, 186), 90, (0, 0, 0, 30),
                  (255, 255, 255), (196, 198, 204), (50, 52, 60), (40, 44, 54)),
}


@dataclass
class Shape:
    name: str
    width: int
    height: int
    margin_x: int
    margin_y: int
    font_size: int
    cell_w: int
    cell_h: int
    title_h: int = 54
    pad: int = 22
    caption_h: int = 0          # room kept under the window for a line of caption

    @property
    def window(self):
        return (self.margin_x, self.margin_y, self.width - self.margin_x,
                self.height - self.margin_y - self.caption_h)

    @property
    def grid_origin(self):
        x0, y0, _, _ = self.window
        return x0 + self.pad, y0 + self.title_h + self.pad

    @property
    def cols(self):
        x0, _, x1, _ = self.window
        return (x1 - x0 - 2 * self.pad) // self.cell_w

    @property
    def rows(self):
        _, y0, _, y1 = self.window
        return (y1 - y0 - self.title_h - 2 * self.pad) // self.cell_h


# Text big enough to read in a feed on a phone. The 9:16 window keeps 64 px clear of
# each side, because tall phones crop the edges of a reel.
SHAPES = {
    "16:9": Shape("16x9", 1920, 1080, 96, 32, 26, 16, 32),
    "9:16": Shape("9x16", 1080, 1920, 64, 150, 25, 16, 32),
    # Smaller text, for takes that print long lines (--list shows whole paths): 129 x 34.
    "16:9-small": Shape("16x9-small", 1920, 1080, 96, 32, 21, 13, 27),
}
# The same grid in a slightly smaller window, with room under it for a line of caption,
# so one recording can be rendered with captions or without.
CAPTIONED = {
    "16:9": Shape("16x9", 1920, 1080, 150, 28, 24, 15, 30, caption_h=86),
}
for _aspect, _shape in CAPTIONED.items():
    assert (_shape.cols, _shape.rows) == (SHAPES[_aspect].cols, SHAPES[_aspect].rows), _aspect


# -------------------------------------------------------------------- takes
# A take is a list of steps:
#   ("wait", seconds)
#   ("type", text)                     typed at a person's speed
#   ("key", name)                      one key from KEYS
#   ("until", text[, timeout])         wait until the screen shows the text (or, given a
#                                      list of texts, any one of them)
#   ("started"[, timeout])             wait until the program has drawn its first screen; the
#                                      blank moment before that is trimmed to a third of a second
#   ("ff", text, timeout, seconds)     the same, but the wait is shown fast-forwarded in
#                                      about that many seconds (the deep look takes minutes)
#   ("seek", text, key[, presses])     press the key until the highlighted row shows the text
#                                      (or any one of a list of texts)
#   ("say", caption)                   a line of caption under the window ("" clears it)

def _question(choice: list, command: str = "raccoon") -> list:
    return [("wait", 1.0), ("type", command), ("wait", 0.45), ("key", "enter"), ("started",),
            ("until", "How much should I clean up?"), ("wait", 1.7)] + choice


_EMPTY = [("until", "press any key to leave", 60), ("wait", 2.6), ("key", "enter"),
          ("until", "free now", 10), ("wait", 2.8)]

TAKES = {
    "quick": ("Quick tidy", _question([("key", "up"), ("wait", 1.0), ("key", "enter")]) + [
        ("until", "Empty the can?", 60), ("wait", 2.4), ("key", "enter")] + _EMPTY),
    "inside": ("Look inside first", _question([("wait", 0.6), ("key", "enter")]) + [
        ("until", "Empty the can?", 90), ("wait", 2.2),
        ("key", "down"), ("wait", 0.6), ("key", "enter"),
        ("until", "what's in the can"), ("wait", 1.5),
    ] + [("key", "down"), ("wait", 0.11)] * 22 + [
        ("wait", 0.7), ("key", "space"), ("wait", 0.8), ("key", "down"), ("wait", 0.35),
        ("key", "down"), ("wait", 0.35), ("key", "space"), ("wait", 1.4),
        ("key", "enter"), ("wait", 1.6), ("key", "enter")] + _EMPTY),
    "everything": ("Everything", _question([("key", "down"), ("wait", 1.6), ("key", "enter")]) + [
        ("until", "Empty the can?", 120), ("wait", 2.6), ("key", "enter")] + _EMPTY),
    # The deep look: the can fills, the whole home folder is sized up (fast-forwarded),
    # then the first big thing is picked for the Trash.
    "big": ("What's big", _question([("key", "down"), ("wait", 0.5), ("key", "down"), ("wait", 1.4),
                                     ("key", "enter")]) + [
        ("wait", 6.0), ("ff", "Empty the can?", 900, 4.5), ("wait", 3.0),
        ("key", "down"), ("wait", 0.7), ("key", "enter"),
        ("until", "what's in the can"), ("wait", 1.6), ("key", "b"), ("wait", 2.2),
        ("key", "space"), ("wait", 1.8), ("key", "enter"), ("wait", 2.4), ("key", "enter"),
        ("until", "press any key to leave", 60), ("wait", 2.8), ("key", "enter"),
        ("until", "to the Trash", 10), ("wait", 3.2),
    ]),
}

KEYS = {"enter": "\r", "up": "\x1b[A", "down": "\x1b[B", "space": " ", "esc": "\x1b", "q": "q",
        "b": "b", "home": "\x1b[H", "end": "\x1b[F", "pgup": "\x1b[5~", "pgdn": "\x1b[6~"}
KEYCAPS = {"enter": "return", "up": "↑", "down": "↓", "space": "space", "esc": "esc", "q": "q",
           "b": "b", "home": "home", "end": "end", "pgup": "page up", "pgdn": "page down"}


def load_takes(path: str) -> dict:
    """Takes kept in a JSON file: {"name": {"title": "...", "steps": [[...], ...]}}.

    A step may also be {"use": "question", "choice": [...], "command": "raccoon"} for
    the opening every take shares, or {"use": "empty"} for the usual ending.
    """
    with open(path) as fh:
        raw = json.load(fh)
    out = {}
    for name, take in raw.items():
        steps: list = []
        for step in take["steps"]:
            if isinstance(step, dict):
                if step["use"] == "question":
                    steps += _question([tuple(c) for c in step.get("choice", [])],
                                       step.get("command", "raccoon"))
                elif step["use"] == "empty":
                    steps += _EMPTY
                else:
                    raise ValueError(f"{name}: unknown shortcut {step['use']!r}")
            else:
                steps.append(tuple(step))
        out[name] = (take.get("title", name), steps)
    return out


# --------------------------------------------------------------- emulator

def _xterm256(n: int) -> tuple:
    base = [(0, 0, 0), (205, 49, 49), (13, 188, 121), (229, 229, 16), (36, 114, 200), (188, 63, 188),
            (17, 168, 205), (229, 229, 229), (102, 102, 102), (241, 76, 76), (35, 209, 139),
            (245, 245, 67), (59, 142, 234), (214, 112, 214), (41, 184, 219), (255, 255, 255)]
    if n < 16:
        return base[n]
    if n < 232:
        n -= 16
        lv = (0, 95, 135, 175, 215, 255)
        return lv[n // 36], lv[(n // 6) % 6], lv[n % 6]
    v = 8 + (n - 232) * 10
    return v, v, v


class VT:
    """Enough of a terminal for zsh and Raccoon: cursor moves, SGR colour,
    erase, alternate screen, autowrap, scrolling."""

    CSI = re.compile(r"\x1b\[([0-9;?<>=!]*)([ -/]*)([@-~])")
    BLANK = (" ", None, None, False)

    def __init__(self, cols: int, rows: int):
        self.cols, self.rows = cols, rows
        self.main = self._grid()
        self.grid = self.main
        self.saved_main = (0, 0)
        self.x = self.y = 0
        self.fg = self.bg = None
        self.bold = False
        self.autowrap = True
        self.cursor_visible = True
        self.saved = (0, 0)
        self.pending = ""
        self.dec = codecs.getincrementaldecoder("utf-8")("replace")

    def _grid(self):
        return [[self.BLANK] * self.cols for _ in range(self.rows)]

    def text(self) -> str:
        return "\n".join("".join(c[0] for c in row) for row in self.grid)

    def feed(self, data: bytes) -> None:
        s = self.pending + self.dec.decode(data)
        self.pending = ""
        i, n = 0, len(s)
        while i < n:
            c = s[i]
            if c == "\x1b":
                if i + 1 >= n:
                    self.pending = s[i:]
                    return
                nx = s[i + 1]
                if nx == "[":
                    m = self.CSI.match(s, i)
                    if not m:
                        if n - i < 64:
                            self.pending = s[i:]
                            return
                        i += 2
                        continue
                    self._csi(m.group(1), m.group(3))
                    i = m.end()
                    continue
                if nx == "]":
                    j = s.find("\x07", i)
                    k = s.find("\x1b\\", i)
                    ends = [e for e in (j + 1 if j >= 0 else -1, k + 2 if k >= 0 else -1) if e > 0]
                    if not ends:
                        self.pending = s[i:]
                        return
                    i = min(ends)
                    continue
                if nx in "()#%":
                    i += 3
                    continue
                if nx == "7":
                    self.saved = (self.x, self.y)
                elif nx == "8":
                    self.x, self.y = self.saved
                elif nx == "M":
                    self.y = max(0, self.y - 1)
                i += 2
                continue
            if c == "\r":
                self.x = 0
            elif c == "\n":
                self._lf()
            elif c == "\b":
                self.x = max(0, min(self.x, self.cols) - 1)
            elif c == "\t":
                self.x = min(self.cols - 1, (self.x // 8 + 1) * 8)
            elif ord(c) >= 32:
                self._put(c)
            i += 1

    def _lf(self) -> None:
        if self.y < self.rows - 1:
            self.y += 1
        else:
            self.grid.pop(0)
            self.grid.append([self.BLANK] * self.cols)

    def _put(self, c: str) -> None:
        if self.x >= self.cols:
            if self.autowrap:
                self.x = 0
                self._lf()
            else:
                self.x = self.cols - 1
        row = self.grid[self.y]
        row[self.x] = (c, self.fg, self.bg, self.bold)
        self.x += 1

    def _csi(self, params: str, final: str) -> None:
        private = params.startswith("?")
        nums = [int(p) if p.isdigit() else 0 for p in params.lstrip("?<>=!").split(";")] if params else []

        def arg(k, default=1):
            return nums[k] if len(nums) > k and nums[k] else default

        if final in "Hf":
            self.y = min(self.rows - 1, max(0, arg(0) - 1))
            self.x = min(self.cols - 1, max(0, arg(1) - 1))
        elif final == "A":
            self.y = max(0, self.y - arg(0))
        elif final == "B":
            self.y = min(self.rows - 1, self.y + arg(0))
        elif final == "C":
            self.x = min(self.cols - 1, self.x + arg(0))
        elif final == "D":
            self.x = max(0, min(self.x, self.cols) - arg(0))
        elif final == "G":
            self.x = min(self.cols - 1, max(0, arg(0) - 1))
        elif final == "d":
            self.y = min(self.rows - 1, max(0, arg(0) - 1))
        elif final == "K":
            mode, row, x = arg(0, 0), self.grid[self.y], min(self.x, self.cols)
            rng = range(x, self.cols) if mode == 0 else range(0, x + 1) if mode == 1 else range(self.cols)
            for k in rng:
                if k < self.cols:
                    row[k] = self.BLANK
        elif final == "J":
            mode = arg(0, 0)
            if mode in (2, 3):
                self.grid[:] = self._grid()
            elif mode == 0:
                self._csi("0", "K")
                for r in range(self.y + 1, self.rows):
                    self.grid[r] = [self.BLANK] * self.cols
            elif mode == 1:
                for r in range(0, self.y):
                    self.grid[r] = [self.BLANK] * self.cols
        elif final == "P":
            row = self.grid[self.y]
            del row[self.x:self.x + arg(0)]
            row += [self.BLANK] * (self.cols - len(row))
        elif final == "@":
            row = self.grid[self.y]
            for _ in range(arg(0)):
                row.insert(self.x, self.BLANK)
            del row[self.cols:]
        elif final == "X":
            row = self.grid[self.y]
            for k in range(self.x, min(self.cols, self.x + arg(0))):
                row[k] = self.BLANK
        elif final == "m":
            self._sgr(nums or [0])
        elif final in "hl" and private:
            on = final == "h"
            for p in nums:
                if p in (1049, 1047, 47):
                    if on and self.grid is self.main:
                        self.saved_main = (self.x, self.y)
                        self.grid = self._grid()
                    elif not on and self.grid is not self.main:
                        self.grid = self.main
                        self.x, self.y = self.saved_main
                elif p == 25:
                    self.cursor_visible = on
                elif p == 7:
                    self.autowrap = on
        elif final == "s":
            self.saved = (self.x, self.y)
        elif final == "u":
            self.x, self.y = self.saved

    def _sgr(self, nums: list) -> None:
        i = 0
        while i < len(nums):
            p = nums[i]
            if p == 0:
                self.fg = self.bg = None
                self.bold = False
            elif p == 1:
                self.bold = True
            elif p == 22:
                self.bold = False
            elif 30 <= p <= 37:
                self.fg = _xterm256(p - 30)
            elif 90 <= p <= 97:
                self.fg = _xterm256(p - 90 + 8)
            elif 40 <= p <= 47:
                self.bg = _xterm256(p - 40)
            elif 100 <= p <= 107:
                self.bg = _xterm256(p - 100 + 8)
            elif p == 39:
                self.fg = None
            elif p == 49:
                self.bg = None
            elif p in (38, 48) and i + 1 < len(nums):
                if nums[i + 1] == 2 and i + 4 < len(nums):
                    col = tuple(nums[i + 2:i + 5])
                    i += 4
                elif nums[i + 1] == 5 and i + 2 < len(nums):
                    col = _xterm256(nums[i + 2])
                    i += 2
                else:
                    col = None
                if p == 38:
                    self.fg = col
                else:
                    self.bg = col
            i += 1


# --------------------------------------------------------------- recording

class _UnixShell:
    """A shell in a pseudo-terminal: zsh on macOS, bash elsewhere, both with a bare prompt."""

    def __init__(self, shape: Shape, env: dict):
        import fcntl
        import pty
        import termios
        if sys.platform == "darwin":
            env["ZDOTDIR"] = os.path.join(HERE, "film-zsh")
            argv = ["/bin/zsh", "-i"]
        else:
            argv = ["/bin/bash", "--noprofile", "--rcfile", os.path.join(HERE, "film-bash", "bashrc"), "-i"]
        self.pid, self.fd = pty.fork()
        if self.pid == 0:
            os.chdir(os.path.expanduser("~"))
            os.execve(argv[0], argv, env)
        fcntl.ioctl(self.fd, termios.TIOCSWINSZ, struct.pack("HHHH", shape.rows, shape.cols, 0, 0))

    def read(self, timeout: float) -> bytes:
        import select
        r, _, _ = select.select([self.fd], [], [], timeout)
        if not r:
            return b""
        try:
            return os.read(self.fd, 65536)
        except OSError:
            return b""

    def write(self, data: bytes) -> None:
        os.write(self.fd, data)

    def close(self) -> None:
        _hang_up(self.pid)
        os.close(self.fd)


class _WindowsConsole:
    """cmd.exe in a Windows pseudo console (ConPTY), through pywinpty."""

    def __init__(self, shape: Shape, env: dict):
        from winpty import PtyProcess
        # $E is an escape in cmd's prompt: the same grey ~ and green arrow as the other shells.
        env["PROMPT"] = "$E[38;2;138;144;160m~$E[0m $E[38;2;118;224;170m>$E[0m "
        if env.get("RACCOON_FILM_BIN"):
            env["PATH"] = env["RACCOON_FILM_BIN"] + os.pathsep + env.get("PATH", "")
        self.proc = PtyProcess.spawn("cmd.exe /q /k cls", dimensions=(shape.rows, shape.cols),
                                     env=env, cwd=os.path.expanduser("~"))
        self.got: queue.Queue = queue.Queue()
        self.decoder = codecs.getincrementaldecoder("utf-8")("replace")
        threading.Thread(target=self._pull, daemon=True).start()

    def _pull(self) -> None:
        while True:
            try:
                text = self.proc.read(65536)
            except (EOFError, OSError):
                return
            if text:
                self.got.put(text.encode("utf-8") if isinstance(text, str) else text)

    def read(self, timeout: float) -> bytes:
        try:
            data = self.got.get(timeout=max(timeout, 0.001))
        except queue.Empty:
            return b""
        while not self.got.empty():
            data += self.got.get_nowait()
        return data

    def write(self, data: bytes) -> None:
        self.proc.write(data.decode("utf-8"))

    def close(self) -> None:
        try:
            self.proc.terminate(force=True)
        except Exception:
            pass


def _real_allowed() -> bool:
    """A real take deletes for real, so it only ever runs on a throwaway CI machine."""
    return os.environ.get("CI", "").lower() == "true"


def record(steps: list, shape: Shape, look: Look, hide: str | None = None, log=print,
           real: bool = False) -> dict:
    """Run the take for real.

    Without `real`, Raccoon runs in demo mode and deletes nothing. With it, the installed
    `raccoon` on PATH runs as anyone would run it.

    Returns {'events': [(t, bytes)], 'keys': [(t, label)], 'warps': [(t0, t1, shown, marked)],
    'captions': [(t, text)], 'duration': seconds}.
    """
    env = dict(os.environ)
    env.update(TERM="xterm-256color", COLORTERM="truecolor", RACCOON_FPS=str(FPS), LANG="en_US.UTF-8")
    for name in ("TERM_PROGRAM", "NO_COLOR", "RACCOON_FILM_HIDE", "RACCOON_DEMO", "RACCOON_FILM_BIN"):
        env.pop(name, None)
    if real:
        if not _real_allowed():
            raise SystemExit("--real deletes for real, so it only runs on a CI machine (CI=true)")
        installed = shutil.which("raccoon")
        if not installed:
            raise SystemExit("--real films the installed raccoon, and there is none on PATH")
        env["RACCOON_FILM_BIN"] = os.path.dirname(installed)
    else:
        env.update(RACCOON_DEMO="1", RACCOON_FILM_BIN=os.path.join(HERE, "film-bin"))
        if hide:
            env["RACCOON_FILM_HIDE"] = hide
    term = _WindowsConsole(shape, env) if WINDOWS else _UnixShell(shape, env)
    vt = VT(shape.cols, shape.rows)
    t0 = time.monotonic()
    events, keys, warps, captions = [], [], [], []
    bg = "rgb:%04x/%04x/%04x" % tuple(c * 257 for c in look.term_bg)

    def pump(secs: float) -> None:
        end = time.monotonic() + secs
        while True:
            left = end - time.monotonic()
            data = term.read(max(0.0, min(left, 0.05)))
            if data:
                events.append((time.monotonic() - t0, data))
                vt.feed(data)
                if b"\x1b]11;?" in data:
                    term.write(f"\x1b]11;{bg}\x1b\\".encode())
                if b"\x1b[c" in data:
                    term.write(b"\x1b[?62;22c")
                if b"\x1b[6n" in data:
                    term.write(f"\x1b[{vt.y + 1};{vt.x + 1}R".encode())
            if left <= 0:
                return

    def press(name: str) -> None:
        keys.append((time.monotonic() - t0, KEYCAPS[name]))
        term.write(KEYS[name].encode())
        pump(0.02)

    def wait_for(text, limit: float) -> None:
        """Wait for the text, or for any one of a list of texts, to be on screen."""
        wanted = [text] if isinstance(text, str) else list(text)
        end = time.monotonic() + limit
        while not any(w in vt.text() for w in wanted):
            if time.monotonic() > end:
                raise TimeoutError(f"never saw {text!r}:\n{vt.text()}")
            pump(0.05)

    def highlighted() -> str:
        return "\n".join(line for line in vt.text().splitlines() if line.lstrip().startswith("›"))

    def drawn() -> bool:
        # The program's first screen. A Windows pseudo console redraws the alternate screen
        # into the main one, so there the question itself is the sign.
        return vt.grid is not vt.main or (WINDOWS and "How much should I clean up?" in vt.text())

    try:
        for step in steps:
            kind = step[0]
            if kind == "wait":
                pump(step[1])
            elif kind == "type":
                for ch in step[1]:
                    term.write(ch.encode())
                    pump(random.uniform(0.085, 0.16))
            elif kind == "key":
                press(step[1])
            elif kind == "until":
                wait_for(step[1], step[2] if len(step) > 2 else 20)
            elif kind == "started":
                # How long Python takes to start says nothing about Raccoon and varies with
                # whatever else the machine is doing, so the blank wait is cut short, unmarked.
                started = time.monotonic() - t0
                end = time.monotonic() + (step[1] if len(step) > 1 else 30)
                while not drawn():
                    if time.monotonic() > end:
                        raise TimeoutError(f"the program never drew a screen:\n{vt.text()}")
                    pump(0.02)
                ended = time.monotonic() - t0
                if ended - started > 0.5:
                    warps.append((started, ended, 0.35, False))
            elif kind == "ff":
                started = time.monotonic() - t0
                wait_for(step[1], step[2])
                ended = time.monotonic() - t0
                if ended - started > step[3] * 1.5:
                    warps.append((started, ended, float(step[3]), True))
            elif kind == "seek":
                # A narrow window shortens long names, so a take may give more than one spelling.
                wanted = [step[1]] if isinstance(step[1], str) else list(step[1])
                for _ in range(step[3] if len(step) > 3 else 60):
                    if any(w in highlighted() for w in wanted):
                        break
                    press(step[2])
                    pump(0.16)
                else:
                    raise TimeoutError(f"never reached a row with {step[1]!r}:\n{vt.text()}")
            elif kind == "say":
                captions.append((time.monotonic() - t0, step[1]))
            else:
                raise ValueError(f"unknown step {step!r}")
        duration = time.monotonic() - t0
    finally:
        term.close()
    log(f"  recorded {duration:.1f}s, {len(events)} chunks, {sum(len(d) for _, d in events) / 1e6:.1f} MB")
    return {"events": events, "keys": keys, "warps": warps, "captions": captions, "duration": duration}


def _processes() -> dict:
    """{pid: (parent pid, command)} for everything running."""
    try:
        table = subprocess.run(["/bin/ps", "-axo", "pid=,ppid=,comm="], capture_output=True, text=True).stdout
    except OSError:
        return {}
    out = {}
    for row in table.splitlines():
        parts = row.split(None, 2)
        if len(parts) == 3 and parts[0].isdigit() and parts[1].isdigit():
            out[int(parts[0])] = (int(parts[1]), parts[2])
    return out


def _hang_up(pid: int, grace: float = 6.0) -> None:
    """Close the filmed shell, and make sure nothing it started outlives the take."""
    before = _processes()
    family, stack = [], [pid]
    while stack:
        parent = stack.pop()
        for child, (ppid, _) in before.items():
            if ppid == parent:
                family.append(child)
                stack.append(child)
    try:
        os.kill(pid, signal.SIGHUP)
    except ProcessLookupError:
        pass
    end = time.monotonic() + grace
    gone = False
    while not gone and time.monotonic() < end:
        try:
            gone = os.waitpid(pid, os.WNOHANG)[0] != 0
        except ChildProcessError:
            gone = True
        if not gone:
            time.sleep(0.05)
    # Anything of ours still running didn't take the hint. Only a process that is still
    # the same program counts, so a reused process id is never touched.
    after = _processes()
    for p in family + ([] if gone else [pid]):
        if p in after and p in before and after[p][1] == before[p][1]:
            try:
                os.kill(p, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
    if not gone:
        try:
            os.waitpid(pid, 0)
        except ChildProcessError:
            pass


class Timeline:
    """Video time against recorded time, with the fast-forwarded stretches squeezed."""

    def __init__(self, duration: float, warps: list):
        self.parts = []          # (video start, real start, real end, rate, marked on screen)
        v = t = 0.0
        for warp in sorted(tuple(w) for w in warps):
            t0, t1, shown = warp[:3]
            marked = warp[3] if len(warp) > 3 else True
            if t0 > t:
                self.parts.append((v, t, t0, 1.0, False))
                v += t0 - t
            rate = (t1 - t0) / shown
            self.parts.append((v, t0, t1, rate, marked))
            v += shown
            t = t1
        if duration > t:
            self.parts.append((v, t, duration, 1.0, False))
            v += duration - t
        self.length = v

    def real(self, v: float) -> tuple:
        """(recorded time, the rate to show on screen) at a moment of video."""
        for v0, t0, t1, rate, marked in reversed(self.parts):
            if v >= v0:
                return min(t1, t0 + (v - v0) * rate), rate if marked else 1.0
        return 0.0, 1.0

    def video(self, t: float) -> float:
        for v0, t0, t1, rate, _ in reversed(self.parts):
            if t >= t0:
                return v0 + (min(t, t1) - t0) / rate
        return 0.0


def screen_text(take: dict, shape: Shape) -> list:
    """Every distinct line of text the take ever shows, in order of first appearance."""
    vt = VT(shape.cols, shape.rows)
    seen: dict = {}
    for _, data in take["events"]:
        vt.feed(data)
        for line in vt.text().splitlines():
            line = line.strip()
            if line and line not in seen:
                seen[line] = None
    return list(seen)


def audit(lines: list, hide: str | None) -> list:
    """Lines that show something the rules say must stay off screen."""
    if not hide:
        return []
    with open(hide) as fh:
        cfg = json.load(fh)
    words = [w.lower() for w in cfg.get("words", [])]
    shown = set(cfg.get("show_projects", []))
    names = []
    for base in cfg.get("project_dirs", []):
        try:
            names += [n for n in os.listdir(os.path.expanduser(base))
                      if n not in shown and len(n) >= 4 and not n.startswith(".")]
        except OSError:
            pass
    # A project that isn't on the list, named as a path or as the start of a label.
    private = re.compile("|".join(r"(?:/%s(?![\w.-]))|(?:(?<![\w/.-])%s(?: \(agent copy\))? ·)"
                                  % (re.escape(n), re.escape(n)) for n in names)) if names else None
    bad = []
    for line in lines:
        low = line.lower()
        if any(w in low for w in words) or (private is not None and private.search(line)):
            bad.append(line)
    return bad


# --------------------------------------------------------------- rendering

class Painter:
    def __init__(self, shape: Shape, look: Look):
        self.s = shape
        self.look = look
        self.regular = ImageFont.truetype(MONO, shape.font_size)
        self.regular.set_variation_by_name("Regular")
        self.boldf = ImageFont.truetype(MONO, shape.font_size)
        self.boldf.set_variation_by_name("Semibold")
        asc, desc = self.regular.getmetrics()
        self.baseline = (shape.cell_h - (asc + desc)) // 2
        self.glyphs: dict = {}

    def _draw(self, ch: str, font) -> Image.Image:
        w, h = self.s.cell_w, self.s.cell_h
        g = Image.new("L", (w, h), 0)
        ImageDraw.Draw(g).text((0, self.baseline), ch, font=font, fill=255)
        return g

    def glyph(self, ch: str, bold: bool):
        key = (ch, bold)
        g = self.glyphs.get(key)
        if g is None:
            font = self.boldf if bold else self.regular
            g = self._draw(ch, font)
            if g.tobytes() == self._draw("\U0010FFFD", font).tobytes():  # missing: fall back
                for path in FALLBACKS:
                    alt = ImageFont.truetype(path, self.s.font_size)
                    cand = self._draw(ch, alt)
                    if cand.tobytes() != self._draw("\U0010FFFD", alt).tobytes():
                        g = cand
                        break
            self.glyphs[key] = g
        return g

    def cell(self, img: Image.Image, d: ImageDraw.ImageDraw, x: int, y: int, cell: tuple) -> None:
        s = self.s
        ch, fg, bg, bold = cell
        x0, y0 = s.grid_origin
        px, py = x0 + x * s.cell_w, y0 + y * s.cell_h
        w, h = s.cell_w, s.cell_h
        d.rectangle([px, py, px + w - 1, py + h - 1], fill=bg or self.look.term_bg)
        fg = fg or self.look.term_fg
        if ch == " ":
            return
        o = ord(ch)
        if ch == "▀":
            d.rectangle([px, py, px + w - 1, py + h // 2 - 1], fill=fg)
        elif ch == "▄":
            d.rectangle([px, py + h // 2, px + w - 1, py + h - 1], fill=fg)
        elif ch == "█":
            d.rectangle([px, py, px + w - 1, py + h - 1], fill=fg)
        elif 0x2589 <= o <= 0x258F:  # left eighth blocks ▉..▏
            frac = (0x2590 - o) / 8
            d.rectangle([px, py, px + max(1, round(w * frac)) - 1, py + h - 1], fill=fg)
        elif ch == "─":
            t = max(1, h // 16)
            d.rectangle([px, py + h // 2 - t // 2, px + w - 1, py + h // 2 - t // 2 + t - 1], fill=fg)
        elif 0x2800 <= o <= 0x28FF:  # braille: draw the dots
            bits = o - 0x2800
            pos = [(0, 0), (0, 1), (0, 2), (1, 0), (1, 1), (1, 2), (0, 3), (1, 3)]
            r = max(1, w // 7)
            for b, (cx, cy) in enumerate(pos):
                if bits >> b & 1:
                    ccx = px + w * (0.3 + 0.4 * cx)
                    ccy = py + h * (0.2 + 0.2 * cy)
                    d.ellipse([ccx - r, ccy - r, ccx + r, ccy + r], fill=fg)
        else:
            img.paste(fg, (px, py, px + w, py + h), self.glyph(ch, bold))


def _rounded(size, radius, fill):
    im = Image.new("L", size, 0)
    ImageDraw.Draw(im).rounded_rectangle([0, 0, size[0] - 1, size[1] - 1], radius, fill=fill)
    return im


def _sans(size: int, weight: str = "Semibold"):
    font = ImageFont.truetype(SANS, size)
    try:
        font.set_variation_by_name(weight)
    except (OSError, ValueError, AttributeError):
        pass
    return font


def base_frame(shape: Shape, look: Look, title: str) -> Image.Image:
    W, H = shape.width, shape.height
    # soft vertical gradient backdrop with a glow behind the window
    grad = Image.linear_gradient("L").resize((W, H))
    bg = Image.composite(Image.new("RGB", (W, H), look.back_bottom), Image.new("RGB", (W, H), look.back_top), grad)
    glow = Image.new("L", (W, H), 0)
    ImageDraw.Draw(glow).ellipse([W * 0.15, -H * 0.2, W * 0.95, H * 0.55], fill=70)
    glow = glow.filter(ImageFilter.GaussianBlur(min(W, H) // 6))
    bg = Image.composite(Image.new("RGB", (W, H), look.glow), bg, glow.point(lambda v: v // 3))
    x0, y0, x1, y1 = shape.window
    ww, wh = x1 - x0, y1 - y0
    shadow = Image.new("L", (W, H), 0)
    shadow.paste(_rounded((ww, wh), 22, look.shadow), (x0, y0 + 18))
    shadow = shadow.filter(ImageFilter.GaussianBlur(34))
    bg = Image.composite(Image.new("RGB", (W, H), (0, 0, 0)), bg, shadow)
    win = Image.new("RGB", (ww, wh), look.term_bg)
    d = ImageDraw.Draw(win)
    d.rectangle([0, 0, ww, shape.title_h], fill=look.bar)
    d.line([0, shape.title_h, ww, shape.title_h], fill=look.bar_line, width=1)
    for k, col in enumerate([(255, 95, 87), (254, 188, 46), (40, 200, 64)]):
        cx, cy, r = 30 + k * 26, shape.title_h // 2, 8
        d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=col)
    font = ImageFont.truetype(SANS, 19)
    tw = d.textlength(title, font=font)
    d.text(((ww - tw) / 2, shape.title_h / 2 - 11), title, font=font, fill=look.title)
    bg.paste(win, (x0, y0), _rounded((ww, wh), 22, 255))
    # hairline border
    border = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    ImageDraw.Draw(border).rounded_rectangle([x0, y0, x1 - 1, y1 - 1], 22, outline=look.border, width=1)
    bg = Image.alpha_composite(bg.convert("RGBA"), border).convert("RGB")
    return bg


def _mix(a: tuple, b: tuple, k: float) -> tuple:
    return tuple(int(x + (y - x) * k) for x, y in zip(a, b))


def frames(take: dict, shape: Shape, look: Look, title: str):
    """Yield (frame number, video seconds, image) for every frame of the finished video."""
    vt = VT(shape.cols, shape.rows)
    painter = Painter(shape, look)
    frame = base_frame(shape, look, title)
    d = ImageDraw.Draw(frame)
    drawn = [[None] * shape.cols for _ in range(shape.rows)]
    events = take["events"]
    line = Timeline(take["duration"] + 0.2, take.get("warps", []))
    keys = [(line.video(kt), label) for kt, label in take["keys"]]
    captions = [(line.video(ct), text) for ct, text in take.get("captions", [])]
    total = int(line.length * FPS)
    keyfont = _sans(20)
    capfont = _sans(40 if shape.width >= 1600 else 34)
    ei = 0
    x0, y0, x1, y1 = shape.window
    for k in range(total):
        v = k / FPS
        t, rate = line.real(v)
        while ei < len(events) and events[ei][0] <= t:
            vt.feed(events[ei][1])
            ei += 1
        for y in range(shape.rows):
            row, prev = vt.grid[y], drawn[y]
            for x in range(shape.cols):
                c = row[x]
                if c is not prev[x]:
                    if c != prev[x]:
                        painter.cell(frame, d, x, y, c)
                    prev[x] = c
        out = frame.copy()
        od = ImageDraw.Draw(out)
        if vt.cursor_visible and vt.grid is vt.main:
            gx, gy = shape.grid_origin
            cx = gx + min(vt.x, shape.cols - 1) * shape.cell_w
            cy = gy + vt.y * shape.cell_h
            od.rectangle([cx, cy + 4, cx + 2, cy + shape.cell_h - 5], fill=look.accent)
        right = x1 - 18
        if rate > 1.5:
            # Say so when time is squeezed: two arrowheads and how much faster.
            text = f"×{rate:.0f}"
            tw = od.textlength(text, font=keyfont)
            w, h = tw + 58, 34
            top = y0 + (shape.title_h - h) // 2
            od.rounded_rectangle([right - w, top, right, top + h], 8, fill=look.key_fill, outline=look.accent)
            for j in range(2):
                ax = right - w + 14 + j * 12
                od.polygon([(ax, top + 10), (ax + 10, top + 17), (ax, top + 24)], fill=look.accent)
            od.text((right - tw - 14, top + 5), text, font=keyfont, fill=look.accent)
            right -= w + 10
        # keycaps: the last few keys, fading out, in the title bar
        recent = [(kt, label) for kt, label in keys if 0 <= v - kt < 1.3]
        if recent:
            groups = []
            for kt, label in recent:
                if groups and groups[-1][1] == label and kt - groups[-1][2] < 0.4:
                    groups[-1] = (groups[-1][0], label, kt, groups[-1][3] + 1)
                else:
                    groups.append((kt, label, kt, 1))
            for first, label, last, count in reversed(groups[-4:]):
                age = v - last
                alpha = 1.0 if age < 0.8 else max(0.0, 1 - (age - 0.8) / 0.5)
                pop = min(1.0, (v - first) / 0.08)
                text = label + (f" ×{count}" if count > 1 else "")
                tw = od.textlength(text, font=keyfont)
                w, h = tw + 28, 34
                top = y0 + (shape.title_h - h) // 2 + round((1 - pop) * 4)
                od.rounded_rectangle([right - w, top, right, top + h], 8,
                                     fill=_mix(look.bar, look.key_fill, alpha),
                                     outline=_mix(look.bar, look.key_edge, alpha))
                od.text((right - w + 14, top + 5), text, font=keyfont, fill=_mix(look.bar, look.key_text, alpha))
                right -= w + 10
        if shape.caption_h and captions:
            now = [(ct, text) for ct, text in captions if ct <= v]
            if now:
                ct, text = now[-1]
                later = [c for c, _ in captions if c > v]
                fade = min(1.0, (v - ct) / 0.18)
                if later:
                    fade = min(fade, max(0.0, (later[0] - v) / 0.14))
                if text and fade > 0:
                    tw = od.textlength(text, font=capfont)
                    cy = y1 + (shape.height - y1) // 2 - 30
                    back = out.getpixel((shape.width // 2, min(shape.height - 1, cy + 20)))
                    od.text(((shape.width - tw) / 2, cy), text, font=capfont, fill=_mix(back, look.caption, fade))
        yield k, v, out


def render(take: dict, shape: Shape, look: Look, title: str, out_path: str, log=print) -> None:
    cmd = ["ffmpeg", "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "rgb24",
           "-s", f"{shape.width}x{shape.height}", "-r", str(FPS), "-i", "-",
           "-c:v", "libx264", "-preset", "slow", "-crf", "14", "-pix_fmt", "yuv420p",
           "-movflags", "+faststart", out_path]
    ff = subprocess.Popen(cmd, stdin=subprocess.PIPE)
    started = time.monotonic()
    length = 0.0
    for k, v, out in frames(take, shape, look, title):
        ff.stdin.write(out.tobytes())
        length = v
        if k and k % (FPS * 10) == 0:
            log(f"  rendered {v:.0f}s ({time.monotonic() - started:.0f}s)")
    ff.stdin.close()
    if ff.wait() != 0:
        raise RuntimeError("ffmpeg failed")
    log(f"  video is {length:.1f}s")


def sheet(take: dict, shape: Shape, look: Look, title: str, out_path: str, count: int = 12) -> None:
    """A contact sheet: stills spread over the take, for checking it at a glance."""
    line = Timeline(take["duration"] + 0.2, take.get("warps", []))
    total = int(line.length * FPS)
    # Just after each key lands, plus an even spread, so every screen is seen once settled.
    wanted = sorted({min(total - 1, int((line.video(kt) + 0.9) * FPS)) for kt, _ in take["keys"]}
                    | {int(total * (j + 0.5) / count) for j in range(count)} | {total - 1})
    picked, last = [], -10 ** 9
    for k in wanted:
        if k - last >= FPS * 0.8:
            picked.append(k)
            last = k
    scale = 640 / shape.width
    tw, th = 640, round(shape.height * scale)
    per_row = 4 if shape.width > shape.height else 6
    rows = (len(picked) + per_row - 1) // per_row
    canvas = Image.new("RGB", (per_row * tw, rows * th), (0, 0, 0))
    want = set(picked)
    n = 0
    for k, v, out in frames(take, shape, look, title):
        if k in want:
            small = out.resize((tw, th), Image.LANCZOS)
            ImageDraw.Draw(small).text((8, th - 26), f"{v:.1f}s", font=_sans(18), fill=(255, 220, 90))
            canvas.paste(small, ((n % per_row) * tw, (n // per_row) * th))
            n += 1
    canvas.save(out_path, quality=88)


def save_recording(rec: dict, aspect: str, look: str, path: str) -> None:
    with open(path, "w") as fh:
        json.dump({"events": [(t, base64.b64encode(d).decode()) for t, d in rec["events"]],
                   "keys": rec["keys"], "warps": rec.get("warps", []), "captions": rec.get("captions", []),
                   "duration": rec["duration"], "aspect": aspect, "look": look}, fh)


def load_recording(path: str, captions: bool = True) -> tuple:
    with open(path) as fh:
        saved = json.load(fh)
    rec = {"events": [(t, base64.b64decode(d)) for t, d in saved["events"]], "keys": saved["keys"],
           "warps": [tuple(w) for w in saved.get("warps", [])],
           "captions": [tuple(c) for c in saved.get("captions", [])], "duration": saved["duration"]}
    return rec, pick_shape(saved["aspect"], captions and bool(rec["captions"])), LOOKS[saved.get("look", "dark")]


def pick_shape(aspect: str, captioned: bool) -> Shape:
    return CAPTIONED.get(aspect, SHAPES[aspect]) if captioned else SHAPES[aspect]


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--take", action="append", help="a take to film (default: every built-in take)")
    ap.add_argument("--takes", metavar="JSON", help="more takes, kept in a file of your own")
    ap.add_argument("--aspect", choices=list(SHAPES), action="append")
    ap.add_argument("--look", choices=list(LOOKS), default="dark", help="a dark or a light terminal")
    ap.add_argument("--hide", metavar="JSON", help="rules for what must stay off screen (tools/film_hide.py)")
    ap.add_argument("--out", default=os.path.expanduser("~/Desktop/racoon-demo"))
    ap.add_argument("--name", help="file name for the take, instead of raccoon-<shape>-<take>")
    ap.add_argument("--keep-recording", action="store_true", help="also save the raw session as JSON")
    ap.add_argument("--sheet", action="store_true", help="also save a contact sheet of stills")
    ap.add_argument("--no-video", action="store_true", help="record, check and save, but don't render")
    ap.add_argument("--no-captions", action="store_true", help="leave a take's captions out of the picture")
    ap.add_argument("--render", metavar="JSON", help="re-render a saved recording instead of filming")
    ap.add_argument("--real", action="store_true",
                    help="film the installed raccoon cleaning up for real (CI machines only)")
    ap.add_argument("--say", metavar="TEXT", help="a caption under the window from the start of each take")
    args = ap.parse_args()
    sys.stdout.reconfigure(line_buffering=True)     # progress shows even when piped to a log
    if args.render:
        rec, shape, look = load_recording(args.render, not args.no_captions)
        os.makedirs(args.out, exist_ok=True)
        stem = os.path.join(args.out, args.name or os.path.basename(os.path.splitext(args.render)[0]))
        if args.sheet:
            sheet(rec, shape, look, "raccoon", stem + ".sheet.jpg")
            print(f"  → {stem}.sheet.jpg")
        if not args.no_video:
            render(rec, shape, look, "raccoon", stem + ".mp4")
            print(f"  → {stem}.mp4")
        return
    takes = dict(TAKES)
    if args.takes:
        takes.update(load_takes(args.takes))
    hide = os.path.abspath(os.path.expanduser(args.hide)) if args.hide else None
    os.makedirs(args.out, exist_ok=True)
    look = LOOKS[args.look]
    failed = []
    for aspect in args.aspect or ["16:9", "9:16"]:
        for name in args.take or list(TAKES):
            if name not in takes:
                sys.exit(f"no take called {name!r}; there are: {', '.join(takes)}")
            title, steps = takes[name]
            if args.say:
                steps = [("say", args.say)] + list(steps)
            shape = pick_shape(aspect, not args.no_captions and any(step[0] == "say" for step in steps))
            label = args.name or f"raccoon-{shape.name}-{name}"
            stem = os.path.join(args.out, label)
            print(f"{label}: {shape.cols}x{shape.rows} terminal")
            rec = record(steps, shape, look, hide, real=args.real)
            lines = screen_text(rec, shape)
            with open(stem + ".screen.txt", "w", encoding="utf-8") as fh:
                fh.write("\n".join(lines) + "\n")
            bad = audit(lines, hide)
            if bad:
                # Never render something the rules say is private; keep only the list of what slipped.
                failed.append(label)
                print(f"  NOT RENDERED: {len(bad)} lines show something the rules hide:")
                for line in bad[:20]:
                    print(f"    {line}")
                continue
            if args.keep_recording:
                os.makedirs(os.path.join(args.out, "recordings"), exist_ok=True)
                save_recording(rec, aspect, args.look, os.path.join(args.out, "recordings", label + ".json"))
            if args.sheet:
                sheet(rec, shape, look, "raccoon", stem + ".sheet.jpg")
                print(f"  → {stem}.sheet.jpg")
            if not args.no_video:
                render(rec, shape, look, "raccoon", stem + ".mp4")
                print(f"  → {stem}.mp4")
    if failed:
        sys.exit(f"{len(failed)} take(s) were not rendered: {', '.join(failed)}")


if __name__ == "__main__":
    main()
