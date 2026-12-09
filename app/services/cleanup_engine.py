"""Cleanup engine — move files/folders to Recycle Bin or permanently delete.

Permanent deletion requires a separate confirmed plan from a verified
Recycle Bin refusal. A recycle attempt never invokes permanent deletion.
"""
from __future__ import annotations

import os
import re
import ntpath
import copy
import errno
import hashlib
import stat
import threading
import time
from dataclasses import dataclass, field
from typing import Optional

from PySide6.QtCore import QObject, QThread, Signal

from app.services.keep_list import is_kept, kept_inside
from app.services.path_safety import has_link_ancestor, is_link_or_junction, contains_links


# ── Exception ────────────────────────────────────────────────────

class ProtectedPathError(Exception):
    """Raised when deletion is attempted on a protected system path."""


# ── Protected-path guard ─────────────────────────────────────────

# "c:" after the trailing slash is stripped — a whole drive.
_DRIVE_ROOT_RE = re.compile(r"[a-z]:")

_PROTECTED_SEGMENTS = {
    "windows", "system32", "syswow64", "winsxs",
    "programdata", "recovery", "boot",
    "$windows.~bt", "$windows.~ws",
    "msocache", "perflogs", ".ssh", "$recycle.bin",
}


# Why the executor refused a path, as stored in errors_by_path. English
# source text, translated where it is shown. The first group is Podbye's
# fixed protection; the second is content Podbye cannot vouch for, which the
# user may still review and remove by hand.
PROTECTED_REASONS = {
    "drive_root": "A whole drive. Podbye never removes it.",
    "system": "Windows or system location. Podbye never removes it.",
    "self": "Podbye's own files. Podbye never removes them.",
}
MANUAL_REVIEW_REASONS = {
    "link": "Contains a link or junction. Podbye does not remove links; review it manually.",
    "contains_system_name": ("Contains an item named like a Windows system folder. "
                             "Review it manually."),
    "contains_protected": "Contains protected app data. Review it manually.",
    "unreadable": "Part of it could not be read. Review it manually.",
}


def _is_protected_for_delete(path: str) -> bool:
    """Double-check path protection at delete time."""
    return bool(_protection_reason(path))


def _protection_reason(path: str) -> str:
    """The reason code the executor refuses *path* for, or "".

    Mirrors the logic in entity_detector._is_protected_path() so protection
    is enforced by the engine regardless of what the UI said at selection time.
    """
    # strip() before rstrip("/"): "  C:/  " has no trailing slash to strip
    # until the padding is gone, and it is a whole drive either way.
    norm = path.replace("\\", "/").strip().lower().rstrip("/")
    if not norm.strip() or _DRIVE_ROOT_RE.fullmatch(norm.strip()):
        return "drive_root"
    if path.strip() and (has_link_ancestor(path.strip()) or contains_links(path.strip())):
        return "link"
    norm = os.path.normpath(norm).replace("\\", "/").lower().rstrip("/")
    resolved = os.path.realpath(norm).replace("\\", "/").lower().rstrip("/")
    # A bare drive root, or nothing at all. No product story reaches here with
    # one — a file list holds files, and the confirm dialog screens folders —
    # but this is the layer that is supposed to hold "regardless of what the UI
    # said", and it did not hold for the single most destructive input there
    # is. Recycling C:/ is not a cleanup anyone can undo.
    if not norm.strip() or _DRIVE_ROOT_RE.fullmatch(norm.strip()):
        return "drive_root"
    from app.services.entity_detector import _is_protected_path
    if _is_protected_path(norm) or _is_protected_path(resolved):
        return "system"
    for part in (norm + "/" + resolved).split("/"):
        if part in _PROTECTED_SEGMENTS:
            return "system"
    from app.services.self_paths import self_roots
    roots = tuple(os.path.realpath(root).replace("\\", "/").lower().rstrip("/")
                  for root in self_roots())
    if any(p == root or p.startswith(root + "/")
           for p in (norm, resolved) for root in roots):
        return "self"
    if os.path.isdir(path):
        if any(root.startswith(p + "/") for p in (norm, resolved) for root in roots):
            return "self"
        unreadable = []
        for root, dirs, files in os.walk(path, followlinks=False, onerror=unreadable.append):
            if any(name.lower() in _PROTECTED_SEGMENTS for name in dirs + files):
                return "contains_system_name"
            prefix = root.replace("\\", "/").lower().rstrip("/") + "/"
            if "appdata/" in prefix and any(_is_protected_path(prefix + name.lower())
                                             for name in dirs + files):
                return "contains_protected"
        if unreadable:
            return "unreadable"
    return ""


def _scope_key(path: str) -> str:
    return os.path.abspath(path)


# Why an operation's scope could not be approved or no longer matches what was
# approved. English source text, translated where it is shown.
SCOPE_REASONS = {
    "link": "Contains a link or junction, so Podbye cannot verify what it would remove.",
    "special": "Contains a device or other special file that Podbye does not remove.",
    "missing": "It no longer exists.",
    "unreadable": "Podbye could not read all of it, so it cannot verify what it would remove.",
    "changed": ("Its contents changed after the cleanup was confirmed, often because an "
                "app is still using it. Close that app, scan again and retry."),
    "not_checked": "It was not verified before the cleanup was confirmed. Scan again and retry.",
}


