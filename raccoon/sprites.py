"""Pixel art. One character per pixel; '.' is transparent.

Each terminal cell holds two vertical pixels (via half blocks), so a sprite
`w` pixels wide and `h` tall occupies w columns and h/2 rows.
"""
from __future__ import annotations

PALETTE = {
    "k": (28, 29, 36),      # mask, eyes, nose
    "d": (88, 92, 106),     # ears, paws, tail rings
    "g": (140, 145, 158),   # fur
    "l": (190, 194, 203),   # belly
    "w": (238, 236, 228),   # face markings
    "e": (250, 250, 250),   # eye shine
    "p": (226, 148, 160),   # inner ear
    "n": (20, 20, 24),      # nose
    # bin
    "B": (40, 92, 70),      # dark green
    "M": (72, 150, 108),    # green
    "H": (128, 205, 160),   # highlight
    "I": (16, 30, 26),      # inside of the bin
    "R": (98, 178, 132),    # rim
}

HEAD = [
    ".dd.......dd.",
    "dpdd.....ddpd",
    "dggggdddggggd",
    "gwwwggdggwwwg",
    "gkkkkgdgkkkkg",
    "kkekkkdkkkekk",
    "kkkkkwwwkkkkk",
    ".wwwwwnwwwww.",
    "..wwwwwwwww..",
]
HEAD_BLINK = HEAD[:5] + [
    "kkkkkkdkkkkkk",
] + HEAD[6:]
HEAD_LOOK = HEAD[:5] + [
    "kkkekkdkkkkek",
] + HEAD[6:]

BODY = [
    "...ggggggg...",
    "..gglllllgg..",
    "..glllllllg..",
    "..glllllllg..",
    "..gglllllgg..",
    ".ddgg...ggdd.",
]
# Arms are overlays relative to the body origin, so poses compose freely.
# (dx, dy, colour); negative dy reaches up beside the head.
ARMS = {
    "down": [(1, 1, "g"), (1, 2, "g"), (1, 3, "d"), (11, 1, "g"), (11, 2, "g"), (11, 3, "d")],
    "reach": [(1, 1, "g"), (1, 2, "g"), (1, 3, "d"),
              (11, 1, "g"), (12, 1, "g"), (13, 1, "g"), (14, 1, "d"), (14, 0, "d")],
    "throw": [(1, 1, "g"), (1, 2, "g"), (1, 3, "d"),
              (11, 0, "g"), (12, -1, "g"), (12, -2, "g"), (13, -3, "g"), (13, -4, "d"), (14, -4, "d")],
    "cheer": [(1, 0, "g"), (0, -1, "g"), (0, -2, "g"), (-1, -3, "g"), (-1, -4, "d"), (-2, -4, "d"),
              (11, 0, "g"), (12, -1, "g"), (12, -2, "g"), (13, -3, "g"), (13, -4, "d"), (14, -4, "d")],
}
# Where an item sits in the paw for each pose (relative to body origin).
PAW = {"down": (11, 3), "reach": (15, 0), "throw": (14, -6), "cheer": (14, -6)}

TAIL = [
    "..dd",
    ".dgg",
    "dddd",
    "ggg.",
    "ddd.",
    "gg..",
    ".dd.",
]
TAIL_SWAY = [
    ".dd.",
    "dgg.",
    "dddd",
    ".ggg",
    ".ddd",
    "..gg",
    "..dd",
]

LID = [
    ".....BBBB.....",
    ".....B..B.....",
    ".RRRRRRRRRRRR.",
    "BMMMMMMMMMMMMB",
]
BIN = [
    ".BBBBBBBBBBBB.",
    ".BHMMHMMHMMHB.",
    ".BHMMHMMHMMHB.",
    ".BHMMHMMHMMHB.",
    "..BHMHMMHMHB..",
    "..BHMHMMHMHB..",
    "..BHMHMMHMHB..",
    "..BHMHMMHMHB..",
    "...BHMMMMHB...",
    "...BHMMMMHB...",
    "...BBBBBBBB...",
]
# Shown above the bin while the lid is off: the rim and the dark inside.
MOUTH = [
    ".RRRRRRRRRRRR.",
    "RIIIIIIIIIIIIR",
]

# A 3x5 font for the big counter.
FONT = {
    "0": ["###", "#.#", "#.#", "#.#", "###"],
    "1": [".#.", "##.", ".#.", ".#.", "###"],
    "2": ["###", "..#", "###", "#..", "###"],
    "3": ["###", "..#", ".##", "..#", "###"],
    "4": ["#.#", "#.#", "###", "..#", "..#"],
    "5": ["###", "#..", "###", "..#", "###"],
    "6": ["###", "#..", "###", "#.#", "###"],
    "7": ["###", "..#", ".#.", ".#.", ".#."],
    "8": ["###", "#.#", "###", "#.#", "###"],
    "9": ["###", "#.#", "###", "..#", "###"],
    ".": [".", ".", ".", ".", "#"],
    ",": [".", ".", ".", "#", "#"],
    "G": ["###", "#..", "#.#", "#.#", "###"],
    "B": ["##.", "#.#", "##.", "#.#", "##."],
    "M": ["#...#", "##.##", "#.#.#", "#...#", "#...#"],
    "K": ["#.#", "#.#", "##.", "#.#", "#.#"],
    "T": ["###", ".#.", ".#.", ".#.", ".#."],
    " ": ["..", "..", "..", "..", ".."],
}


def text_width(s: str) -> int:
    return sum(len(FONT.get(c, FONT[" "])[0]) + 1 for c in s) - 1 if s else 0
