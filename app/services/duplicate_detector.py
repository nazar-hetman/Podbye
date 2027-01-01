"""Duplicate detection — background content comparison.

Finds identical files above a size threshold (default 10 MB) and builds one
SmartEntity(duplicate_group) per group. Three steps, each reading only what the
one before could not rule out:

1. Size, from the scan. Nothing is read. A file whose size no other file has
   cannot have a copy.
2. The first and last 64 KB of the files that share a size.
3. The whole file, for those whose ends match too. Only this makes a group.

Before this every file above the threshold was read whole. Measured on the
reporting machine: 25,012 files, 1,741 GB. Of those 12,580 share a size and
7,911 (383 GB) also match at both ends; without the USB drive it is 3,393
(224 GB). Sampling the middle as well ruled out four more files.

Design constraints:
- Runs in a QThread — never blocks the main thread.
- Drives that are slow to read (USB, network, cards; see drives.slow_kind) are
  left out until the user asks for them, and the result says so.
- Pause and stop are honoured between chunks.
- A file that cannot be read is skipped. A *drive* that goes away ends the
  comparison, and nothing on that drive is reported as found.
- Nothing here deletes. Cleanup compares the copies again, byte for byte.
"""
from __future__ import annotations

import hashlib
import logging
import os
import threading
import time
from collections import defaultdict
from dataclasses import dataclass, field, replace

from PySide6.QtCore import QThread, Signal

from app.models.finding import _format_size
from app.models.smart_entity import SmartEntity
from app.services.drives import slow_kind, volume_root
from app.services.duplicate_log import ComparisonLog
from app.services.cleanup_identity import EXTENDED_ATTRIBUTES_BIT
from app.services.scanner import _CLOUD_PLACEHOLDER_MASK

_CHUNK = 1 << 20           # small enough that Pause and Stop feel immediate
_SAMPLE = 65_536
_REPORT_EVERY = 0.2        # seconds between progress signals

DONE, STOPPED, DRIVE_LOST, FAILED = "done", "stopped", "drive_lost", "failed"
SKIPPED = "skipped"        # stopped too, but the scan was to go on
OFF = "off"                # not wanted at all, see Settings
MATCHING, READING = "matching", "reading"


def _safe_date(ts: float) -> str:
    try:
        if ts <= 0:
            return "—"
        return time.strftime("%Y-%m-%d", time.localtime(ts))
    except Exception:
        return "—"


def _duplicate_safety(paths: list[str]) -> tuple[str, str]:
    """Return duplicate cleanup risk with ownership-aware safety guards."""
    paths = [path.replace("\\", "/").lower() for path in paths]
    system_segments = (
        "/windows/system32", "/windows/syswow64", "/windows/winsxs",
        "/windows/installer", "/windows/servicing", "/windows/systemapps",
        "/windows/fonts", "/windows/assembly", "/windows/microsoft.net",
    )
    if any(seg in p for p in paths for seg in system_segments):
        return "Protected", "duplicate group inside Windows-managed system files"

    if any("/windows/" in p for p in paths):
        return "Protected", "duplicate group inside Windows-owned files"

    app_segments = (
        "/program files/", "/program files (x86)/", "/_internal/",
        "/runtimes/", "/runtime/", "/site-packages/", "/dist-packages/",
        "/torch/lib/", "/library/bin/", "/library/lib/",
    )
    if any(seg in p for p in paths for seg in app_segments):
        return "Review", "duplicate group inside installed application or bundled runtime"

    return "Optional", ""


def _used_by_summary(paths: list[str], limit: int = 3) -> str:
    """Compact location summary for duplicate rows and AI context."""
    all_parents: list[str] = []
    seen: set[str] = set()
    for path in paths:
        parent = os.path.dirname(path)
        if not parent:
            parent = path
        key = parent.replace("\\", "/").lower()
        if key in seen:
            continue
        seen.add(key)
        all_parents.append(parent)
    parents = all_parents[:limit]
    if not parents:
        return "locations unknown"
    extra = max(0, len(all_parents) - len(parents))
    text = " · ".join(parents)
    if extra:
        text += f" · +{extra} more"
    return text


def _new_hash():
    try:
        import blake3  # type: ignore
        return blake3.blake3()
    except ImportError:
        return hashlib.sha256()