def _scope_walk(path: str, should_stop, entries=None, on_entry=None) -> tuple[bytes | None, str]:
    """(token, reason): the fingerprint of *path*'s subtree, or None and why."""
    if should_stop():
        return None, "cancelled"
    if has_link_ancestor(path):
        return None, "link"
    digest = hashlib.sha256()
    pending = [path]
    try:
        while pending:
            if should_stop():
                return None, "cancelled"
            current = pending.pop()
            info = os.lstat(current)
            if stat.S_ISLNK(info.st_mode) or getattr(info, "st_reparse_tag", 0) & 0x20000000:
                return None, "link"
            if not (stat.S_ISREG(info.st_mode) or stat.S_ISDIR(info.st_mode)):
                return None, "special"
            fields = (current[len(path):], info.st_dev, info.st_ino, info.st_mode,
                      info.st_size, info.st_mtime_ns, info.st_ctime_ns)
            digest.update(repr(fields).encode("utf-8", "surrogatepass"))
            if on_entry is not None:
                on_entry()
            if entries is not None:
                if (not info.st_ino or getattr(info, "st_file_attributes", 0)
                        & stat.FILE_ATTRIBUTE_REPARSE_POINT):
                    return None, "link"
                entries[current] = info
            if stat.S_ISDIR(info.st_mode):
                with os.scandir(current) as listing:
                    children = []
                    for entry in listing:
                        if should_stop():
                            return None, "cancelled"
                        children.append(entry.path)
                pending.extend(sorted(children, reverse=True))
    except FileNotFoundError:
        return None, "missing" if current == path else "changed"
    except OSError:
        return None, "unreadable"
    return digest.digest(), ""


def cleanup_scope_token(path: str, should_stop=lambda: False, *, entries=None) -> bytes | None:
    """Fingerprint the names, identities and metadata covered by a shell operation."""
    return _scope_walk(path, should_stop, entries)[0]


def _expand_target(path: str, exclusions: list) -> list:
    from app.models.deletion_scope import expand_targets

    return expand_targets(path, exclusions) if exclusions else [path]


class ScopeCapture(dict):
    """Approved scope tokens by operation path, with why any could not be taken.

    A missing or None token never authorizes a shell call. Each target is
    fingerprinted on its own, so one large or unreadable folder cannot stop
    the rest of a selection from being verified.
    """

    def __init__(self):
        super().__init__()
        self.reasons: dict[str, str] = {}
        self.cancelled = False


def capture_cleanup_scope(paths: list, exclude_by_path: dict | None = None, *,
                          should_stop=lambda: False, progress=None) -> ScopeCapture:
    """Capture the concrete operations before displaying the confirmation.

    The walk has no time budget. It can take a while on a very large folder,
    so screens run it on a ScopeCaptureWorker with progress and Cancel; a
    cancelled capture authorizes nothing.
    """
    tokens = ScopeCapture()
    seen = [0]

    def counted():
        seen[0] += 1
        if progress is not None and seen[0] % 500 == 0:
            progress(seen[0])

    for path in paths:
        if should_stop():
            tokens.cancelled = True
            break
        exclusions = list((exclude_by_path or {}).get(path) or []) + kept_inside(path)
        for target in _expand_target(path, exclusions):
            if should_stop():
                tokens.cancelled = True
                break
            key = _scope_key(target)
            if key in tokens:
                continue
            token, reason = _scope_walk(key, should_stop, on_entry=counted)
            if reason == "cancelled":
                tokens.cancelled = True
                break
            tokens[key] = token
            if reason:
                tokens.reasons[key] = reason
    if progress is not None:
        progress(seen[0])
    return tokens


# How long a screen may fingerprint inline before handing the work to a
# ScopeCaptureWorker. An inline attempt that runs out is discarded whole and
# repeated in the background; a partial capture never authorizes anything.
INLINE_SCOPE_BUDGET_S = 0.2


def capture_cleanup_scope_inline(paths: list, exclude_by_path: dict | None = None,
                                 budget_s: float | None = None) -> ScopeCapture | None:
    """The complete capture if it finishes within the budget, else None."""
    deadline = time.monotonic() + (INLINE_SCOPE_BUDGET_S if budget_s is None else budget_s)
    capture = capture_cleanup_scope(paths, exclude_by_path,
                                    should_stop=lambda: time.monotonic() >= deadline)
    return None if capture.cancelled else capture


