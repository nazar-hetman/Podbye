r"""Quick Cleanup detector — locates known safe reclaimable locations.

Scans two categories in a background thread:
  1. User Temp     — items in %TEMP% / %LOCALAPPDATA%\Temp untouched for a week
  2. Browser Cache — Chrome, Edge, Brave, Firefox, Opera, Vivaldi cache dirs

Windows Temp, the Windows Update download cache and the Explorer thumbnail
cache used to be offered too. All three live under a folder named Windows,
which the cleanup engine refuses at delete time - so they were measured,
counted in the total and then skipped item by item. Their locations also need
administrator rights (and, for Windows Update, a stopped service) that Podbye
does not take. Offering only what the engine will actually clean is the fix;
loosening the engine's protection is not.

Each scanner returns a QuickCleanupCategory or None if nothing reclaimable
was found. Categories with zero bytes are suppressed.
"""
from __future__ import annotations

import os
import sys
import threading
import time
from dataclasses import dataclass, field
from typing import Optional

from PySide6.QtCore import QThread, Signal

from app.models.finding import _format_size
from app.services.path_safety import is_link_or_junction, has_link_ancestor
from app.services.cleanup_engine import observe_cleanup_files


# ── Data model ────────────────────────────────────────────────────

@dataclass
class QuickCleanupCategory:
    key: str            # unique identifier
    label: str          # display name
    subtitle: str       # path hint shown in the row
    paths: list         # filesystem paths passed to CleanupWorker
    size_bytes: int
    file_count: int
    risk: str = "Safe"
    scan_scope: dict = field(default_factory=dict)
    scan_files: tuple | None = None

    @property
    def size_display(self) -> str:
        return _format_size(self.size_bytes)


# ── Measurement helpers ───────────────────────────────────────────

def _raise_walk_error(error):
    raise error


class _Cancelled(Exception):
    """Raised out of a walk once the detector running it has been cancelled."""


# Set only by QuickCleanupDetector.run(), for its own thread, so a cancel is
# seen inside a walk rather than once the whole of Temp has been walked. The
# helpers called any other way have nothing to check and behave as before.
_run_state = threading.local()


def _stop_if_cancelled():
    should_cancel = getattr(_run_state, "should_cancel", None)
    if should_cancel is not None and should_cancel():
        raise _Cancelled

def _measure_dir(path: str) -> tuple:
    """Return (total_bytes, file_count) for a directory tree. Best-effort."""
    if has_link_ancestor(path):
        return 0, 0
    total, count = 0, 0
    try:
        for root, dirs, files in os.walk(path, onerror=_raise_walk_error):
            _stop_if_cancelled()
            dirs[:] = [d for d in dirs if not is_link_or_junction(os.path.join(root, d))]
            for fn in files:
                try:
                    if is_link_or_junction(os.path.join(root, fn)):
                        continue
                    total += os.path.getsize(os.path.join(root, fn))
                    count += 1
                except OSError:
                    pass
    except OSError:
        pass
    return total, count


def _measure_path(path: str) -> tuple:
    """Measure a single file or directory. Returns (bytes, count)."""
    if has_link_ancestor(path):
        return 0, 0
    try:
        if os.path.isfile(path):
            return os.path.getsize(path), 1
        if os.path.isdir(path):
            return _measure_dir(path)
    except OSError:
        pass
    return 0, 0


# A Temp item is offered only when nothing in it changed for this long. An
# installer mid-run, an app's working files and an attachment opened a minute
# ago all live in Temp; a week without a single write is the conservative end
# of what Windows' own tools use.
TEMP_MIN_AGE_SECONDS = 7 * 24 * 60 * 60


def _newest_mtime(path: str) -> float:
    """The most recent modification time of *path* or anything inside it.

    Unreadable means unknown, and unknown is treated as "just now" - so a
    folder that cannot be fully read is never offered on a guess.
    """
    if has_link_ancestor(path):
        return time.time()
    try:
        newest = os.stat(path, follow_symlinks=False).st_mtime
    except OSError:
        return time.time()
    if not os.path.isdir(path) or os.path.islink(path):
        return newest
    try:
        for root, dirs, files in os.walk(path, onerror=_raise_walk_error):
            _stop_if_cancelled()
            if any(is_link_or_junction(os.path.join(root, name)) for name in dirs + files):
                return time.time()
            for name in dirs + files:
                try:
                    newest = max(newest, os.stat(os.path.join(root, name),
                                                 follow_symlinks=False).st_mtime)
                except OSError:
                    return time.time()
    except OSError:
        return time.time()
    return newest


