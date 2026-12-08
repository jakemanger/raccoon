"""The interactive experience: one question, a raccoon, and a can."""
from __future__ import annotations

import math
import os
import random
import sys
import textwrap
import time
from collections import deque

from . import sprites as S
from .canvas import Canvas, Encoder, bounce, clamp, ease_in_out, ease_out, ease_out_back, lerp
from .clean import Remover, free_space
from .fmt import ago, clean, fit, fit_path, human, plural, tilde
from .rules import ALL, CATEGORIES, CATEGORY, DEEP, DEV, ORDER, QUICK, RunningApps
from .scan import Scanner
from .system import COMPUTER, FILE_MANAGER, MAC, SHOW, TRASH, WINDOWS, reveal

THE_TRASH = f"the {TRASH}"

FPS = 30
SPIN = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"
LEVEL_NAMES = {QUICK: "just the obvious stuff", DEV: "developer clutter too", ALL: "everything",
               DEEP: "everything, and the big stuff"}


def approach(cur: float, target: float, rate: float, dt: float) -> float:
    """Frame-rate independent exponential easing toward a target."""
    return target + (cur - target) * math.exp(-rate * dt)


class Theme:
    def __init__(self, bg: tuple | None):
        light = bg is not None and (0.2126 * bg[0] + 0.7152 * bg[1] + 0.0722 * bg[2]) > 140
        self.light = light
        self.bg = bg or ((250, 250, 250) if light else (18, 18, 22))
        if light:
            self.text, self.dim, self.faint = (34, 36, 42), (104, 108, 120), (178, 181, 190)
            self.accent, self.accent2 = (20, 140, 92), (60, 175, 125)
            self.gold, self.red = (176, 116, 8), (196, 64, 52)
        else:
            self.text, self.dim, self.faint = (230, 232, 238), (138, 144, 158), (78, 83, 96)
            self.accent, self.accent2 = (118, 224, 170), (190, 245, 214)
            self.gold, self.red = (246, 198, 104), (240, 120, 110)


def counter_text(v: float) -> str:
    if v >= 999.5e9:
        return f"{v / 1e12:.2f} TB"
    if v >= 999.5e6:
        return f"{v / 1e9:.1f} GB"
    return f"{v / 1e6:.0f} MB"


def big_text(c: Canvas, x: int, y: int, s: str, top: tuple, bottom: tuple, glow: float = 0.0) -> None:
    """Draw with the 3x5 pixel font; y is in pixels. Vertical gradient."""
    for ch in s:
        glyph = S.FONT.get(ch, S.FONT[" "])
        for gy, row in enumerate(glyph):
            col = lerp(top, bottom, gy / 4)
            if glow:
                col = lerp(col, (255, 255, 255), glow * 0.6)
            for gx, p in enumerate(row):
                if p == "#":
                    c.px(x + gx, y + gy, col)
        x += len(glyph[0]) + 1


# ------------------------------------------------------------------ widgets

class Choice:
    """A vertical list picked with the arrow keys, with eased highlight."""

    def __init__(self, labels: list[str], selected: int = 0):
        self.labels = labels
        self.selected = selected
        self.glow = [1.0 if i == selected else 0.0 for i in range(len(labels))]

    def update(self, dt: float) -> None:
        for i in range(len(self.glow)):
            self.glow[i] = approach(self.glow[i], 1.0 if i == self.selected else 0.0, 16, dt)

    def key(self, k: str) -> bool:
        """Returns True when the selection moved."""
        if k in ("up", "k", "left", "h"):
            self.selected = (self.selected - 1) % len(self.labels)
            return True
        if k in ("down", "j", "right", "l", "tab"):
            self.selected = (self.selected + 1) % len(self.labels)
            return True
        if k.isdigit() and 1 <= int(k) <= len(self.labels):
            self.selected = int(k) - 1
            return True
        return False

    def draw(self, c: Canvas, x: int, y: int, th: Theme, alpha: float = 1.0, notes=None, note_x=0,
             right: int | None = None) -> None:
        for i, label in enumerate(self.labels):
            g = self.glow[i]
            col = c.fade(lerp(th.dim, th.accent, g), alpha)
            if g > 0.15:
                c.text(x, y + i, "›", c.fade(th.accent, alpha * clamp(g * 1.4 - 0.2)), bold=True)
            c.text(x + 2 + round(g), y + i, label, col, bold=g > 0.5)
            if notes and notes[i]:
                width = (right if right is not None else c.w) - note_x
                c.text(note_x, y + i, fit(notes[i], width), c.fade(lerp(th.faint, th.dim, g), alpha))


# --------------------------------------------------------------- question

ASK_QUESTION = "How much should I clean up?"
ASK_OPTIONS = [
    (QUICK, "Just the obvious stuff",
     ("App caches, crash dumps and week-old temporary files" if WINDOWS else
      "App caches and old logs" if MAC else "App and browser caches") +
     ". Apps quietly rebuild these, so you won't notice they're gone."),
    (DEV, "Developer clutter too",
     "Also node_modules, build folders and virtualenvs from projects you haven't touched in "
     f"two weeks, plus {'Xcode leftovers and ' if MAC else ''}package-manager caches."),
    (ALL, "Everything I can find",
     "Also old installers, unfinished downloads and AI model caches, and build folders "
     "nobody has rebuilt for three days."),
    (DEEP, "Everything, and show me what's big",
     "All of that, then a slower look through your whole home folder. The big things it "
     f"finds stay out of the can unless you pick them, and picked ones go to {THE_TRASH}."),
]


