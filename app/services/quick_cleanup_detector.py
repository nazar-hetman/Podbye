r"""Quick Cleanup detector — locates known safe reclaimable locations.

Scans two categories in a background thread:
  1. User Temp     — individual verified .tmp files in Windows' known Temp
  2. Browser Cache — report only until a verified profile is available

Windows Temp, the Windows Update download cache and the Explorer thumbnail
cache used to be offered too. All three live under a folder named Windows,
which the cleanup engine refuses at delete time - so they were measured,
counted in the total and then skipped item by item. Their locations also need
administrator rights (and, for Windows Update, a stopped service) that Podbye
does not take. Offering only what the engine will actually clean is the fix;
loosening the engine's protection is not.

An excluded-only category may carry counters but no executable paths.
"""
from __future__ import annotations

import os
import threading
from dataclasses import dataclass, field
from typing import Optional

from PySide6.QtCore import QThread, Signal

from app.models.finding import _format_size
from app.services.path_safety import is_link_or_junction, has_link_ancestor
from app.services import cleanup_policy, file_stamp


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
    policy_code: str = ""
    rule_id: str = ""
    excluded_counts: dict[str, int] = field(default_factory=dict)
    excluded_bytes: int = 0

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


def _scan_user_temp() -> Optional[QuickCleanupCategory]:
    """Walk the verified root once. Neither a TEMP alias nor a folder is a target."""
    policy = cleanup_policy.TempPolicy()
    root = policy.root
    if not root:
        return None

    category = QuickCleanupCategory(
        key="user_temp", label="Temp Files", subtitle=root, paths=[], size_bytes=0,
        file_count=0, policy_code="verified_temp", rule_id="temp_file",
    )

    def exclude(reason: str, size=0):
        counts = category.excluded_counts
        counts[reason] = counts.get(reason, 0) + 1
        category.excluded_bytes += size

    for parent, dirs, files in os.walk(root, onerror=lambda exc: exclude("unreadable")):
        _stop_if_cancelled()
        if issue := file_stamp.path_issue(parent):
            dirs.clear()
            exclude(issue)
            continue
        allowed = []
        for name in dirs:
            _stop_if_cancelled()
            path = os.path.join(parent, name)
            reason = cleanup_policy.blocked_reason(path) or file_stamp.path_issue(path)
            if reason:
                exclude(reason)
            else:
                allowed.append(name)
        dirs[:] = allowed
        for name in files:
            _stop_if_cancelled()
            path = os.path.join(parent, name)
            try:
                size = os.stat(path, follow_symlinks=False).st_size
            except OSError:
                exclude("unreadable")
                continue
            if not name.lower().endswith(".tmp"):
                exclude(cleanup_policy.blocked_reason(path)
                        or cleanup_policy.content_issue(path) or "temp_unverified", size)
                continue
            for _ in range(2):
                before = file_stamp.file_token(path)
                reason = policy.issue(path)
                if reason:
                    exclude(reason, size)
                    break
                try:
                    size = os.stat(path, follow_symlinks=False).st_size
                except OSError:
                    exclude("unreadable")
                    break
                if before and before == file_stamp.file_token(path):
                    category.paths.append(path)
                    category.scan_scope[path] = before
                    category.size_bytes += size
                    category.file_count += 1
                    break
            else:
                exclude("unstable", size)
    if not category.paths:
        if not category.excluded_counts:
            return None
        category.risk = "Protected"
        category.policy_code = next(iter(category.excluded_counts))
    return category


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
        if not os.path.isdir(base) or file_stamp.path_issue(base):
            continue
        try:
            with os.scandir(base) as it:
                for entry in it:
                    if not entry.is_dir(follow_symlinks=False) or file_stamp.path_issue(entry.path):
                        continue
                    candidate = os.path.join(entry.path, sub)
                    if os.path.isdir(candidate) and not file_stamp.path_issue(candidate):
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
    for d in cache_dirs:
        sz, fc = _measure_dir(d)
        if sz > 0 or fc > 0:
            paths.append(d)
            total += sz
            count += fc

    if not paths:
        return None

    subtitle = " · ".join(sorted(browsers)) if browsers else "Browsers"
    return QuickCleanupCategory(
        key="browser_cache",
        label="Browser Cache",
        subtitle=subtitle,
        paths=[],
        size_bytes=total,
        file_count=count,
        risk="Protected",
        policy_code="disabled",
        rule_id="browser_cache",
        excluded_counts={"disabled": count},
        excluded_bytes=total,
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