class ScopeCaptureWorker(QObject):
    """Runs capture_cleanup_scope off the UI thread.

    A Python thread rather than a QThread, and owned by no widget: the dialog
    that started it can be closed or garbage-collected mid-walk, and a QThread
    destroyed while running terminates the process. The thread keeps this
    object alive until it returns; Qt delivers the signals on the UI thread
    and drops them if the receiver is gone.

    Signals:
      progress(int)       — entries fingerprinted so far
      captured(object)    — the ScopeCapture, cancelled or complete
    """

    progress = Signal(int)
    captured = Signal(object)

    def __init__(self, paths: list, exclude_by_path: dict | None = None):
        super().__init__()
        self._paths = list(paths)
        self._exclude_by_path = copy.deepcopy(exclude_by_path or {})
        self._cancel = False
        self._thread: threading.Thread | None = None

    def start(self):
        self._thread = threading.Thread(target=self.run, name="podbye-scope-check", daemon=True)
        self._thread.start()

    def cancel(self):
        self._cancel = True

    requestInterruption = cancel

    def isRunning(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def wait(self, timeout_ms: int | None = None) -> bool:
        if self._thread is not None:
            self._thread.join(None if timeout_ms is None else timeout_ms / 1000)
        return not self.isRunning()

    def run(self):
        capture = capture_cleanup_scope(
            self._paths, self._exclude_by_path,
            should_stop=lambda: self._cancel, progress=self._emit_progress)
        if self._cancel:
            capture.cancelled = True
        try:
            self.captured.emit(capture)
        except RuntimeError:
            pass

    def _emit_progress(self, entries: int):
        try:
            self.progress.emit(entries)
        except RuntimeError:
            pass


# ── Result dataclass ─────────────────────────────────────────────

@dataclass(frozen=True)
class PermanentCandidate:
    scope: bytes
    estimated_bytes: int
    is_temp: bool
    # For an extra duplicate copy: the copy that stays, re-checked before deletion.
    keeper: str = ""


# Why an extra duplicate copy was left in place. English source text,
# translated where it is shown.
DUPLICATE_REASONS = {
    "missing": "The copy Podbye would keep no longer exists, so this duplicate was left in place.",
    "not_plain": ("The copy Podbye would keep is no longer a plain file, so this duplicate "
                  "was left in place."),
    "mismatch": ("The copy Podbye would keep no longer matches this one, so this duplicate "
                 "was left in place. Scan again."),
    "unreadable": ("The copy Podbye would keep could not be read to confirm it matches, so "
                   "this duplicate was left in place."),
    "same": "This is the copy Podbye would keep, so it was left in place.",
    "removed": ("The copy Podbye would keep was removed in this cleanup, so this duplicate "
                "was left in place."),
}


# Every message a pre-removal check leaves in errors_by_path for a path it
# refused. Such a failure is Podbye declining to act, not Windows failing to.
TEMP_CHANGED = "Temp contents changed since detection. Scan again."
TEMP_RECENT = "Temp contents are recent or unreadable. Scan again."
NO_PERMANENT_APPROVAL = "No verified permanent deletion approval for this path"
CLOUD_UNVERIFIED = "Cloud-sync locations could not be verified."
# A permanent deletion the user cancelled while it was inside a folder.
PERMANENT_STOPPED = ("Stopped part-way because you cancelled. What was already "
                     "deleted cannot be restored; the rest was left in place.")


def verification_messages() -> set:
    return (set(SCOPE_REASONS.values()) | set(DUPLICATE_REASONS.values())
            | {TEMP_CHANGED, TEMP_RECENT, NO_PERMANENT_APPROVAL, CLOUD_UNVERIFIED,
               "Cleanup scope changed or could not be verified. "
               "Scan again or select a smaller scope."})


def count_verification_failures(failed, errors_by_path: dict) -> int:
    """How many *failed* paths a pre-removal check refused (legacy text included)."""
    known = verification_messages()
    return sum(1 for path in failed if (errors_by_path or {}).get(path) in known)


def _duplicate_keeper_problem(copy_path: str, keeper: str, removed: set,
                              should_stop=lambda: False) -> str:
    """"" when *keeper* still holds exactly what *copy_path* holds, else a reason code.

    The detector compared hashes when it ran; by cleanup time the kept copy
    may have been moved, edited or deleted, and removing the "extra" copy
    would then remove the last one. Compared byte for byte, here, right
    before the shell call.
    """
    def same_name(a, b):
        return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))

    if same_name(copy_path, keeper):
        return "same"
    if any(same_name(keeper, p) for p in removed):
        return "removed"
    try:
        kept = os.lstat(keeper)
        extra = os.lstat(copy_path)
    except FileNotFoundError:
        return "missing"
    except OSError:
        return "unreadable"
    if (not stat.S_ISREG(kept.st_mode)
            or getattr(kept, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        return "not_plain"
    if (kept.st_dev, kept.st_ino) == (extra.st_dev, extra.st_ino) and kept.st_ino:
        return ""      # two names for one file: the data stays under the keeper's
    if kept.st_size != extra.st_size:
        return "mismatch"
    try:
        with open(keeper, "rb") as a, open(copy_path, "rb") as b:
            while True:
                if should_stop():
                    return "unreadable"
                left, right = a.read(1 << 20), b.read(1 << 20)
                if left != right:
                    return "mismatch"
                if not left:
                    return ""
    except OSError:
        return "unreadable"


@dataclass
class CleanupResult:
    succeeded: list = field(default_factory=list)          # paths successfully recycled/deleted
    in_use: list = field(default_factory=list)             # paths skipped because Windows/app still uses them
    failed: list = field(default_factory=list)             # paths that hit unexpected errors
    skipped_protected: list = field(default_factory=list)  # paths skipped (protected)
    # Paths skipped because the user marked them Keep. Kept apart from
    # skipped_protected on purpose: one is Podbye's judgement about the system,
    # the other is the user's standing instruction about their own files, and
    # a result that blurs them cannot explain itself.
    skipped_kept: list = field(default_factory=list)
    # Paths that were removed from disk but did NOT land in the Recycle Bin,
    # so they are gone for good. Subset of `succeeded` — the removal did work,
    # it just was not recoverable. Callers must not describe these as restorable.
    not_recycled: list = field(default_factory=list)
    # Paths deliberately left alone because the Recycle Bin would not have
    # taken them, so honouring the request would have meant destroying them.
    # Nothing here was touched: it is a refusal, not a failure and not a
    # removal. path -> reason ("too_large" | "bin_disabled").
    skipped_not_recyclable: dict = field(default_factory=dict)
    permanent_candidates: dict[str, PermanentCandidate] = field(default_factory=dict)
    # Paths left alone because they sit in a cloud-sync folder and the caller
    # did not pass the user's acknowledgment that recycling them deletes them
    # from the cloud account too. Refused here, not only in the dialog, because
    # the dialog's auto-confirm path never looked at its checkbox.
    skipped_cloud: list = field(default_factory=list)
    # Bytes each succeeded path moved. total_bytes_freed is their sum; callers
    # that report per category or per item read this instead of dividing it.
    bytes_by_path: dict = field(default_factory=dict)
    total_bytes_freed: int = 0
    errors_by_path: dict = field(default_factory=dict)     # path → error string
    error_codes_by_path: dict = field(default_factory=dict)  # path → parsed Windows error code
    session_changed: bool = False
    cancelled: bool = False
    unattempted: list = field(default_factory=list)


def merge_permanent_followup(result: CleanupResult, followup: CleanupResult) -> CleanupResult:
    """One result describing a recycle run and the permanent deletion that followed it.

    Items the follow-up deleted stop being "kept on disk"; whatever it could
    not delete is reported with its reason. The inputs are not modified.
    """
    merged = copy.deepcopy(result)
    for path in followup.succeeded:
        merged.skipped_not_recyclable.pop(path, None)
        merged.errors_by_path.pop(path, None)
    merged.permanent_candidates = {}
    merged.succeeded += [p for p in followup.succeeded if p not in merged.succeeded]
    merged.not_recycled += [p for p in followup.not_recycled if p not in merged.not_recycled]
    for name in ("in_use", "failed", "skipped_protected", "skipped_kept", "skipped_cloud"):
        current = getattr(merged, name)
        current += [p for p in getattr(followup, name) if p not in current]
    merged.bytes_by_path.update(followup.bytes_by_path)
    merged.total_bytes_freed += followup.total_bytes_freed
    merged.errors_by_path.update(followup.errors_by_path)
    merged.error_codes_by_path.update(followup.error_codes_by_path)
    merged.cancelled = result.cancelled or followup.cancelled
    return merged


# ERROR_SHARING_VIOLATION and ERROR_LOCK_VIOLATION, as Win32 codes and as the
# HRESULTs IFileOperation reports, plus the copy engine's own sharing
# violations (COPYENGINE_E_SHARING_VIOLATION_SRC / _DEST).
_LOCK_ERROR_CODES = {32, 33, 0x80070020, 0x80070021, 0x80270027, 0x80270028}


def _extract_windows_error_code(err: str) -> Optional[int]:
    """Best-effort parse of a Windows error code from an error string."""
    if not err:
        return None
    patterns = [
        r"winerror\s+(\d+)",
        r"error\s+0x([0-9a-fA-F]+)",
        r"error\s+(\d+)",
    ]
    lowered = err.lower()
    for pattern in patterns:
        match = re.search(pattern, lowered)
        if not match:
            continue
        try:
            base = 16 if "0x" in pattern else 10
            return int(match.group(1), base)
        except ValueError:
            return None
    return None


def _is_expected_in_use_error(err: str) -> bool:
    """Return True for common Windows file-lock/share-violation cases."""
    code = _extract_windows_error_code(err)
    if code in _LOCK_ERROR_CODES:
        return True

    lowered = (err or "").lower()
    markers = (
        "being used by another process",
        "used by another process",
        "because it is being used",
        "sharing violation",
        "file is in use",
        "directory is not empty",
    )
    return any(marker in lowered for marker in markers)


def _cloud_roots() -> dict | None:
    """Cloud-sync roots on this machine, read at delete time.

    A seam for tests, and a fresh read on purpose: the worker must not trust
    what a scan - possibly one reopened from History - believed days ago.
    """
    try:
        from app.services.cloud_detector import detect_cloud_roots
        return detect_cloud_roots()
    except Exception:
        return None


# ── Size helper ──────────────────────────────────────────────────

def _get_size(path: str) -> int:
    """Best-effort byte count of a file or directory tree."""
    try:
        if os.path.isfile(path):
            return os.path.getsize(path)
        total = 0
        for dirpath, dirs, filenames in os.walk(path):
            dirs[:] = [d for d in dirs if not is_link_or_junction(os.path.join(dirpath, d))]
            for fn in filenames:
                try:
                    if is_link_or_junction(os.path.join(dirpath, fn)):
                        continue
                    total += os.path.getsize(os.path.join(dirpath, fn))
                except OSError:
                    pass
        return total
    except OSError:
        return 0


# ── Windows Recycle Bin ────────────────────────────────────────

def _recycle_one(path: str) -> Optional[str]:
    from app.services.recycle_api import recycle_one
    return recycle_one(path)


def _local_delete_path(path: str) -> bool:
    drive, tail = ntpath.splitdrive(path)
    if (not re.fullmatch(r"[A-Za-z]:", drive) or not tail.startswith(("\\", "/"))
            or ":" in tail or any(part in (".", "..") or part != part.rstrip(" .")
                                   for part in re.split(r"[/\\]", tail))):
        return False
    try:
        import ctypes
        return ctypes.windll.kernel32.GetDriveTypeW(ctypes.c_wchar_p(drive + "\\")) in (2, 3, 6)
    except (AttributeError, OSError):
        return False


def _record_success(result, path, size, *, permanent=False):
    result.succeeded.append(path)
    if permanent:
        result.not_recycled.append(path)
    result.bytes_by_path[path] = size
    result.total_bytes_freed += size


class _Stopped(Exception):
    pass


def _delete_one(entries: dict, result: CleanupResult, cancelled=None) -> Optional[str]:
    """Remove only verified members. Directories must be empty at removal.

    *cancelled* is asked before each member: one folder can hold tens of
    thousands of files, and Cancel used to wait for all of them to go.
    """
    removed = {}

    def verify(item, expected, is_dir):
        live = os.lstat(item)
        if (live.st_dev, live.st_ino, live.st_mode) != (
                expected.st_dev, expected.st_ino, expected.st_mode):
            raise OSError("Cleanup scope changed. Scan again.")
        if getattr(live, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise OSError("A reparse point appeared in the cleanup scope.")
        if not is_dir and (live.st_size, live.st_mtime_ns, live.st_ctime_ns) != (
                expected.st_size, expected.st_mtime_ns, expected.st_ctime_ns):
            raise OSError("Cleanup scope changed. Scan again.")

    def remove(item, expected):
        if cancelled is not None and cancelled():
            raise _Stopped()
        if has_link_ancestor(item) or is_kept(item):
            raise OSError("The cleanup path is now a link or marked Keep.")
        parent = os.path.dirname(item)
        while parent in entries:
            verify(parent, entries[parent], True)
            parent = os.path.dirname(parent)
        is_dir = stat.S_ISDIR(expected.st_mode)
        verify(item, expected, is_dir)
        if is_dir:
            os.rmdir(item)
        else:
            os.unlink(item)
        removed[item] = 0 if is_dir else expected.st_size

    try:
        for item, expected in entries.items():
            if not stat.S_ISDIR(expected.st_mode):
                remove(item, expected)
        for item, expected in reversed(entries.items()):
            if stat.S_ISDIR(expected.st_mode):
                remove(item, expected)
    except _Stopped:
        for item, size in removed.items():
            _record_success(result, item, size, permanent=True)
        return PERMANENT_STOPPED
    except OSError as exc:
        # A folder operation is not atomic. Keep the receipt for each member
        # removed before the failure, and let the worker report the parent.
        for item, size in removed.items():
            _record_success(result, item, size, permanent=True)
        if getattr(exc, "winerror", None) == 145 or exc.errno == errno.ENOTEMPTY:
            return "A directory still contains unremoved items. Scan again."
        return str(exc)
    return None


# ── Public API ───────────────────────────────────────────────────

# Additional aggregate diagnostics for large items. The modern API's per-item
# receipt, recycle-only request and pre-operation guards provide safety.
_VERIFY_RECYCLED_MIN_BYTES = 256 * 1024 * 1024   # 256 MB


def _bin_size_for(path: str) -> Optional[int]:
    """Bytes currently in the Recycle Bin of *path*'s volume, or None."""
    drive = os.path.splitdrive(os.path.abspath(path))[0]
    if not drive:
        return None
    try:
        from app.services.recycle_bin import recycle_bin_status
        size, count = recycle_bin_status(drive + "\\")
    except Exception:
        return None
    # recycle_bin_status reports (0, 0) both for an empty bin and for an
    # unavailable API. An unavailable API must not be read as "nothing
    # arrived", so treat the all-zero answer as "no measurement".
    return None if (size == 0 and count == 0) else size


def _refuses_to_recycle(path: str, size: int) -> str:
    """Why the bin would not take *path*, or "".

    Asked before anything is deleted, alongside the modern API's explicit
    recycle request. Disabled bins and oversized items are skipped; a user
    who chose the Recycle Bin has not consented to permanent deletion.

    An unreadable or incomplete policy refuses the operation before touching
    the file. Post-hoc bin measurements are diagnostics, not a safety guard.
    """
    try:
        from app.services.recycle_bin import recycle_bin_policy
        return recycle_bin_policy(path).refuses(size)
    except Exception:
        return "policy_unknown"


def move_to_recycle_bin(paths: list) -> CleanupResult:
    """Move each path to the Windows Recycle Bin.

    Protected paths are silently skipped (counted in skipped_protected).
    Errors on individual paths do not abort the rest of the batch.

    The native API requires a per-item receipt before reporting success.
    Global bin-size changes cannot prove what happened to an individual item.
    """
    result = CleanupResult()
    for path in paths:
        if _is_protected_for_delete(path):
            result.skipped_protected.append(path)
            continue
        # Enforced here, not only in the UI. A session reopened from History
        # carries entity dicts built before the user marked anything Keep, so
        # the only layer that can be trusted to hold is the one doing the
        # deleting.
        if is_kept(path):
            result.skipped_kept.append(path)
            continue
        size = _get_size(path)
        refusal = _refuses_to_recycle(path, size)
        if refusal:
            result.skipped_not_recyclable[path] = refusal
            continue
        err = _recycle_one(path)
        if err:
            result.errors_by_path[path] = err
            code = _extract_windows_error_code(err)
            if code is not None:
                result.error_codes_by_path[path] = code
            if _is_expected_in_use_error(err):
                result.in_use.append(path)
            else:
                result.failed.append(path)
        else:
            result.succeeded.append(path)
            result.bytes_by_path[path] = size
            result.total_bytes_freed += size
    return result


def permanent_delete(paths: list, perm_delete_enabled: bool) -> CleanupResult:
    """Reject legacy path-only requests. Use a confirmed retry plan."""
    if not perm_delete_enabled:
        raise ValueError("Permanent delete is disabled in settings")
    for path in paths:
        if _is_protected_for_delete(path):
            raise ProtectedPathError(
                f"Protected path cannot be permanently deleted: {path}"
            )
        # A Keep mark is not advice. Nothing about this call is reversible, so
        # it refuses rather than skipping, exactly as it does for a protected
        # path.
        if is_kept(path):
            raise ProtectedPathError(
                f"Path is marked Keep and cannot be deleted: {path}"
            )
    raise ValueError("Permanent cleanup requires a verified and confirmed retry plan")


# ── Background worker ─────────────────────────────────────────────

class CleanupWorker(QThread):
    """Runs cleanup operations off the UI thread.

    Signals:
      progress(done, total, current_path) — emitted before each item
      log_line(str)                        — operator-feed messages
      finished(CleanupResult)              — emitted when all items processed
    """

    progress = Signal(int, int, str)   # done, total, path
    log_line = Signal(str)
    finished = Signal(object)          # CleanupResult

    MODE_RECYCLE   = "recycle_bin"
    MODE_PERMANENT = "permanent"

    def __init__(self, paths: list, mode: str = MODE_RECYCLE,
                 perm_delete_enabled: bool = False, parent=None,
                 exclude_by_path: dict | None = None,
                 allow_cloud: bool = False,
                 selection_scopes: list[dict] | None = None,
                 session_is_current=None,
                 approved_scope: dict | None = None,
                 temp_paths=(), temp_scan_scope: dict | None = None,
                 permanent_plan: dict[str, PermanentCandidate] | None = None):
        super().__init__(parent)
        self._paths = list(paths)
        self._mode = mode
        # The old settings flag cannot authorize an irreversible operation.
        self._permanent_plan = dict(permanent_plan or {})
        # Expand again against live Keep marks. The approved scope still
        # limits which resulting paths can reach the shell.
        self._exclude_by_path = copy.deepcopy(exclude_by_path or {})
        # True only when the user ticked "I understand this will delete files
        # from my cloud account". Without it, a path in a cloud-sync folder is
        # refused here whatever the screen that queued it believed.
        self._allow_cloud = bool(allow_cloud)
        # An independent snapshot of what was confirmed. Caller paths cannot
        # broaden an explicit file selection, even to its containing folder.
        self._selection_scopes = copy.deepcopy(selection_scopes)
        self._session_is_current = session_is_current
        self._approved_scope = None if approved_scope is None else dict(approved_scope)
        self._temp_paths = set(temp_paths)
        self._temp_scan_scope = dict(temp_scan_scope or {})
        self._temp_targets = set()
        self._cancel = False
        # Extra duplicate copy -> the copy that stays, from the confirmed
        # selection (or the permanent plan, which carries it forward).
        self._duplicate_keepers = {}
        for scope in self._selection_scopes or ():
            if scope.get("entity_type") == "duplicate_group" and scope.get("path"):
                for copy_path in scope.get("removable_duplicate_paths") or ():
                    if copy_path:
                        self._duplicate_keepers[copy_path] = scope["path"]
        for path, target in self._permanent_plan.items():
            if target.keeper:
                self._duplicate_keepers[path] = target.keeper

    @classmethod
    def for_permanent_retry(cls, candidates, *, session_is_current=None, parent=None):
        plan = dict(candidates)
        return cls(
            list(plan), mode=cls.MODE_PERMANENT, permanent_plan=plan,
            approved_scope={_scope_key(path): target.scope for path, target in plan.items()},
            temp_paths={path for path, target in plan.items() if target.is_temp},
            session_is_current=session_is_current, parent=parent,
        )

    def _selection_allows(self, path: str) -> bool:
        if self._selection_scopes is None:
            return True  # legacy folder callers still carry their explicit paths
        from app.models.deletion_scope import covers, is_folder_backed
        from app.models.risk import is_protected
        for scope in self._selection_scopes:
            if is_protected(scope.get("risk")) or not covers(scope, path):
                continue
            if not is_folder_backed(scope) and not os.path.isfile(path):
                continue  # a selected file replaced by a directory is not consent
            return True
        return False

    def _expanded_paths(self, result: CleanupResult | None = None) -> list:
        """Replace each folder that holds another finding, or something the
        user is keeping, with the parts it owns. Runs on the worker thread.

        Keep is read here, live, rather than trusted from the caller: a kept
        folder inside a target is carved around no matter which screen queued
        the target or how old the scan behind it is.
        """
        if result is None:
            result = CleanupResult()
        out = []
        for path in self._paths:
            if self._cancel:
                break
            if self._mode == self.MODE_PERMANENT:
                # A confirmed retry lists concrete roots. A new Keep mark
                # must refuse a root, never generate different delete targets.
                if path in self._temp_paths:
                    self._temp_targets.add(path)
                out.append(path)
                continue
            if path in self._temp_scan_scope:
                expected = self._temp_scan_scope[path]
                if expected is None or cleanup_scope_token(path, lambda: self._cancel) != expected:
                    if not self._cancel:
                        self._scope_failure(result, path, TEMP_CHANGED)
                    continue
            nested = list(self._exclude_by_path.get(path) or [])
            kept = kept_inside(path)
            owned = _expand_target(path, nested + kept)
            if path in self._temp_paths:
                self._temp_targets.update(owned)
            out.extend(owned)
            if not nested and not kept:
                continue
            parts = [f"{len(owned)} part(s)"]
            if nested:
                parts.append(f"keeping {len(nested)} nested finding(s)")
            if kept:
                parts.append(f"leaving {len(kept)} kept folder(s) in place")
            self.log_line.emit(
                f"[cleanup] {os.path.basename(path) or path}: "
                + ", ".join(parts))
        return out

    def _scope_failure(self, result, path, reason):
        result.failed.append(path)
        result.errors_by_path[path] = reason
        self.log_line.emit(f"[cleanup] skipped: {path}: {reason}")

    def cancel(self):
        self._cancel = True

    def _check_session(self, result: CleanupResult) -> bool:
        if self._session_is_current is None or self._session_is_current():
            return True
        result.session_changed = True
        self.log_line.emit("[cleanup] stopped: the active scan changed")
        return False

    def run(self):
        result = CleanupResult()
        permanent = self._mode == self.MODE_PERMANENT
        if not self._check_session(result):
            if permanent:
                result.unattempted = list(self._permanent_plan)
            self.finished.emit(result)
            return
        self._paths = self._expanded_paths(result)
        cloud_roots = _cloud_roots()
        total = len(self._paths)
        mode_label = "Recycle Bin" if self._mode == self.MODE_RECYCLE else "permanent delete"
        self.log_line.emit(f"[cleanup] moving {total} item(s) → {mode_label}...")

        for i, path in enumerate(self._paths):
            if self._cancel:
                self.log_line.emit("[cleanup] cancelled by user")
                break
            if not self._check_session(result):
                break

            self.progress.emit(i, total, path)

            if permanent and (path not in self._permanent_plan or not _local_delete_path(path)):
                self._scope_failure(result, path, NO_PERMANENT_APPROVAL)
                continue

            if not self._selection_allows(path):
                result.skipped_protected.append(path)
                result.errors_by_path[path] = "Outside the confirmed cleanup selection"
                self.log_line.emit(f"[cleanup] skipped (outside selection): {path}")
                continue

            protection = _protection_reason(path)
            if protection:
                result.skipped_protected.append(path)
                result.errors_by_path[path] = (PROTECTED_REASONS.get(protection)
                                               or MANUAL_REVIEW_REASONS[protection])
                self.log_line.emit(f"[cleanup] skipped (protected, {protection}): "
                                   f"{os.path.basename(path)}")
                continue

            # The user's Keep mark, enforced where the deleting happens. The
            # screens filter kept items out of their plans too; this is the
            # layer that holds when one of them does not.
            if is_kept(path):
                result.skipped_kept.append(path)
                self.log_line.emit(f"[cleanup] skipped (kept): {os.path.basename(path)}")
                continue

            provider = None
            if cloud_roots:
                from app.services.cloud_detector import is_cloud_path
                # Check the expanded operation, including a parent containing
                # a sync root. Excluded/kept subtrees have already been carved out.
                provider = is_cloud_path(path, cloud_roots)
                if provider and (permanent or not self._allow_cloud):
                    result.skipped_cloud.append(path)
                    self.log_line.emit(
                        f"[cleanup] skipped (cloud-synced, {provider}): "
                        f"{os.path.basename(path)} — removing it would delete "
                        f"it from the cloud account, which was not confirmed")
                    continue

            size = 0 if permanent else _get_size(path)

            refusal = "" if permanent else _refuses_to_recycle(path, size)
            if refusal:
                result.skipped_not_recyclable[path] = refusal

            if path in self._temp_targets:
                from app.services.quick_cleanup_detector import _newest_mtime, TEMP_MIN_AGE_SECONDS
                if _newest_mtime(path) > time.time() - TEMP_MIN_AGE_SECONDS:
                    self._scope_failure(result, path, TEMP_RECENT)
                    continue

            entries = {} if permanent else None
            if self._approved_scope is not None or permanent:
                key = _scope_key(path)
                expected = (self._permanent_plan[path].scope if permanent
                            else self._approved_scope.get(key))
                live, live_reason = _scope_walk(key, lambda: self._cancel, entries)
                if expected is None or live != expected:
                    result.skipped_not_recyclable.pop(path, None)
                    if not self._cancel:
                        if expected is None:
                            why = getattr(self._approved_scope, "reasons", {}).get(key, "not_checked")
                        else:
                            why = live_reason or "changed"
                        self._scope_failure(result, path, SCOPE_REASONS.get(why, SCOPE_REASONS["changed"]))
                    continue

            # Keep marks can change while a plan is being checked. A newly
            # kept descendant must stop the whole shell operation.
            if is_kept(path) or (os.path.isdir(path) and kept_inside(path)):
                result.skipped_not_recyclable.pop(path, None)
                result.skipped_kept.append(path)
                continue
            if permanent:
                from app.services.cloud_detector import is_cloud_path
                fresh_roots = _cloud_roots()
                if fresh_roots is None:
                    self._scope_failure(result, path, CLOUD_UNVERIFIED)
                    continue
                if is_cloud_path(path, fresh_roots):
                    result.skipped_cloud.append(path)
                    continue
            if self._cancel:
                self.log_line.emit("[cleanup] cancelled by user")
                break
            if not self._check_session(result):
                break
            if self._cancel:
                break
            keeper = self._duplicate_keepers.get(path)
            if keeper:
                problem = _duplicate_keeper_problem(path, keeper, set(result.succeeded),
                                                    lambda: self._cancel)
                if problem:
                    result.skipped_not_recyclable.pop(path, None)
                    self._scope_failure(result, path, DUPLICATE_REASONS[problem])
                    continue
            if refusal:
                if (refusal in {"too_large", "bin_disabled", "policy_unknown"}
                        and self._approved_scope is not None and live is not None
                        and cloud_roots is not None and not provider and _local_delete_path(path)):
                    result.permanent_candidates[path] = PermanentCandidate(
                        live, size, path in self._temp_targets, keeper or "")
                self.log_line.emit(
                    f"[cleanup] kept on disk: {path}; Recycle Bin policy refused it. "
                    "Permanent deletion requires separate approval.")
                continue
            err = (_delete_one(entries, result, lambda: self._cancel) if permanent
                   else _recycle_one(path))
            if err == PERMANENT_STOPPED:
                # Not a failure: the path stays unattempted, so the run reads
                # as cancelled, and its reason says what part-way means.
                result.errors_by_path[path] = err
                self.log_line.emit("[cleanup] cancelled by user part-way through "
                                   f"{os.path.basename(path)}")
                break

            if err:
                result.errors_by_path[path] = err
                code = _extract_windows_error_code(err)
                if code is not None:
                    result.error_codes_by_path[path] = code
                if _is_expected_in_use_error(err):
                    result.in_use.append(path)
                    self.log_line.emit(
                        f"[cleanup] in use: {os.path.basename(path)} — still used by Windows or another app"
                    )
                else:
                    result.failed.append(path)
                    self.log_line.emit(
                        f"[cleanup] failed: {os.path.basename(path)} — {err}"
                    )
            else:
                if permanent:
                    size = sum(info.st_size for info in entries.values()
                               if stat.S_ISREG(info.st_mode))
                _record_success(result, path, size, permanent=permanent)

        result.cancelled = self._cancel
        if permanent:
            accounted_for = set(result.succeeded + result.failed + result.in_use
                                + result.skipped_protected + result.skipped_kept + result.skipped_cloud)
            result.unattempted = [p for p in self._permanent_plan if p not in accounted_for]
            result.cancelled = self._cancel and bool(result.unattempted)
        if not result.cancelled and not result.session_changed:
            self.progress.emit(total, total, "")

        parts = [f"{len(result.succeeded)} succeeded"]
        if result.in_use:
            parts.append(f"{len(result.in_use)} in use")
        if result.failed:
            parts.append(f"{len(result.failed)} failed")
        if result.skipped_protected:
            parts.append(f"{len(result.skipped_protected)} protected skipped")
        if result.skipped_kept:
            parts.append(f"{len(result.skipped_kept)} kept skipped")
        if result.skipped_cloud:
            parts.append(f"{len(result.skipped_cloud)} cloud skipped")
        self.log_line.emit(f"[cleanup] done: {', '.join(parts)}")

        self.finished.emit(result)