class Ask:
    def __init__(self, app: "App"):
        self.app = app
        self.t = 0.0
        self.choice = Choice([o[1] for o in ASK_OPTIONS], selected=1)
        self.desc_shown = self.choice.selected
        self.desc_alpha = 0.0
        self.leaving: float | None = None

    def key(self, k: str) -> None:
        if k in ("q", "esc", "ctrl-c", "ctrl-d"):
            self.app.finish(["Raccoon left without touching anything."])
            return
        if self.leaving is not None:
            return
        if self.choice.key(k):
            return
        if k in ("enter", "space") and self.t > 0.25:
            self.leaving = 0.0
            self.app.begin(ASK_OPTIONS[self.choice.selected][0])

    def update(self, dt: float) -> None:
        self.t += dt
        self.choice.update(dt)
        if self.desc_shown != self.choice.selected:
            self.desc_alpha -= dt * 12
            if self.desc_alpha <= 0:
                self.desc_alpha, self.desc_shown = 0.0, self.choice.selected
        elif self.t > 0.75:
            self.desc_alpha = min(1.0, self.desc_alpha + dt * 5)
        if self.leaving is not None:
            self.leaving += dt
            if self.leaving > 0.55:
                self.app.show_stage()

    def draw(self, c: Canvas) -> None:
        th = self.app.theme
        width = min(c.w - 4, 64)
        desc = textwrap.wrap(ASK_OPTIONS[self.desc_shown][2], width - 4)
        x0 = max(2, (c.w - width) // 2)
        n_opts = len(self.choice.labels)
        desc_y = 3 + n_opts            # rows below the question: options, a gap, then the description
        hint_y = desc_y + 4
        y0 = max(0, (c.h - hint_y - 1) // 2 - 1)
        out = 1.0 if self.leaving is None else 1 - ease_out(self.leaving / 0.35)

        n = int(clamp(self.t / 0.6) * len(ASK_QUESTION) + 0.999)
        c.text(x0, y0, ASK_QUESTION[:n], c.fade(th.text, out), bold=True)
        if n < len(ASK_QUESTION) and int(self.t * 8) % 2 == 0:
            c.text(x0 + n, y0, "▏", th.accent)

        for i, label in enumerate(self.choice.labels):
            start = 0.45 + i * 0.09
            a = ease_out((self.t - start) / 0.3)
            if a <= 0:
                continue
            g = self.choice.glow[i]
            chosen = self.leaving is not None and i == self.choice.selected
            alpha = a * (1.0 if chosen else out)
            slide = round((1 - a) * 3)
            col = lerp(th.dim, th.accent, g)
            if chosen:
                col = lerp(col, th.accent2, math.sin(clamp(self.leaving / 0.3) * math.pi))
            y = y0 + 2 + i
            if g > 0.15:
                c.text(x0 + slide, y, "›", c.fade(th.accent, alpha * clamp(g * 1.4 - 0.2)), bold=True)
            c.text(x0 + 2 + round(g) + slide, y, label, c.fade(col, alpha), bold=g > 0.5)

        da = self.desc_alpha * out
        for j, line in enumerate(desc[:3]):
            c.text(x0 + 2, y0 + desc_y + j, line, c.fade(th.dim, da))

        ha = ease_out((self.t - 0.95) / 0.4) * out
        hint = "↑↓ choose   enter start   q quit"
        note = "nothing is deleted until you say so"
        c.text(x0, y0 + hint_y, hint, c.fade(th.faint, ha))
        if x0 + len(hint) + 3 + len(note) <= c.w - 1:
            c.text(x0 + len(hint) + 3, y0 + hint_y, note, c.fade(lerp(th.faint, th.dim, 0.5), ha))
        else:
            c.text(x0, y0 + hint_y + 1, note, c.fade(lerp(th.faint, th.dim, 0.5), ha))


# ------------------------------------------------------------------ actors

class Raccoon:
    W, H = 18, 15  # including the tail

    def __init__(self):
        self.pose = "down"
        self.look = False
        self.blink = 0.0
        self.next_blink = random.uniform(1.5, 3.5)
        self.tail_t = 0.0
        self.toss: float | None = None
        self.t = 0.0
        self.dx = 0.0      # pixel offsets for hops and entrances
        self.dy = 0.0
        self.squash = 0.0
        self.cheering = False

    TOSS = 0.34
    RELEASE = 0.13

    def start_toss(self) -> bool:
        if self.toss is not None:
            return False
        self.toss = 0.0
        return True

    def update(self, dt: float) -> bool:
        """Advance; returns True on the frame the paw lets go of an item."""
        self.t += dt
        self.tail_t += dt
        self.squash = max(0.0, self.squash - dt)
        if self.blink > 0:
            self.blink -= dt
        else:
            self.next_blink -= dt
            if self.next_blink <= 0:
                self.blink = 0.13
                self.next_blink = random.uniform(2.2, 5.0)
        released = False
        if self.toss is not None:
            before = self.toss
            self.toss += dt
            released = before < self.RELEASE <= self.toss
            if self.toss >= self.TOSS:
                self.toss = None
        if self.toss is not None:
            self.pose = "reach" if self.toss < 0.1 else "throw" if self.toss < 0.26 else "down"
        elif self.cheering:
            self.pose = "cheer" if (self.t * 3.2) % 2 < 1.2 else "throw"
        else:
            self.pose = "down"
        return released

    def paw(self, x: int, y: int) -> tuple[int, int]:
        dx, dy = S.PAW[self.pose]
        return x + 3 + dx + int(self.dx), y + 9 + dy + int(self.dy)

    def draw(self, c: Canvas, x: int, y: int, alpha: float = 1.0) -> None:
        x += int(round(self.dx))
        y += int(round(self.dy))
        P = S.PALETTE
        fast = self.toss is not None or self.cheering
        sway = (self.tail_t * (2.6 if fast else 1.1)) % 2 < 1
        c.sprite(S.TAIL_SWAY if sway else S.TAIL, x, y + 8, P, alpha)
        c.sprite(S.BODY, x + 3, y + 9, P, alpha)
        breathe = 1 if math.sin(self.t * 2.4) > 0.55 else 0
        head_y = y + (1 if self.squash > 0 else breathe)
        head = S.HEAD_BLINK if self.blink > 0 else S.HEAD_LOOK if self.look else S.HEAD
        c.sprite(head, x + 3, head_y, P, alpha)
        for dx, dy, col in S.ARMS[self.pose]:
            rgb = P[col]
            c.px(x + 3 + dx, y + 9 + dy, rgb if alpha >= 1 else c.fade(rgb, alpha))


class Bin:
    W = 14

    def __init__(self):
        self.lid_dy = 0.0     # pixels, negative is up
        self.lid_v = 0.0
        self.lid_hold: float | None = None  # target height while emptying
        self.dy = 0.0
        self.glow = 0.0

    def kick(self, strength: float = 1.0) -> None:
        if self.lid_dy > -2:
            self.lid_v = min(self.lid_v, -46 * strength)

    def update(self, dt: float) -> None:
        target = self.lid_hold if self.lid_hold is not None else 0.0
        k, damp = (260.0, 13.0) if self.lid_hold is None else (60.0, 9.0)
        for _ in range(2):  # two half-steps keep the spring stable at low frame rates
            h = dt / 2
            acc = -k * (self.lid_dy - target) - damp * self.lid_v
            self.lid_v += acc * h
            self.lid_dy += self.lid_v * h
        if self.lid_hold is None and self.lid_dy > 0:
            self.lid_dy, self.lid_v = 0.0, -self.lid_v * 0.25  # clank
        self.glow = max(0.0, self.glow - dt * 4)

    def mouth(self, x: int, y: int) -> tuple[int, int]:
        return x + 7, y - 1

    def draw(self, c: Canvas, x: int, y: int, alpha: float = 1.0) -> None:
        """(x, y) is the top-left of the bin body, in pixels."""
        y += int(round(self.dy))
        P = dict(S.PALETTE)
        if self.glow > 0:
            P["H"] = lerp(P["H"], (210, 255, 230), self.glow)
            P["R"] = lerp(P["R"], (210, 255, 230), self.glow)
        open_ = self.lid_dy < -1.5
        if open_:
            c.sprite(S.MOUTH, x, y - 2, P, alpha)
        c.sprite(S.BIN, x, y, P, alpha)
        lid_y = y - 4 + int(round(self.lid_dy))
        lid_x = x + int(round(-self.lid_dy * 0.3))
        c.sprite(S.LID, lid_x, lid_y, P, alpha)


class Token:
    """An item in flight from paw to bin."""

    def __init__(self, item, delay: float, jitter: int, start: tuple[int, int]):
        self.item = item
        self.start = start
        self.t = -delay
        self.dur = 0.5 + random.uniform(-0.04, 0.06)
        self.jitter = jitter
        self.kicked = False
        self.color = CATEGORY[item.category].color
        self.size = 3 if item.size >= 1e9 else 2


class Particle:
    __slots__ = ("x", "y", "vx", "vy", "life", "max", "color", "g")

    def __init__(self, x, y, vx, vy, life, color, g=40.0):
        self.x, self.y, self.vx, self.vy = x, y, vx, vy
        self.life = self.max = life
        self.color, self.g = color, g


# ------------------------------------------------------------------- stage

class Stage:
    def __init__(self, app: "App", level: int, scanner):
        self.app = app
        self.level = level
        self.scanner = scanner
        self.t = 0.0
        self.phase = "arrive"
        self.phase_t = 0.0
        self.phase_since = time.monotonic()
        self.can: list = []           # items that have landed in the can
        self.offers: list = []        # big things from the deep look; they start outside the can
        self.hold_until = 0.0         # keys can't confirm before this moment (just back from the list)
        self.pending: deque = deque()
        self.held: list = []
        self.flying: list[Token] = []
        self.particles: list[Particle] = []
        self.rac = Raccoon()
        self.bin = Bin()
        self.shown = 0.0              # counter value on screen
        self.pulse = 0.0
        self.bars: dict[str, float] = {}
        self.bar_alpha: dict[str, float] = {}
        self.ticker: deque = deque(maxlen=3)
        self.scan_done = False
        self.prompt = Choice(["Yes, empty it", "Look inside first", "Not now"])
        self.prompt_alpha = 0.0
        self.remover: Remover | None = None
        self.removed_seen = 0.0
        self.free = app.free_space()
        self.free_t = 0.0
        self.done_note: list[str] = []
        self.layout = None
        self.totals: dict[str, int] = {}
        self.bar_peak = 0.0          # bars are scaled to the biggest they've been, so they drain

    # ---- data
    def in_can(self) -> list:
        return [i for i in self.can + self.offers if not i.taken_out and not i.locked]

    def total(self) -> int:
        return sum(i.size for i in self.in_can())

    def pickable(self) -> list:
        """Big things the user may put in the can (whether or not they have)."""
        return [i for i in self.offers if not i.locked]

    def to_trash(self) -> list:
        """Picked things that can't be rebuilt: emptying moves them to the Trash."""
        return [i for i in self.in_can() if i.trash]

    def cat_totals(self) -> dict[str, int]:
        out: dict[str, int] = {}
        if self.remover is not None:
            gone = {id(i) for i in list(self.remover.done_items)}
            for i in self.in_can():
                out[i.category] = out.get(i.category, 0) + (0 if id(i) in gone else i.size)
            return out
        for i in self.in_can():
            out[i.category] = out.get(i.category, 0) + i.size
        return out

    def _drain_scanner(self) -> None:
        while True:
            try:
                kind, item = self.scanner.events.get_nowait()
            except Exception:
                return
            if kind == "done":
                self.scan_done = True
            elif kind == "held":
                self.held.append(item)
            elif kind in ("offer", "info"):
                self.offers.append(item)     # never tossed in: it waits beside the can
            else:
                self.pending.append(item)

    # ---- layout
    def compute_layout(self, w: int, h: int) -> dict:
        L = self._layout(w, h, 0)
        if L["scene"]:
            # Tall windows: centre the whole scene instead of leaving the bottom empty.
            bars = sum(1 for c in CATEGORIES if c.level <= self.level)
            need = L["list_row"] + bars + 10
            if h > need + 3:
                L = self._layout(w, h, (h - need) // 2)
        return L

    def _layout(self, w: int, h: int, oy: int) -> dict:
        cw = min(w - 4, 88)
        cx = (w - cw) // 2
        scene = w >= 56 and h >= 20
        tall = h >= 30
        top = (1 if tall else 0) + oy
        wide = cw >= 75
        roomy = not wide and h >= 40
        L = {"cw": cw, "cx": cx, "scene": scene, "top": top, "wide": wide,
             "peak": (10 if tall else 7) + (4 if roomy else 0), "sky": (top + 1) * 2}
        if not scene:
            L["counter_row"] = top + 2
            L["list_row"] = top + 4
            return L
        stage_rows = (11 if tall else 10) + (3 if roomy else 0)
        counter_rows = 0 if wide else 5
        stage_top = top + (2 if tall else 1) + counter_rows
        ground = stage_top + stage_rows
        L["ground"] = ground
        if not wide:
            L["sky"] = (stage_top - 1) * 2   # keep flying things off the counter above
        gap = 12
        pair_w = Raccoon.W + gap + Bin.W
        if wide:
            px0 = cx + 1
            L["counter_x"] = px0 + pair_w + 4
            L["counter_row"] = ground - 7
        else:
            px0 = cx + (cw - pair_w) // 2
            L["counter_x"] = None
            L["counter_row"] = top + 2
        L["rac_x"] = px0
        L["rac_y"] = ground * 2 - Raccoon.H
        L["bin_x"] = px0 + Raccoon.W + gap
        L["bin_y"] = ground * 2 - len(S.BIN)
        L["list_row"] = ground + (2 if tall else 1)
        return L

    # ---- update
    def update(self, dt: float) -> None:
        self.t += dt
        self.phase_t += dt
        self.free_t += dt
        if self.free_t > 4:
            self.free_t = 0
            self.free = self.app.free_space()
        L = self.layout = self.compute_layout(*self.app.size)
        self._drain_scanner()
        released = self.rac.update(dt)
        self.bin.update(dt)
        self.pulse = max(0.0, self.pulse - dt * 3)

        if self.phase == "arrive":
            p = self.phase_t
            self.bin.dy = -(1 - bounce(p / 0.75)) * (L.get("bin_y", 0) + 30) if L["scene"] else 0
            hop = clamp((p - 0.35) / 1.1)
            start = -(L.get("rac_x", 0) + Raccoon.W + 4)
            self.rac.dx = start * (1 - ease_in_out(hop))
            self.rac.dy = -abs(math.sin(hop * math.pi * 3)) * 5 * (1 - hop * 0.4)
            if hop >= 1:
                self.rac.dx = self.rac.dy = 0
                self.rac.squash = 0.12
                self.bin.dy = 0
                self._set("collect")
            if not L["scene"]:
                self._set("collect")

        elif self.phase == "collect":
            self._collect(dt, released)

        elif self.phase == "ready":
            self.prompt.update(dt)
            self.prompt_alpha = min(1.0, self.prompt_alpha + dt * 3.5)
            self.rac.look = (self.t % 6) > 4.5

        elif self.phase == "empty":
            self._emptying(dt)

        elif self.phase == "done":
            p = self.phase_t
            self.rac.dy = -abs(math.sin(clamp(p / 0.9) * math.pi * 2)) * 5
            if p > 1.6:
                self.rac.cheering = False

        # tokens and particles
        for tok in list(self.flying):
            tok.t += dt
            if not tok.kicked and tok.t > tok.dur * 0.62:
                tok.kicked = True
                self.bin.kick(1.0 if tok.size == 2 else 1.25)
            if tok.t >= tok.dur:
                self.flying.remove(tok)
                self._land(tok)
        for p in list(self.particles):
            p.life -= dt
            if p.life <= 0:
                self.particles.remove(p)
                continue
            p.vy += p.g * dt
            p.x += p.vx * dt
            p.y += p.vy * dt

        # bars ease toward their totals
        self.totals = self.cat_totals()
        for key, total in self.totals.items():
            self.bars[key] = approach(self.bars.get(key, 0.0), float(total), 7, dt)
            self.bar_alpha[key] = min(1.0, self.bar_alpha.get(key, 0.0) + dt * 4)
        for key in list(self.bars):
            target = float(self.totals.get(key, 0))
            if key not in self.totals:
                self.bars[key] = approach(self.bars[key], 0.0, 7, dt)
            if abs(self.bars[key] - target) < max(5e5, self.bar_peak * 0.002):
                self.bars[key] = target
        if self.bars:
            self.bar_peak = max(self.bar_peak, max(self.bars.values()))
        for row in self.ticker:
            row[1] += dt

        target = self._counter_target()
        self.shown = approach(self.shown, target, 6.5, dt)
        if abs(self.shown - target) < max(1e5, target * 0.0005):
            self.shown = target

    def _counter_target(self) -> float:
        if self.remover is not None:
            return self.remover.removed_bytes
        return float(self.total())

    def _set(self, phase: str) -> None:
        self.phase = phase
        self.phase_t = 0.0
        self.phase_since = time.monotonic()

    def _collect(self, dt: float, released: bool) -> None:
        L = self.layout
        if not L["scene"]:
            while self.pending:
                self._land_item(self.pending.popleft())
        else:
            if self.pending and self.rac.toss is None and len(self.flying) < 40:
                self.rac.start_toss()
            if released and self.pending:
                n = len(self.pending)
                if self.scan_done:
                    batch = max(1, math.ceil(n / 8))
                else:
                    batch = 1 if n < 4 else min(12, n // 3)
                start = self.rac.paw(L["rac_x"], L["rac_y"])
                for j in range(min(batch, n)):
                    item = self.pending.popleft()
                    self.flying.append(Token(item, delay=j * 0.035, jitter=random.randint(-2, 2), start=start))
            self.rac.look = not self.pending and not self.flying and (self.t % 3.4) > 2.2
        if self.scan_done and not self.pending and not self.flying and self.rac.toss is None:
            if self.phase_t > 0.3:
                self.rac.look = False
                if not self.can and not self.offers:
                    self._set("nothing")
                else:
                    self.can.sort(key=lambda i: (ORDER[i.category], -i.size))
                    self.offers.sort(key=lambda i: (ORDER[i.category], -i.size))
                    if not self.can:
                        self.prompt.selected = 1   # nothing to empty yet: start on "Look inside"
                    self._set("ready")

    def _land(self, tok: Token) -> None:
        self._land_item(tok.item)
        L = self.layout
        if L and L["scene"]:
            mx, my = self.bin.mouth(L["bin_x"], L["bin_y"])
            for _ in range(2 if tok.size == 2 else 4):
                self.particles.append(Particle(mx + random.uniform(-4, 4), my - 1, random.uniform(-10, 10),
                                               random.uniform(-22, -12), random.uniform(0.22, 0.36),
                                               tok.color, g=110))
            self.bin.glow = min(0.8, self.bin.glow + 0.3)

    def _land_item(self, item) -> None:
        self.can.append(item)
        self.ticker.append([item, 0.0])
        self.pulse = 1.0

    def _emptying(self, dt: float) -> None:
        r = self.remover
        L = self.layout
        delta = r.removed_bytes - self.removed_seen
        self.removed_seen = r.removed_bytes
        if L["scene"] and r.total:
            mx, my = self.bin.mouth(L["bin_x"], L["bin_y"])
            current = list(r.current)
            colors = [CATEGORY[i.category].color for i in (current or r.items[:1])] or [(200, 200, 200)]
            n = min(10, int(delta / max(1.0, r.total / 240)))
            if not r.finished.is_set() and random.random() < 0.4:
                n += 1
            for _ in range(n):
                self.particles.append(Particle(mx + random.uniform(-5, 5), my - 1, random.uniform(-16, 16),
                                               random.uniform(-44, -24), random.uniform(0.8, 1.5),
                                               random.choice(colors), g=22))
        if r.finished.is_set() and self.phase_t > 0.6:
            self.free = self.app.free_space()
            self.bin.lid_hold = None
            self.rac.cheering = True
            self._set("done")

    # ---- actions
    def key(self, k: str) -> None:
        if self.phase in ("arrive", "collect"):
            if k in ("q", "esc", "ctrl-c", "ctrl-d"):
                self.scanner.stop()
                self.app.finish(["Raccoon stopped looking. Nothing was deleted."])
            return
        if self.phase == "ready":
            if k in ("q", "esc", "ctrl-c", "ctrl-d"):
                self._leave_untouched()
                return
            self.prompt.key(k)
            if k in ("enter", "space") and self.phase_t > 0.6 and self.t >= self.hold_until:
                sel = self.prompt.selected
                if sel == 0 and k == "space":
                    return       # Space ticks things in the list; only Enter may empty the can
                if sel == 0 and not self.in_can():
                    self._leave_untouched()
                elif sel == 0:
                    self._start_empty()
                elif sel == 1:
                    self.app.show_inside(self)
                else:
                    self._leave_untouched()
            return
        if self.phase == "empty":
            if k in ("q", "esc", "ctrl-c", "ctrl-d") and self.remover:
                self.remover.stop.set()
            return
        # Ignore a key still held from the Enter that started it. Animation time moves at most
        # 0.1 s a frame, so on a slow terminal the clock on the wall ends the wait too.
        if self.phase in ("done", "nothing") and (self.phase_t > 0.5 or time.monotonic() - self.phase_since > 0.5):
            self._finish_done()

    def _leave_untouched(self) -> None:
        self.app.finish([f"Raccoon put everything back. Nothing was deleted "
                         f"({human(self.total())} could be freed)."])

    def _start_empty(self) -> None:
        self.remover = self.app.make_remover(self.in_can())
        self.removed_seen = 0.0
        self.bin.lid_hold = -8.0
        self.bin.lid_v = -60.0
        self.rac.cheering = True
        self.shown = 0.0
        self._set("empty")

    def _finish_done(self) -> None:
        r = self.remover
        lines = []
        if r is None:
            lines.append(f"Raccoon found nothing worth cleaning. Your {COMPUTER} is already tidy.")
        else:
            trashed = getattr(r, "trashed_bytes", 0.0)
            moved = len(getattr(r, "trashed_items", ()))
            gone = max(0.0, r.removed_bytes - trashed)     # what was really erased
            erased = len(r.done_items) - moved
            if erased or not moved:
                lines.append(f"Raccoon emptied the can: {human(gone)} removed "
                             f"({plural(erased, 'thing')}). {human(r.free_after)} free now.")
            if moved:
                lines.append(f"Moved {plural(moved, 'big thing')} ({human(trashed)}) to {THE_TRASH}. "
                             f"Empty {THE_TRASH} to get that space back.")
                # Finder's Put Back won't know these, so say where each one came from. (The
                # Recycle Bin and the Linux Trash remember, so Restore works there.)
                landed = list(getattr(r, "landed", ())) if MAC else []
                for item, where in landed[:30]:
                    lines.append(f"  {tilde(item.path, self.app.home)}  ->  {os.path.basename(where)} in the Trash")
                if len(landed) > 30:
                    lines.append(f"  and {len(landed) - 30} more")
            gained = r.free_after - r.free_before
            if MAC and gained < gone * 0.5 and gone > 1e9:
                lines.append("macOS may hold some of that space in local Time Machine snapshots "
                             "for a day or so before it shows up as free.")
            if r.failed:
                lines.append(f"Kept {plural(len(r.failed), 'thing')} it couldn't remove:")
                for item, why in r.failed[:12]:
                    lines.append(f"  {tilde(item.path, self.app.home)}  ({why})")
            handled = {id(i) for i in r.done_items} | {id(i) for i, _ in r.failed}
            left = [i for i in self.in_can() if id(i) not in handled]
            if left and r.stop.is_set():
                lines.append(f"Stopped early; {plural(len(left), 'thing')} stayed in place.")
        self.app.finish(lines)

    # ---- drawing
    def draw(self, c: Canvas) -> None:
        th = self.app.theme
        L = self.layout or self.compute_layout(c.w, c.h)
        cx, cw, top = L["cx"], L["cw"], L["top"]
        intro = ease_out(self.t / 0.5)

        # header
        x = c.text(cx, top, "raccoon", c.fade(th.accent, intro), bold=True)
        c.text(x, top, "  ·  " + LEVEL_NAMES[self.level], c.fade(th.dim, intro))
        free = f"{human(self.free)} free"
        c.text(cx + cw - len(free), top, free, c.fade(th.faint if self.phase != "done" else th.accent, intro))

        if L["scene"]:
            self._draw_scene(c, L, th)
        self._draw_counter(c, L, th)
        free_rows = c.h - L["list_row"]
        notes = []
        if self.phase in ("ready", "nothing"):
            for note in self._left_alone_note():
                notes += textwrap.wrap(note, L["cw"] - 2)
        footer = self._footer_rows(len(notes))
        if free_rows - footer < 2 and notes:
            notes, footer = [], self._footer_rows(0)   # the prompt matters more than the notes
        y = self._draw_bars(c, L, th, max(0, free_rows - footer))
        self._draw_footer(c, L, th, y, notes)

    def _footer_rows(self, notes: int) -> int:
        if self.phase in ("arrive", "collect"):
            return 7
        if self.phase == "ready":
            return 7 + (notes + 1 if notes else 0)
        if self.phase == "empty":
            return 2
        return 6 + notes

    def _draw_scene(self, c: Canvas, L: dict, th: Theme) -> None:
        g = L["ground"]
        a = ease_out(self.t / 0.6)
        c.text(L["cx"], g, "─" * L["cw"], c.fade(th.faint, a * 0.8))
        self.bin.draw(c, L["bin_x"], L["bin_y"])
        self.rac.draw(c, L["rac_x"], L["rac_y"])
        # flying tokens follow an arc from the paw to the mouth; nothing flies over the header
        sky = L["sky"]
        mx, my = self.bin.mouth(L["bin_x"], L["bin_y"])
        for tok in self.flying:
            if tok.t < 0:
                continue
            sx, sy = tok.start
            for trail, fade in ((0.0, 1.0), (0.05, 0.45), (0.1, 0.2)):
                p = clamp((tok.t - trail) / tok.dur)
                if p <= 0:
                    continue
                ex = mx + tok.jitter
                x = sx + (ex - sx) * ease_in_out(p * 0.9 + 0.1 * p * p)
                peak = L["peak"] + abs(tok.jitter)
                y = sy + (my - sy) * p - 4 * peak * p * (1 - p)
                ix, iy = int(round(x)), int(round(y))
                if iy - tok.size < sky:
                    continue
                if trail:
                    c.px(ix, iy, c.fade(tok.color, fade * 0.8))
                    continue
                s = tok.size
                shade = lerp(tok.color, (0, 0, 0), 0.35)
                for dx in range(s):
                    for dy in range(s):
                        col = shade if (dx == s - 1 or dy == s - 1) and s > 2 else tok.color
                        c.px(ix + dx - s // 2, iy + dy - s // 2, col)
                c.px(ix - s // 2, iy - s // 2, lerp(tok.color, (255, 255, 255), 0.45))
        for p in self.particles:
            if p.y < sky:
                continue
            k = p.life / p.max
            col = lerp(p.color, (255, 255, 255), 0.5) if k < 0.25 and int(p.life * 30) % 2 else p.color
            c.px(int(round(p.x)), int(round(p.y)), c.fade(col, min(1.0, k * 1.6)))

    def _draw_counter(self, c: Canvas, L: dict, th: Theme) -> None:
        a = ease_out((self.t - 0.4) / 0.5)
        if a <= 0:
            return
        emptying = self.remover is not None
        value = counter_text(self.shown)
        if emptying:
            sub = "removed" if self.phase == "done" else "removing…"
            if self.phase == "done" and getattr(self.remover, "trashed_bytes", 0.0):
                sub = "cleared out"           # some of it is in the Trash, not gone
            note = f"of {human(self.remover.total)}"
        else:
            sub = "in the can"
            n = len(self.in_can())
            note = plural(n, "thing") if n else "empty, for now"
        topc = th.accent2
        botc = th.accent
        if L["scene"] and L["counter_x"] is not None:
            x, row = L["counter_x"], L["counter_row"]
        else:
            x = L["cx"] + (L["cw"] - max(S.text_width(value), 14)) // 2 if L["scene"] else L["cx"]
            row = L["counter_row"]
        if L["scene"] and L["counter_x"] is not None:
            big_text(c, x, row * 2, value, c.fade(topc, a), c.fade(botc, a), glow=self.pulse * 0.5)
            c.text(x, row + 3, sub, c.fade(th.text, a))
            c.text(x, row + 4, note, c.fade(th.dim, a))
        elif L["scene"]:
            line = f"{sub} · {note}"
            bx = L["cx"] + (L["cw"] - S.text_width(value)) // 2
            big_text(c, bx, row * 2, value, c.fade(topc, a), c.fade(botc, a), glow=self.pulse * 0.5)
            c.text(L["cx"] + (L["cw"] - len(line)) // 2, row + 3, line, c.fade(th.dim, a))
        else:
            xx = c.text(x, row, value, c.fade(th.accent, a), bold=True)
            c.text(xx + 1, row, sub + " · " + note, c.fade(th.dim, a))

    def _draw_bars(self, c: Canvas, L: dict, th: Theme, room: int) -> int:
        y = L["list_row"]
        cx, cw = L["cx"], L["cw"]
        keys = [cat.key for cat in CATEGORIES if cat.key in self.bars]
        if not keys or room <= 0:
            return y
        if len(keys) > room:
            keys = sorted(keys, key=lambda k: -self.bars.get(k, 0))[:room]
            keys.sort(key=lambda k: ORDER[k])
        biggest = self.bar_peak or 1
        label_w = 25
        bar_w = max(6, cw - label_w - 14)
        for k in keys:
            cat = CATEGORY[k]
            v = self.bars.get(k, 0.0)
            a = self.bar_alpha.get(k, 0.0)
            c.text(cx + 1, y, "●", c.fade(cat.color, a))
            c.text(cx + 3, y, fit(cat.title, label_w - 2), c.fade(th.text, a))
            frac = v / biggest
            eighths = int(round(frac * bar_w * 8))
            full, part = divmod(eighths, 8)
            bar = "█" * full + (" ▏▎▍▌▋▊▉"[part] if part else "")
            c.text(cx + label_w + 1, y, "·" * bar_w, c.fade(th.faint, a * 0.6))
            c.text(cx + label_w + 1, y, bar, c.fade(cat.color, a))
            if v >= 1:
                c.text(cx + cw - len(human(v)), y, human(v), c.fade(th.dim, a))
            else:
                done = self.remover is not None
                word = "cleared" if done else "taken out"
                if done and k == "big":
                    word = "in the bin" if WINDOWS else "in the Trash"     # moved, not erased
                c.text(cx + cw - len(word), y, word, c.fade(th.accent if done else th.faint, a))
            y += 1
        return y

    def _draw_footer(self, c: Canvas, L: dict, th: Theme, y: int, notes: list[str]) -> None:
        cx, cw = L["cx"], L["cw"]
        if y > L["list_row"]:
            y += 1
        if self.phase in ("arrive", "collect"):
            rows = list(self.ticker)
            for i, (item, age) in enumerate(rows):
                fresh = clamp(1 - age / 2.5)
                rank = len(rows) - 1 - i
                a = (0.45 + 0.55 * fresh) * (1 - rank * 0.28)
                cat = CATEGORY[item.category]
                size = f"+ {human(item.size)}"
                c.text(cx + 1, y + i, f"{size:>10}", c.fade(cat.color, a))
                c.text(cx + 13, y + i, fit(clean(item.label), cw - 14), c.fade(th.text, a))
            y += max(3, len(rows)) + 1
            spin = SPIN[int(self.t * 12) % len(SPIN)]
            where = self.scanner.where if not self.scan_done else ""
            verb = getattr(self.scanner, "verb", "looking in")
            msg = f"{verb} {fit_path(clean(where), cw - 22)}" if where else "packing up…"
            if self.phase == "arrive":
                msg = "on its way…"
            c.text(cx + 1, y, spin, th.accent)
            c.text(cx + 3, y, msg, th.dim)
            c.text(cx + cw - 6, y, "q quit", th.faint)
            return

        if self.phase == "ready":
            a = self.prompt_alpha
            for line in notes:
                c.text(cx + 1, y, fit(line, cw - 1), c.fade(th.dim, a))
                y += 1
            if notes:
                y += 1
            total = human(self.total())
            picked = self.to_trash()
            offered = self.pickable()
            c.text(cx + 1, y, "Empty the can?", c.fade(th.text, a), bold=True)
            consequence = "Deletes it for good. It all rebuilds or re-downloads when needed."
            frees = f"frees about {total}"
            if picked:
                consequence = (f"Clutter is deleted for good. {'Picked things' if WINDOWS else 'Big things you picked'} "
                               f"go to {THE_TRASH}.")     # "Recycle Bin" is longer: keep it on one line
                rebuilt = self.total() - sum(i.size for i in picked)
                frees = (f"frees about {human(rebuilt)}, and {human(sum(i.size for i in picked))} "
                         f"more once you empty {THE_TRASH}")
            look = "see what's in there, take anything out"
            if offered:
                look = f"pick from {human(sum(i.size for i in offered))} of big things, take anything out"
            c.text(cx + 17, y, fit(consequence, cw - 17), c.fade(th.faint, a))
            self.prompt.draw(c, cx + 1, y + 1, th, a, notes=[frees, look, "leave everything as it is"],
                             note_x=cx + 24, right=cx + cw)
            c.text(cx + 1, y + 5, "↑↓ choose   enter confirm   q quit", c.fade(th.faint, a))
            return

        if self.phase == "empty":
            r = self.remover
            spin = SPIN[int(self.t * 12) % len(SPIN)]
            current = list(r.current)
            cur = current[0].label if current else "finishing up"
            c.text(cx + 1, y, spin, th.accent)
            c.text(cx + 3, y, fit(f"removing {clean(cur)}", cw - 22), th.dim)
            c.text(cx + cw - 16, y, "q stop safely", th.faint)
            return

        if self.phase == "done":
            r = self.remover
            a = ease_out(self.phase_t / 0.6)
            trashed = getattr(r, "trashed_bytes", 0.0)
            gone = max(0.0, r.removed_bytes - trashed)
            msg = f"All clean. {human(gone)} gone, {human(self.free)} free now."
            if trashed and gone < 1:
                msg = f"Done. {human(trashed)} moved to {THE_TRASH}."
            if r.stop.is_set():
                msg = f"Stopped. {human(r.removed_bytes)} removed; the rest stayed put."
            c.text(cx + 1, y, msg, c.fade(th.accent, a), bold=True)
            row = y + 1
            if trashed:
                note = (f"{human(trashed)} more is in {THE_TRASH}. Empty {THE_TRASH} to free it."
                        if gone >= 1 else f"Empty {THE_TRASH} to get that space back.")
                c.text(cx + 1, row, fit(note, cw - 1), c.fade(th.text, a))
                row += 1
            if r.failed:
                c.text(cx + 1, row, f"{plural(len(r.failed), 'thing')} couldn't be removed; "
                       "they're listed when you leave.", c.fade(th.gold, a))
                row += 1
            c.text(cx + 1, max(row + 1, y + 3), "press any key to leave", c.fade(th.faint, a))
            return

        if self.phase == "nothing":
            a = ease_out(self.phase_t / 0.6)
            c.text(cx + 1, y, f"Nothing worth cleaning here. Your {COMPUTER} is already tidy.", c.fade(th.text, a), bold=True)
            for i, line in enumerate(notes):
                c.text(cx + 1, y + 1 + i, fit(line, cw - 1), c.fade(th.dim, a))
            c.text(cx + 1, y + 4, "press any key to leave", c.fade(th.faint, a))

    def _left_alone_note(self) -> list[str]:
        out = []
        offered = self.pickable()
        if offered:
            out.append(f"Also found {plural(len(offered), 'big thing')} ({human(sum(i.size for i in offered))}) "
                       "that only you can judge. They aren't in the can: look inside to pick any.")
        if self.held:
            apps = []
            for i in sorted(self.held, key=lambda i: -i.size):
                if i.held_by not in apps:
                    apps.append(i.held_by)
            names = ", ".join(apps[:3]) + (f" and {len(apps) - 3} more" if len(apps) > 3 else "")
            out.append(f"Left alone: {human(sum(i.size for i in self.held))} that open apps are using "
                       f"({names}). Quit them and run Raccoon again to include it.")
        skipped = getattr(self.scanner, "active_skipped", 0)
        if skipped:
            out.append(f"Also skipped {plural(skipped, 'build folder')} in projects you've worked on "
                       "lately or that installed tools run from.")
        errors = getattr(self.scanner, "errors", [])
        if errors:
            out.append(f"Couldn't check everything ({plural(len(errors), 'problem')}); "
                       "they're listed when you leave.")
        return out


# ------------------------------------------------------------- inside view

class Inside:
    """A list of everything in the can; take things out with space.

    After a deep look it also lists the big things waiting beside the can. Those
    go in one at a time, and the ones only shown for information can't go in at all.
    """

    def __init__(self, app: "App", stage: Stage):
        self.app = app
        self.stage = stage
        self.t = 0.0
        self.rows: list = []
        for cat in CATEGORIES:
            group = [i for i in stage.can + stage.offers if i.category == cat.key]
            if group:
                self.rows.append(("cat", cat, group))
                self.rows += [("item", i, None) for i in group]
        self.cursor = 1 if len(self.rows) > 1 else 0
        self.scroll = 0
        self.glow = 0.0
        self.nudge = 0.0             # flashes the explanation when space can't do anything

    def key(self, k: str) -> None:
        n = len(self.rows)
        if k in ("up", "k"):
            self.cursor = max(0, self.cursor - 1)
        elif k in ("down", "j"):
            self.cursor = min(n - 1, self.cursor + 1)
        elif k == "pgup":
            self.cursor = max(0, self.cursor - 10)
        elif k == "pgdn":
            self.cursor = min(n - 1, self.cursor + 10)
        elif k == "home":
            self.cursor = 0
        elif k == "end":
            self.cursor = n - 1
        elif k in ("space", "x"):
            kind, obj, group = self.rows[self.cursor]
            if kind == "item":
                if obj.locked:
                    self.nudge = 1.0         # only here so you know where the space went
                else:
                    obj.taken_out = not obj.taken_out
            elif obj.key in ("big", "elsewhere"):
                self.nudge = 1.0             # things that can't be rebuilt go in one at a time
            else:
                put_back = all(i.taken_out for i in group)
                for i in group:
                    i.taken_out = not put_back
        elif k == "b":
            # Straight to the big things, which sit below everything that's in the can.
            for i, (kind, obj, _) in enumerate(self.rows):
                if kind == "cat" and obj.key == "big":
                    self.cursor = min(n - 1, i + 1)
                    self.scroll = i
                    break
        elif k == "o":
            kind, obj, group = self.rows[self.cursor]
            path = obj.path if kind == "item" else (group[0].path if group else None)
            if path:
                try:
                    reveal(path)
                except OSError:
                    pass
        elif k in ("enter", "esc", "q", "left", "backspace", "ctrl-c"):
            self.stage.prompt.selected = 0
            self.app.back_to_stage()

    def update(self, dt: float) -> None:
        self.t += dt
        self.nudge = max(0.0, self.nudge - dt * 1.6)

    def draw(self, c: Canvas) -> None:
        th = self.app.theme
        st = self.stage
        cw = min(c.w - 4, 100)
        cx = (c.w - cw) // 2
        top = 1 if c.h >= 20 else 0
        x = c.text(cx, top, "raccoon", th.accent, bold=True)
        c.text(x, top, "  ·  what's in the can", th.dim)
        n = len(st.in_can())
        summary = f"{human(st.total())} · {plural(n, 'thing')}"
        c.text(cx + cw - len(summary), top, summary, th.text, bold=True)

        list_top = top + 2
        detail_rows = 5
        visible = max(3, c.h - list_top - detail_rows - 1)
        if self.cursor < self.scroll:
            self.scroll = self.cursor
        elif self.cursor >= self.scroll + visible:
            self.scroll = self.cursor - visible + 1
        for vi, (kind, obj, group) in enumerate(self.rows[self.scroll:self.scroll + visible]):
            i = self.scroll + vi
            y = list_top + vi
            a = ease_out((self.t - vi * 0.012) / 0.25)
            sel = i == self.cursor
            if sel:
                c.text(cx, y, "›", c.fade(th.accent, a), bold=True)
            if kind == "cat":
                inside = [g for g in group if not g.taken_out and not g.locked]
                c.text(cx + 2, y, "●", c.fade(obj.color, a))
                c.text(cx + 4, y, obj.title, c.fade(th.text, a), bold=True)
                if obj.key == "big":
                    # Nothing here is in the can by default, so show what's on offer.
                    size = human(sum(g.size for g in group))
                    note = f"{len(inside)} of {len(group)} picked" if inside else "none picked"
                elif obj.key == "elsewhere":
                    size = human(sum(g.size for g in group))
                    note = "not Raccoon's to touch"
                else:
                    size = human(sum(g.size for g in inside))
                    note = (f"{len(inside)} of {len(group)}" if len(inside) != len(group)
                            else plural(len(group), "thing"))
                c.text(cx + cw - len(size), y, size, c.fade(th.text, a), bold=True)
                c.text(cx + cw - len(size) - len(note) - 3, y, note, c.fade(th.faint, a))
                continue
            item = obj
            out = item.taken_out
            age = (f"untouched {plural(int(item.idle_days), 'day')}"
                   if item.idle_days is not None and (not item.trash or item.idle_days >= 1) else "")
            if item.locked:
                mark, mcol = "–", th.faint
                col = th.dim if sel else lerp(th.dim, th.faint, 0.5)
                right = "left alone"
            elif item.trash:
                # Waiting beside the can until picked; never dimmed like something taken out.
                mark, mcol = ("·", th.faint) if out else ("✓", obj_color(item))
                col = th.text if sel else lerp(th.text, th.dim, 0.35)
                right = age if out else f"to {THE_TRASH}"
            else:
                mark, mcol = ("·", th.faint) if out else ("✓", obj_color(item))
                col = th.faint if out else (th.text if sel else lerp(th.text, th.dim, 0.35))
                right = "taken out" if out else age
            c.text(cx + 4, y, mark, c.fade(mcol, a), bold=not out)
            size = human(item.size)
            label_w = cw - 8 - len(size) - (len(right) + 3 if right else 0)
            c.text(cx + 6, y, fit(clean(item.label), label_w), c.fade(col, a))
            if right:
                c.text(cx + cw - len(size) - 3 - len(right), y, right, c.fade(th.faint, a))
            c.text(cx + cw - len(size), y, size, c.fade(th.faint if out else th.dim, a))
        if self.scroll > 0:
            c.text(cx + cw // 2, list_top - 1, "▲", th.faint)
        if self.scroll + visible < len(self.rows):
            c.text(cx + cw // 2, list_top + visible, "▼", th.faint)

        # details for the highlighted row
        dy = c.h - detail_rows
        c.text(cx, dy - 1, "─" * cw, th.faint)
        kind, obj, group = self.rows[self.cursor]
        flash = lerp(th.dim, th.accent2, self.nudge)   # brightens when space had nothing to do
        jump = "b big things   " if st.pickable() else ""
        hint = f"↑↓ move   space take out / put back   {jump}o {SHOW}   enter done"
        if kind == "item":
            c.text(cx, dy, fit_path(clean(tilde(obj.path, self.app.home)), cw), th.text)
            why = obj.reason + (" (only its contents; the folder stays)" if obj.keep_root else "")
            if obj.locked:
                why += " Shown so you know where the space is; it can't go in the can."
            elif obj.trash:
                why += (f" In the can: emptying moves it to {THE_TRASH}." if not obj.taken_out
                        else f" Space puts it in the can; from there it goes to {THE_TRASH}, not the shredder.")
                hint = f"↑↓ move   space put in the can / take out   {jump}o {SHOW}   enter done"
            for j, line in enumerate(textwrap.wrap(why, cw)[:2]):
                c.text(cx, dy + 1 + j, line, flash if obj.locked else th.dim)
        else:
            c.text(cx, dy, f"{obj.title}: {plural(len(group), 'thing')}, {human(sum(g.size for g in group))}",
                   th.text)
            if obj.key == "big":
                c.text(cx, dy + 1, fit("None of these rebuild themselves, so none start in the can. "
                                       "Pick them one at a time with Space.", cw), flash)
                c.text(cx, dy + 2, fit(f"Picked ones are moved to {THE_TRASH}, so you can still change "
                                       "your mind.", cw), th.dim)
            elif obj.key == "elsewhere":
                c.text(cx, dy + 1, fit("Where the rest of your space is. Raccoon never touches these; "
                                       f"o shows one in {FILE_MANAGER}.", cw), flash)
            else:
                c.text(cx, dy + 1, "Space takes the whole group out (or puts it back).", th.dim)
        c.text(cx, c.h - 1, fit(hint, cw), th.faint)


def obj_color(item) -> tuple:
    return CATEGORY[item.category].color


# --------------------------------------------------------------------- app

class App:
    def __init__(self, home: str, theme: Theme, level: int | None = None, make_scanner=None,
                 make_remover=None, demo: bool = False):
        self.home = home
        self.demo = demo
        self.theme = theme
        self.size = (80, 24)
        self.done = False
        self.summary: list[str] = []
        self.make_scanner = make_scanner or (lambda lvl: Scanner(home, lvl, running=RunningApps()).start())
        if make_remover is None and demo:
            from .demo import DemoRemover
            make_remover = lambda items: DemoRemover(items, home).start()  # noqa: E731
        self.make_remover = make_remover or (lambda items: Remover(items, home).start())
        self.stage: Stage | None = None
        self.level = level
        self.screen = Ask(self) if level is None else None
        if level is not None:
            self.begin(level)
            self.show_stage()

    def free_space(self) -> float:
        """Free space on the home volume; in demo mode, as if the can were really emptied."""
        free = free_space(self.home)
        if self.demo and self.stage is not None and self.stage.remover is not None:
            r = self.stage.remover
            free += r.removed_bytes - getattr(r, "trashed_bytes", 0.0)   # the Trash still takes space
        return free

    def begin(self, level: int) -> None:
        """Start looking as soon as the question is answered."""
        self.level = level
        self.stage = Stage(self, level, self.make_scanner(level))

    def show_stage(self) -> None:
        self.screen = self.stage

    def show_inside(self, stage: Stage) -> None:
        self.screen = Inside(self, stage)

    def back_to_stage(self) -> None:
        self.screen = self.stage
        # The list hands back with "Yes, empty it" highlighted. A key still on its way
        # from the list must not land there and empty the can.
        self.stage.hold_until = self.stage.t + 0.6

    def finish(self, lines: list[str]) -> None:
        errors = getattr(self.stage.scanner, "errors", []) if self.stage is not None else []
        if errors:
            lines = lines + ["Some places couldn't be checked:"] + [f"  {e}" for e in errors[:8]]
        self.summary = lines
        self.done = True
        if self.stage is not None and self.stage.remover is None:
            self.stage.scanner.stop()

    def key(self, k: str) -> None:
        self.screen.key(k)

    def update(self, dt: float) -> None:
        self.screen.update(dt)
        if self.stage is not None and self.screen is not self.stage:
            # The scan keeps flowing in while the question fades out.
            self.stage._drain_scanner()

    def draw(self, c: Canvas) -> None:
        self.screen.draw(c)


def run(home: str, level: int | None = None, demo: bool = False) -> int:
    from .term import Terminal

    app = None
    with Terminal() as term:
        theme = Theme(term.bg)
        enc = Encoder(term.truecolor)
        app = App(home, theme, level, demo=demo)
        try:
            fps = min(120, max(10, int(os.environ.get("RACCOON_FPS", FPS))))
        except ValueError:
            fps = FPS
        frame = 1.0 / fps
        last = time.monotonic()
        while not app.done:
            try:
                now = time.monotonic()
                dt = min(0.1, now - last)
                last = now
                w, h = term.size()
                app.size = (w, h)
                if term.redraw:
                    enc.invalidate()
                    term.redraw = False
                app.update(dt)
                canvas = Canvas(w, h, theme.bg)
                app.draw(canvas)
                term.write("\033[?2026h" + enc.frame(canvas) + "\033[?2026l")
                spent = time.monotonic() - now
                for k in term.keys(max(0.0, frame - spent)):
                    app.key(k)
                    if app.done:
                        break
            except KeyboardInterrupt:
                enc.invalidate()
                app.key("ctrl-c")
        # Let an in-flight delete finish its current items rather than abandon them midway.
        stage = app.stage
        if stage and stage.remover and not stage.remover.finished.is_set():
            stage.remover.stop.set()
            stage.remover.finished.wait()
    for line in app.summary:
        print(line)
    return 0
