"""Filesystem scanner — runs in a QThread, emits results to ScanState."""
from __future__ import annotations

import os
import stat
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool

from PySide6.QtCore import QThread, Signal

from app.models.finding import Finding
from app.services.cleanup_policy import TempPolicy
from app.services.file_stamp import file_token
from app.services.scan_batch import (
    _CLOUD_PLACEHOLDER_MASK, _VCS_DIRS, make_finding, observe_files,
)
from app.services.path_safety import is_link_or_junction, has_link_ancestor


# Batch size: emit findings every N items to avoid overwhelming the UI. Larger
# batches mean fewer cross-thread signal deliveries — important now that the
# scandir walk produces items far faster than the old os.walk did.
_BATCH_SIZE = 2000
_PARALLEL_AFTER = 4000
_MIN_FILE_BATCH = 256

# Never descend into these or expose a finding. Report the gap separately so
# a whole-tree selection cannot silently include their unexamined contents.
_SKIP_DIRS = {
    "$recycle.bin", "system volume information",
}

# Per-folder metadata the OS writes and rewrites on its own. These are a few
# hundred bytes each, cannot be meaningfully deleted (Windows recreates them),
# and are never what a user is looking for — but they count as files, so an
# otherwise-empty C:/Users/<u>/Videos was reported as a "Videos / Movies"
# collection on the strength of its desktop.ini, and C:/Users/<u>/Saved Games
# holds nothing else at all.
_OS_METADATA_FILES = {
    "desktop.ini",      # folder icon / localized name (Windows)
    "thumbs.db",        # Explorer thumbnail cache (Windows)
    "ehthumbs.db",
    ".ds_store",        # Finder folder state (macOS, common on shared drives)
    "icon\r",           # macOS custom folder icon
}

# Reason codes for structured skipped entries
SKIP_REASON_PERMISSION  = "Permission denied"
SKIP_REASON_LOCKED      = "Locked by system"
SKIP_REASON_ENCRYPTED   = "Encrypted or unavailable"
SKIP_REASON_LOOP        = "Symbolic link / junction (skipped to prevent loops)"
SKIP_REASON_VOLUME      = "Different drive / volume (not followed)"

# Known root-level protected folders → human description for AI / UI
_KNOWN_PROTECTED: dict[str, str] = {
    "windowsapps":                "Microsoft Store application storage",
    "windows":                    "Windows operating system files",
    "system volume information":  "Windows restore and indexing data",
    "$windows.~bt":               "Windows upgrade staging files",
    "$windows.~ws":               "Windows upgrade workspace",
    "program files":              "Installed 64-bit applications",
    "program files (x86)":        "Installed 32-bit applications",
    "programdata":                "Shared application data",
    "recovery":                   "Windows recovery partition data",
    "boot":                       "Boot configuration files",
    "perflogs":                   "Performance log files",
    "msocache":                   "Microsoft Office installation cache",
    "config.msi":                 "Windows Installer temporary data",
    "documents and settings":     "Legacy user profile junction",
}


