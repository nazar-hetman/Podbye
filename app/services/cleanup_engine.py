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
from contextlib import ExitStack
from dataclasses import dataclass, field
from itertools import accumulate
from typing import Optional

from PySide6.QtCore import QObject, QThread, Signal

from app.services.keep_list import cleanup_settings_current, is_kept, kept_inside
from app.services.recycle_api import (
    RecycleMismatch, UnverifiedRecycle, expected_identity, recycle_batch)
from app.services.windows_file_metadata import file_change_time
from app.services.cleanup_identity import (
    NamedDataError, ancestors, checked_handle, file_stamp, parent_stamp, remove_verified)
from app.services.path_safety import has_link_ancestor, is_link_or_junction, link_or_unreadable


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


def protected_by_name(path: str) -> bool:
    """Whether *path* lies in a protected place, judged by its name alone.

    For lists of thousands of files; nothing on disk is read. _protection_reason
    still decides before anything is removed.
    """
    from app.services.entity_detector import _is_protected_path
    norm = os.path.normpath(path).replace("\\", "/").lower()
    return _is_protected_path(norm) or not _PROTECTED_SEGMENTS.isdisjoint(norm.split("/"))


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
    if path.strip():
        if has_link_ancestor(path.strip()):
            return "link"
        # The same walk as before and the same refusal; a part it cannot
        # read now says so instead of claiming a link.
        blocked = link_or_unreadable(path.strip())
        if blocked:
            return blocked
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
    roots = _resolved_self_roots()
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


# Podbye's own roots, resolved. The check above runs for every file cleanup
# recycles, and resolving the same three folders each time was 16 path
# resolutions per file. Re-resolved whenever the roots change and at least
# every few seconds.
_SELF_ROOTS_TTL_S = 2.0
_self_roots_cache: tuple = (0.0, None, ())


def _resolved_self_roots() -> tuple[str, ...]:
    global _self_roots_cache
    from app.services.self_paths import self_roots
    roots = self_roots()
    now = time.monotonic()
    expires, cached_for, resolved = _self_roots_cache
    if cached_for != roots or now >= expires:
        resolved = tuple(os.path.realpath(root).replace("\\", "/").lower().rstrip("/")
                         for root in roots)
        _self_roots_cache = (now + _SELF_ROOTS_TTL_S, roots, resolved)
    return resolved


def _scope_key(path: str) -> str:
    return os.path.abspath(path)


# Why an operation's scope could not be approved or no longer matches what was
# approved. English source text, translated where it is shown.
SCOPE_REASONS = {
    "streams": "This item contains additional data streams. Review it manually.",
    "link": "Contains a link or junction, so Podbye cannot verify what it would remove.",
    "special": "Contains a device or other special file that Podbye does not remove.",
    "missing": "It no longer exists.",
    "unreadable": "Podbye could not read all of it, so it cannot verify what it would remove.",
    # Raised before confirmation too (a file that no longer matches the scan),
    # so it must not say "after the cleanup was confirmed".
    "changed": ("It changed after Podbye checked it, often because an app is still "
                "using it. Close that app, scan again and retry."),
    "not_checked": "It was not verified before the cleanup was confirmed. Scan again and retry.",
}


@dataclass(frozen=True, slots=True)
class ApprovedFile:
    path: str
    stamp: bytes
    size: int
    volume: int = 0  # st_dev: the volume holding the file (identity plumbing)
    file_id: int = 0  # st_ino: the file's identity on that volume (identity plumbing)


# NTFS marks a folder's own name entry with this bit, "has an index of names"
# (FILE_ATTR_I30_INDEX_PRESENT in ntfs-3g). It says only that this is a folder,
# and is not among the attributes Windows documents. Windows sometimes passes it
# on for a folder that is closed, and no longer while a program has that open.
_NTFS_NAME_INDEX = 0x10000000


def _own_metadata(info) -> tuple[int, int]:
    """(size, attributes) of an entry, as far as only a change can change them.

    A folder's own size is that of its list of names on disk. Windows can report
    it as 0 while a program has the folder open, or just after. What is in the
    folder is compared entry by entry, so its size says nothing more.
    """
    attributes = getattr(info, "st_file_attributes", 0)
    if stat.S_ISDIR(info.st_mode):
        return 0, attributes & ~_NTFS_NAME_INDEX
    return info.st_size, attributes


