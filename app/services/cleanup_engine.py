"""Cleanup engine — move files/folders to Recycle Bin or permanently delete.

Permanent deletion requires a separate confirmed plan from a verified
Recycle Bin refusal. A recycle attempt never invokes permanent deletion.
"""
from __future__ import annotations

import os
import re
import ntpath
import copy
import stat
import threading
import time
from types import MappingProxyType
from app.models.deletion_scope import FileApproval, Selection
from app.models.risk import normalize_risk
from app.services import cleanup_policy, file_stamp, project_cache
from app.services.keep_list import cleanup_settings_issue
from app.services.workers import cleanup_lock, cleanup_revision, advance_cleanup_revision
from dataclasses import dataclass, field
from typing import Optional

from PySide6.QtCore import QObject, QThread, Signal

from app.services.keep_list import is_kept, kept_inside
from app.services.path_safety import has_link_ancestor, contains_links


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


def _protection_reason(path: str, *, recursive=True) -> str:
    """The reason code the executor refuses *path* for, or "".

    Mirrors the logic in entity_detector._is_protected_path() so protection
    is enforced by the engine regardless of what the UI said at selection time.
    """
    # strip() before rstrip("/"): "  C:/  " has no trailing slash to strip
    # until the padding is gone, and it is a whole drive either way.
    norm = path.replace("\\", "/").strip().lower().rstrip("/")
    if not norm.strip() or _DRIVE_ROOT_RE.fullmatch(norm.strip()):
        return "drive_root"
    if path.strip() and (has_link_ancestor(path.strip()) or (recursive and contains_links(path.strip()))):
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
        if not recursive:
            return ""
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


POLICY_REASONS = {
    "unproven": "Review this item before cleanup.",
    "git_unknown": "Git could not confirm that these files are ignored and untracked.",
    "cache_location": "This location is synced, temporary or could not be verified.",
    "owner_unknown": "The project may be in use.",
    "wsl_unknown": "Could not verify whether WSL is using this project.",
    "diagnostic_only": "Inspection only. Automatic recovery has not been verified.",
    "project_stopped": "Stopped after an earlier item could not be moved.",
    "invalid_plan": "No verified cleanup plan. Scan again.",
    "incomplete_scope": "The scan did not verify every item. Scan again.",
    "unsupported_volume": "Cleanup requires a local fixed NTFS volume.",
    "case_sensitive": "Cleanup is unavailable in case-sensitive folders.",
    "placeholder": "This cloud file may not be available locally.",
    "disabled": "Cleanup is disabled for this item or configuration.",
    "elevated": "Restart Podbye without administrator rights to clean up.",
    "busy": "Another operation is using these files. Try again later.",
    "secret_or_vcs": "Credentials and version control data are protected.",
    "project_content": "Review project files individually.",
    "streams": "The file contains additional data streams.",
    "sync_confirm": "Confirm cloud deletion before removing this item.",
    "sync_unknown": "Cloud-sync locations could not be verified.",
    "temp_unverified": "This file could not be verified as temporary.",
    "kept": "You marked this item Keep.",
    "recent": "Temp contents are recent or unreadable. Scan again.",
    "changed": SCOPE_REASONS["changed"],
    "unreadable": SCOPE_REASONS["unreadable"],
    "link": SCOPE_REASONS["link"],
}


def cleanup_scope_token(path: str, should_stop=lambda: False, *, entries=None) -> bytes | None:
    """Compatibility diagnostic for one file. A token alone never grants consent."""
    if should_stop() or not os.path.isfile(path):
        return None
    token = file_stamp.file_token(path)
    if token and entries is not None:
        entries[path] = os.lstat(path)
    return token


class ScopeCapture(dict):
    """S1 diagnostics by root and immutable, per-file authorizations for S2."""

    def __init__(self):
        super().__init__()
        self.reasons = {}
        self.cancelled = False
        self.plans = MappingProxyType({})
        self.cloud_paths = set()
        self.project_plan = None
        self.revision = 0


def _profile(path, row):
    if project_cache.is_project_row(row):
        return project_cache.PROFILE
    if row.get("entity_type") == "duplicate_group":
        return "duplicates"
    if cleanup_policy.is_temp_path(path):
        return "temp_file"
    rule = row.get("rule_id")
    return rule if rule in {"dep_node", "dep_venv", "dep_nuget"} else ""


