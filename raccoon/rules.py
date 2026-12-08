"""What Raccoon may put in the can, and why.

Every rule here targets something that is rebuilt or re-downloaded on demand:
caches, logs, build output, installed dependencies, and leftover installers.
Raccoon never puts documents, photos, source code or app data in the can by
itself. The deepest level also lists big things for you to judge (see big.py);
those stay out of the can unless you pick them, and go to the Trash.
"""
from __future__ import annotations

import os
import plistlib
import re
import stat
import subprocess
import threading
import time
from dataclasses import dataclass, field
from typing import Iterator

from . import system
from .fmt import ago, tilde
from .system import LINUX, MAC, WINDOWS, is_link, walk_into

DAY = 86400.0
QUICK, DEV, ALL, DEEP = 1, 2, 3, 4


@dataclass(frozen=True)
class Category:
    key: str
    title: str
    level: int
    color: tuple


CATEGORIES = [
    Category("app-caches", "App caches", QUICK, (110, 190, 235)),
    Category("logs", "Logs", QUICK, (170, 155, 235)),
    Category("dev-caches", "Developer caches", DEV, (90, 205, 190)),
    Category("xcode", "Xcode leftovers", DEV, (95, 150, 240)),
    Category("deps", "Project dependencies", DEV, (235, 125, 165)),
    Category("builds", "Build output", DEV, (240, 165, 90)),
    Category("downloads", "Old installers", ALL, (235, 205, 95)),
    Category("models", "AI model downloads", ALL, (200, 130, 235)),
    Category("other-caches", "Other tool caches", ALL, (150, 170, 190)),
    # Found by the deep look (big.py). Never in the can unless you pick them.
    Category("big", "Big things · your call", DEEP, (240, 122, 104)),
    Category("elsewhere", "Also big · left alone", DEEP, (128, 134, 146)),
]
CATEGORY = {c.key: c for c in CATEGORIES}
ORDER = {c.key: i for i, c in enumerate(CATEGORIES)}

# How long a project must sit untouched before its dependencies are fair game, and how
# long build output must go without being rebuilt.
IDLE_DAYS = {DEV: 14, ALL: 3, DEEP: 3}
# Test output is only ever looked at right after a run.
TEST_IDLE_DAYS = 1


@dataclass
class Item:
    path: str
    category: str
    label: str
    reason: str
    keep_root: bool = False          # empty the folder, leave the folder itself
    idle_days: float | None = None
    held_by: str | None = None       # an open app is using it: left alone
    size: int = 0
    files: int = 0
    dev: int = 0
    ino: int = 0
    is_dir: bool = True
    taken_out: bool = False          # the user pulled it back out of the can
    trash: bool = False              # can't be rebuilt: moved to the Trash, never erased
    locked: bool = False             # shown for information only; can never go in the can
    min_age_days: float | None = None  # only files untouched this long count, and go

    def __post_init__(self) -> None:
        if WINDOWS and self.path:
            self.path = os.path.normpath(self.path)     # one kind of slash, as the checks expect


# ---------------------------------------------------------------- open apps

def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", s.lower())


class RunningApps:
    """Which apps (and command-line tools) are running, so their caches are left alone."""

    def __init__(self, apps: list[tuple[str, str]] | None = None, processes: list[str] | None = None):
        # apps: [(display name, bundle id)]; processes: executable names
        self.apps = self._query_apps() if apps is None else apps
        self.processes = (self._query_processes() if apps is None else []) if processes is None else processes

    @staticmethod
    def _query_apps() -> list[tuple[str, str]]:
        if not MAC:
            return []       # no app bundles elsewhere: process names say it all
        try:
            out = subprocess.run(["/usr/bin/lsappinfo", "list"], capture_output=True,
                                 text=True, timeout=3).stdout
        except (OSError, subprocess.SubprocessError):
            return []
        apps, name = [], None
        for line in out.splitlines():
            m = re.match(r'\s*\d+\) "(.*)" ASN', line)
            if m:
                name = m.group(1)
                continue
            m = re.search(r'bundleID="([^"]+)"', line)
            if m and name is not None:
                apps.append((name, m.group(1)))
                name = None
        return apps

    @staticmethod
    def _query_processes() -> list[str]:
        if not MAC:
            return sorted(system.process_names())
        try:
            out = subprocess.run(["/bin/ps", "-x", "-o", "comm="], capture_output=True,
                                 text=True, timeout=3).stdout
        except (OSError, subprocess.SubprocessError):
            return []
        return sorted({os.path.basename(line.strip()) for line in out.splitlines() if line.strip()})

    def owner(self, folder: str) -> str | None:
        """Name of a running app or tool that owns a cache folder name, if any."""
        f = folder.lower()
        fn = _norm(folder)
        if not fn:
            return None
        for name, bid in self.apps:
            b = bid.lower()
            if "." in f:
                if f == b or f.startswith(b + ".") or b.startswith(f + "."):
                    return name
                continue
            if b.startswith("com.apple."):
                continue  # Apple's own apps only match by exact bundle id
            parts = b.split(".")
            last = _norm(parts[-1])
            vendor = _norm(parts[1]) if len(parts) > 2 else ""
            if fn in (_norm(name), last) or (len(vendor) >= 4 and fn.startswith(vendor)):
                return name
            if (len(fn) >= 4 and last.endswith(fn)) or (len(last) >= 4 and fn.startswith(last)):
                return name
        if "." not in f:
            for proc in self.processes:
                pn = _norm(proc)
                if pn and (pn == fn or (len(pn) >= 5 and fn.startswith(pn))):
                    return proc
        return None


# ------------------------------------------------------------ app names

_app_names: dict[str, str] = {}
_app_names_ready = threading.Event()
_app_names_started = False


def _load_app_names() -> None:
    roots = ["/Applications", "/Applications/Utilities", "/System/Applications",
             os.path.expanduser("~/Applications")]
    names: dict[str, str] = {}
    for root in roots:
        try:
            entries = os.listdir(root)
        except OSError:
            continue
        for e in entries:
            if not e.endswith(".app"):
                continue
            try:
                with open(os.path.join(root, e, "Contents", "Info.plist"), "rb") as fh:
                    info = plistlib.load(fh)
                bid = info.get("CFBundleIdentifier")
                if isinstance(bid, str):
                    name = info.get("CFBundleDisplayName") or info.get("CFBundleName") or e[:-4]
                    names.setdefault(bid.lower(), str(name))
            except Exception:
                continue
    _app_names.update(names)