def _scope_walk(path: str, should_stop, entries=None, on_entry=None, *,
                check_streams=False, files=None, changes=None) -> tuple[bytes | None, str]:
    """(token, reason): the fingerprint of *path*'s subtree, or None and why."""
    if should_stop():
        return None, "cancelled"
    if has_link_ancestor(path):
        return None, "link"
    digest = hashlib.sha256()
    pending = [path]
    current = path
    parents = {}
    try:
        for parent in ancestors(path):
            digest.update(repr(parent).encode("utf-8", "surrogatepass"))
        while pending:
            if should_stop():
                return None, "cancelled"
            current = pending.pop()
            info = os.lstat(current)
            if stat.S_ISLNK(info.st_mode) or getattr(info, "st_reparse_tag", 0) & 0x20000000:
                return None, "link"
            if not (stat.S_ISREG(info.st_mode) or stat.S_ISDIR(info.st_mode)):
                return None, "special"
            if check_streams:
                with checked_handle(current, info, check_streams=True):
                    pass
            change = file_change_time(current) if stat.S_ISREG(info.st_mode) else None
            if changes is not None and change is not None:
                changes[current] = change
            size, attributes = _own_metadata(info)
            fields = (current[len(path):], info.st_dev, info.st_ino, info.st_mode, change,
                      size, info.st_mtime_ns, info.st_ctime_ns, info.st_nlink, attributes)
            digest.update(repr(fields).encode("utf-8", "surrogatepass"))
            if on_entry is not None:
                on_entry()
            if files is not None and stat.S_ISREG(info.st_mode):
                parent = os.path.dirname(current)
                if parent not in parents:
                    parents[parent] = parent_stamp(current)
                stamp = file_stamp(info, parents[parent], change)
                if not stamp:
                    return None, "unreadable"
                files.append(ApprovedFile(current, stamp, info.st_size,
                                          info.st_dev, info.st_ino))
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
    except NamedDataError:
        return None, "streams"
    except FileNotFoundError:
        return None, "missing" if current == path else "changed"
    except OSError:
        return None, "unreadable"
    return digest.digest(), ""


def cleanup_scope_token(path: str, should_stop=lambda: False, *, entries=None) -> bytes | None:
    """Fingerprint the names, identities and metadata covered by a shell operation."""
    return _scope_walk(path, should_stop, entries)[0]


def observe_cleanup_files(path, should_stop):
    """Record the exact files measured by Quick Cleanup in the same walk."""
    files = []
    token, _ = _scope_walk(_scope_key(path), should_stop, files=files)
    return token, tuple(files) if token else ()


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
        self.files: dict[str, tuple[ApprovedFile, ...]] = {}
        self.omitted: dict[str, tuple[str, ...]] = {}
        self.folders: set[str] = set()
        self.origins: dict[str, str] = {}  # carved targets still share one folder quota
        self.file_count = self.file_bytes = 0
        self.cloud_roots = {}
        self.cancelled = False

    def snapshot(self):
        # File records and tuples are immutable. Copy the mutable indexes only.
        frozen = ScopeCapture()
        frozen.update(self)
        frozen.reasons = self.reasons.copy()
        frozen.files = self.files.copy()
        frozen.omitted = self.omitted.copy()
        frozen.folders = self.folders.copy()
        frozen.origins = self.origins.copy()
        frozen.file_count, frozen.file_bytes = self.file_count, self.file_bytes
        frozen.cloud_roots = self.cloud_roots.copy()
        frozen.cancelled = self.cancelled
        return frozen

    def match_scan(self, observations, should_stop):
        # Index only the requested files, even on a multi-million-item scan.
        wanted = {f.path: None for group in self.files.values() for f in group}
        for row in observations:
            if should_stop():
                self.cancelled = True
                return
            if isinstance(row, ApprovedFile):
                path, stamp = row.path, row.stamp
            else:
                path, stamp = row.path, getattr(row, "scan_stamp", b"")
            if path in wanted:
                wanted[path] = stamp
            elif "/" in path:
                key = _scope_key(path)
                if key in wanted:
                    wanted[key] = stamp
        for key, group in self.files.items():
            good, missing = [], []
            for f in group:
                if should_stop():
                    self.cancelled = True
                    return
                expected = wanted[f.path]
                if expected and expected == f.stamp:
                    good.append(f)
                else:
                    self.reasons[f.path] = "changed" if expected else "not_checked"
                    missing.append(f.path)
            if missing:
                self.omitted[key] = tuple(missing)
                self.files[key] = tuple(good)
                if not good:
                    self[key] = None


def capture_cleanup_scope(paths: list, exclude_by_path: dict | None = None, *,
                          should_stop=lambda: False, progress=None, observations=None) -> ScopeCapture:
    """Capture the concrete operations before displaying the confirmation.

    The walk has no time budget. It can take a while on a very large folder,
    so screens run it on a ScopeCaptureWorker with progress and Cancel; a
    cancelled capture authorizes nothing.
    """
    tokens = ScopeCapture()
    tokens.cloud_roots = dict(_cloud_roots() or {})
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
            group = []
            token, reason = _scope_walk(key, should_stop, on_entry=counted, files=group)
            if reason == "cancelled":
                tokens.cancelled = True
                break
            tokens[key] = token
            if reason:
                tokens.reasons[key] = reason
            else:
                tokens.files[key] = tuple(group)
                tokens.origins[key] = _scope_key(path)
                if not group or group[0].path != key:
                    tokens.folders.add(key)
    if observations is not None and not tokens.cancelled:
        tokens.match_scan(observations, should_stop)
    # Nested rows can refer to the same file. Charge it only once.
    counted_paths = set()
    for group in tokens.files.values():
        for member in group:
            if should_stop():
                tokens.cancelled = True
                return tokens
            if member.path not in counted_paths:
                counted_paths.add(member.path)
                tokens.file_count += 1
                tokens.file_bytes += member.size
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

    def __init__(self, paths: list, exclude_by_path: dict | None = None, *, observations=None):
        super().__init__()
        self._paths = list(paths)
        self._observations = observations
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
        kwargs = {"observations": self._observations} if self._observations is not None else {}
        capture = capture_cleanup_scope(
            self._paths, self._exclude_by_path,
            should_stop=lambda: self._cancel, progress=self._emit_progress, **kwargs)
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
    reason: str = ""        # why the Recycle Bin cannot take it, one of NEVER_FITS
    files: int = 1
    linked: int = 0         # files that stay on the disk under another name