def _policy_issue(path, row, profile, *, projects, roots, in_tree=False, permanent=False):
    if not _local_delete_path(path):
        return "unsupported_volume"
    if is_kept(path):
        return "kept"
    reason = (_protection_reason(path, recursive=False)
              or cleanup_policy.blocked_reason(path)
              or cleanup_settings_issue("permanent_retry" if permanent else "recycle", profile))
    if reason:
        return reason
    if profile == project_cache.PROFILE:
        from app.services.cloud_detector import cloud_matches
        if (permanent or in_tree or row.get("policy_code") != project_cache.VERIFIED
                or row.get("risk") != "Optional" or not projects.get("inspection")
                or path not in projects["inspection"].members):
            return "invalid_plan"
        if roots is None or cloud_matches(path, roots) or cleanup_policy.is_temp_path(path):
            return "cache_location"
    elif project_cache.is_project_row(row) or (
            profile in {"", "duplicates"} and project_cache.cache_path(path)):
        return "project_content"
    if in_tree and cleanup_policy.is_temp_path(path):
        return "temp_root"
    if issue := cleanup_policy.dependency_issue(row, profile):
        return issue
    if in_tree and cleanup_policy.is_project_content(path):
        return "project_content"
    if normalize_risk(row.get("risk")) == "Safe" or permanent:
        if profile != "temp_file" or in_tree:
            return "temp_unverified"
        return cleanup_policy.temp_issue(path, projects=projects, cloud_roots=roots)
    return ""


def _keeper_issue(path, keeper, expected, should_stop):
    try:
        if not expected or file_stamp.file_token(keeper) != expected:
            return "keeper_mismatch"
        if file_stamp.has_streams(path) or file_stamp.has_streams(keeper):
            return "streams"
        if os.path.samefile(path, keeper):
            return "keeper_conflict"
        problem = _duplicate_keeper_problem(path, keeper, (), should_stop)
        if problem or file_stamp.file_token(keeper) != expected:
            return "keeper_mismatch"
    except OSError:
        return "unreadable"
    return ""


def _selected_observations(scan_scope, rows, should_stop):
    """Partition S0 once. Hold only selected names, keepers and descendants.

    A file list selects no siblings. Overlapping trees each receive the
    observations they must verify, including skipped or unverified entries.
    Tokens from ScanState stay encoded until a path matches the selection.
    Quick Cleanup already supplies a mapping of decoded observations.
    """
    wanted = set()
    trees = {}
    for key, row in rows.items():
        if should_stop():
            return None
        if not row:
            continue
        wanted.add(key)
        if row.get("entity_type") == "duplicate_group":
            wanted.add(_scope_key(row["path"]))
        elif (row.get("is_dir") is not False and not row.get("removable_file_paths")
              and "cleanup_selected_paths" not in row):
            trees[key] = {}
    observed = {}
    if not wanted or scan_scope is None:
        return observed, trees
    # Scandir delivers siblings together. Reuse the last directory's owners
    # without retaining an index of every unrelated folder on the drive.
    last_parent = None
    owners = []
    for i, (path, token) in enumerate(scan_scope.items()):
        if i % 128 == 0 and should_stop():
            return None
        if not path:
            continue
        key = os.path.normpath(path)
        exact = key in wanted
        if trees:
            parent = key.rpartition(os.sep)[0]
            if parent != last_parent:
                last_parent = parent
                owners.clear()
                while parent:
                    if parent in trees:
                        owners.append(trees[parent])
                    parent = parent.rpartition(os.sep)[0]
        if not exact and not owners:
            continue
        if isinstance(token, str):
            try:
                token = bytes.fromhex(token)
            except ValueError:
                token = None
        if not isinstance(token, bytes) or len(token) != 32:
            token = None
        if exact:
            observed[key] = token
        for owner in owners:
            owner[key] = token
    return None if should_stop() else (observed, trees)