def _load_app_names_safely() -> None:
    try:
        _load_app_names()
    except Exception:
        pass
    finally:
        _app_names_ready.set()


def preload_app_names() -> None:
    global _app_names_started
    if not _app_names_started:
        _app_names_started = True
        threading.Thread(target=_load_app_names_safely, daemon=True, name="raccoon-apps").start()


def friendly(folder: str) -> str:
    """`com.spotify.client` -> `Spotify`; plain names pass through."""
    if _app_names_started:
        _app_names_ready.wait(1.5)
    key = folder.lower()
    if key in _app_names:
        return _app_names[key]
    if re.match(r"^[a-z0-9-]+(\.[A-Za-z0-9_-]+){2,}$", folder):
        last = folder.split(".")[-1]
        return last[:1].upper() + last[1:] if last.islower() else last
    return folder


# ------------------------------------------------------------- context

@dataclass
class Context:
    home: str
    level: int
    now: float = field(default_factory=time.time)
    running: RunningApps = field(default_factory=lambda: RunningApps([]))
    where: str = ""
    active_skipped: int = 0          # build folders left alone in recent projects
    spared: set = field(default_factory=set)     # their paths, so the deep look leaves them be too
    linked: set = field(default_factory=set)     # folders installed tools run from
    errors: list = field(default_factory=list)
    stop: threading.Event = field(default_factory=threading.Event)

    def p(self, *parts: str) -> str:
        return os.path.join(self.home, *parts)


def _entries(path: str):
    try:
        with os.scandir(path) as it:
            return sorted(it, key=lambda e: e.name.lower())
    except (OSError, ValueError):
        return []


def _redirect(entry) -> bool:
    """On Windows a junction lists as a plain folder; its attributes give it away."""
    if not WINDOWS:
        return False
    try:
        return is_link(entry.stat(follow_symlinks=False))
    except OSError:
        return True


def _is_real_dir(entry) -> bool:
    try:
        return entry.is_dir(follow_symlinks=False) and not _redirect(entry)
    except OSError:
        return False


def _is_real_file(entry) -> bool:
    try:
        return entry.is_file(follow_symlinks=False) and not _redirect(entry)
    except OSError:
        return False


def _isdir(path: str) -> bool:
    try:
        st = os.lstat(path)
        return stat.S_ISDIR(st.st_mode) and not is_link(st)
    except (OSError, ValueError):
        return False


# --------------------------------------------------------- the rules

# ~/Library/Caches entries that macOS manages itself, or that hold more than cache:
# R's renv keeps the package store that project libraries symlink into, and
# JetBrains IDEs keep Local History (your edit history) under Caches.
SYSTEM_CACHES = {
    "cloudkit", "familycircle", "geoservices", "metadata", "storeassetd",
    "passkit", "mobileasset", "com.crashlytics.data", "fscacheddata",
    "org.r-project.r", "jetbrains",
}
# Package-manager and toolchain caches: safe, but cost a re-download.
DEV_CACHE_NAMES = {
    "pip", "pipenv", "pip-tools", "uv", "hatch", "pdm", "virtualenv",
    "homebrew", "yarn", "pnpm", "bun", "node-gyp", "npm", "typescript", "deno",
    "esbuild", "vite", "turbo", "nx", "next-swc", "prisma", "electron", "electron-builder",
    "cocoapods", "go-build", "gopls", "golangci-lint", "org.swift.swiftpm", "sccache",
    "ccache", "clangd", "mypy", "ruff", "black", "pre-commit", "bazel", "zig", "jedi",
    "pylint", "giget", "pkg", "vscode-cpptools", "nvim", "fontconfig",
}
# Poetry keeps virtualenvs under its "cache" folder on macOS; only these parts are cache.
POETRY = {"pypoetry", "poetry"}
POETRY_CACHE_PARTS = ("cache", "artifacts")
# Browsers downloaded by test tools. Nothing fetches these again automatically.
BROWSER_DOWNLOADS = {"ms-playwright", "ms-playwright-go", "cypress", "puppeteer"}
BROWSER_REASON = ("Browsers downloaded for testing tools. They don't come back on their own: run the "
                  "tool's install step (for example `npx playwright install`) when you need them again.")
MODEL_CACHE_NAMES = {
    "huggingface", "torch", "whisper", "vosk", "modelscope", "sentence_transformers",
    "clip", "diffusers", "insightface", "pyannote", "tts", "suno", "chroma",
}
# Folders in ~/.cache that hold things people curate by hand.
CACHE_KEEP = {"lm-studio", "ollama"}

ELECTRON_CACHE_DIRS = (
    "Cache", "Code Cache", "GPUCache", "DawnCache", "DawnGraphiteCache", "DawnWebGPUCache",
    "GrShaderCache", "ShaderCache", "CachedData", "CachedExtensionVSIXs",
    os.path.join("Service Worker", "CacheStorage"), os.path.join("Service Worker", "ScriptCache"),
)

def _cache_named(name: str) -> bool:
    """A folder an app plainly named as its cache: `stremio-cache`, `appcache`, `Caches`.

    Some "caches" hold things you chose to keep or haven't sent yet: music saved for
    offline, downloads, a queue waiting to sync or upload. Those names never count.
    """
    low = name.lower()
    if any(word in low for word in ("offline", "persist", "download", "sync", "upload")):
        return False
    return low == "caches" or low.endswith("cache")


APP_CACHE_REASON = "Cache files. {app} downloads or rebuilds them when it needs them."
DEV_CACHE_REASON = "Package and toolchain cache. Anything needed is downloaded again on the next install or build."
LOG_REASON = "Log files. Only useful when troubleshooting; apps start new ones."


def _poetry(ctx: Context, entry) -> Iterator[Item]:
    for part in POETRY_CACHE_PARTS:
        path = os.path.join(entry.path, part)
        if _isdir(path):
            yield Item(path, "dev-caches", f"Poetry {part}", DEV_CACHE_REASON, keep_root=True,
                       held_by=ctx.running.owner("poetry"))