def _with_other_names(members) -> tuple[int, int]:
    """How many of *members* have a second name (a hard link), and their size."""
    count = size = 0
    for member in members:
        try:
            if os.lstat(member.path).st_nlink > 1:
                count, size = count + 1, size + member.size
        except OSError:
            pass            # the check right before deletion deals with it
    return count, size


# The refusals that leave permanent deletion as the only way: the drive has no
# bin, its bin is off, or the item is larger than the bin. Settings Podbye could
# not read are not among them, since Windows may well have room.
NEVER_FITS = frozenset({"no_recycle_bin", "bin_disabled", "too_large"})


# Why an extra duplicate copy was left in place. English source text,
# translated where it is shown.
DUPLICATE_REASONS = {
    "overlap": "This selection includes a copy Podbye must keep.",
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
BIN_TAKES_IT = "The Recycle Bin can take this now. Nothing was removed."
CLOUD_UNVERIFIED = "Cloud-sync locations could not be verified."
SETTINGS_UNVERIFIED = "Cleanup settings changed or could not be verified. Check your Keep list and restart Podbye."
# A permanent deletion the user cancelled while it was inside a folder.
PERMANENT_STOPPED = ("Stopped part-way because you cancelled. What was already "
                     "deleted cannot be restored; the rest was left in place.")


# Why the Recycle Bin check refused one file of a folder cleanup just before
# Windows would have moved it (the folder itself passed the check earlier).
# Reported as such: these used to read "It changed after Podbye checked it",
# which was not what happened. Like SCOPE_REASONS, a refusal by Podbye's own
# check, so the outcome is unchanged: the file is left in place, counted as
# not verified, and never offered for permanent deletion.
MEMBER_REFUSAL_REASONS = {
    "too_large": ("The Recycle Bin would not take it: it is too large for this "
                  "drive's Recycle Bin. Podbye left it in place."),
    "bin_disabled": ("The Recycle Bin would not take it: the Recycle Bin is turned "
                     "off for this drive. Podbye left it in place."),
    "policy_unknown": ("The Recycle Bin would not take it: this drive's Recycle Bin "
                       "settings could not be verified. Podbye left it in place."),
    "no_recycle_bin": ("The Recycle Bin would not take it: this drive has none. "
                       "Podbye left it in place."),
    "filesystem_unsupported": ("The Recycle Bin would not take it: this drive's file "
                               "system is not supported for cleanup in this version. "
                               "Podbye left it in place."),
}
MEMBER_REFUSAL_UNKNOWN = ("The Recycle Bin would not take it, for an unknown reason. "
                          "Podbye left it in place.")


def member_refusal_reason(code: str) -> str:
    """The reason text for a bin refusal code; unknown codes say so."""
    return MEMBER_REFUSAL_REASONS.get(code, MEMBER_REFUSAL_UNKNOWN)


def verification_messages() -> set:
    return (set(SCOPE_REASONS.values()) | set(DUPLICATE_REASONS.values())
            | set(MEMBER_REFUSAL_REASONS.values()) | {MEMBER_REFUSAL_UNKNOWN}
            | {TEMP_CHANGED, TEMP_RECENT, NO_PERMANENT_APPROVAL, BIN_TAKES_IT, CLOUD_UNVERIFIED, SETTINGS_UNVERIFIED,
               # Earlier wording, still stored in older History records.
               "Cleanup scope changed or could not be verified. "
               "Scan again or select a smaller scope.",
               "Its contents changed after the cleanup was confirmed, often because an "
               "app is still using it. Close that app, scan again and retry."})


def count_verification_failures(failed, errors_by_path: dict) -> int:
    """How many *failed* paths a pre-removal check refused (legacy text included)."""
    known = verification_messages()
    return sum(1 for path in failed if (errors_by_path or {}).get(path) in known)


def _keeper_paths(keepers):
    """A separate selection must never remove a keeper or a folder containing it."""
    reserved = set()
    for keeper in set(keepers):
        path = os.path.normcase(os.path.realpath(keeper))
        while path and path not in reserved:
            reserved.add(path)
            path = os.path.dirname(path)
    return reserved


def _duplicate_keeper_problem(copy_path: str, keeper: str, removed: set,
                              should_stop=lambda: False, locks=None) -> str:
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
    if has_link_ancestor(keeper) or has_link_ancestor(copy_path):
        return "not_plain"
    try:
        kept = os.lstat(keeper)
        extra = os.lstat(copy_path)
    except FileNotFoundError:
        return "missing"
    except OSError:
        return "unreadable"
    if any(not stat.S_ISREG(info.st_mode) or
           getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
           for info in (kept, extra)):
        return "not_plain"
    if (kept.st_dev, kept.st_ino) == (extra.st_dev, extra.st_ino) and kept.st_ino:
        return "same"
    if kept.st_size != extra.st_size:
        return "mismatch"
    try:
        if locks is not None:
            locks.enter_context(checked_handle(keeper, kept))
        with open(keeper, "rb") as a, open(copy_path, "rb") as b:
            if not os.path.samestat(kept, os.fstat(a.fileno())) or not os.path.samestat(extra, os.fstat(b.fileno())):
                return "mismatch"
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
    unverified: list = field(default_factory=list)  # subset of failed, never safe to retry
    # Subset of both failed and unverified: the receipt's identity differed
    # from the scan-approved expectation, so a different file reached the
    # Recycle Bin. Never safe to retry and never counted as success; callers
    # that distinguish it test isinstance(err, RecycleMismatch) first.
    mismatched: list = field(default_factory=list)
    retained_folders: list = field(default_factory=list)


def merge_permanent_followup(result: CleanupResult, followup: CleanupResult) -> CleanupResult:
    """One result describing a recycle run and the permanent deletion that followed it.

    Items the follow-up deleted stop being "kept on disk"; whatever it could
    not delete is reported with its reason. The inputs are not modified.
    """
    merged = copy.deepcopy(result)
    for path in (followup.succeeded + followup.failed + followup.in_use + followup.skipped_kept
                 + followup.skipped_protected + followup.skipped_cloud + followup.unattempted):
        merged.skipped_not_recyclable.pop(path, None)
        merged.errors_by_path.pop(path, None)
    merged.permanent_candidates = {}
    merged.succeeded += [p for p in followup.succeeded if p not in merged.succeeded]
    merged.not_recycled += [p for p in followup.not_recycled if p not in merged.not_recycled]
    for name in ("in_use", "failed", "skipped_protected", "skipped_kept", "skipped_cloud",
                 "unattempted", "unverified", "mismatched"):
        current = getattr(merged, name)
        current += [p for p in getattr(followup, name) if p not in current]
    merged.bytes_by_path.update(followup.bytes_by_path)
    merged.total_bytes_freed += followup.total_bytes_freed
    merged.errors_by_path.update(followup.errors_by_path)
    merged.error_codes_by_path.update(followup.error_codes_by_path)
    merged.cancelled = result.cancelled or followup.cancelled
    merged.session_changed = result.session_changed or followup.session_changed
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


def _record_error_code(result, path: str, err) -> None:
    """Record a known numeric Windows error code for the path.

    Prefers the exact code carried on the error object (normalized unsigned
    32-bit at the source) over re-parsing localized text. The idea came from
    slawa19's PR #9.
    """
    code = getattr(err, "code", None)
    if code is None:
        code = _extract_windows_error_code(err)
    if code is not None:
        result.error_codes_by_path[path] = code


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
        return detect_cloud_roots(strict=True)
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

def _recycle_one(path: str, verify, expected=None) -> Optional[str]:
    from app.services.recycle_api import recycle_one
    return recycle_one(path, verify, expected)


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


def _delete_one(entries: dict, result: CleanupResult, cancelled=None, check_streams=False,
                changes=None) -> Optional[str]:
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
        def authorize():
            from app.services.cloud_detector import is_cloud_path
            roots = _cloud_roots()
            if roots is None or is_cloud_path(item, roots):
                raise OSError(CLOUD_UNVERIFIED)
            if not cleanup_settings_current():
                raise OSError(SETTINGS_UNVERIFIED)
            if has_link_ancestor(item) or is_kept(item):
                raise OSError("The cleanup path is now a link or marked Keep.")
            if cancelled is not None and cancelled():
                raise _Stopped()

        remove_verified(item, expected, authorize, check_streams=check_streams or is_dir,
                        change=changes.get(item) if changes is not None else None)
        # A file with another name keeps its space until that one is gone too.
        removed[item] = 0 if is_dir or expected.st_nlink > 1 else expected.st_size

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
        if isinstance(exc, NamedDataError):
            return SCOPE_REASONS["streams"]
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

    A drive that has no bin ("no_recycle_bin") or whose file system Podbye
    cannot confirm a move on ("filesystem_unsupported") is refused first. The
    second is deliberately absent from the refusals that offer permanent
    deletion: Windows may well have a bin there.
    """
    try:
        from app.services.recycle_bin import filesystem_refusal, recycle_bin_policy
        return filesystem_refusal(path) or recycle_bin_policy(path).refuses(size)
    except Exception:
        return "policy_unknown"


def move_to_recycle_bin(paths: list) -> CleanupResult:
    """Legacy explicit file-only requests. Folders require a confirmed manifest.

    Protected paths are silently skipped (counted in skipped_protected).
    Stop after any uncertain Shell outcome.

    The native API requires a per-item receipt before reporting success.
    Global bin-size changes cannot prove what happened to an individual item.
    """
    result = CleanupResult()
    for i, path in enumerate(paths):
        if _is_protected_for_delete(path):
            result.skipped_protected.append(path)
            continue
        # Enforced here, not only in the UI. A session reopened from History
        # carries entity dicts built before the user marked anything Keep, so
        # the only layer that can be trusted to hold is the one doing the
        # deleting.
        if is_kept(path) or kept_inside(path):
            result.skipped_kept.append(path)
            continue
        from app.services.cloud_detector import is_cloud_path
        roots = _cloud_roots()
        if roots is None:
            result.failed.append(path)
            result.errors_by_path[path] = CLOUD_UNVERIFIED
            continue
        if is_cloud_path(path, roots):
            result.skipped_cloud.append(path)
            continue
        if not os.path.isfile(path):
            result.failed.append(path)
            result.errors_by_path[path] = SCOPE_REASONS["not_checked"]
            continue
        _, files = observe_cleanup_files(path, lambda: False)
        if len(files) != 1 or files[0].path != _scope_key(path):
            result.failed.append(path)
            result.errors_by_path[path] = SCOPE_REASONS["changed"]
            continue
        size = files[0].size
        refusal = _refuses_to_recycle(path, size)
        if refusal:
            result.skipped_not_recyclable[path] = refusal
            continue
        if not cleanup_settings_current():
            result.failed.append(path)
            result.errors_by_path[path] = SETTINGS_UNVERIFIED
            continue
        checks = CleanupWorker([])
        err = _recycle_one(
            path, lambda _: not checks._handoff_issue(files[0], result),
            # Keyed by the path submitted to the recycler, which looks it up by
            # that spelling; files[0].path is its absolute form.
            {path: expected_identity(path, files[0].volume, files[0].file_id,
                                     files[0].size)})
        if isinstance(err, UnverifiedRecycle):
            result.errors_by_path[path] = str(err)
            _record_error_code(result, path, err)
            if isinstance(err, RecycleMismatch):
                result.mismatched.append(path)
            result.unverified.append(path)
            result.failed.append(path)
            result.unattempted = paths[i + 1:]
            break
        if err:
            result.errors_by_path[path] = err
            _record_error_code(result, path, err)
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
                 permanent_plan: dict[str, PermanentCandidate] | None = None,
                 plan_only: bool = False, afterwards=None):
        super().__init__(parent)
        # Called on this thread with the paths that went, before finished is
        # emitted. What it returns is kept in follow_up: work the UI thread
        # would stand still for on a large scan.
        self._afterwards = afterwards
        self.follow_up = None
        self._files_before = self._files_total = 0      # for progress, in files
        # Make every check and report what only permanent deletion could
        # remove. Nothing is handed to Windows.
        self._plan_only = plan_only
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
        from app.models.deletion_scope import coverage
        self._selection_scopes = copy.deepcopy(selection_scopes)
        self._scope_checks = [(scope, coverage(scope)) for scope in self._selection_scopes or ()]
        self._session_is_current = session_is_current
        self._approved_scope = (approved_scope.snapshot() if isinstance(approved_scope, ScopeCapture)
                                else copy.deepcopy(approved_scope))
        self._temp_paths = set(temp_paths)
        self._temp_scan_scope = dict(temp_scan_scope or {})
        self._temp_targets = set()
        self._carved_from = {}      # part of a folder -> that folder
        self._cancel = bool(getattr(approved_scope, "cancelled", False))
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
    def for_permanent_retry(cls, candidates, *, session_is_current=None, parent=None,
                            afterwards=None):
        plan = dict(candidates)
        return cls(
            list(plan), mode=cls.MODE_PERMANENT, permanent_plan=plan,
            approved_scope={_scope_key(path): target.scope for path, target in plan.items()},
            temp_paths={path for path, target in plan.items() if target.is_temp},
            session_is_current=session_is_current, parent=parent, afterwards=afterwards,
        )

    def _selection_allows(self, path: str) -> bool:
        if self._selection_scopes is None:
            return True  # legacy folder callers still carry their explicit paths
        from app.models.deletion_scope import is_folder_backed
        from app.models.risk import is_protected
        for scope, includes in self._scope_checks:
            if is_protected(scope.get("risk")) or not includes(path):
                continue
            if not is_folder_backed(scope) and not os.path.isfile(path):
                continue  # a selected file replaced by a directory is not consent
            return True
        return False

    def _may_go_for_good(self, path: str) -> bool:
        """Whether permanent deletion of *path* may be offered at all.

        Asked here and not only on the screens: no program, nothing protected
        or kept, no folder of several projects, and no duplicate group that is
        shown for inspection only.
        """
        if self._selection_scopes is None:
            return True         # Quick Cleanup's own categories
        from app.models.finding_case import can_tick
        scopes = [scope for scope, includes in self._scope_checks if includes(path)]
        return bool(scopes) and all(map(can_tick, scopes))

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
        for index, path in enumerate(self._paths):
            if self._cancel:
                out.extend(self._paths[index:])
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
                    if self._cancel:
                        out.extend(self._paths[index:])
                        break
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
            self._carved_from.update(dict.fromkeys(owned, path))
            parts = [f"{len(owned)} part(s)"]
            if nested:
                parts.append(f"keeping {len(nested)} nested finding(s)")
            if kept:
                parts.append(f"leaving {len(kept)} kept folder(s) in place")
            self.log_line.emit(
                f"[cleanup] {os.path.basename(path) or path}: "
                + ", ".join(parts))
        return list(dict.fromkeys(out))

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

    def _handoff_issue(self, member, result, *, check_streams=False):
        """Called again inside the Shell's PreDeleteItem callback."""
        from app.services.cloud_detector import is_cloud_path
        path = member.path
        if self._cancel or not self._check_session(result):
            return "cancelled"
        try:
            info = os.lstat(path)
            if (not member.stamp or not stat.S_ISREG(info.st_mode)
                    or info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT
                    or file_stamp(info, parent_stamp(path), file_change_time(path)) != member.stamp):
                return "changed"
            if _protection_reason(path):
                return "protected"
            if not cleanup_settings_current():
                return SETTINGS_UNVERIFIED
            if is_kept(path):
                return "kept"
            roots = _cloud_roots()
            if roots is None:
                return CLOUD_UNVERIFIED
            if is_cloud_path(path, roots) and not self._cloud_approved(path, roots):
                return "cloud"
            refusal = _refuses_to_recycle(path, member.size)
            if refusal:
                return member_refusal_reason(refusal)
            if check_streams:
                with checked_handle(path, info, check_streams=True):
                    pass
            if self._cancel or not self._check_session(result):
                return "cancelled"
            if file_stamp(os.lstat(path), parent_stamp(path), file_change_time(path)) != member.stamp:
                return "changed"
        except NamedDataError:
            return "streams"
        except OSError:
            return "unreadable"
        return ""

    def _cloud_approved(self, path, roots):
        """Consent cannot spread to another provider, account or local target."""
        from app.services.cloud_detector import is_cloud_path
        if not self._allow_cloud:
            return False
        approved = getattr(self._approved_scope, "cloud_roots", {})
        for root, provider in roots.items():
            if not is_cloud_path(path, {root: provider}):
                continue
            if approved.get(root) != provider:
                return False
            if self._selection_scopes is not None:
                if not any(row.get("cloud_sync_provider") == provider and includes(path)
                           for row, includes in self._scope_checks):
                    return False
        return True

    def _member_refusal(self, result, path, issue):
        if issue == "kept":
            result.skipped_kept.append(path)
        elif issue == "cloud":
            result.skipped_cloud.append(path)
        elif issue == "protected":
            result.skipped_protected.append(path)
        else:
            self._scope_failure(result, path, SCOPE_REASONS.get(issue, issue))

    def _recycle_members(self, result, root, members):
        """Bound COM queue size. Each next item requires the preceding receipt."""
        result.retained_folders.append(root)
        index = 0
        done = set()  # confirmed paths: never also unattempted
        while index < len(members):
            if self._cancel or not self._check_session(result):
                break
            chunk = members[index:index + 32]
            by_path = {f.path: f for f in chunk}
            issues = {}

            def verify(path):
                problem = self._handoff_issue(by_path[path], result,
                                               check_streams=root in self._temp_targets)
                if problem:
                    issues[path] = problem
                return not problem

            self.progress.emit(self._files_before + index,
                               self._files_total or len(members), chunk[0].path)
            expected = {f.path: expected_identity(f.path, f.volume, f.file_id, f.size)
                        for f in chunk}
            receipt = recycle_batch(tuple(by_path), verify, expected)
            for path in receipt.confirmed:
                _record_success(result, path, by_path[path].size)
            done.update(receipt.confirmed)
            # Items whose sink started but was never confirmed are failed and
            # unverified, never unattempted: the file's fate is uncertain, so
            # they must not read as untouched. The batch stopped at one of
            # them, recorded exactly once by the stop lookup below; any
            # started-but-unconfirmed items after the stop land here.
            for upath in receipt.uncertain:
                if upath == receipt.stopped_at:
                    continue
                self._scope_failure(result, upath, str(receipt.error))
                if upath in receipt.codes:
                    result.error_codes_by_path[upath] = receipt.codes[upath]
                if upath in receipt.mismatched:
                    result.mismatched.append(upath)
                result.unverified.append(upath)
                done.add(upath)
            start = index
            index += len(receipt.confirmed)
            if not receipt.stopped_at:
                continue
            # The batch can stop at any item, not just the first unconfirmed
            # one: a preparation failure names the failing item itself. Locate
            # it by position (stopped_at is a path string, members are file
            # objects), and count the prepared-but-never-executed items before
            # it as unattempted, so every member is accounted once.
            # A contradicted item can sit before items that later confirmed,
            # so search from the start of this chunk and skip confirmed ones.
            stop = next(i for i, f in enumerate(members)
                        if i >= start and f.path == receipt.stopped_at)
            result.unattempted.extend(f.path for f in members[start:stop]
                                      if f.path not in done)
            path = receipt.stopped_at
            if receipt.refused and path in issues:
                if issues[path] == "cancelled":
                    break
                self._member_refusal(result, path, issues[path])
            else:
                self._scope_failure(result, path, str(receipt.error))
                # Only a failure Windows reported; Podbye's own veto aborts
                # with E_ABORT, which says nothing about the file.
                if receipt.code is not None:
                    result.error_codes_by_path[path] = receipt.code
            index = stop + 1
            if isinstance(receipt.error, RecycleMismatch):
                result.mismatched.append(path)
            if isinstance(receipt.error, UnverifiedRecycle):
                result.unverified.append(path)
                break
            if not receipt.refused or path not in issues:
                break
        result.unattempted.extend(f.path for f in members[index:] if f.path not in done)

    def run(self):
        result = CleanupResult()
        permanent = self._mode == self.MODE_PERMANENT
        if not self._check_session(result):
            result.unattempted = list(self._paths)
            self.finished.emit(result)
            return
        self._paths = self._expanded_paths(result)
        processed_groups = set()
        submitted = set()
        reserved = _keeper_paths(self._duplicate_keepers.values()) if not self._cancel else set()
        cloud_roots = _cloud_roots()
        # A folder goes whole or not at all, also when something inside it stays:
        # what its parts add up to is what has to fit.
        whole = {}
        for part, root in self._carved_from.items():
            files = getattr(self._approved_scope, "files", {}).get(_scope_key(part), ())
            whole[root] = whole.get(root, 0) + sum(f.size for f in files)
        moved, counted, drive = {}, 0, ""    # bytes this run sent to each drive's bin
        total = len(self._paths)
        mode_label = "Recycle Bin" if self._mode == self.MODE_RECYCLE else "permanent delete"
        self.log_line.emit(f"[cleanup] moving {total} item(s) → {mode_label}...")
        # A folder with nested findings is several parts. Count the files of all
        # of them, or the count starts again with every part.
        files = getattr(self._approved_scope, "files", {})
        counts = [len(files.get(_scope_key(path), ())) for path in self._paths]
        before = [0, *accumulate(counts)]
        self._files_total = before[-1]

        for i, path in enumerate(self._paths):
            if self._cancel:
                self.log_line.emit("[cleanup] cancelled by user")
                break
            if not self._check_session(result):
                break

            if self._files_total:
                self._files_before = before[i]
                self.progress.emit(self._files_before, self._files_total, path)
            else:
                self.progress.emit(i, total, path)
            moved[drive] = moved.get(drive, 0) + result.total_bytes_freed - counted
            counted, drive = result.total_bytes_freed, os.path.splitdrive(path)[0].lower()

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

            if reserved and os.path.normcase(os.path.realpath(path)) in reserved:
                self._scope_failure(result, path, DUPLICATE_REASONS["overlap"])
                continue
            if cloud_roots is None:
                self._scope_failure(result, path, CLOUD_UNVERIFIED)
                continue
            provider = None
            if cloud_roots:
                from app.services.cloud_detector import is_cloud_path
                # Check the expanded operation, including a parent containing
                # a sync root. Excluded/kept subtrees have already been carved out.
                provider = is_cloud_path(path, cloud_roots)
                if provider and (permanent or not self._cloud_approved(path, cloud_roots)):
                    result.skipped_cloud.append(path)
                    self.log_line.emit(
                        f"[cleanup] skipped (cloud-synced, {provider}): "
                        f"{os.path.basename(path)} — removing it would delete "
                        f"it from the cloud account, which was not confirmed")
                    continue

            key = _scope_key(path)
            scope = self._approved_scope
            members = getattr(scope, "files", {}).get(key)
            folder = key in getattr(scope, "folders", ())
            omitted = getattr(scope, "omitted", {}).get(key, ())
            for missing in omitted:
                self._scope_failure(result, missing, SCOPE_REASONS[scope.reasons[missing]])
            if omitted and not members:
                processed_groups.add(path)
                continue
            size = (0 if permanent else sum(f.size for f in members) if folder else _get_size(path))

            if path in self._temp_targets:
                from app.services.quick_cleanup_detector import _newest_mtime, TEMP_MIN_AGE_SECONDS
                if _newest_mtime(path) > time.time() - TEMP_MIN_AGE_SECONDS:
                    self._scope_failure(result, path, TEMP_RECENT)
                    continue

            keeper = self._duplicate_keepers.get(path)
            check_streams = bool(keeper or path in self._temp_targets)
            with ExitStack() as locks:
                if keeper:
                    if self._approved_scope is not None:
                        key = _scope_key(path)
                        expected = self._approved_scope.get(key)
                        if not expected or cleanup_scope_token(key, lambda: self._cancel) != expected:
                            if not self._cancel:
                                self._scope_failure(result, path, SCOPE_REASONS["changed"])
                            continue
                    # All keepers and their ancestors were reserved before the batch.
                    problem = _duplicate_keeper_problem(path, keeper, set(),
                                                        lambda: self._cancel, locks)
                    if self._cancel:
                        break
                    if problem:
                        self._scope_failure(result, path, DUPLICATE_REASONS[problem])
                        continue

                # The comparison or size walk can take minutes. Re-read policy
                # before the final scope, Keep and session checks.
                from app.services.cloud_detector import is_cloud_path
                fresh_roots = _cloud_roots()
                if fresh_roots is None:
                    self._scope_failure(result, path, CLOUD_UNVERIFIED)
                    continue
                provider = provider or is_cloud_path(path, fresh_roots)
                if provider and (permanent or not self._cloud_approved(path, fresh_roots)):
                    result.skipped_cloud.append(path)
                    continue
                refusal = "" if permanent else _refuses_to_recycle(path, size)
                if not refusal and not permanent:
                    if (path in self._carved_from and _refuses_to_recycle(
                            path, whole[self._carved_from[path]]) == "too_large"):
                        refusal = "too_large"
                    elif (moved.get(drive) and _refuses_to_recycle(
                            path, moved[drive] + size) == "too_large"):
                        # Each fits, all of them do not. Windows would make room
                        # by deleting the first ones moved, for good.
                        refusal = "bin_full"
                entries = {} if permanent else None
                changes = {} if permanent else None
                if self._approved_scope is not None or permanent:
                    key = _scope_key(path)
                    expected = (self._permanent_plan[path].scope if permanent
                                else self._approved_scope.get(key))
                    live, live_reason = _scope_walk(key, lambda: self._cancel, entries,
                                                    check_streams=check_streams, changes=changes)
                    if expected is None or live != expected:
                        if not self._cancel:
                            if expected is None:
                                why = getattr(self._approved_scope, "reasons", {}).get(key, "not_checked")
                            else:
                                why = live_reason or "changed"
                            self._scope_failure(result, path, SCOPE_REASONS.get(why, SCOPE_REASONS["changed"]))
                        continue

                # Keep marks can change while a plan is being checked. A newly
                # kept descendant must stop the whole shell operation.
                if not cleanup_settings_current():
                    self._scope_failure(result, path, SETTINGS_UNVERIFIED)
                    continue
                if is_kept(path) or (os.path.isdir(path) and kept_inside(path)):
                    result.skipped_kept.append(path)
                    continue
                if self._cancel:
                    self.log_line.emit("[cleanup] cancelled by user")
                    break
                if not self._check_session(result):
                    break
                if self._cancel:
                    break
                if self._plan_only and not refusal:
                    self._scope_failure(result, path, BIN_TAKES_IT)
                    continue
                if not permanent and (folder or os.path.isdir(path)):
                    if (not folder or members is None or any(
                            not f.path.startswith(key + os.sep) or _scope_key(f.path) != f.path
                            for f in members)):
                        self._scope_failure(result, path, SCOPE_REASONS["not_checked"])
                        continue
                    if not refusal:
                        processed_groups.add(path)
                        unique = tuple(f for f in members if f.path not in submitted)
                        submitted.update(f.path for f in unique)
                        self._recycle_members(result, path, unique)
                        if result.unverified or self._cancel or result.session_changed:
                            break
                        continue
                    # The folder is one item: too large for the bin, it is offered
                    # for permanent deletion as one, though each of its files might
                    # fit. A partial selection never covers a root.
                    # A drive that cannot recycle refuses the folder whatever it
                    # holds, so it keeps its own reason: "select fewer files"
                    # would be wrong advice.
                    if refusal not in ("filesystem_unsupported", "no_recycle_bin",
                                       "bin_full") and (not members or omitted):
                        result.skipped_not_recyclable[path] = "batch_capacity"
                        continue
                if refusal:
                    result.skipped_not_recyclable[path] = refusal
                    if (refusal in NEVER_FITS and members and not omitted
                            and self._approved_scope is not None and live is not None
                            and not provider and _local_delete_path(path)
                            and self._may_go_for_good(path)):
                        linked, linked_size = _with_other_names(members)
                        result.permanent_candidates[path] = PermanentCandidate(
                            live, max(0, size - linked_size), path in self._temp_targets,
                            keeper or "", refusal, len(members), linked)
                    self.log_line.emit(
                        f"[cleanup] kept on disk: {path}; Recycle Bin policy refused it. "
                        "Permanent deletion requires separate approval.")
                    continue
                if permanent:
                    def stopped():
                        return self._cancel or not self._check_session(result)

                    err = _delete_one(entries, result, stopped, check_streams, changes)
                else:
                    if not members or len(members) != 1 or members[0].path != key:
                        self._scope_failure(result, path, SCOPE_REASONS["not_checked"])
                        continue
                    if key in submitted:
                        continue
                    submitted.add(key)
                    member = members[0]
                    size = member.size
                    err = _recycle_one(
                        path, lambda _: not self._handoff_issue(
                            member, result, check_streams=check_streams),
                        # Keyed by the submitted path, as the recycler sees it.
                        {path: expected_identity(path, member.volume, member.file_id,
                                                 member.size)})
            if isinstance(err, UnverifiedRecycle):
                if isinstance(err, RecycleMismatch):
                    result.mismatched.append(path)
                result.unverified.append(path)
                result.failed.append(path)
                result.errors_by_path[path] = str(err)
                _record_error_code(result, path, err)
                self.log_line.emit(f"[cleanup] stopped: unverified recycle outcome: {path}")
                break
            if err == PERMANENT_STOPPED:
                if result.session_changed:
                    break
                # Not a failure: the path stays unattempted, so the run reads
                # as cancelled, and its reason says what part-way means.
                result.errors_by_path[path] = err
                self.log_line.emit("[cleanup] cancelled by user part-way through "
                                   f"{os.path.basename(path)}")
                break

            if err:
                result.errors_by_path[path] = err
                _record_error_code(result, path, err)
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
                    # A file with another name keeps its space until that one goes too.
                    size = sum(info.st_size for info in entries.values()
                               if stat.S_ISREG(info.st_mode) and info.st_nlink < 2)
                _record_success(result, path, size, permanent=permanent)

        if self._cancel or result.session_changed or result.unverified:
            accounted_for = set(result.succeeded + result.failed + result.in_use
                                + result.skipped_protected + result.skipped_kept + result.skipped_cloud
                                + list(result.skipped_not_recyclable))
            result.unattempted.extend(p for p in self._paths
                                      if p not in accounted_for and p not in processed_groups)
            result.cancelled = self._cancel and bool(result.unattempted)
            result.permanent_candidates.clear()
        if not result.cancelled and not result.session_changed and not result.unverified:
            done = self._files_total or total
            self.progress.emit(done, done, "")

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

        self._conclude(result)
        if self._afterwards is not None and result.succeeded:
            try:
                self.follow_up = self._afterwards(result.succeeded)
            except Exception:
                self.follow_up = None       # the receiver works it out itself
        self.finished.emit(result)

    def _conclude(self, result):
        """For a subclass with more to find out before *result* is reported."""