class ScanWorker(QThread):
    """Recursive filesystem scanner running off the main thread.

    Signals:
        batch_ready(list)       — a batch of Finding objects
        progress(int, str)      — (scanned_count, current_path)
        log(str)                — operator feed line
        skipped(list)           — batch of skipped-entry dicts
                                  keys: path, name, reason, description
        finished_scan()         — scan completed (normal or halted)
        frontier_update(list)   — snapshot of directories discovered but not yet
                                  walked (the resume frontier); [] at completion
    """

    batch_ready = Signal(list)
    progress = Signal(int, str)
    log = Signal(str)
    skipped = Signal(list)  # list of dicts: {path, name, reason, description}
    finished_scan = Signal()
    frontier_update = Signal(list)  # pending-directory stack for resume

    # Minimum seconds between frontier snapshots (emitted at dir boundaries).
    _FRONTIER_INTERVAL_S = 3.0

    def __init__(self, target: str, skip_paths: set = None,
                 cross_volumes: bool = False, resume_stack: list = None,
                 roots: list = None, parent=None):
        super().__init__(parent)
        self._target = target
        # Roots to walk. A single-folder scan has one; "Scan all drives" seeds
        # the walk with every fixed-drive root. `target` stays the display label
        # ("All drives"), so the rest of the pipeline is unchanged.
        self._roots = [r for r in (roots or [target]) if r]
        self._halt = False
        self.error = ""
        self._scanned = 0
        self._skipped_perms = 0
        self._skipped_symlinks = 0
        self._skipped_known = 0
        self._skipped_volume = 0
        self._cross_volumes = cross_volumes  # follow into other drives/volumes?
        self._root_devs = None               # st_dev set of the seeded roots
        self._skip_paths: set = skip_paths or set()  # normalized paths to skip (resume)
        # Directories left to walk from a previous (interrupted) run. When set,
        # the walk continues from this frontier instead of re-walking from root.
        self._resume_stack: list = resume_stack or []
        self._skipped_batch: list = []               # pending structured skipped entries
        self._skipped_total: int = 0                 # total protected/skipped items
        self._parent_stamp: bytes | None = None
        self._current_dir: Finding | None = None
        self._temp_policy = None
        self._pool = None
        cores = os.cpu_count() or 1
        self._helpers = min(4, cores - 2) if os.name == "nt" and cores >= 4 else 0

    def halt(self):
        """Request graceful stop."""
        self._halt = True

    def cancel(self):
        """Shared worker-stop contract; halt() remains available to scan controls."""
        self.halt()

    def run(self):
        try:
            self._walk()
        finally:
            self._close_pool()

    def _close_pool(self):
        if self._pool is not None:
            self._pool.shutdown(wait=True, cancel_futures=True)
            self._pool = None

    def _publish(self, batch):
        """Resolve at most one UI batch before publishing its resume frontier."""
        records = [row for row in batch if isinstance(row, tuple)]
        if records:
            try:
                rows = self._observe_batch(records)
            except Exception:
                batch.clear()  # Never deliver unresolved records as findings.
                raise
            # Pickle loses interning across batches, notably for parent paths.
            completed = iter(rows)
            for i, row in enumerate(batch):
                if isinstance(row, tuple):
                    finding = next(completed)
                    finding.parent = sys.intern(finding.parent)
                    finding.extension = sys.intern(finding.extension)
                    batch[i] = finding
        self.batch_ready.emit(batch[:])
        batch.clear()

    def _observe_batch(self, records):
        # Split one bounded batch, not whole trees. This also accelerates one
        # large directory. The ScanWorker thread handles a share while waiting.
        if (self._halt or not self._helpers or len(records) < _MIN_FILE_BATCH
                or (self._pool is None and self._scanned < _PARALLEL_AFTER)):
            return observe_files(records)
        try:
            if self._pool is None:
                self._pool = ProcessPoolExecutor(max_workers=self._helpers)
            n = len(records) // (self._helpers + 1)
            jobs = [self._pool.submit(observe_files, records[i * n:(i + 1) * n])
                    for i in range(self._helpers)]
            local = observe_files(records[n * self._helpers:])
            return [item for job in jobs for item in job.result()] + local
        except (BrokenProcessPool, OSError, RuntimeError) as exc:
            self.log.emit(f"[scan] helpers unavailable, continuing locally: {exc}")
            self._close_pool()
            self._helpers = 0
            return observe_files(records)

    def _walk(self):
        if len(self._roots) > 1:
            self.log.emit(f"[scan] starting recursive walk: {len(self._roots)} "
                          f"roots ({', '.join(self._roots)})")
        else:
            self.log.emit(f"[scan] starting recursive walk: {self._target}")
        self.log.emit("[scan] symlinks/junctions: skipped (not followed)")
        if not self._cross_volumes:
            # Allow every seeded root's own volume, prune anything else (junction
            # or mount into a volume the user did not choose). A set so a
            # multi-drive scan keeps each drive without crossing into others.
            self._root_devs = set()
            for r in self._roots:
                try:
                    self._root_devs.add(os.stat(r, follow_symlinks=False).st_dev)
                except OSError:
                    pass
            self.log.emit("[scan] cross-volume descent: off (staying on the "
                          "selected drive(s))")
        else:
            self._root_devs = None
            self.log.emit("[scan] cross-volume descent: on")
        t0 = time.time()
        batch: list = []
        self._last_log = 0  # _scanned value at the last periodic progress log
        last_frontier = 0.0  # time of the last frontier snapshot emit

        # Keep references only for pending directories. A failed descent or
        # skipped child must also invalidate the directory seen by detection.
        pending_dirs: dict[str, Finding] = {}
        self._current_dir = None
        self._parent_stamp = None
        self._temp_policy = None
        if self._resume_stack:
            # Continuation run: pick up exactly where we stopped. Findings for
            # everything already walked were restored into ScanState, and
            # _should_skip() dedups any overlap, so we never re-record them.
            stack: list[str] = []
            for pending in self._resume_stack:
                if has_link_ancestor(pending):
                    self._record_skipped(pending, SKIP_REASON_LOOP)
                else:
                    stack.append(pending)
            self.log.emit(
                f"[scan] resuming from {len(stack):,} pending director"
                f"{'y' if len(stack) == 1 else 'ies'} (skipping re-walk)"
            )
        else:
            # Fresh run: record each scan-root directory itself, then descend.
            stack = []
            for root in self._roots:
                root_finding = self._stat_entry(root, is_dir=True)
                if root_finding is None:
                    self.error = f"Could not read selected scan root: {root}"
                    continue
                if has_link_ancestor(root):
                    self._record_skipped(root, SKIP_REASON_LOOP)
                    continue
                stack.append(root)
                pending_dirs[root] = root_finding
                if self._should_skip(root_finding.path):
                    self._skipped_known += 1
                else:
                    batch.append(root_finding)
                    self._scanned += 1

        try:
            while stack:
                if self._halt:
                    self.log.emit("[scan] halted by user — partial results preserved")
                    break
                dirpath = stack.pop()
                self._current_dir = pending_dirs.pop(dirpath, None)
                # Capture the original prefix once. A skipped entry invalidates
                # the whole-folder operation, not a verified individual sibling.
                self._parent_stamp = (bytes.fromhex(self._current_dir.scan_token)
                                      if self._current_dir is not None else None)
                # Recheck before descent even when the parent listing was
                # safe. A queued directory may now be a junction or placeholder.
                try:
                    info = os.lstat(dirpath)
                except OSError:
                    self._record_skipped(dirpath, SKIP_REASON_PERMISSION)
                    if dirpath in self._roots:
                        self.error = f"Could not read selected scan root: {dirpath}"
                    continue
                attrs = getattr(info, "st_file_attributes", 0)
                if not stat.S_ISDIR(info.st_mode) or attrs & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                    self._record_skipped(dirpath, SKIP_REASON_LOOP)
                    continue
                if attrs & _CLOUD_PLACEHOLDER_MASK:
                    self._record_skipped(dirpath, SKIP_REASON_ENCRYPTED)
                    continue
                if self._parent_stamp is None:
                    # A resumed frontier has no observations in this worker.
                    self._parent_stamp = file_token(dirpath) or b""

                try:
                    scan_it = os.scandir(dirpath)
                except OSError as exc:
                    self._skipped_perms += 1
                    self._record_skipped(dirpath, SKIP_REASON_PERMISSION)
                    if dirpath in self._roots:
                        self.error = f"Could not scan selected root {dirpath}: {exc}"
                    continue

                with scan_it:
                    for entry in scan_it:
                        if self._halt:
                            break

                        try:
                            is_dir = entry.is_dir(follow_symlinks=False)
                        except OSError:
                            self._record_skipped(entry.path, SKIP_REASON_PERMISSION)
                            continue
                        # Symlinks / junctions / mount points are never followed
                        # (loop safety). Junctions need a separate check from
                        # is_symlink on Windows.
                        try:
                            is_link = is_link_or_junction(entry.path, entry)
                        except OSError:
                            self._record_skipped(entry.path, SKIP_REASON_PERMISSION)
                            continue

                        if is_dir:
                            if is_link:
                                self._skipped_symlinks += 1
                                self._record_skipped(entry.path, SKIP_REASON_LOOP)
                                continue
                            entry_lower = entry.name.lower()
                            if entry_lower in _SKIP_DIRS:
                                self._record_skipped(entry.path, SKIP_REASON_LOCKED)
                                continue
                            if entry_lower in _VCS_DIRS:
                                # Recorded, not descended: one finding that
                                # names the parent a project, without the
                                # object store behind it.
                                #
                                # Keep the approximate size for display. An
                                # unexamined tree never provides a cleanup token.
                                vcs_finding = self._finding_from_entry(
                                    entry, is_dir=True)
                                if vcs_finding and not self._should_skip(
                                        vcs_finding.path):
                                    size, files = self._measure_subtree(entry.path)
                                    vcs_finding.undescended_bytes = size
                                    vcs_finding.undescended_files = files
                                    batch.append(vcs_finding)
                                    self._scanned += 1
                                continue
                            if (self._root_devs is not None
                                    and self._crosses_volume(entry.path)):
                                # Different drive/volume (mounted disk, junction
                                # to another volume) — don't descend unless the
                                # user opted into cross-volume scans.
                                self._skipped_volume += 1
                                self._record_skipped(entry.path, SKIP_REASON_VOLUME)
                                continue
                            # Record the directory so the entity detector can
                            # build a complete children_index, then queue it for
                            # descent.
                            finding = self._finding_from_entry(entry, is_dir=True)
                            if finding is None:
                                continue
                            if self._should_skip(finding.path):
                                self._skipped_known += 1
                            else:
                                batch.append(finding)
                                self._scanned += 1
                            if finding.cloud_only or finding.policy_code in ("link", "placeholder"):
                                continue
                            pending_dirs[entry.path] = finding
                            stack.append(entry.path)
                        else:
                            if is_link:
                                self._skipped_symlinks += 1
                                self._record_skipped(entry.path, SKIP_REASON_LOOP)
                                continue
                            if entry.name.lower() in _OS_METADATA_FILES:
                                continue
                            finding = self._finding_from_entry(entry, is_dir=False)
                            if finding:
                                if self._should_skip(entry.path):
                                    self._skipped_known += 1
                                else:
                                    batch.append(finding)
                                    self._scanned += 1

                        # Emit progress periodically (reduce signal spam).
                        if self._scanned % 2000 == 0:
                            self.progress.emit(self._scanned, self._shorten(dirpath))

                        # Flush batch.
                        if len(batch) >= _BATCH_SIZE:
                            self._publish(batch)

                # If halted mid-directory, this dir wasn't fully enumerated —
                # re-queue it so a resume re-walks it (already-recorded entries
                # are deduped by _should_skip), then stop.
                if self._halt:
                    stack.append(dirpath)
                    break

                # Log progress periodically (~every 25k items).
                if self._scanned - self._last_log >= 25_000:
                    self._last_log = self._scanned
                    elapsed = time.time() - t0
                    rate = self._scanned / max(elapsed, 0.01)
                    self.log.emit(
                        f"[scan] {self._scanned:,} items · {elapsed:.1f}s · "
                        f"{rate:.0f}/s"
                    )

                # Publish the resume frontier at clean directory boundaries,
                # throttled. Flush pending findings first so persisted findings
                # always cover everything up to the frontier (never behind it).
                now = time.time()
                if now - last_frontier >= self._FRONTIER_INTERVAL_S:
                    last_frontier = now
                    if batch:
                        self._publish(batch)
                    self.frontier_update.emit(list(stack))

        except Exception as exc:
            self.error = str(exc)
            if dirpath not in stack:
                stack.append(dirpath)
            self.log.emit(f"[warning] scan failed: {exc}")

        # Flush remaining
        if batch:
            try:
                self._publish(batch)
            except Exception as exc:
                self.error = str(exc)
                if dirpath not in stack:
                    stack.append(dirpath)
        self._close_pool()

        # Flush any remaining skipped entries
        self._flush_skipped(force=True)

        # Final frontier: the directories still pending. Empty on a completed
        # scan (not resumable); non-empty when halted (resume continues here).
        self.frontier_update.emit(list(stack))

        elapsed = time.time() - t0
        rate = self._scanned / max(elapsed, 0.01)
        status = "failed" if self.error else ("halted" if self._halt else "complete")
        parts = [
            f"[scan] {status} · {self._scanned:,} items · {elapsed:.1f}s · {rate:.0f}/s",
        ]
        if self._skipped_total > 0:
            parts.append(f"{self._skipped_total:,} protected/skipped")
        if self._skipped_symlinks > 0:
            parts.append(f"{self._skipped_symlinks} symlinks")
        if self._skipped_volume > 0:
            parts.append(f"{self._skipped_volume} on other volumes")
        if self._skipped_known > 0:
            parts.append(f"{self._skipped_known:,} already known (resume)")
        self.log.emit(" · ".join(parts))
        # Empty, not "done": this argument is the path currently being scanned
        # and the receiver prints it verbatim under the elapsed clock. A
        # sentinel here rendered as the literal word "done" sitting where a
        # path belongs. CleanupWorker already emits "" for the same final tick.
        self.progress.emit(self._scanned, "")
        self.finished_scan.emit()

    def _record_skipped(self, path: str, reason: str):
        """Record a structured skipped entry and flush in batches."""
        directory = self._current_dir
        if directory is not None and directory.scan_token:
            directory.scan_token = ""
            directory.risk = "Protected"
            directory.policy_code = {
                SKIP_REASON_LOOP: "link", SKIP_REASON_ENCRYPTED: "placeholder",
                SKIP_REASON_VOLUME: "unsupported_volume",
            }.get(reason, "incomplete_scope")
            directory.risk_reason = "system-critical or protected path"
        name = os.path.basename(path)
        lower = name.lower()
        description = _KNOWN_PROTECTED.get(lower, "")
        entry = {
            "path": path,
            "name": name,
            "reason": reason,
            "description": description,
        }
        self._skipped_batch.append(entry)
        self._skipped_total += 1
        self._flush_skipped()

    def _flush_skipped(self, force: bool = False):
        """Emit pending skipped entries in batches of 50."""
        if self._skipped_batch and (force or len(self._skipped_batch) >= 50):
            self.skipped.emit(self._skipped_batch[:])
            self._skipped_batch.clear()

    def _make_finding(self, path: str, name: str, st, is_dir: bool) -> Finding:
        if self._temp_policy is None:
            self._temp_policy = TempPolicy()
        issue = self._current_dir.policy_code if self._current_dir is not None else ""
        return make_finding(path, name, st, is_dir, self._parent_stamp, issue, self._temp_policy)

    def _stat_entry(self, path: str, is_dir: bool):
        """Stat a single file/dir by path (used for the scan root)."""
        try:
            st = os.stat(path, follow_symlinks=False)
        except (OSError, PermissionError):
            self._skipped_perms += 1
            self._record_skipped(path, SKIP_REASON_PERMISSION)
            return None
        return self._make_finding(path, os.path.basename(path), st, is_dir)

    def _finding_from_entry(self, entry: "os.DirEntry", is_dir: bool):
        """Keep the listing stat until verification, inline or in the next batch."""
        try:
            st = entry.stat(follow_symlinks=False)
        except OSError:
            self._skipped_perms += 1
            self._record_skipped(entry.path, SKIP_REASON_PERMISSION)
            return None
        # Keep the exact directory observation and expected stat from S0.
        # Never send directories, policy-bearing Temp files or placeholders.
        if (not is_dir and self._helpers and self._parent_stamp
                and not entry.name.lower().endswith(".tmp")
                and not getattr(st, "st_file_attributes", 0) & _CLOUD_PLACEHOLDER_MASK):
            return entry.path, entry.name, st, self._parent_stamp
        return self._make_finding(entry.path, entry.name, st, is_dir)

    def _measure_subtree(self, path: str) -> tuple:
        """(bytes, files) under *path*, without recording anything.

        For a directory the walk deliberately does not enter. Cheap next to
        the scan around it — a scandir walk with no Finding construction, no
        batching and no signals — and it honours halt() so a cancelled scan
        does not sit inside a large object store.

        Symlinks are not followed and unreadable directories are skipped: an
        approximate total is worth more than none, and the alternative is the
        under-report this exists to fix.
        """
        total = files = 0
        stack = [path]
        while stack:
            if self._halt:
                break
            current = stack.pop()
            try:
                attrs = getattr(os.lstat(current), "st_file_attributes", 0)
                if attrs & (stat.FILE_ATTRIBUTE_REPARSE_POINT | _CLOUD_PLACEHOLDER_MASK):
                    continue
                entries = list(os.scandir(current))
            except OSError:
                continue
            for entry in entries:
                try:
                    if is_link_or_junction(entry.path, entry):
                        continue
                    if entry.is_dir(follow_symlinks=False):
                        stack.append(entry.path)
                        continue
                    info = entry.stat(follow_symlinks=False)
                    if getattr(info, "st_file_attributes", 0) & _CLOUD_PLACEHOLDER_MASK:
                        continue
                    total += info.st_size
                    files += 1
                except OSError:
                    continue
        return total, files

    def _crosses_volume(self, path: str) -> bool:
        """True if *path* sits on a volume that was not one of the scan roots.

        Uses st_dev (the volume identifier). Fail-open: a stat error returns
        False so a single unreadable entry is not silently pruned here — the
        normal stat path will record it as permission-denied instead.
        """
        try:
            return os.stat(path, follow_symlinks=False).st_dev not in self._root_devs
        except OSError:
            return False

    def _should_skip(self, path: str) -> bool:
        """Check if a path was already known (resume dedup)."""
        if not self._skip_paths:
            return False
        return path.replace("\\", "/").lower() in self._skip_paths

    @staticmethod
    def _shorten(path: str, max_len: int = 60) -> str:
        """Shorten a path for display."""
        if len(path) <= max_len:
            return path
        parts = path.replace("\\", "/").split("/")
        if len(parts) <= 3:
            return path
        return parts[0] + "/.../" + "/".join(parts[-2:])