def app_caches(ctx: Context) -> Iterator[Item]:
    if LINUX:
        # ~/.cache is where Linux apps keep what they can recreate.
        yield from _xdg_cache(ctx, want={"app-caches"})
        yield from _electron_caches(ctx, ctx.p(".config"))
        return
    if WINDOWS:
        yield from _windows_caches(ctx)
        yield from _electron_caches(ctx, ctx.p("AppData", "Roaming"))
        return
    root = ctx.p("Library", "Caches")
    ctx.where = root
    for e in _entries(root):
        name = e.name
        low = name.lower()
        if name.startswith(".") or not (_is_real_dir(e) or _is_real_file(e)):
            continue
        if low == "com.apple.dt.xcode":
            if ctx.level >= DEV:
                yield Item(e.path, "xcode", "Xcode caches", "Xcode's own cache. It rebuilds it as you work.",
                           keep_root=True, held_by=ctx.running.owner("com.apple.dt.Xcode"),
                           is_dir=_is_real_dir(e))
            continue
        if low.startswith("com.apple.") or low in SYSTEM_CACHES:
            continue
        held = ctx.running.owner(name)
        if low in POETRY:
            if ctx.level >= DEV:
                yield from _poetry(ctx, e)
            continue
        if low in BROWSER_DOWNLOADS:
            if ctx.level >= ALL:
                yield Item(e.path, "other-caches", name, BROWSER_REASON, keep_root=True, held_by=held,
                           is_dir=_is_real_dir(e))
            continue
        if low in DEV_CACHE_NAMES:
            if ctx.level >= DEV:
                yield Item(e.path, "dev-caches", friendly(name), DEV_CACHE_REASON,
                           keep_root=True, held_by=held, is_dir=_is_real_dir(e))
            continue
        app = friendly(name)
        yield Item(e.path, "app-caches", app, APP_CACHE_REASON.format(app=app),
                   keep_root=True, held_by=held, is_dir=_is_real_dir(e))

    # Electron and Chromium apps keep big web caches in Application Support.
    yield from _electron_caches(ctx, ctx.p("Library", "Application Support"))


def _electron_caches(ctx: Context, support: str) -> Iterator[Item]:
    """Web caches Electron and Chromium apps keep beside their settings: Application Support
    on macOS, ~/.config on Linux, AppData\\Roaming on Windows."""
    for e in _entries(support):
        if ctx.stop.is_set():
            return
        if e.name.startswith((".", "com.apple.")) or not _is_real_dir(e):
            continue
        if WINDOWS and e.name.lower() == "microsoft":
            continue     # Windows' own settings: never Raccoon's to judge
        app = friendly(e.name)
        held = ctx.running.owner(e.name)
        known = set()
        for sub in ELECTRON_CACHE_DIRS:
            path = os.path.join(e.path, sub)
            if _isdir(path):
                known.add(path)
                yield Item(path, "app-caches", f"{app} · {sub.split(os.sep)[-1]}",
                           APP_CACHE_REASON.format(app=app), keep_root=True, held_by=held)
        # Anything else the app itself named as a cache, one level in.
        for sub in _entries(e.path):
            if sub.path not in known and _is_real_dir(sub) and _cache_named(sub.name):
                yield Item(sub.path, "app-caches", f"{app} · {sub.name}",
                           APP_CACHE_REASON.format(app=app), keep_root=True, held_by=held)


# Windows: temporary files only go once nothing has touched them for this long.
WINDOWS_TEMP_DAYS = 7
CHROMIUM_BROWSERS = (
    (("Google", "Chrome"), "Chrome", "chrome"),
    (("Microsoft", "Edge"), "Edge", "msedge"),
    (("BraveSoftware", "Brave-Browser"), "Brave", "brave"),
    (("Vivaldi",), "Vivaldi", "vivaldi"),
    (("Chromium",), "Chromium", "chrome"),
)
CHROMIUM_PROFILE_CACHES = ("Cache", "Code Cache", "GPUCache", "DawnCache", "DawnGraphiteCache",
                           "DawnWebGPUCache", os.path.join("Service Worker", "CacheStorage"))
CHROMIUM_SHARED_CACHES = ("ShaderCache", "GrShaderCache", "GraphiteDawnCache")
SHADER_CACHES = ((("D3DSCache",), "DirectX shader cache"), (("NVIDIA", "DXCache"), "NVIDIA shader cache"),
                 (("NVIDIA", "GLCache"), "NVIDIA OpenGL cache"), (("AMD", "DxCache"), "AMD shader cache"),
                 (("AMD", "DxcCache"), "AMD shader cache"), (("AMD", "VkCache"), "AMD Vulkan cache"))
SHADER_REASON = "Shader cache. Games and graphics drivers rebuild it as they need it."


def _windows_caches(ctx: Context) -> Iterator[Item]:
    """Windows has no one cache folder: temporary files, browsers' caches, shader caches."""
    local = ctx.p("AppData", "Local")
    ctx.where = local
    temp = os.path.join(local, "Temp")
    if _isdir(temp):
        yield Item(temp, "app-caches", "Temporary files",
                   f"Files programs left in the temporary folder. Only ones untouched for "
                   f"{WINDOWS_TEMP_DAYS} days go; anything newer or still open stays.",
                   keep_root=True, min_age_days=WINDOWS_TEMP_DAYS)
    for parts, name, process in CHROMIUM_BROWSERS:
        data = os.path.join(local, *parts, "User Data")
        if not _isdir(data):
            continue
        held = ctx.running.owner(process)
        reason = APP_CACHE_REASON.format(app=name)
        for sub in CHROMIUM_SHARED_CACHES:
            path = os.path.join(data, sub)
            if _isdir(path):
                yield Item(path, "app-caches", f"{name} · {sub}", reason, keep_root=True, held_by=held)
        for profile in _entries(data):
            if not _is_real_dir(profile):
                continue
            for sub in CHROMIUM_PROFILE_CACHES:
                path = os.path.join(profile.path, sub)
                if _isdir(path):
                    yield Item(path, "app-caches", f"{name} · {profile.name} · {sub.split(os.sep)[-1]}",
                               reason, keep_root=True, held_by=held)
    for profile in _entries(os.path.join(local, "Mozilla", "Firefox", "Profiles")):
        path = os.path.join(profile.path, "cache2")
        if _is_real_dir(profile) and _isdir(path):
            yield Item(path, "app-caches", f"Firefox · {profile.name}", APP_CACHE_REASON.format(app="Firefox"),
                       keep_root=True, held_by=ctx.running.owner("firefox"))
    for parts, label in SHADER_CACHES:
        path = os.path.join(local, *parts)
        if _isdir(path):
            yield Item(path, "app-caches", label, SHADER_REASON, keep_root=True)