def _capture_root(root, row, exclusions, observed, expected, roots, should_stop, counted, projects):
    """Enumerate a tree once, matching the scan exactly except for owned exclusions.

    The disk can only veto a scanned path. New entries never create approvals.
    A file-list selection reaches this function once for each selected file.
    """
    from app.services.cloud_detector import cloud_matches
    from app.services.scanner import _OS_METADATA_FILES
    from app.models.deletion_scope import is_folder_backed, excluded_paths

    if issue := _protection_reason(root, recursive=False):
        return (), issue
    if issue := cleanup_policy.blocked_reason(root):
        return (), issue
    if not _local_delete_path(root):
        return (), "unsupported_volume"
    if is_kept(root):
        return (), "kept"
    tree = os.path.isdir(root)
    if tree and not is_folder_backed(row):
        return (), "changed"
    if tree and cleanup_policy.is_temp_path(root):
        return (), "temp_root"
    # A file has no descendants. Rebuilding a whole file-list selection per
    # target here would make a batch of N individual files quadratic.
    exclusions = list(exclusions)
    if tree:
        exclusions += excluded_paths(row) + kept_inside(root)
    prefixes = tuple(os.path.normcase(_scope_key(p)) for p in exclusions if p)

    def omitted(path):
        name = os.path.normcase(path)
        return ((os.path.basename(path).lower() in _OS_METADATA_FILES and os.path.isfile(path)) or
                any(name == p or name.startswith(p + os.sep) for p in prefixes))

    pending = [root]
    approved = []
    risk = normalize_risk(row.get("risk"))
    while pending:
        if should_stop():
            return (), "cancelled"
        path = pending.pop()
        counted()
        if omitted(path):
            return (), "changed"
        if is_kept(path):
            return (), "kept"
        if path == root:
            token = observed.get(root)
        elif path in expected:
            token = expected.pop(path)
        else:
            return (), "changed"
        if not token:
            return (), file_stamp.path_issue(path) or "incomplete_scope"
        if file_stamp.file_token(path) != token:
            return (), (file_stamp.path_issue(path) if os.path.lexists(path) else "") or "changed"
        if os.path.isdir(path):
            if cleanup_policy.is_temp_path(path):
                return (), "temp_root"
            if issue := cleanup_policy.blocked_reason(path):
                return (), issue
            with os.scandir(path) as listing:
                for entry in listing:
                    if should_stop():
                        return (), "cancelled"
                    if not omitted(entry.path):
                        pending.append(entry.path)
            continue
        if not os.path.isfile(path):
            return (), "incomplete_scope"
        profile = _profile(path, row)
        issue = _policy_issue(path, row, profile, projects=projects, roots=roots, in_tree=tree)
        if issue:
            return (), issue
        keeper = ""
        keeper_token = b""
        if profile == "duplicates":
            keeper = _scope_key(row["path"])
            keeper_token = observed.get(keeper)
            issue = _keeper_issue(path, keeper, keeper_token, should_stop)
            if issue:
                return (), issue
        matches = cloud_matches(path, roots)
        approved.append(FileApproval(path, os.path.getsize(path), token,
                                     matches[0][1] if matches else "",
                                     keeper, keeper_token, profile, risk, matches))
    # Every remaining S0 entry must be an explicit exclusion. A path that
    # disappeared since scanning invalidates the whole selected tree.
    for path in expected:
        if should_stop():
            return (), "cancelled"
        if not omitted(path):
            return (), "changed"
    if not approved:
        return (), "incomplete_scope"
    return tuple(approved), ""


