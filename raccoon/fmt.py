"""Text helpers: sizes, paths, and terminal-safe strings."""
from __future__ import annotations

import os
import unicodedata


def human(n: float) -> str:
    """Decimal units, matching what Finder and About This Mac report."""
    n = max(0, n)
    if n < 1000:
        return f"{int(n)} bytes" if n != 1 else "1 byte"
    for unit in ("KB", "MB", "GB", "TB"):
        n /= 1000
        if n < 999.5 or unit == "TB":
            if n >= 99.95 or (unit in ("KB", "MB") and n >= 9.95):
                return f"{n:.0f} {unit}"
            return f"{n:.1f} {unit}"
    return f"{n:.1f} TB"  # pragma: no cover


def plural(n: int, one: str, many: str | None = None) -> str:
    return f"{n:,} {one if n == 1 else (many or one + 's')}"


def ago(days: float | None) -> str:
    if days is None:
        return ""
    d = int(days)
    if d < 1:
        return "today"
    if d == 1:
        return "yesterday"
    if d < 60:
        return f"{d} days ago"
    if d < 730:
        return f"{d // 30} months ago"
    return f"{d // 365} years ago"


def clean(text: object) -> str:
    """Make filenames safe for a cell grid.

    macOS stores names decomposed (NFD); compose them so accents occupy one cell.
    Control characters (including escape sequences hidden in filenames) and wide
    glyphs that would break column alignment are replaced.
    """
    s = unicodedata.normalize("NFC", str(text))
    out = []
    for ch in s:
        cat = unicodedata.category(ch)
        if cat in ("Cc", "Cf", "Cs", "Co", "Zl", "Zp"):
            out.append("?")
        elif cat.startswith("M"):
            continue
        elif unicodedata.east_asian_width(ch) in ("W", "F"):
            out.append("?")
        else:
            out.append(ch)
    return "".join(out)


def tilde(path: str, home: str) -> str:
    if path == home:
        return "~"
    for sep in {"/", os.sep}:
        if path.startswith(home + sep):
            return "~" + path[len(home):]
    return path


def fit(text: str, width: int) -> str:
    """Truncate at the end with an ellipsis."""
    if width <= 0:
        return ""
    if len(text) <= width:
        return text
    if width == 1:
        return "…"
    return text[: width - 1] + "…"


def fit_path(text: str, width: int) -> str:
    """Truncate in the middle, keeping the start and the file or folder name."""
    if width <= 0:
        return ""
    if len(text) <= width:
        return text
    if width < 8:
        return fit(text, width)
    tail = max(4, (width * 3) // 5)
    head = width - tail - 1
    return text[:head] + "…" + text[-tail:]