def logs(ctx: Context) -> Iterator[Item]:
    if WINDOWS:
        dumps = ctx.p("AppData", "Local", "CrashDumps")
        if _isdir(dumps):
            yield Item(dumps, "logs", "Crash reports",
                       "Memory dumps saved when programs crashed. Only useful when troubleshooting.",
                       keep_root=True)
        return
    if not MAC:
        return
    root = ctx.p("Library", "Logs")
    ctx.where = root
    for e in _entries(root):
        if e.name.startswith("."):
            continue
        if _is_real_dir(e) or _is_real_file(e):
            label = "Crash reports" if e.name == "DiagnosticReports" else friendly(e.name)
            yield Item(e.path, "logs", label, LOG_REASON, keep_root=True, is_dir=_is_real_dir(e),
                       held_by=ctx.running.owner(e.name))


def xcode(ctx: Context) -> Iterator[Item]:
    dev = ctx.p("Library", "Developer")
    if not _isdir(dev):
        return
    ctx.where = dev
    held = ctx.running.owner("com.apple.dt.Xcode")
    for e in _entries(os.path.join(dev, "Xcode", "DerivedData")):
        if _is_real_dir(e) and e.name != "ModuleCache.noindex":
            project = re.sub(r"-[a-z]{20,}$", "", e.name)
            yield Item(e.path, "xcode", f"{project} · DerivedData",
                       "Xcode build data. Rebuilt the next time you build the project.", held_by=held)
        elif _is_real_dir(e):
            yield Item(e.path, "xcode", "Xcode module cache", "Shared Xcode build cache. Rebuilt on demand.",
                       held_by=held)
    for platform in ("iOS", "watchOS", "tvOS", "visionOS", "xrOS"):
        for e in _entries(os.path.join(dev, "Xcode", f"{platform} DeviceSupport")):
            if _is_real_dir(e):
                yield Item(e.path, "xcode", f"{platform} device support · {e.name}",
                           "Debug symbols copied from a device. Xcode copies them again when you plug it in.",
                           held_by=held)
    sim = os.path.join(dev, "CoreSimulator", "Caches")
    if _isdir(sim):
        yield Item(sim, "xcode", "Simulator caches", "Simulator caches. Rebuilt when a simulator boots.",
                   keep_root=True, held_by=held or ctx.running.owner("com.apple.iphonesimulator"))


def dev_caches(ctx: Context) -> Iterator[Item]:
    fixed = [
        ((".npm", "_cacache"), "npm"),
        ((".npm", "_npx"), "npx"),
        ((".yarn", "berry", "cache"), "Yarn"),
        ((".bun", "install", "cache"), "Bun"),
        ((".gradle", "caches"), "Gradle"),
        ((".gradle", "wrapper", "dists"), "Gradle wrappers"),
        ((".cargo", "registry", "cache"), "Cargo downloads"),
        ((".cargo", "registry", "src"), "Cargo sources"),
        ((".cargo", "git", "checkouts"), "Cargo git checkouts"),
        ((".rustup", "downloads"), "rustup downloads"),
        ((".rustup", "tmp"), "rustup temp files"),
        ((".node-gyp",), "node-gyp"),
        ((".electron",), "Electron downloads"),
        ((".android", "cache"), "Android SDK cache"),
        ((".pkg-cache",), "pkg downloads"),
        ((".pnpm-store",), "pnpm store"),
        ((".m2", "repository"), "Maven downloads"),
        ((".cocoapods", "repos"), "CocoaPods specs"),
        ((".nuget", "packages"), "NuGet packages"),
        ((".composer", "cache"), "Composer"),
    ]
    if WINDOWS:
        local = ("AppData", "Local")
        fixed += [
            ((*local, "npm-cache", "_cacache"), "npm"),
            ((*local, "npm-cache", "_npx"), "npx"),
            ((*local, "pip", "Cache"), "pip"),
            ((*local, "uv", "cache"), "uv"),
            ((*local, "Yarn", "Cache"), "Yarn"),
            ((*local, "pnpm", "store"), "pnpm store"),
            ((*local, "NuGet", "v3-cache"), "NuGet downloads"),
            ((*local, "go-build"), "Go build cache"),
            ((*local, "node-gyp", "Cache"), "node-gyp"),
            ((*local, "electron", "Cache"), "Electron downloads"),
            ((*local, "electron-builder", "Cache"), "electron-builder downloads"),
        ]
    if LINUX:
        fixed += [((".local", "share", "pnpm", "store"), "pnpm store")]
    for parts, label in fixed:
        path = ctx.p(*parts)
        if _isdir(path):
            ctx.where = path
            tool = next(p for p in parts if p not in ("AppData", "Local", ".local", "share")).lstrip(".")
            yield Item(path, "dev-caches", label, DEV_CACHE_REASON, keep_root=True,
                       held_by=ctx.running.owner(tool))
    if WINDOWS:
        poetry = ctx.p("AppData", "Local", "pypoetry", "Cache")
        for part in POETRY_CACHE_PARTS:
            path = os.path.join(poetry, part)
            if _isdir(path):
                yield Item(path, "dev-caches", f"Poetry {part}", DEV_CACHE_REASON, keep_root=True,
                           held_by=ctx.running.owner("poetry"))
    yield from _xdg_cache(ctx, want={"dev-caches"})


# On Linux ~/.cache is the app cache folder, so what isn't a known tool's is an app's cache.
# Elsewhere it only holds command-line tools' leftovers, offered at the "everything" level.
GENERIC_CACHE = "app-caches" if LINUX else "other-caches"
# Linux ~/.cache folders that hold more than cache: R's renv package store, Evolution's
# offline mail, Spotify's songs saved for offline listening.
LINUX_CACHE_KEEP = {"r", "evolution", "spotify"}


def _xdg_cache(ctx: Context, want: set[str]) -> Iterator[Item]:
    root = ctx.p(".cache")
    ctx.where = root
    for e in _entries(root):
        low = e.name.lower()
        if e.name.startswith(".") or low in CACHE_KEEP or not (_is_real_dir(e) or _is_real_file(e)):
            continue
        held = ctx.running.owner(e.name)
        if low in MODEL_CACHE_NAMES:
            if "models" in want:
                for item in _models(ctx, e):
                    item.held_by = held
                    yield item
        elif low in POETRY:
            if "dev-caches" in want:
                yield from _poetry(ctx, e)
        elif low in BROWSER_DOWNLOADS:
            if "other-caches" in want:
                yield Item(e.path, "other-caches", e.name, BROWSER_REASON, keep_root=True, held_by=held,
                           is_dir=_is_real_dir(e))
        elif low in DEV_CACHE_NAMES:
            if "dev-caches" in want:
                yield Item(e.path, "dev-caches", e.name, DEV_CACHE_REASON, keep_root=True,
                           held_by=held, is_dir=_is_real_dir(e))
        elif GENERIC_CACHE in want:
            if LINUX:
                # Same care as the names apps give their caches elsewhere.
                if low in SYSTEM_CACHES or low in LINUX_CACHE_KEEP or not _plain_cache_name(low):
                    continue
                app = friendly(e.name)
                yield Item(e.path, "app-caches", app, APP_CACHE_REASON.format(app=app),
                           keep_root=True, held_by=held, is_dir=_is_real_dir(e))
                continue
            yield Item(e.path, "other-caches", e.name,
                       "Lives in ~/.cache, where command-line tools keep files they can recreate.",
                       keep_root=True, held_by=held, is_dir=_is_real_dir(e))