def capture_cleanup_scope(paths: list, exclude_by_path: dict | None = None, *,
                          scan_scope=None, selection_scopes=None,
                          should_stop=lambda: False, progress=None) -> ScopeCapture:
    """Bind the selected roots to S0. Never synthesize S0 from the live disk."""
    capture = ScopeCapture()
    capture.revision = cleanup_revision()
    plans = {}
    seen = 0
    current = getattr(scan_scope, "current", None)

    def interrupted():
        return should_stop() or (current is not None and not current())

    def aborted():
        if current is not None and not current():
            capture.reasons = {_scope_key(p): "session_changed" for p in paths}
        else:
            capture.cancelled = True
        return capture

    def counted():
        nonlocal seen
        seen += 1
        if progress is not None and seen % 500 == 0:
            progress(seen)

    projects = {}
    if interrupted():
        return aborted()
    if (isinstance(scan_scope, project_cache.Inspection)
            or any(project_cache.is_project_row(r) for r in selection_scopes or ())):
        try:
            if not isinstance(scan_scope, project_cache.Inspection) or exclude_by_path:
                raise ValueError("invalid_plan")
            capture.project_plan = scan_scope.prepare(paths, selection_scopes, interrupted)
            projects["inspection"] = capture.project_plan
        except Exception as exc:
            capture.reasons = {_scope_key(p): project_cache._reason(exc) for p in paths}
            return capture
    selection = Selection(selection_scopes)
    rows = {}
    for path in paths:
        if interrupted():
            return aborted()
        key = _scope_key(path)
        rows[key] = selection.owner(key)
    selected = _selected_observations(scan_scope, rows, interrupted)
    if selected is None:
        return aborted()
    observed, trees = selected
    roots = _cloud_roots()
    issue = file_stamp.elevation_issue() or cleanup_settings_issue("recycle")
    for path in paths:
        if interrupted():
            return aborted()
        key = _scope_key(path)
        if key in capture:
            continue
        row = rows[key]
        reason = issue
        entries = ()
        if not row or not path or not os.path.isabs(path):
            reason = "invalid_plan"
        elif not reason and roots is None:
            reason = "sync_unknown"
        elif not reason:
            try:
                entries, reason = _capture_root(
                    key, row, (exclude_by_path or {}).get(path, ()), observed,
                    trees.pop(key, {}), roots, interrupted, counted, projects)
            except (OSError, ValueError):
                reason = "unreadable"
        if reason == "cancelled":
            return aborted()
        if reason:
            capture.reasons[key] = reason
            capture[key] = None
        else:
            plans[key] = entries
            capture[key] = observed[key]
            capture.cloud_paths.update(entry.path for entry in entries if entry.provider)
    all_paths = {os.path.normcase(e.path) for entries in plans.values() for e in entries}
    conflicts = {os.path.normcase(e.keeper) for entries in plans.values() for e in entries
                 if e.keeper and os.path.normcase(e.keeper) in all_paths}
    if conflicts:
        for key, entries in list(plans.items()):
            if any(os.path.normcase(e.path) in conflicts or
                   os.path.normcase(e.keeper) in conflicts for e in entries):
                del plans[key]
                capture.reasons[key] = "keeper_conflict"
                capture[key] = None
    if progress is not None:
        progress(seen)
    if interrupted():
        return aborted()
    if not capture.project_plan or not capture.reasons:
        capture.plans = MappingProxyType(plans)
    return capture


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

    def __init__(self, paths: list, exclude_by_path: dict | None = None, *,
                 scan_scope=None, selection_scopes=None):
        super().__init__()
        self._paths = list(paths)
        self._exclude_by_path = copy.deepcopy(exclude_by_path or {})
        self._cancel = False
        self._scan_scope = scan_scope
        self._selection_scopes = copy.deepcopy(selection_scopes)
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
        try:
            capture = capture_cleanup_scope(
                self._paths, self._exclude_by_path,
                scan_scope=self._scan_scope, selection_scopes=self._selection_scopes,
                should_stop=lambda: self._cancel, progress=self._emit_progress)
        except Exception:
            # Return a terminal result to the dialog even if a provider fails.
            capture = ScopeCapture()
            capture.reasons = {_scope_key(path): "unreadable" for path in self._paths}
        finally:
            self._scan_scope = None  # release borrowed scan lists on completion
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
    approval: FileApproval | None = None
    refusal: str = ""
    revision: int = -1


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
    return (set(POLICY_REASONS.values()) | set(SCOPE_REASONS.values()) | set(DUPLICATE_REASONS.values())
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
    policy_codes_by_path: dict = field(default_factory=dict)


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
    merged.policy_codes_by_path.update(followup.policy_codes_by_path)
    merged.unattempted = list(dict.fromkeys(result.unattempted + followup.unattempted))
    merged.session_changed = result.session_changed or followup.session_changed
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
    return file_stamp.local_ntfs(path)


def _record_success(result, path, size, *, permanent=False):
    result.succeeded.append(path)
    if permanent:
        result.not_recycled.append(path)
    result.bytes_by_path[path] = size
    result.total_bytes_freed += size


def _delete_one(item: FileApproval, result: CleanupResult, cancelled=None) -> Optional[str]:
    """A separate retry removes just one verified file. Never recurse."""
    def check():
        if is_kept(item.path):
            return "kept"
        return "cancelled" if cancelled is not None and cancelled() else ""

    try:
        if (not item.token or item.profile != "temp_file" or item.risk != "Safe"
                or item.keeper or item.provider):
            return "invalid_plan"
        issue = check() or file_stamp.delete_verified(item.path, item.token, check=check)
        if issue == "cancelled":
            return PERMANENT_STOPPED
        if issue:
            return "changed" if issue == "unstable" else issue
    except OSError:
        return "unreadable"
    return None


# ── Public API ───────────────────────────────────────────────────

def _bin_size_for(path: str) -> Optional[int]:
    """Bytes currently in the Recycle Bin of *path*'s volume, or None."""
    drive = os.path.splitdrive(os.path.abspath(path))[0]
    if not drive:
        return None
    from app.services.recycle_bin import measured_bin_status
    status = measured_bin_status(drive + "\\")
    return None if status is None else status[0]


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
        policy = recycle_bin_policy(path)
        if policy.nuke_on_delete:
            return "bin_disabled"
        used = _bin_size_for(path)
        if not policy.known or used is None or size < 0:
            return "policy_unknown"
        return policy.refuses(used + size)
    except Exception:
        return "policy_unknown"


def move_to_recycle_bin(paths: list) -> CleanupResult:
    """Reject old path-only requests while retaining protection diagnostics."""
    result = CleanupResult()
    for path in paths:
        reason = _protection_reason(path)
        if reason:
            result.skipped_protected.append(path)
        elif is_kept(path):
            reason = "kept"
            result.skipped_kept.append(path)
        else:
            reason = "invalid_plan"
            result.failed.append(path)
            result.errors_by_path[path] = POLICY_REASONS[reason]
        result.policy_codes_by_path[path] = reason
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
        self._permanent_plan = dict(permanent_plan or {})
        self._retry_authorized = False
        self._selection_scopes = copy.deepcopy(selection_scopes)
        self._selection = Selection(self._selection_scopes)
        self._session_is_current = session_is_current
        self._allow_cloud = allow_cloud
        self._capture = approved_scope if isinstance(approved_scope, ScopeCapture) else None
        self._plans = dict(self._capture.plans) if self._capture else {}
        self._project = getattr(self._capture, "project_plan", None)
        self._revision = self._capture.revision if self._capture else -1
        self._temp_paths = {_scope_key(p) for p in temp_paths}
        self._temp_scan_scope = {_scope_key(p): t for p, t in (temp_scan_scope or {}).items()}
        self._cancel = False
        self._approved = {}
        self._projects = {"inspection": self._project}

    @classmethod
    def for_permanent_retry(cls, candidates, *, session_is_current=None, parent=None):
        """Carry the original immutable approval; never re-authorize from disk."""
        plan = dict(candidates)
        capture = ScopeCapture()
        rows, members = [], {}
        revision = None
        for path, target in plan.items():
            if not isinstance(target, PermanentCandidate):
                continue
            item = target.approval
            if (not isinstance(item, FileApproval) or item.path != path or item.token != target.scope
                    or not target.is_temp or item.profile != "temp_file" or item.risk != "Safe"
                    or target.refusal not in {"too_large", "bin_disabled"}
                    or item.keeper or item.provider or target.estimated_bytes != item.size
                    or (revision is not None and revision != target.revision)):
                continue
            revision = target.revision
            capture[path] = item.token
            members[path] = (item,)
            rows.append({"path": path, "risk": "Safe", "is_dir": False})
        capture.plans = MappingProxyType(members)
        capture.revision = revision
        worker = cls(list(plan), mode=cls.MODE_PERMANENT, permanent_plan=plan,
                     approved_scope=capture, selection_scopes=rows,
                     session_is_current=session_is_current, parent=parent)
        worker._retry_authorized = bool(members) and len(members) == len(plan)
        return worker

    def _refuse(self, result, path, reason):
        result.policy_codes_by_path[path] = {
            "contains_system_name": "system", "contains_protected": "system",
            "not_checked": "incomplete_scope", "missing": "changed",
        }.get(reason, reason)
        if reason == "kept":
            result.skipped_kept.append(path)
        elif reason == "sync_confirm":
            result.skipped_cloud.append(path)
        elif reason in PROTECTED_REASONS or reason in MANUAL_REVIEW_REASONS or reason == "secret_or_vcs":
            result.skipped_protected.append(path)
        elif reason == "busy":
            result.in_use.append(path)
        else:
            result.failed.append(path)
        message = (POLICY_REASONS.get(reason) or PROTECTED_REASONS.get(reason)
                   or MANUAL_REVIEW_REASONS.get(reason) or SCOPE_REASONS.get(reason))
        if reason == "keeper_mismatch":
            message = DUPLICATE_REASONS["mismatch"]
        if reason == "keeper_conflict":
            message = DUPLICATE_REASONS["removed"]
        result.errors_by_path[path] = message or SCOPE_REASONS["not_checked"]
        self.log_line.emit(f"[cleanup] skipped ({reason}): {path}")

    def _expanded_paths(self, result: CleanupResult | None = None) -> list:
        """Flatten frozen S1 members only. No directory access or live expansion."""
        result = result if result is not None else CleanupResult()
        approved = {}
        # Account for every frozen member, even when cancelled before start.
        # Files selected individually are their own roots. A changed tree
        # stops as a unit without stopping unrelated roots.
        self._root_by_path = {}
        for original in dict.fromkeys(self._paths):
            root = _scope_key(original)
            if not self._capture or self._capture.cancelled or not self._selection_scopes:
                self._refuse(result, original, "invalid_plan")
                continue
            items = self._plans.get(root)
            if not items:
                self._refuse(result, original, self._capture.reasons.get(root, "invalid_plan"))
                continue
            owner = self._selection.owner(root)
            for item in items:
                selected = self._selection.owner(item.path)
                if not selected or not owner:
                    self._refuse(result, item.path, "invalid_plan")
                    continue
                if selected is not owner:
                    # A more specific row owns this file. Only its approval
                    # can authorize it, regardless of request order.
                    continue
                if (item.path in self._temp_paths
                        and self._temp_scan_scope.get(item.path) != item.token):
                    self._refuse(result, item.path, "changed")
                    continue
                approved.setdefault(os.path.normcase(item.path), item)
                self._root_by_path.setdefault(item.path, root)
        self._approved = {item.path: item for item in approved.values()}
        return list(self._approved)

    def cancel(self):
        self._cancel = True

    def _check_session(self, result):
        try:
            if (callable(self._session_is_current) and self._session_is_current()
                    and self._revision == cleanup_revision()):
                return True
        except Exception:
            pass
        result.session_changed = True
        self.log_line.emit("[cleanup] stopped: the active scan changed")
        return False

    def run(self):
        result = CleanupResult()
        if not cleanup_lock.acquire(blocking=False):
            for path in self._paths:
                self._refuse(result, path, "busy")
        else:
            try:
                self._execute(result)
            except Exception as exc:
                self.log_line.emit(f"[cleanup] stopped: {type(exc).__name__}")
                for path in self._paths:
                    if path not in result.policy_codes_by_path:
                        self._refuse(result, path, "unreadable")
            finally:
                if result.succeeded or "unverified" in result.policy_codes_by_path.values():
                    advance_cleanup_revision()
                cleanup_lock.release()
        result.cancelled = self._cancel
        result.unattempted = [p for p in self._paths if p not in result.policy_codes_by_path]
        stopped = "project_stopped" if self._project and not result.session_changed else "session_changed"
        for path in result.unattempted:
            result.policy_codes_by_path[path] = "cancelled" if self._cancel else stopped
        if not self._cancel and not result.session_changed:
            self.progress.emit(len(self._paths), len(self._paths), "")
        self.finished.emit(result)

    def _execute(self, result):
        if not self._project:
            return self._execute_plan(result)
        try:
            if self._mode != self.MODE_RECYCLE or self._allow_cloud or self._capture.reasons:
                raise ValueError("invalid_plan")
            self._project.claim(self._paths, self._selection_scopes)
        except ValueError:
            for path in self._paths:
                self._refuse(result, path, "invalid_plan")
            return
        try:
            self._execute_plan(result)
        finally:
            self._project.close()

    def _execute_plan(self, result):
        permanent = self._mode == self.MODE_PERMANENT
        if (self._mode not in {self.MODE_PERMANENT, self.MODE_RECYCLE}
                or not callable(self._session_is_current)
                or (permanent and not self._retry_authorized)
                or (not permanent and self._permanent_plan)):
            for path in self._paths:
                self._refuse(result, path, "invalid_plan")
            return
        self._paths = self._expanded_paths(result)
        if not self._paths or not self._check_session(result):
            return
        if self._project and (self._paths != list(self._project.members)
                              or any(i.profile != project_cache.PROFILE for i in self._approved.values())):
            for path in self._paths:
                self._refuse(result, path, "invalid_plan")
            return
        totals = {}
        for item in self._approved.values():
            drive = ntpath.splitdrive(item.path)[0].upper()
            totals[drive] = totals.get(drive, 0) + item.size
        refused_volumes = {}
        stopped_roots = {}
        pending_retry = {}
        for i, path in enumerate(self._paths):
            if self._cancel or not self._check_session(result):
                break
            self.progress.emit(i, len(self._paths), path)
            item = self._approved[path]
            if permanent and path not in self._permanent_plan:
                self._refuse(result, path, "invalid_plan")
                continue
            drive = ntpath.splitdrive(path)[0].upper()
            refusal = refused_volumes.get(drive, "")
            if not permanent and not refusal:
                refusal = _refuses_to_recycle(path, totals[drive])
                if refusal:
                    refused_volumes[drive] = refusal
            totals[drive] -= item.size
            if self._cancel or not self._check_session(result):
                break
            root = self._root_by_path[path]
            issue = stopped_roots.get(root) or self._recheck(item, permanent)
            if self._cancel or not self._check_session(result):
                break
            if issue:
                stopped_roots[root] = issue
                self._refuse(result, path, issue)
                if self._project:
                    break
                continue
            if refusal:
                self.log_line.emit(
                    f"[cleanup] kept on disk: {path}; Recycle Bin policy refused it. "
                    "No automatic permanent deletion.")
                result.skipped_not_recyclable[path] = refusal
                result.policy_codes_by_path[path] = "quota" if refusal == "too_large" else refusal
                if self._project:
                    break
                if (refusal in {"too_large", "bin_disabled"} and not item.provider
                        and item.risk == "Safe" and item.profile == "temp_file"
                        and not item.keeper and not cleanup_settings_issue("permanent_retry", item.profile)):
                    pending_retry[path] = (item, refusal)
                continue
            if permanent:
                err = _delete_one(item, result, lambda: self._cancel or not self._check_session(result))
                if err in POLICY_REASONS:
                    self._refuse(result, path, err)
                    continue
            else:
                err = _recycle_one(path)
            if err == PERMANENT_STOPPED:
                break
            if err:
                result.errors_by_path[path] = err
                code = _extract_windows_error_code(err)
                if code is not None:
                    result.error_codes_by_path[path] = code
                if _is_expected_in_use_error(err):
                    result.in_use.append(path)
                    result.policy_codes_by_path[path] = "busy"
                else:
                    result.failed.append(path)
                    result.policy_codes_by_path[path] = (
                        "unverified" if "unverified" in err.lower() else "failed")
                if self._project:
                    break
            else:
                if self._project:
                    self._project.receipt(path)
                _record_success(result, path, item.size, permanent=permanent)
                result.policy_codes_by_path[path] = "deleted" if permanent else "recycled"
        if (not self._cancel and not result.session_changed
                and "unverified" not in result.policy_codes_by_path.values()):
            revision = cleanup_revision() + int(bool(result.succeeded))
            for path, (item, reason) in pending_retry.items():
                result.permanent_candidates[path] = PermanentCandidate(
                    item.token, item.size, True, "", item, reason, revision)

    def _recheck(self, item, permanent):
        """S2: check live policy, including grant revocation, before each call."""
        from app.services.cloud_detector import cloud_matches

        path = item.path
        row = self._selection.owner(path)
        if not row or normalize_risk(row.get("risk")) != item.risk:
            return "invalid_plan"
        if permanent and (not item.token or item.risk != "Safe"
                          or item.profile != "temp_file" or item.provider or item.keeper):
            return "invalid_plan"
        if issue := file_stamp.elevation_issue():
            return issue
        if file_stamp.file_token(path) != item.token:
            return (file_stamp.path_issue(path) if os.path.exists(path) else "") or "changed"
        if not os.path.isfile(path):
            return "changed"
        roots = _cloud_roots()
        if roots is None:
            return "sync_unknown"
        if issue := _policy_issue(path, row, item.profile, projects=self._projects,
                                  roots=roots, permanent=permanent):
            return issue
        matches = cloud_matches(path, roots)
        if matches != item.sync_roots or (matches and (permanent or not self._allow_cloud)):
            return "sync_confirm"
        if is_kept(path):
            return "kept"
        if self._project:
            try:
                self._project.check(path, roots, lambda: self._cancel)
            except Exception as exc:
                return project_cache._reason(exc)
        # Finish potentially slow provider queries before comparing copies.
        if item.keeper:
            problem = _keeper_issue(path, item.keeper, item.keeper_token, lambda: self._cancel)
            if problem:
                return problem
        if file_stamp.file_token(path) != item.token:
            return "changed"
        return ""