def _hash_file(path: str, halt_fn, on_read=None) -> str | None:
    """Return hex digest for file at path, or None on error / halt."""
    if halt_fn():
        return None
    try:
        h = _new_hash()
        with open(path, "rb", buffering=0) as f:
            while True:
                if halt_fn():
                    return None
                chunk = f.read(_CHUNK)
                if not chunk:
                    break
                h.update(chunk)
                if on_read is not None:
                    on_read(len(chunk))
        return h.hexdigest()
    except OSError:
        return None


def _sample_file(path: str, size: int) -> str | None:
    """Digest of the two ends of the file, or None on error."""
    try:
        h = _new_hash()
        with open(path, "rb", buffering=0) as f:
            for at in (0, max(0, size - _SAMPLE)):
                f.seek(at)
                h.update(f.read(_SAMPLE))
        return h.hexdigest()
    except OSError:
        return None


@dataclass
class Progress:
    """What is being read right now."""

    phase: str = MATCHING
    drive: str = ""
    path: str = ""
    files: int = 0
    total_files: int = 0
    bytes_read: int = 0
    total_bytes: int = 0
    seconds_left: int | None = None
    sampled: int = 0           # files the first step went through, while READING


@dataclass
class Held:
    """A drive that was not read, and what asking for it would involve."""

    kind: str                  # drives.slow_kind
    files: int = 0
    size_bytes: int = 0        # if every one of them had to be read whole


@dataclass
class Result:
    outcome: str = DONE
    groups: list = field(default_factory=list)         # SmartEntity
    sizes: set = field(default_factory=set)            # file sizes fully dealt with
    held: dict = field(default_factory=dict)           # drive -> Held
    lost: str = ""                                     # the drive that went away
    read: frozenset = frozenset()                      # slow drives included
    unreadable: int = 0
    bytes_read: int = 0
    compared: int = 0          # files that were to be compared

    @property
    def skipped(self) -> bool:
        """Only slow drives had anything to compare, so nothing was."""
        return self.outcome == DONE and bool(self.held) and not self.compared


@dataclass(frozen=True)
class _File:
    """One name of one file, as it is on disk now."""

    path: str
    size_bytes: int
    modified: float
    drive: str
    file_id: tuple | None      # set only when the file has other names too
    stamp: tuple               # what a remembered digest is valid for


class _Halted(Exception):
    pass


class _DriveLost(Exception):
    def __init__(self, drive):
        self.drive = drive


def build_group(files: list, others=()) -> SmartEntity | None:
    """The finding for *files*, which hold the same bytes, or None.

    The newest is kept and the rest are extras. *others* are paths that take no
    part but do count for safety: more names of the same files, and files of
    the same size that were not compared. Leaving one out must never make a
    group look safer than it did with it.

    An extra with a second name elsewhere is not offered: deleting one name of
    a file frees nothing.

    Copies on several drives are listed and nothing more; SmartEntity sees to
    that, see app/models/duplicate_copies.py.
    """
    files = sorted(files, key=lambda ff: ff.modified, reverse=True)
    keeper = files[0]
    duplicates = [ff for ff in files[1:] if ff.file_id is None]
    if not duplicates:
        return None
    all_files, files = files, [keeper, *duplicates]
    dup_bytes = sum(ff.size_bytes for ff in duplicates)
    sample_paths = [ff.path for ff in files[:6]]
    risk, safety_reason = _duplicate_safety([ff.path for ff in all_files] + list(others))
    locations = []
    for idx, ff in enumerate(files):
        role = "keep candidate (newest)" if idx == 0 else "extra copy candidate"
        if risk in ("Review", "Protected") and idx > 0:
            role = "review before removing"
        locations.append({
            "path": ff.path,
            "volume": ff.drive,
            "name": os.path.basename(ff.path),
            "parent": os.path.dirname(ff.path),
            "size_bytes": ff.size_bytes,
            "size": _format_size(ff.size_bytes),
            "modified": ff.modified,
            "modified_display": _safe_date(ff.modified),
            "role": role,
        })
    name = os.path.basename(keeper.path.rstrip("\\/")) or "Duplicate files"
    return SmartEntity(
        path=keeper.path,
        name=f"{name} · {len(files)} copies",
        entity_type="duplicate_group",
        size_bytes=sum(ff.size_bytes for ff in files),
        file_count=len(files),
        folder_count=0,
        modified=keeper.modified,
        children_sample=sample_paths,
        risk=risk,
        risk_reason=safety_reason or (
            f"{len(files)} identical copies · keep newest · "
            f"{_format_size(dup_bytes)} reclaimable"),
        summary=(f"{len(files)} copies · {_format_size(dup_bytes)} reclaimable · "
                 f"Used by: {_used_by_summary(sample_paths)}"),
        dup_reclaimable=dup_bytes,
        duplicate_locations=locations,
        removable_duplicate_paths=[ff.path for ff in duplicates],
    )