def _plain_cache_name(low: str) -> bool:
    """No word in the name says it holds things kept on purpose or not yet sent."""
    return not any(word in low for word in ("offline", "persist", "download", "sync", "upload"))


MODEL_REASON = ("Downloaded AI model. Whatever uses it downloads it again on next use, "
                "which can take a while for big models.")


def _models(ctx: Context, entry) -> Iterator[Item]:
    hub = os.path.join(entry.path, "hub")
    if entry.name.lower() == "huggingface" and _isdir(hub):
        for e in _entries(hub):
            m = re.match(r"^(models|datasets|spaces)--(.+)$", e.name)
            if m and _is_real_dir(e):
                name = m.group(2).replace("--", "/")
                yield Item(e.path, "models", name, MODEL_REASON)
        for e in _entries(entry.path):
            if e.name != "hub" and _is_real_dir(e) and not e.name.startswith("."):
                yield Item(e.path, "models", f"huggingface · {e.name}", MODEL_REASON, keep_root=True)
        return
    if _is_real_dir(entry):
        yield Item(entry.path, "models", entry.name, MODEL_REASON, keep_root=True)


def models(ctx: Context) -> Iterator[Item]:
    yield from _xdg_cache(ctx, want={"models"})


def other_caches(ctx: Context) -> Iterator[Item]:
    yield from _xdg_cache(ctx, want={"other-caches"})
    if WINDOWS:
        for parts, name in ((("AppData", "Local", "ms-playwright"), "ms-playwright"),
                            (("AppData", "Local", "Cypress", "Cache"), "Cypress")):
            path = ctx.p(*parts)
            if _isdir(path):
                yield Item(path, "other-caches", name, BROWSER_REASON, keep_root=True,
                           held_by=ctx.running.owner(name))


# Files that only ever install something. A Windows .exe only counts when its name says
# setup or install: people run portable programs straight from Downloads.
INSTALLERS = ((".dmg", ".pkg", ".mpkg", ".xip") if MAC else
              (".msi", ".msix", ".msixbundle", ".appx", ".appxbundle", ".exe") if WINDOWS else
              (".deb", ".rpm", ".run", ".flatpakref"))
PARTIAL = (".crdownload", ".part", ".partial", ".download", ".opdownload")


def _installer(name: str) -> bool:
    low = name.lower()
    if not low.endswith(INSTALLERS):
        return False
    return not (WINDOWS and low.endswith(".exe")) or bool(re.search(r"setup|install", low))


def _from_internet(path: str) -> bool:
    """The system marked the file as downloaded: never a disk image or package you made."""
    if MAC:
        return _has_xattr(path, "com.apple.quarantine") and not _encrypted_image(path)
    if WINDOWS:
        try:
            with open(path + ":Zone.Identifier", encoding="utf-8", errors="replace") as fh:
                m = re.search(r"ZoneId=(\d+)", fh.read(4096))
            return bool(m) and int(m.group(1)) >= 3      # 3 is the internet
        except OSError:
            return False
    try:
        # Chrome and Firefox record where a download came from.
        os.getxattr(path, "user.xdg.origin.url", follow_symlinks=False)
        return True
    except (OSError, AttributeError):
        return False


def _has_xattr(path: str, name: str) -> bool:
    """True if the file carries the extended attribute (never follows links)."""
    try:
        import ctypes
        libc = ctypes.CDLL(None, use_errno=True)
        f = libc.getxattr
        f.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_void_p, ctypes.c_size_t,
                      ctypes.c_uint32, ctypes.c_int]
        f.restype = ctypes.c_ssize_t
        return f(os.fsencode(path), name.encode(), None, 0, 0, 0x0001) >= 0  # XATTR_NOFOLLOW
    except Exception:
        return False


def _encrypted_image(path: str) -> bool:
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
        try:
            return os.read(fd, 8) == b"encrcdsa"
        finally:
            os.close(fd)
    except OSError:
        return True  # can't tell: treat it as precious


def downloads(ctx: Context) -> Iterator[Item]:
    root = ctx.p("Downloads")
    ctx.where = root
    stack = [(root, 0)]
    while stack:
        folder, depth = stack.pop()
        for e in _entries(folder):
            if e.name.startswith("."):
                continue
            low = e.name.lower()
            try:
                st = e.stat(follow_symlinks=False)
            except OSError:
                continue
            if is_link(st):
                continue
            age = (ctx.now - max(st.st_mtime, getattr(st, "st_birthtime", 0))) / DAY
            is_dir = stat.S_ISDIR(st.st_mode)
            if low.endswith(PARTIAL) and age >= 2:
                yield Item(e.path, "downloads", e.name,
                           f"A download that never finished, last touched {ago(age)}.", is_dir=is_dir)
            elif (_installer(e.name) and age >= 7 and stat.S_ISREG(st.st_mode)
                  # Only things the system saw arrive from the internet; never your own images.
                  and _from_internet(e.path)):
                yield Item(e.path, "downloads", e.name,
                           f"Installer downloaded {ago(age)}. Once the app is installed this is a leftover.",
                           is_dir=False)
            elif is_dir and depth < 2 and not low.endswith((".app", ".bundle")):
                stack.append((e.path, depth + 1))


# -------------------------------------------------------- project clutter

SKIP_AT_HOME = {"Library", "Applications", "Public", "AppData"}
NO_DESCEND = {
    ".git", ".hg", ".svn", ".Trash", ".Trashes", ".fseventsd", ".Spotlight-V100",
    ".DocumentRevisions-V100", ".idea", ".vscode", "__pycache__", ".cache", "node_modules",
}
BUNDLES = (
    ".app", ".photoslibrary", ".musiclibrary", ".tvlibrary", ".imovielibrary", ".fcpbundle",
    ".logicx", ".band", ".lrdata", ".lrlibrary", ".aplibrary", ".xcarchive", ".bundle",
    ".framework", ".plugin", ".kext", ".sparsebundle", ".dSYM", ".xcodeproj", ".xcworkspace",
    ".playground", ".photoslibrary", ".pkg", ".mpkg",
)
PY_MARKERS = {"pyproject.toml", "requirements.txt", "requirements-dev.txt", "setup.py",
              "setup.cfg", "Pipfile", "poetry.lock", "uv.lock", "environment.yml"}