def _changed_since(path: str, cutoff: float) -> bool:
    """Whether *path*, or anything inside it, changed after *cutoff*.

    Most of Temp is in use, and one recent file settles it. So this first looks
    at the dates Windows returns with each folder listing and stops at the
    first recent one, or at a link. A listing can lag behind the file, so an
    item that looks old is still checked in full before it counts as old.
    """
    try:
        if os.stat(path, follow_symlinks=False).st_mtime > cutoff:
            return True
        folders = [path] if os.path.isdir(path) and not is_link_or_junction(path) else []
        while folders:
            _stop_if_cancelled()
            with os.scandir(folders.pop()) as entries:
                for entry in entries:
                    if (entry.stat(follow_symlinks=False).st_mtime > cutoff
                            or is_link_or_junction(entry.path, entry)):
                        return True
                    if entry.is_dir(follow_symlinks=False):
                        folders.append(entry.path)
    except OSError:
        return True
    return _newest_mtime(path) > cutoff


def _canonical_dir(path: str) -> str:
    """One spelling per folder: long name, resolved links, case-folded.

    %TEMP% is commonly the 8.3 short form (C:\\Users\\ANNSMI~1\\...) of the
    folder %LOCALAPPDATA%\\Temp spells in full; comparing strings counted it
    twice and offered every item in it twice.
    """
    p = os.path.abspath(path)
    if sys.platform == "win32":
        try:
            import ctypes
            buf = ctypes.create_unicode_buffer(32768)
            if ctypes.windll.kernel32.GetLongPathNameW(p, buf, len(buf)):
                p = buf.value
        except Exception:
            pass
    return os.path.normcase(os.path.realpath(p))


def _enum_top_level(folder: str) -> list:
    """Return absolute paths of all top-level entries inside folder."""
    result = []
    try:
        with os.scandir(folder) as it:
            for entry in it:
                result.append(entry.path)
    except FileNotFoundError:
        pass
    return result


# ── Category scanners ─────────────────────────────────────────────

def _scan_user_temp() -> Optional[QuickCleanupCategory]:
    r"""Top-level items in %TEMP% and %LOCALAPPDATA%\Temp untouched for a week."""
    candidates = []
    for var in ("TEMP", "TMP"):
        p = os.environ.get(var, "")
        if p:
            candidates.append(os.path.normpath(p))
    local = os.environ.get("LOCALAPPDATA", "")
    if local:
        candidates.append(os.path.normpath(os.path.join(local, "Temp")))
    # One entry per real folder, keeping the first spelling seen for display.
    dirs: dict = {}
    for d in candidates:
        if os.path.isdir(d):
            dirs.setdefault(_canonical_dir(d), d)

    cutoff = time.time() - TEMP_MIN_AGE_SECONDS
    paths: list = []
    scope = {}
    observed = []
    total, count = 0, 0
    for d in dirs.values():
        for entry in _enum_top_level(d):
            if _changed_since(entry, cutoff):
                continue
            token, files = observe_cleanup_files(entry, _stop_if_cancelled)
            if token is None:
                continue
            observed.extend(files)
            sz, fc = sum(f.size for f in files), len(files)
            paths.append(entry)
            scope[entry] = token
            total += sz
            count += fc

    # Empty folders and empty files alone free nothing, and a cleanup leaves
    # folders in place anyway: the row read "0 items, 0 B" and stayed for good.
    if not total:
        return None

    subtitle = "; ".join(sorted(dirs.values())[:2])
    return QuickCleanupCategory(
        key="user_temp",
        label="Temp Files",
        subtitle=subtitle,
        paths=paths,
        size_bytes=total,
        file_count=count,
        scan_scope=scope,
        scan_files=tuple(observed),
    )