def without_copies(group: SmartEntity, changed: set) -> SmartEntity | None:
    """*group* without the copies in *changed*, or None when that ends it.

    For a saved group some of whose files are no longer the ones compared. The
    others still hold the same bytes. What is left never looks safer than the
    group did: not every file that made it look unsafe is listed in it.
    """
    rows = [row for row in group.duplicate_locations if row["path"] not in changed]
    if len(rows) < 2 or group.copies_incomplete:
        return None
    left = build_group([_File(row["path"], int(row.get("size_bytes", 0) or 0),
                              float(row.get("modified", 0) or 0), row.get("volume", ""),
                              None, ()) for row in rows], others=changed)
    if left is not None and left.risk != group.risk:
        left.risk, left.risk_reason = group.risk, group.risk_reason
    return left


class DuplicateDetector(QThread):
    """Background worker: compare large files, hand over one Result.

    Signals
    -------
    finished_with(Result)
        Once per run, whatever ended it. Groups come all at once: a run that
        loses a drive has to be able to take back what it found there.
    progress(Progress)
        A few times a second.
    log_line(str)
        Operator-feed log messages.
    """

    finished_with = Signal(object)
    progress = Signal(object)
    log_line = Signal(str)
    log_instead = Signal(str, str)          # a line said before, and its new text

    DEFAULT_THRESHOLD_MB = 10

    def __init__(self, findings, threshold_mb: int = DEFAULT_THRESHOLD_MB, parent=None,
                 include=(), known: dict | None = None, mode: str = "fast"):
        """
        Parameters
        ----------
        findings : list[Finding]
            Raw findings from the scan (Finding objects, not dicts).
        threshold_mb : int
            Only files larger than this (in MB) are compared.
        include : drive roots to read although they are slow
        known : digests by file stamp, filled here and handed to the next run,
            so asking for one more drive does not read the others again
        mode : the setting. "all" reads slow drives as well; "off" reads nothing
            and only finds out which of them could be asked for
        """
        super().__init__(parent)
        self._findings = tuple(findings)
        self._threshold = threshold_mb * 1024 * 1024
        self._include = frozenset(include)
        self._mode = mode
        self._known = {} if known is None else known
        self._halt_flag = self._skip = False
        self._go = threading.Event()
        self._go.set()
        self._volumes: dict[str, str] = {}
        self._serials: dict[str, object] = {}
        self._paused_for = 0.0
        self._reported = 0.0
        self._log = ComparisonLog(self.log_line.emit, self.log_instead.emit)

    # ── control, from the UI thread ───────────────────────────────

    def halt(self):
        self._skip = False         # a Stop after a Skip is a Stop
        self._halt_flag = True
        self._go.set()

    def skip(self):
        """End like halt(). Only the comparison is not wanted, the scan is."""
        if not self._halt_flag:
            self._skip = self._halt_flag = True
            self._go.set()

    def pause(self):
        if not self._halt_flag:
            self._go.clear()

    def resume(self):
        self._go.set()

    @property
    def cancel_requested(self):
        return self._halt_flag

    @property
    def is_off(self):
        return self._mode == "off"

    @property
    def skip_requested(self):
        return self._skip

    @property
    def is_paused(self):
        return not self._go.is_set()

    def _halted(self) -> bool:
        """Wait here while paused; True once a stop was asked for."""
        if not self._go.is_set():
            since = time.monotonic()
            self._go.wait()
            self._paused_for += time.monotonic() - since
        return self._halt_flag

    def _clock(self) -> float:
        """Seconds that were not spent paused."""
        return time.monotonic() - self._paused_for

    def _checkpoint(self):
        if self._halted():
            raise _Halted

    # ── drives ────────────────────────────────────────────────────

    def _drive_of(self, path: str) -> str:
        folder = os.path.dirname(path)
        if folder not in self._volumes:
            self._volumes[folder] = volume_root(path)
        return self._volumes[folder]

    def _require(self, drive: str):
        """Raise when *drive* is gone, or another one has taken its letter."""
        try:
            serial = os.stat(drive).st_dev
        except OSError:
            raise _DriveLost(drive) from None
        if self._serials.setdefault(drive, serial) != serial:
            raise _DriveLost(drive)

    # ── the run ───────────────────────────────────────────────────

    def run(self):
        started = time.monotonic()
        result = Result(read=self._include)
        settled: list = []          # (files, other paths), one per group found
        try:
            self._compare(result, settled)
        except _Halted:
            result.outcome = SKIPPED if self._skip else STOPPED
        except _DriveLost as gone:
            result.outcome, result.lost = DRIVE_LOST, gone.drive
        except Exception:
            logging.exception("[dedup] comparison failed")
            result.outcome = FAILED
        self._finish(result, settled)
        if result.outcome == DONE:
            self._log.finished(result.groups)
        if result.outcome == OFF:
            self._log.off()
        else:
            self.log_line.emit(
                f"[dedup] {result.outcome} · {len(result.groups)} duplicate groups · "
                f"{_format_size(result.bytes_read)} read · "
                f"{time.monotonic() - started:.1f}s")
        self.finished_with.emit(result)

    def _finish(self, result: Result, settled: list):
        """Turn what was settled into groups, without any file that has since gone."""
        if result.outcome == FAILED:
            result.sizes = set()
            return
        gone = {result.lost}
        for drive in {ff.drive for files, _others in settled for ff in files} - gone:
            try:
                self._require(drive)
            except _DriveLost:
                # Unplugged after its last file was read. Still not there to
                # act on, so the same answer as losing it half-way.
                result.outcome, result.lost = DRIVE_LOST, result.lost or drive
                gone.add(drive)
        # Sizes with a copy on that drive go back to what was known before.
        result.sizes -= {files[0].size_bytes for files, _others in settled
                         if any(ff.drive in gone for ff in files)}
        for files, others in settled:
            if files[0].size_bytes not in result.sizes:
                continue
            files = [ff for ff in files if os.path.isfile(ff.path)]
            group = build_group(files, others) if len(files) > 1 else None
            if group is not None:
                result.groups.append(group)

    def _candidates(self, result: Result) -> tuple[dict, dict]:
        """Files by size where at least two share it, and the paths left out."""
        by_size = defaultdict(list)
        for finding in self._findings:
            if self._halt_flag:
                raise _Halted
            size = getattr(finding, "size_bytes", 0)
            if not getattr(finding, "is_dir", True) and size >= self._threshold:
                by_size[size].append(finding.path)
        slow: dict[str, str] = {}
        compare, left_out = {}, defaultdict(list)
        for size, paths in by_size.items():
            if len(paths) < 2:
                continue
            here = []
            for path in paths:
                self._checkpoint()
                drive = self._drive_of(path)
                if drive not in slow:
                    slow[drive] = slow_kind(drive)
                if slow[drive] and drive not in self._include and self._mode != "all":
                    held = result.held.setdefault(drive, Held(slow[drive]))
                    held.files += 1
                    held.size_bytes += size
                    left_out[size].append(path)
                else:
                    here.append((path, drive))
            if len(here) > 1:
                compare[size] = here
        if self._mode == "all":
            result.read |= {drive for drive, kind in slow.items() if kind}
        for drive in self._include:
            self._require(drive)      # asked for by name, so say it if it is gone
        return compare, left_out

    def _stat(self, path: str, drive: str, size: int) -> _File | None:
        try:
            info = os.stat(path)
        except OSError:
            self._require(drive)
            return None
        # Changed since the scan, or moved to the cloud: reading that one
        # would download it.
        if info.st_size != size or (
                info.st_file_attributes & _CLOUD_PLACEHOLDER_MASK & ~EXTENDED_ATTRIBUTES_BIT):
            return None
        links = (info.st_dev, info.st_ino) if info.st_nlink > 1 and info.st_ino else None
        return _File(path, size, info.st_mtime, drive, links,
                     (path, size, info.st_mtime_ns))

    def _compare(self, result: Result, settled: list):
        compare, left_out = self._candidates(result)
        if self.is_off:
            result.outcome = OFF
            return
        total = result.compared = sum(map(len, compare.values()))
        if not total:
            return
        self.log_line.emit(f"[dedup] {total} files share a size with another")
        self._log.started(total)
        state = Progress(total_files=total)
        self._emit(state, force=True)

        # Step 2. Drive by drive, folder by folder, so one disk is not sent
        # back and forth between every pair of files.
        alike = defaultdict(list)
        order = sorted((drive, path, size) for size, files in compare.items()
                       for path, drive in files)
        names: dict[tuple, list] = {}      # a file with several names, once
        for drive, path, size in order:
            self._checkpoint()
            state.drive, state.path = drive, path
            self._emit(state)
            self._log.reading(state)
            found = self._stat(path, drive, size)
            state.files += 1
            if found is None:
                left_out[size].append(path)
                continue
            if found.file_id is not None:
                if found.file_id in names:
                    names[found.file_id].append(path)
                    continue
                names[found.file_id] = []
            sample = self._remember(found, 0, lambda: _sample_file(path, size))
            if sample is None:
                self._require(drive)
                result.unreadable += 1
                left_out[size].append(path)
                continue
            result.bytes_read += min(size, 2 * _SAMPLE)
            alike[size, sample].append(found)

        # Step 3. Biggest files first: a run that is stopped early has then
        # settled what is worth most.
        by_size = defaultdict(list)
        for (size, _sample), files in alike.items():
            if len(files) > 1:
                by_size[size].append(files)
        result.sizes = set(compare) - set(by_size)
        self._log.ends_compared([files for sets in by_size.values() for files in sets])
        self._read_whole(result, settled, by_size, left_out, names, total)

    def _read_whole(self, result, settled, by_size, left_out, names, sampled):
        todo = [ff for sets in by_size.values() for files in sets for ff in files
                if (ff.stamp, 1) not in self._known]
        state = Progress(phase=READING, total_files=len(todo),
                         total_bytes=sum(ff.size_bytes for ff in todo), sampled=sampled)
        waiting: dict[str, int] = defaultdict(int)
        for ff in todo:
            waiting[ff.drive] += ff.size_bytes
        spent: dict[str, list] = defaultdict(lambda: [0, 0.0])      # bytes, seconds
        for size in sorted(by_size, reverse=True):
            found = []
            for files in by_size[size]:
                same = defaultdict(list)
                for ff in files:
                    self._checkpoint()
                    self._require(ff.drive)
                    known = (ff.stamp, 1) in self._known
                    state.drive, state.path = ff.drive, ff.path
                    before, clock = state.bytes_read, self._clock()

                    def on_read(count, ff=ff, clock=clock, before=before):
                        result.bytes_read += count
                        state.bytes_read += count
                        state.seconds_left = self._time_left(
                            waiting, spent, ff.drive, state.bytes_read - before,
                            self._clock() - clock)
                        self._emit(state)
                        self._log.reading(state)

                    self._emit(state)
                    if not known:
                        self._log.reading(state)
                    digest = self._remember(
                        ff, 1, lambda: _hash_file(ff.path, self._halted, on_read))
                    if self._halt_flag:
                        raise _Halted
                    if not known:
                        waiting[ff.drive] -= size
                        spent[ff.drive][0] += state.bytes_read - before
                        spent[ff.drive][1] += self._clock() - clock
                        state.files += 1
                        # A file that could not be read is no longer to be read.
                        state.bytes_read = before + size
                    if digest is None:
                        self._require(ff.drive)
                        result.unreadable += 1
                        left_out[size].append(ff.path)
                        continue
                    same[digest].append(ff)
                found += [files for files in same.values() if len(files) > 1]
            result.sizes.add(size)
            settled += [(files, left_out.get(size, []) + [
                name for ff in files for name in names.get(ff.file_id, ())])
                for files in found]

    # ── small parts ───────────────────────────────────────────────

    def _remember(self, ff: _File, step: int, compute) -> str | None:
        key = (ff.stamp, step)
        if key not in self._known:
            digest = compute()
            if digest is None:
                return None
            self._known[key] = digest
        return self._known[key]

    @staticmethod
    def _time_left(waiting, spent, drive, now_bytes, now_seconds) -> int | None:
        """Seconds to go, each drive at its own speed; None while a guess."""
        left = 0.0
        for name, size in waiting.items():
            if size <= 0:
                continue
            done, seconds = spent[name]
            if name == drive:
                done, seconds, size = done + now_bytes, seconds + now_seconds, size - now_bytes
            if not done or seconds < 1:
                return None
            left += size * seconds / done
        return int(left)

    def _emit(self, state: Progress, force: bool = False):
        now = time.monotonic()
        if force or now - self._reported >= _REPORT_EVERY:
            self._reported = now
            self.progress.emit(replace(state))