GRADLE = {"build.gradle", "build.gradle.kts", "settings.gradle", "settings.gradle.kts"}
JS_BUILDS = {".next", ".nuxt", ".svelte-kit", ".turbo", ".parcel-cache", ".angular", ".docusaurus",
             ".vite", ".cache", ".expo-shared"}
PY_TOOL_CACHES = {".pytest_cache", ".mypy_cache", ".ruff_cache", ".tox", ".nox", ".hypothesis"}
# Where Playwright (and tools that copy it) leave screenshots, videos and traces.
TEST_OUTPUT = {"test-results", "playwright-report"}
# Not part of ARTIFACT_NAMES: work in a test-results folder still counts as work on the project.
ARTIFACT_NAMES = ({"node_modules", "target", ".build", "build", ".gradle", "zig-cache", ".zig-cache",
                   ".venv", "venv"} | JS_BUILDS | PY_TOOL_CACHES)
MAX_DEPTH = 8
CACHEDIR_SIGNATURE = b"Signature: 8a477f597d28d172789f06886806bc55"
# Where coding agents keep their own checkouts of your projects. Hidden folders at home
# are otherwise never walked, so stale copies pile up dependencies and builds unseen.
AGENT_WORKTREES = ((".codex", "worktrees"), (".claude-worktrees",), (".cursor", "worktrees"))
TEST_REASON = ("Test run output: screenshots, videos and traces from earlier runs. "
               "The next run writes new ones.")
RUST_REASON = "Rust build output. The next cargo build recreates it (and takes longer)."


def _is_file(path: str) -> bool:
    try:
        return stat.S_ISREG(os.lstat(path).st_mode)
    except (OSError, ValueError):
        return False


def _playwright_results(path: str) -> bool:
    """True only when everything in a `test-results` folder came from the last Playwright run.

    The name proves nothing: people and coding agents keep plans, scripts and audit
    notes in folders called test-results, git-ignored and right beside a Playwright
    config. Playwright itself empties the folder when a run starts and writes
    `.last-run.json` when the run ends, so anything newer than that file was put
    there by someone else, and then the whole folder is left alone.
    """
    try:
        marker = os.lstat(os.path.join(path, ".last-run.json"))
    except (OSError, ValueError):
        return False
    if not stat.S_ISREG(marker.st_mode):
        return False
    for e in _entries(path):
        try:
            if e.stat(follow_symlinks=False).st_mtime > marker.st_mtime + 120:
                return False
        except OSError:
            return False
    return True


def _playwright_report(path: str, siblings: set[str]) -> bool:
    """Playwright's HTML report and nothing else: index.html with its data and trace folders."""
    if not ("package.json" in siblings or any(s.startswith("playwright.config.") for s in siblings)):
        return False
    names = {e.name for e in _entries(path)}
    return "index.html" in names and names <= {"index.html", "data", "trace", ".DS_Store"}


# What cargo itself puts at the top of a build folder. Anything else there is someone's file.
CARGO_FILES = {".rustc_info.json", "CACHEDIR.TAG", ".rustdoc_fingerprint.json",
               ".future-incompat-report.json", ".cargo-lock", ".DS_Store"}
CARGO_DIRS = {"debug", "release", "doc", "package", "tmp", "criterion", "miri"}


def _cargo_only(path: str) -> bool:
    """A cargo build folder holding nothing but cargo's own output.

    `cargo build --target-dir some/folder` drops its marker into whatever folder it
    is pointed at, including one that already holds notes or figures. Such a
    folder is never Raccoon's to empty.
    """
    if not _is_file(os.path.join(path, ".rustc_info.json")):
        return False
    for e in _entries(path):
        if _is_real_dir(e):
            if e.name in CARGO_DIRS:
                continue
            # a target triple or a custom profile: cargo's if it is laid out like one
            inside = {s.name for s in _entries(e.path)}
            if inside & {"debug", "release", ".fingerprint"}:
                continue
            return False
        if e.name not in CARGO_FILES:
            return False
    return True


def match_artifact(name: str, siblings: set[str], path: str) -> tuple[str, str] | None:
    """(category, reason) when `path` is regenerable project clutter."""
    if name == "node_modules":
        if "package.json" in siblings:
            return "deps", "Installed npm packages. Running npm, yarn or pnpm install brings them back."
        return None
    if name in (".venv", "venv", ".virtualenv", "env", ".env") and siblings & PY_MARKERS:
        if os.path.isfile(os.path.join(path, "pyvenv.cfg")):
            return "deps", "Python virtual environment. Recreate it from the project's requirements."
        return None
    if name == "target" and "Cargo.toml" in siblings:
        return "builds", RUST_REASON
    if name == "test-results":
        return ("builds", TEST_REASON) if _playwright_results(path) else None
    if name == "playwright-report":
        return ("builds", TEST_REASON) if _playwright_report(path, siblings) else None
    if name in JS_BUILDS and "package.json" in siblings:
        return "builds", "Web build output and cache. Recreated by the next dev or build run."
    if name == ".build" and "Package.swift" in siblings:
        return "builds", "Swift package build output. Recreated by the next swift build."
    if name in ("build", ".gradle") and siblings & GRADLE:
        return "builds", "Gradle build output. Recreated by the next build."
    if name in ("zig-cache", ".zig-cache") and "build.zig" in siblings:
        return "builds", "Zig build cache. Recreated by the next zig build."
    if name in PY_TOOL_CACHES:
        return "builds", "Test and lint cache. Recreated the next time the tool runs."
    return None


# Tools known to tag their own throwaway folders. A tag anyone else wrote (people tag
# folders by hand to keep them out of backups) is not a licence to delete.
TAG_TOOLS_BUILD = {"cargo", "mypy", "pytest", "ruff", "pip", "uv", "ccache", "sccache", "black",
                   "deno", "zig", "bazel", "jest", "pre-commit", "go", "hatch"}
TAG_TOOLS_MODEL = {"huggingface_hub"}