# Each tuple: (base_env_path, cache_subdir_name)
# The base is a "User Data"-style directory that may contain profile subdirs.
_BROWSER_CACHE_SPECS: list = [
    (r"%LOCALAPPDATA%\Google\Chrome\User Data",             "Cache"),
    (r"%LOCALAPPDATA%\Google\Chrome\User Data",             "Code Cache"),
    (r"%LOCALAPPDATA%\Google\Chrome\User Data",             "GPUCache"),
    (r"%LOCALAPPDATA%\Microsoft\Edge\User Data",            "Cache"),
    (r"%LOCALAPPDATA%\Microsoft\Edge\User Data",            "Code Cache"),
    (r"%LOCALAPPDATA%\Microsoft\Edge\User Data",            "GPUCache"),
    (r"%LOCALAPPDATA%\BraveSoftware\Brave-Browser\User Data", "Cache"),
    (r"%LOCALAPPDATA%\BraveSoftware\Brave-Browser\User Data", "Code Cache"),
    (r"%LOCALAPPDATA%\Mozilla\Firefox\Profiles",            "cache2"),
    (r"%APPDATA%\Opera Software\Opera Stable",              "Cache"),
    (r"%APPDATA%\Opera Software\Opera GX Stable",           "Cache"),
    (r"%LOCALAPPDATA%\Vivaldi\User Data",                   "Cache"),
]

_BROWSER_LABEL_MAP = {
    "chrome":   "Chrome",
    "edge":     "Edge",
    "brave":    "Brave",
    "firefox":  "Firefox",
    "opera":    "Opera",
    "vivaldi":  "Vivaldi",
}


def _scan_browser_cache() -> Optional[QuickCleanupCategory]:
    """Collect cache directories for all installed Chromium/Firefox browsers."""
    cache_dirs: list = []
    browsers: set = set()

    for base_pattern, sub in _BROWSER_CACHE_SPECS:
        base = os.path.expandvars(base_pattern)
        if not os.path.isdir(base):
            continue
        try:
            with os.scandir(base) as it:
                for entry in it:
                    if not entry.is_dir(follow_symlinks=False):
                        continue
                    candidate = os.path.join(entry.path, sub)
                    if os.path.isdir(candidate):
                        cache_dirs.append(candidate)
                        lo = candidate.lower()
                        for key, name in _BROWSER_LABEL_MAP.items():
                            if key in lo:
                                browsers.add(name)
                                break
        except FileNotFoundError:
            continue

    if not cache_dirs:
        return None

    paths: list = []
    total, count = 0, 0
    observed = []
    for d in cache_dirs:
        _, files = observe_cleanup_files(d, _stop_if_cancelled)
        sz, fc = sum(f.size for f in files), len(files)
        if sz > 0 or fc > 0:
            observed.extend(files)
            paths.append(d)
            total += sz
            count += fc

    if not total:
        return None

    subtitle = " · ".join(sorted(browsers)) if browsers else "Browsers"
    return QuickCleanupCategory(
        key="browser_cache",
        label="Browser Cache",
        subtitle=subtitle,
        paths=paths,
        size_bytes=total,
        file_count=count,
        scan_files=tuple(observed),
    )


# ── Detector thread ───────────────────────────────────────────────

_SCANNERS = [
    _scan_user_temp,
    _scan_browser_cache,
]


# The category names shown in Quick Cleanup. They reach tr() through
# cat.label, so a static scan over tr("...") calls cannot see them — listed
# here so the translation-coverage test can.
CATEGORY_LABELS = ("Temp Files", "Browser Cache")


class QuickCleanupDetector(QThread):
    """Scans all quick cleanup categories in a background thread.

    Signals:
        category_found(QuickCleanupCategory) — one per non-empty category found
        finished()                            — all scanners completed
    """

    category_found = Signal(object)
    finished = Signal()
    failed = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._cancel = False

    def cancel(self):
        self._cancel = True

    def run(self):
        _run_state.should_cancel = lambda: self._cancel
        try:
            for scanner in _SCANNERS:
                if self._cancel:
                    break
                try:
                    cat = scanner()
                    if cat is not None:
                        self.category_found.emit(cat)
                except _Cancelled:
                    break
                except Exception as exc:
                    self.failed.emit(f"{scanner.__name__}: {exc}")
        finally:
            _run_state.should_cancel = None
        self.finished.emit()
