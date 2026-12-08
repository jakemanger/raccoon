"""A cell grid with a half-block pixel layer, and a diffing ANSI encoder."""
from __future__ import annotations

import math

RGB = tuple


def lerp(a: RGB, b: RGB, t: float) -> RGB:
    t = 0.0 if t < 0 else 1.0 if t > 1 else t
    return (int(a[0] + (b[0] - a[0]) * t + 0.5),
            int(a[1] + (b[1] - a[1]) * t + 0.5),
            int(a[2] + (b[2] - a[2]) * t + 0.5))


def clamp(x: float, lo: float = 0.0, hi: float = 1.0) -> float:
    return lo if x < lo else hi if x > hi else x


def ease_out(t: float) -> float:
    t = clamp(t)
    return 1 - (1 - t) ** 3


def ease_in_out(t: float) -> float:
    t = clamp(t)
    return 0.5 - math.cos(math.pi * t) / 2


def ease_out_back(t: float, s: float = 1.7) -> float:
    t = clamp(t) - 1
    return t * t * ((s + 1) * t + s) + 1


def bounce(t: float) -> float:
    """Ease-out bounce: lands, then hops twice, smaller each time."""
    t = clamp(t)
    n, d = 7.5625, 2.75
    if t < 1 / d:
        return n * t * t
    if t < 2 / d:
        t -= 1.5 / d
        return n * t * t + 0.75
    if t < 2.5 / d:
        t -= 2.25 / d
        return n * t * t + 0.9375
    t -= 2.625 / d
    return n * t * t + 0.984375


class Canvas:
    """Text cells plus a pixel layer at 1x2 resolution per cell.

    Pixels win over text in the same cell. Transparent pixel halves leave the
    terminal's own background showing, so the page never paints a background.
    """

    def __init__(self, w: int, h: int, bg: RGB = (0, 0, 0)):
        self.w, self.h, self.bg = w, h, bg
        n = w * h
        self.ch = [" "] * n
        self.fg: list = [None] * n
        self.bold = [False] * n
        self.top: list = [None] * n
        self.bot: list = [None] * n

    def fade(self, rgb: RGB, alpha: float) -> RGB:
        return lerp(self.bg, rgb, alpha)

    def text(self, x: int, y: int, s: str, fg: RGB | None = None, bold: bool = False) -> int:
        """Draw a string; returns the column after it."""
        if 0 <= y < self.h:
            w = self.w
            base = y * w
            for i, c in enumerate(s):
                xx = x + i
                if 0 <= xx < w:
                    k = base + xx
                    self.ch[k] = c
                    self.fg[k] = fg
                    self.bold[k] = bold
                    self.top[k] = self.bot[k] = None
        return x + len(s)

    def px(self, x: int, y: int, rgb: RGB) -> None:
        """Set one pixel; y counts half-cells from the top."""
        if 0 <= x < self.w and 0 <= y < self.h * 2:
            k = (y >> 1) * self.w + x
            if y & 1:
                self.bot[k] = rgb
            else:
                self.top[k] = rgb

    def sprite(self, rows, x: int, y: int, palette: dict, alpha: float = 1.0, flip: bool = False) -> None:
        for dy, row in enumerate(rows):
            if flip:
                row = row[::-1]
            for dx, c in enumerate(row):
                if c != ".":
                    col = palette[c]
                    self.px(x + dx, y + dy, col if alpha >= 1 else self.fade(col, alpha))

    def cells(self) -> list:
        out = []
        ch, fg, bold, top, bot = self.ch, self.fg, self.bold, self.top, self.bot
        for k in range(self.w * self.h):
            t, b = top[k], bot[k]
            if t is None and b is None:
                out.append((ch[k], fg[k], None, bold[k]))
            elif b is None:
                out.append(("▀", t, None, False))
            elif t is None:
                out.append(("▄", b, None, False))
            elif t == b:
                out.append(("█", t, None, False))
            else:
                out.append(("▀", t, b, False))
        return out

    def plain(self) -> list[str]:
        """Rows as plain text, for tests."""
        cells = self.cells()
        return ["".join(c[0] for c in cells[y * self.w:(y + 1) * self.w]) for y in range(self.h)]


# --------------------------------------------------------------- encoding

def _cube(v: int) -> int:
    return 0 if v < 48 else 1 if v < 115 else (v - 35) // 40


_LEVELS = (0, 95, 135, 175, 215, 255)


def to256(rgb: RGB) -> int:
    r, g, b = rgb
    ri, gi, bi = _cube(r), _cube(g), _cube(b)
    cube = 16 + 36 * ri + 6 * gi + bi
    cr, cg, cb = _LEVELS[ri], _LEVELS[gi], _LEVELS[bi]
    grey = (r + g + b) // 3
    gi_ = 23 if grey > 238 else max(0, (grey - 3) // 10)
    gv = 8 + 10 * gi_
    d_cube = (r - cr) ** 2 + (g - cg) ** 2 + (b - cb) ** 2
    d_grey = (r - gv) ** 2 + (g - gv) ** 2 + (b - gv) ** 2
    return 232 + gi_ if d_grey < d_cube else cube


class Encoder:
    """Turns successive canvases into minimal escape sequences."""

    def __init__(self, truecolor: bool = True):
        self.truecolor = truecolor
        self.prev: list | None = None
        self.size: tuple | None = None
        self._fg: dict = {}
        self._bg: dict = {}

    def invalidate(self) -> None:
        self.prev = None

    def _col(self, rgb: RGB | None, bg: bool) -> str:
        cache = self._bg if bg else self._fg
        code = cache.get(rgb)
        if code is None:
            if rgb is None:
                code = "49" if bg else "39"
            elif self.truecolor:
                code = ("48;2;%d;%d;%d" if bg else "38;2;%d;%d;%d") % rgb
            else:
                code = ("48;5;%d" if bg else "38;5;%d") % to256(rgb)
            cache[rgb] = code
        return code

    def frame(self, canvas: Canvas) -> str:
        w, h = canvas.w, canvas.h
        cells = canvas.cells()
        full = self.prev is None or self.size != (w, h)
        prev = self.prev
        out = ["\033[0m"]
        if full:
            out.append("\033[2J")
        cur = (None, None, False)
        for y in range(h):
            row = y * w
            x = 0
            while x < w:
                if not full and cells[row + x] == prev[row + x]:
                    x += 1
                    continue
                # Extend the run across short unchanged gaps; a cursor move costs more.
                end, gap, j = x, 0, x
                while j < w:
                    if full or cells[row + j] != prev[row + j]:
                        end, gap = j, 0
                    else:
                        gap += 1
                        if gap > 6:
                            break
                    j += 1
                out.append(f"\033[{y + 1};{x + 1}H")
                for k in range(row + x, row + end + 1):
                    c, f, b, bo = cells[k]
                    if (f, b, bo) != cur:
                        codes = []
                        if bo != cur[2]:
                            codes.append("1" if bo else "22")
                        if f != cur[0]:
                            codes.append(self._col(f, False))
                        if b != cur[1]:
                            codes.append(self._col(b, True))
                        out.append("\033[" + ";".join(codes) + "m")
                        cur = (f, b, bo)
                    out.append(c)
                x = end + 1
        out.append("\033[0m")
        self.prev = cells
        self.size = (w, h)
        return "".join(out)