def _cachedir_tag(path: str) -> str | None:
    """The tool that tagged this folder as a cache (cachedir spec), if any."""
    try:
        fd = os.open(os.path.join(path, "CACHEDIR.TAG"),
                     os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    except OSError:
        return None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return None
        head = os.read(fd, 512)
    except OSError:
        return None
    finally:
        os.close(fd)
    if not head.startswith(CACHEDIR_SIGNATURE):
        return None
    m = re.search(rb"created (?:automatically )?by ([A-Za-z0-9_.-]+)", head)
    return m.group(1).decode("ascii", "replace").lower().rstrip(".") if m else "unknown"


def _tagged(path: str) -> tuple[str, str] | None:
    tool = _cachedir_tag(path)
    if tool in TAG_TOOLS_MODEL:
        return "models", MODEL_REASON
    if tool in TAG_TOOLS_BUILD:
        return "builds", f"A folder {tool} marked as its cache. Rebuilt when needed."
    # cargo writes this at the top of every build folder, wherever CARGO_TARGET_DIR points.
    if _cargo_only(path):
        return "builds", RUST_REASON
    return None


BUILT_DEPTH = 5        # cargo, Gradle and Angular write their freshest files this far down
BUILT_PER_FOLDER = 400
BUILT_BUDGET = 6000


def last_built(path: str) -> float:
    """When a build folder was last written: the newest thing within five levels.

    Level by level, so a folder with tens of thousands of files (cargo's `deps`)
    can't use up the whole budget before its neighbours are looked at. The
    folder's own date is ignored on purpose: it moves when a sibling is deleted,
    which says nothing about whether anyone still builds here.
    """
    newest = 0.0
    budget = BUILT_BUDGET
    level = [path]
    for depth in range(BUILT_DEPTH):
        below = []
        for folder in level:
            try:
                it = os.scandir(folder)
            except OSError:
                continue
            with it:
                for n, e in enumerate(it):
                    if n >= BUILT_PER_FOLDER or budget <= 0:
                        break
                    budget -= 1
                    try:
                        st = e.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    if st.st_mtime > newest:
                        newest = st.st_mtime
                    if stat.S_ISDIR(st.st_mode) and not is_link(st):
                        below.append(e.path)
        if budget <= 0 or not below:
            break
        level = below
    if not newest:
        try:
            newest = os.lstat(path).st_mtime   # empty folder: its own date is all there is
        except OSError:
            pass
    return newest


def git_dir(project: str, home: str) -> str | None:
    p = project
    while p.startswith(home) and len(p) >= len(home):
        g = os.path.join(p, ".git")
        if os.path.isdir(g):
            return g
        if os.path.isfile(g):
            try:
                with open(g, encoding="utf-8", errors="replace") as fh:
                    line = fh.read(4096).strip()
                if line.startswith("gitdir:"):
                    d = line[7:].strip()
                    if not d or "\x00" in d:
                        return None
                    return d if os.path.isabs(d) else os.path.normpath(os.path.join(p, d))
            except (OSError, ValueError):
                return None
        parent = os.path.dirname(p)
        if parent == p:
            break
        p = parent
    return None


def last_activity(project: str, artifact: str, home: str, budget: int = 4000) -> float:
    """Newest sign of life in a project: edits, git activity, or a fresh build."""
    newest = 0.0

    def see(path: str) -> None:
        nonlocal newest
        try:
            newest = max(newest, os.lstat(path).st_mtime)
        except (OSError, ValueError):
            pass

    see(project)
    see(artifact)
    for e in _entries(artifact)[:64]:
        see(e.path)
    g = git_dir(project, home)
    if g:
        for f in ("index", "HEAD", os.path.join("logs", "HEAD")):
            see(os.path.join(g, f))
    queue = [(project, 0)]
    while queue and budget > 0:
        folder, depth = queue.pop(0)
        for e in _entries(folder):
            budget -= 1
            if budget <= 0:
                break
            if e.name in ARTIFACT_NAMES or e.name in NO_DESCEND or e.name.endswith(BUNDLES):
                continue
            try:
                st = e.stat(follow_symlinks=False)
            except OSError:
                continue
            newest = max(newest, st.st_mtime)
            if stat.S_ISDIR(st.st_mode) and depth < 4:
                queue.append((e.path, depth + 1))
    return newest


def repo_root(project: str, home: str) -> str | None:
    p = project
    while p.startswith(home):
        if os.path.lexists(os.path.join(p, ".git")):
            return p
        parent = os.path.dirname(p)
        if parent == p:
            break
        p = parent
    return None


def _project_label(project: str, home: str) -> str:
    root = repo_root(project, home) or project
    rel = os.path.relpath(project, os.path.dirname(root))
    label = rel if rel != "." else os.path.basename(project)
    if _agent_copy(project, home):
        label += " (agent copy)"
    return label


def _agent_copy(project: str, home: str) -> bool:
    """A checkout a coding agent made for itself, not the one you work in."""
    sep = os.sep
    if f"{sep}.claude{sep}worktrees{sep}" in project + sep:
        return True
    return any(project.startswith(os.path.join(home, *parts) + sep) for parts in AGENT_WORKTREES)


def _file_url_path(url: str) -> str:
    """file:///Users/x/proj or file:///C:/Users/x/proj as a path on this system."""
    from urllib.parse import urlparse
    from urllib.request import url2pathname
    return url2pathname(urlparse(url).path)


def _strings(obj, out: list) -> None:
    if isinstance(obj, str):
        out.append(obj)
    elif isinstance(obj, dict):
        for v in obj.values():
            _strings(v, out)
    elif isinstance(obj, list):
        for v in obj:
            _strings(v, out)


def _mcp_strings(obj, out: list) -> None:
    """Every string inside any "mcpServers" block, however deeply nested."""
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k in ("mcpServers", "mcp_servers"):
                _strings(v, out)
            else:
                _mcp_strings(v, out)
    elif isinstance(obj, list):
        for v in obj:
            _mcp_strings(v, out)


def linked_paths(home: str) -> set[str]:
    """Folders that installed tools run from: `npm link`/global links, editable
    Python installs, and local MCP servers. Their dependencies are in use even
    when nobody has edited the project for months."""
    import glob
    import json

    def home_path(p: str) -> str:
        return home + p[1:] if p.startswith("~") else p

    found: list[str] = []
    for pattern in ("~/.nvm/versions/node/*/lib/node_modules", "/opt/homebrew/lib/node_modules",
                    "/usr/local/lib/node_modules", "~/.npm-global/lib/node_modules",
                    "~/.bun/install/global/node_modules", "~/Library/pnpm/global/*/node_modules",
                    "~/.local/share/fnm/node-versions/*/installation/lib/node_modules",
                    "~/.local/share/pnpm/global/*/node_modules", "~/AppData/Roaming/npm/node_modules",
                    "~/AppData/Local/pnpm/global/*/node_modules"):
        for nm in glob.glob(home_path(pattern)):
            for e in _entries(nm):
                kids = _entries(e.path) if e.name.startswith("@") and _is_real_dir(e) else [e]
                for k in kids:
                    if k.is_symlink() or _redirect(k):     # npm makes junctions on Windows
                        found.append(os.path.realpath(k.path))
    for pattern in ("~/.local/pipx/venvs/*/lib/python3*/site-packages",
                    "~/.local/share/uv/tools/*/lib/python3*/site-packages",
                    "/opt/homebrew/lib/python3*/site-packages", "~/Library/Python/3*/lib/python/site-packages",
                    "~/.pyenv/versions/*/lib/python3*/site-packages", "~/.local/lib/python3*/site-packages",
                    "~/pipx/venvs/*/Lib/site-packages", "~/AppData/Local/pipx/pipx/venvs/*/Lib/site-packages",
                    "~/AppData/Roaming/uv/tools/*/Lib/site-packages",
                    "~/AppData/Roaming/Python/Python3*/site-packages"):
        for sp in glob.glob(home_path(pattern)):
            for f in glob.glob(os.path.join(sp, "*.dist-info", "direct_url.json")):
                try:
                    with open(f) as fh:
                        info = json.load(fh)
                    if info.get("dir_info", {}).get("editable") and info.get("url", "").startswith("file://"):
                        found.append(_file_url_path(info["url"]))
                except Exception:
                    continue
            for f in glob.glob(os.path.join(sp, "*.pth")):
                try:
                    with open(f, errors="replace") as fh:
                        found += [ln.strip() for ln in fh if os.path.isabs(ln.strip())]
                except OSError:
                    continue
    configs = ["~/.claude.json", "~/Library/Application Support/Claude/claude_desktop_config.json",
               "~/.cursor/mcp.json", "~/.codeium/windsurf/mcp_config.json", "~/.gemini/settings.json"]
    for cfg in configs:
        try:
            with open(home_path(cfg)) as fh:
                _mcp_strings(json.load(fh), found)
        except Exception:
            continue
    try:
        with open(home_path("~/.codex/config.toml"), errors="replace") as fh:
            section = ""
            for line in fh:
                if line.lstrip().startswith("["):
                    section = line.strip()
                elif section.startswith(("[mcp_servers", "[mcp-servers")):
                    found += re.findall(r'"([^"]+)"', line)
    except OSError:
        pass
    out = set()
    for f in found:
        f = home_path(f.strip())
        if not f or "\x00" in f:
            continue
        f = os.path.normpath(f)
        if os.path.normcase(f).startswith(os.path.normcase(home + os.sep)):
            out.add(f)
    return out


def _in_use(folder: str, linked: set[str], home: str) -> bool:
    sep = os.sep
    folder_c = os.path.normcase(folder)
    for p in linked:
        pc = os.path.normcase(p)
        if pc == folder_c or pc.startswith(folder_c + sep):
            return True
        # A linked folder deep enough to be a project protects what's inside it.
        if folder_c.startswith(pc + sep) and p.count(sep) - home.count(sep) >= 2:
            return True
    return False


def projects(ctx: Context) -> Iterator[Item]:
    home = ctx.home
    try:
        home_dev = os.stat(home).st_dev
    except OSError:
        return
    threshold = IDLE_DAYS.get(ctx.level, IDLE_DAYS[DEV])
    try:
        linked = linked_paths(home)
    except Exception as e:
        ctx.errors.append(f"finding linked tools: {e!r}")
        linked = set()
    ctx.linked = linked
    activity: dict[str, float] = {}
    stack = [(home, 0)]
    for parts in AGENT_WORKTREES:
        root = ctx.p(*parts)
        if _isdir(root) and not os.path.islink(root):
            stack.append((root, 1))
    while stack:
        if ctx.stop.is_set():
            return
        folder, depth = stack.pop()
        ctx.where = folder
        entries = _entries(folder)
        names = {e.name for e in entries}
        children = []
        for e in entries:
            name = e.name
            if not _is_real_dir(e):
                continue
            if depth == 0 and (name.startswith(".") or name in SKIP_AT_HOME):
                continue
            if name.endswith(BUNDLES):
                continue
            try:
                if not walk_into(e.stat(follow_symlinks=False), home_dev):
                    continue  # another volume is mounted here: never a candidate, never walked
            except OSError:
                continue
            hit = match_artifact(name, names, e.path)
            if hit is None and depth >= 1 and name not in NO_DESCEND:
                hit = _tagged(e.path)
            if hit:
                category, reason = hit
                if category == "builds":
                    # Build and test output go stale on their own clock: a project you edit
                    # every day can still carry a build nobody has run for weeks.
                    idle = (ctx.now - last_built(e.path)) / DAY
                    wait = TEST_IDLE_DAYS if name in TEST_OUTPUT else threshold
                    since = f"Not written to for {int(idle)} days."
                else:
                    if folder not in activity:
                        activity[folder] = last_activity(folder, e.path, home)
                    idle = (ctx.now - activity[folder]) / DAY
                    wait = threshold
                    since = f"Project untouched for {int(idle)} days."
                if idle < wait or _in_use(folder, linked, home):
                    ctx.spared.add(e.path)
                    if CATEGORY[category].level <= ctx.level:
                        ctx.active_skipped += 1
                    continue
                label = f"{_project_label(folder, home)} · {name}"
                yield Item(e.path, category, label, f"{reason} {since}", idle_days=idle)
                continue
            if name in NO_DESCEND or depth + 1 > MAX_DEPTH:
                continue
            children.append((e.path, depth + 1))
        stack.extend(reversed(children))


# ------------------------------------------------------------- the plan

def discover(ctx: Context) -> Iterator[Item]:
    """Every candidate for the chosen level, quickest wins first."""
    steps = [app_caches, logs]
    if ctx.level >= DEV:
        steps += [xcode, dev_caches]
    if ctx.level >= ALL:
        steps += [downloads, models, other_caches]
    if ctx.level >= DEV:
        steps.append(projects)
    for step in steps:
        try:
            for item in step(ctx):
                if ctx.stop.is_set():
                    return
                if ctx.level >= CATEGORY[item.category].level:
                    yield item
        except Exception as e:  # one broken rule must not stop the others
            ctx.errors.append(f"{step.__name__}: {e!r}")


def describe_where(ctx: Context) -> str:
    return tilde(ctx.where, ctx.home)
