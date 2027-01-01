"""Shared scan state — single source of truth for scan results.

Both Analyze and Findings screens connect to this object's signals
to receive live updates during a scan.

Key design: batches are collected here and a throttled signal is emitted
at a controlled interval so the UI is never rebuilt per-batch.
"""
from __future__ import annotations

import logging
import os
import threading
import time
import uuid
from dataclasses import dataclass, field, replace
from typing import NamedTuple

from PySide6.QtCore import QObject, Signal, QTimer, Qt

from app.services import gc_pause
from app.services.scan_memory import ScanMemory
from app.models.finding import Finding, _format_size
from app.models.ai_answers import DETAILED, saved_detail
from app.models.deletion_scope import shown_bytes
from app.models.item_key import item_key
from app.models.reasons import Reason
from app.models.smart_entity import SmartEntity
from app.state.later_results import (
    LaterResults, about, forget_answer, stale_answers)

# Re-export for convenience in this module
_human_size = _format_size

# Internal lifecycle/thread breadcrumbs go here (DEBUG level) instead of the
# UI log panel — set PODBYE_DEBUG=1 (see main.py) to surface them on the console.
_log = logging.getLogger("podbye.scanstate")

# How often the UI refresh signal fires during a scan (ms)
_THROTTLE_MS = 800

# How often session state is auto-saved to disk (ms)
# Increased to reduce serialization overhead on large scans
_AUTOSAVE_MS = 30_000

# How long after an AI answer or a comparison it is saved (ms). Answers come in
# bursts, and each save writes the whole (small) file.
_LATER_SAVE_MS = 1_500

# For large scans, how often (seconds) to write a FULL findings checkpoint so a
# crash stays resumable. Between these, only the small frontier + summary are
# saved (every _AUTOSAVE_MS). Bounded to avoid churning multi-hundred-MB JSON
# to disk — which would also contend with a scan of that same drive.
_FULL_CHECKPOINT_S = 120.0

# Threshold above which scans are considered "large" (affects autosave behavior)
_LARGE_SCAN_THRESHOLD = 50_000



def _restore_reason(ed: dict):
    """The stored explanation, with its template if the session carries one.

    Sessions written before reasons kept their template have only the rendered
    English; those come back as a plain string and stay English, which is
    honest — there is nothing left to translate from.
    """
    from app.models.reasons import Reason
    key = (ed.get("reason_key") or "").strip()
    if key:
        return Reason(key, **(ed.get("reason_args") or {}))
    return ed.get("risk_reason", "")


def _finding_from_dict(fd: dict) -> Finding:
    """A saved finding, as a restored session holds it."""
    saved = fd.get("scan_stamp")
    try:
        stamp = bytes.fromhex(saved) if isinstance(saved, str) and len(saved) == 64 else b""
    except ValueError:
        stamp = b""
    return Finding(
        scan_stamp=stamp,
        path=fd["path"],
        name=fd["name"],
        is_dir=fd.get("is_dir", False),
        size_bytes=fd.get("size_bytes", 0),
        extension=fd.get("name", "").rsplit(".", 1)[-1] if "." in fd.get("name", "") else "",
        # Carry the real mtime across a resume. Hardcoding 0.0 here
        # made every restored finding look ~55 years old and broke
        # age-based sorting for the whole restored session.
        modified=fd.get("modified", 0.0) or 0.0,
        accessed=fd.get("accessed", 0.0) or 0.0,
        parent=fd.get("path", "").rsplit("/", 1)[0].rsplit("\\", 1)[0],
        category=fd.get("category", ""),
        risk=fd.get("risk", ""),
        source_rule=fd.get("source_rule", ""),
        risk_reason=fd.get("risk_reason", ""),
        # Sub-type label; the "What it is:" half of `why` reads it,
        # so dropping it made every restored finding fall back to
        # its coarse category.
        semantic_label=fd.get("semantic_label", ""),
        owner_confidence=fd.get("owner_confidence", "none"),
        size=fd.get("size", ""),
        age=fd.get("age", ""),
        ai_status=fd.get("ai_status", "none"),
        ai_explanation=fd.get("ai_explanation", ""),
        ai_error=fd.get("ai_error", ""),
        ai_model=fd.get("ai_model", ""),
        ai_language=fd.get("ai_language", ""),
        cloud_only=fd.get("cloud_only", False),
        # Saved only for the few findings that have them (see _build_snapshot).
        undescended_bytes=int(fd.get("undescended_bytes", 0) or 0),
        undescended_files=int(fd.get("undescended_files", 0) or 0),
    )


def _entity_from_dict(ed: dict) -> SmartEntity:
    """A saved entity, as a restored session holds it."""
    return SmartEntity(
        path=ed["path"],
        name=ed.get("name", ed["path"]),
        entity_type=ed.get("entity_type", "unknown_folder"),
        size_bytes=ed.get("size_bytes", 0),
        file_count=ed.get("file_count", 0),
        folder_count=ed.get("folder_count", 0),
        risk=ed.get("risk", ""),
        # Rebuild the Reason so a reopened scan can still be
        # re-rendered in the language the reader picks now,
        # not the one that was active when it was saved.
        risk_reason=_restore_reason(ed),
        confidence=ed.get("confidence", "heuristic"),
        confidence_score=ed.get("confidence_score", 0.0),
        ai_status=ed.get("ai_status", "none"),
        ai_explanation=ed.get("ai_explanation", ""),
        ai_error=ed.get("ai_error", ""),
        ai_model=ed.get("ai_model", ""),
        ai_language=ed.get("ai_language", ""),
        ai_updated_at=ed.get("ai_updated_at", 0.0),
        ai_advice=ed.get("ai_advice", ""),
        ai_detailed=saved_detail(ed.get("ai_detailed")),
        summary=ed.get("summary", ""),
        cloud_sync_provider=ed.get("cloud_sync_provider", ""),
        modified=ed.get("modified", 0.0),
        accessed=ed.get("accessed", 0.0),
        age_boost=ed.get("age_boost", 0.0),
        dup_reclaimable=ed.get("dup_reclaimable", 0),
        children_sample=ed.get("children_sample", []),
        duplicate_locations=ed.get("duplicate_locations", []),
        removable_duplicate_paths=ed.get("removable_duplicate_paths", []),
        # Everything below is persisted but used to be dropped on
        # restore, so reopening a session from History silently
        # weakened it: no uninstall command or publisher on app
        # rows, Downloads/Desktop entities falling back to their
        # type category, loose-file groups losing the files they
        # actually stand for, and Podbye's own data losing the
        # is_self flag that protects it from cleanup.
        removable_file_paths=ed.get("removable_file_paths", []),
        contained_bytes=int(ed.get("contained_bytes", 0) or 0),
        contained_files=int(ed.get("contained_files", 0) or 0),
        contained_paths=list(ed.get("contained_paths", []) or []),
        install_date=ed.get("install_date", ""),
        app_version=ed.get("app_version", ""),
        app_publisher=ed.get("app_publisher", ""),
        uninstall_string=ed.get("uninstall_string", ""),
        uninstall_scope=ed.get("uninstall_scope", "") or "",
        uninstalled_at=float(ed.get("uninstalled_at", 0) or 0),
        is_self=ed.get("is_self", False),
        origin=ed.get("origin", ""),
    )


def migrated_classification_totals(data: dict) -> dict | None:
    """A migratable saved session's risk_totals and reclaimable bytes, re-judged.

    The same rows restore_from_session rebuilds, re-judged by the same
    migrate_saved_verdicts, and totalled the way a save totals them - so Home
    and History show what Findings shows once the session is opened. None when
    the session's classifier cannot be migrated, or when the rows the totals
    come from were not saved. Nothing is written.
    """
    from app.models.risk import reclaimable_bytes
    from app.services.entity_detector import migrate_saved_verdicts
    version = int(data.get("classifier_version", 1) or 1)
    entities, findings = [], []
    for ed in data.get("entities", []) or []:
        try:
            entities.append(_entity_from_dict(ed))
        except (KeyError, TypeError):
            continue
    for fd in data.get("findings", []) or []:
        try:
            findings.append(_finding_from_dict(fd))
        except (KeyError, TypeError):
            continue
    if migrate_saved_verdicts(version, entities, findings) is None:
        return None
    if entities:
        rows = [(e.risk, e.to_dict()["reclaimable_bytes"]) for e in entities]
    elif findings:
        rows = [(f.risk, reclaimable_bytes(f.risk, f.size_bytes)) for f in findings]
    else:
        return None
    risk_totals: dict[str, int] = {}
    for risk, _ in rows:
        risk_totals[risk] = risk_totals.get(risk, 0) + 1
    return {"risk_totals": risk_totals,
            "total_reclaimable_bytes": sum(int(b or 0) for _, b in rows)}


def _measure_paths(paths: list, limit: int = 5000) -> int | None:
    """Total bytes of *paths*, or None when it would cost too many stats.

    None means "no better answer than the one already stored" — a guess in its
    place would be worse than a stale figure, because this number is what the
    findings row, the category total and the donut all report.
    """
    if len(paths) > limit:
        return None
    total = 0
    for path in paths:
        try:
            total += os.path.getsize(path)
        except OSError:
            pass
    return total


def _on_disk_bytes(finding) -> int:
    """What a finding takes on disk: its size, plus the subtree the scanner
    measured but did not walk (.git). Entity sizes count those bytes, because
    recycling the folder takes them; a total that left them out came to less
    than the rows it summarised."""
    return finding.size_bytes + (getattr(finding, "undescended_bytes", 0) or 0)


def _norm_key(path: str) -> str:
    return path.replace("\\", "/").lower().rstrip("/")


class _Cleaned:
    """Which paths a cleanup took: the ones named, and all below them."""

    def __init__(self, paths):
        self.names = {_norm_key(p) for p in paths}
        self.names.discard("")

    def __contains__(self, path: str) -> bool:
        # Walk the ancestors instead of comparing with every receipt.
        path = _norm_key(path)
        while path:
            if path in self.names:
                return True
            path = path.rpartition("/")[0]
        return False


def _store_of(key: str) -> str:
    """The .git folder a normalised *key* is in, or "". A scan measures one and
    lists none of its files (see scanner._VCS_DIRS)."""
    for name in ("/.git/", "/.hg/", "/.svn/"):
        at = key.find(name)
        if at >= 0:
            return key[:at + len(name) - 1]
    return ""


class _Receipt(NamedTuple):
    """A cleaned file of which only the path and the size are known."""

    path: str
    size_bytes: int
    is_dir: bool = False


@dataclass
class Removal:
    """What a cleanup takes out of the raw findings. See prepare_removal()."""

    source: list                 # the findings it was worked out from
    length: int
    cleaned: _Cleaned
    removed: list                # findings that are gone
    left: list                   # those that stay
    by_path: dict                # the ones a partly cleaned bucket still holds
    stores: dict = field(default_factory=dict)  # .git folders some files went from


class ScanState(QObject):
    """Global scan state shared across screens."""

    # Throttled signal — UI should connect to this, not findings_changed
    ui_refresh = Signal()
    analysis_failed = Signal(str)
    _entity_failed_internal = Signal(int, str)
    # Keys of the items whose place on disk turned out to have changed.
    presence_changed = Signal(object)
    _presence_found = Signal(int, object)

    # Emitted when scan starts (target path)
    scan_started = Signal(str)

    # Emitted when scan completes normally
    scan_finished = Signal()

    # Emitted when scan is halted early — partial results preserved
    scan_halted = Signal()

    # Emitted for each progress tick: (scanned_count, current_path)
    progress = Signal(int, str)

    # Emitted for operator feed log lines
    log_line = Signal(str)

    # Emitted when a Finding's AI fields change (forwarded from AIExplainer)
    ai_finding_updated = Signal(object)  # Finding

    # Emitted after entity detection completes in smart mode
    entities_ready = Signal()
    session_restored = Signal()
    
    # Emitted when scan phase changes: (phase_name, message)
    # phases: "filesystem", "entity_detection", "ai_classification", "complete"
    scan_phase_changed = Signal(str, str)
    
    # Emitted during entity detection with semantic coverage stats:
    # (phase, grouped_files, ungrouped_files, entities_created, coverage_pct)
    entity_progress = Signal(str, int, int, int, int)
    
    # Internal signal for thread-safe entity results delivery from worker to main thread
    # Carries the entity list directly — emitted by worker, received on main thread
    _entity_results_internal = Signal(int, list)  # (generation, entities)
    _changes_found = Signal(int, list, list)  # (generation, groups, answers)

    # Emitted when new skipped/protected entries arrive from ScanWorker
    skipped_entries_updated = Signal()
    # A scan could not be saved: ("progress" or "result", error text). At most
    # once per run and kind, so a full disk does not raise the same warning at
    # every autosave.
    save_failed = Signal(str, str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._scan_error = ""
        self._analysis_generation = 0
        self._entity_failed_internal.connect(self._on_entity_failure, Qt.QueuedConnection)
        self._presence_found.connect(self._on_presence_found, Qt.QueuedConnection)
        self._changes_found.connect(self._on_changes_found, Qt.QueuedConnection)
        self._findings: list[Finding] = []
        self._dict_cache: list[dict] = []
        self._dict_cache_dirty: bool = True
        self._target: str = ""
        self._is_running: bool = False
        self._halted: bool = False
        self._stopped: bool = False
        self._scan_mode: str = "smart"  # "smart" or "all"
        self._ai_explainer = None      # set via set_ai_explainer()
        self._settings_store = None    # set via set_settings_store()

        # Session tracking
        self._session_id: str = ""
        self._start_time: float = 0.0
        self._omitted_finding_count = 0
        # The classifier version behind the results held here. A live scan's
        # is always current; a restored session's is whatever it was saved
        # with (1 when it predates the field).
        self._classifier_version: int = 0
        # Every path held, to leave out one that arrives twice. None when no
        # files are arriving: it is a second copy of every path, about 150
        # bytes a file, and the known_paths property can rebuild it.
        self._known_paths: set | None = None

        # Smart mode entity storage
        self._entities: list[SmartEntity] = []
        self._entity_dict_cache: list[dict] = []
        self._entity_dict_dirty: bool = True

        # Skipped / protected entries from scanner
        self._skipped_entries: list[dict] = []  # {path, name, reason, description}
        
        # Scan phase tracking
        # idle, filesystem, entity_detection, duplicates, ai_classification, complete
        self._current_phase: str = "idle"
        # Set by the screen that will compare duplicates once grouping is done.
        # The AI queue, or the end of the run, then waits for finish_duplicates().
        self.duplicates_first = False
        self._after_duplicates: tuple | None = None
        self._entity_detection_running: bool = False
        self._entity_detection_cancelled: bool = False
        self._entity_threads: set[threading.Thread] = set()
        self._bulk_ai_run = None
        self._pending_bulk_ai = None
        
        # AI run mode tracking (new, resume, restore)
        self._run_mode: str = "new"
        # Restored results that hold none of the per-file checks cleanup needs
        # (saved by an earlier version, or a large scan saved as totals).
        self._restored_unchecked: bool = False

        # Resume: findings count captured after restore_from_session, so that
        # set_running(False) can detect "no new files found" and skip re-detection.
        self._resume_baseline_count: int = 0

        # Aggregation caches (updated incrementally)
        self._cat_counts: dict = {}    # {cat: int}
        self._cat_sizes: dict = {}     # {cat: int}
        self._risk_counts: dict = {}   # {risk: int}
        self._total_size: int = 0

        # Resume frontier: directories the scanner hasn't walked yet.
        # _scan_frontier is updated live by the running worker (for checkpoints);
        # _resume_frontier is the frontier restored from a saved session, handed
        # to the next ScanWorker so it continues instead of re-walking.
        self._scan_frontier: list = []
        self._resume_frontier: list = []
        self._last_full_checkpoint: float = 0.0  # time of last full-findings save

        # Roots being scanned. One for a folder/drive scan; several for "Scan
        # all drives". Entity detection partitions findings by these so each
        # drive is grouped against its own root.
        self._scan_roots: list = []

        # Lazy {normalized_path: SmartEntity|Finding} index, built on the first
        # find_by_path() call and dropped whenever findings/entities change.
        self._path_index: dict | None = None
        self._raw_path_index: dict | None = None
        self._raw_key_index: dict | None = None
        self._key_index: dict | None = None

        # {item key: Presence} for items that are not as the scan left them.
        # Laid over what is shown; never written into the results themselves.
        self._presence: dict = {}

        # In-flight background session saves. Daemon threads are killed
        # abruptly at interpreter exit, so shutdown joins these to make sure a
        # save that was already started actually lands on disk.
        self._save_lock = threading.Lock()
        self._save_threads: set = set()
        self._save_failures_announced: set = set()      # (session id, kind)
        self.last_save_failure = ""     # why the latest failed save failed
        # Reserve a place on the caller's thread, before dispatching work.
        # Each save releases its successor only after the whole write/history
        # operation, including failure handling, has finished.
        self._save_tail = threading.Event()
        self._save_tail.set()

        # What is learned about these results after they were saved.
        self._later = LaterResults("")
        self._later_timer = QTimer(self)
        self._later_timer.setSingleShot(True)
        self._later_timer.setInterval(_LATER_SAVE_MS)
        self._later_timer.timeout.connect(self._save_later)

        # Throttle timer
        self._throttle = QTimer(self)
        self._throttle.setInterval(_THROTTLE_MS)
        self._throttle.setSingleShot(False)
        self._throttle.timeout.connect(self._flush_ui)
        self._pending_ui = False

        # Auto-save timer
        self._autosave = QTimer(self)
        self._autosave.setInterval(_AUTOSAVE_MS)
        self._autosave.setSingleShot(False)
        self._autosave.timeout.connect(self._autosave_session)
        self._memory = ScanMemory(self)
        
        # Connect internal signal for thread-safe entity results delivery
        # QueuedConnection ensures handler runs on main thread even when emitted from worker
        self._entity_results_internal.connect(
            self._on_entity_results_delivered, 
            type=Qt.ConnectionType.QueuedConnection
        )

    # ── Properties ───────────────────────────────────────────

    @property
    def findings(self) -> list[Finding]:
        return self._findings

    @property
    def target(self) -> str:
        return self._target

    @property
    def is_running(self) -> bool:
        return self._is_running
    
    @property
    def is_analysis_active(self) -> bool:
        """True if any analysis phase is running (scan, entity detection, or AI)."""
        self._entity_threads = {t for t in self._entity_threads if t.is_alive()}
        return self._is_running or self._entity_detection_running or bool(self._entity_threads)

    def wait_for_analysis(self, timeout_ms: int = 3000) -> bool:
        """Join cancelled grouping work before its QObject owner is destroyed."""
        deadline = time.monotonic() + timeout_ms / 1000
        pending = list(self._entity_threads)
        for thread in pending:
            thread.join(max(0, deadline - time.monotonic()))
        self._entity_threads.difference_update(t for t in pending if not t.is_alive())
        return not self._entity_threads
    
    @property
    def current_phase(self) -> str:
        """Current scan phase: idle, filesystem, entity_detection, ai_classification, complete, stopped."""
        return self._current_phase
    
    @property
    def has_entities(self) -> bool:
        """True if semantic entities are available."""
        return len(self._entities) > 0

    @property
    def total_count(self) -> int:
        return len(self._findings)

    @property
    def scanned_count(self) -> int:
        """Display count, including saved summaries that omit raw rows."""
        return self._omitted_finding_count or self.total_count

    @property
    def total_size(self) -> int:
        return self._total_size

    @property
    def total_size_str(self) -> str:
        return _format_size(self._total_size)

    @property
    def halted(self) -> bool:
        return self._halted

    @property
    def stopped(self) -> bool:
        return self._stopped

    @property
    def session_id(self) -> str:
        return self._session_id

    @property
    def session_context(self) -> tuple[str, int]:
        """Identify this live load, including a later reload of the same saved ID."""
        return self._session_id, self._analysis_generation

    @property
    def start_time(self) -> float:
        return self._start_time

    @property
    def known_paths(self) -> set:
        if self._known_paths is None:
            self._known_paths = {f.path.replace("\\", "/").lower() for f in self._findings}
        return self._known_paths

    @property
    def resume_frontier(self) -> list:
        """Directories a restored session hadn't walked yet (for continuation)."""
        return self._resume_frontier

    @property
    def scan_mode(self) -> str:
        return self._scan_mode

    @property
    def entities(self) -> list[SmartEntity]:
        return self._entities

    @property
    def entity_count(self) -> int:
        return len(self._entities)

    def add_entities(self, entities: list) -> None:
        """Append entities to the current list and refresh the UI.

        Called by DuplicateDetector when new duplicate groups are ready.
        Thread-safe: caller must emit via a queued signal or call from main thread.
        """
        if not entities:
            return
        self._entities.extend(entities)
        self._entity_dict_dirty = True
        self._invalidate_path_index()
        self.ui_refresh.emit()

    def set_duplicate_groups(self, groups: list, sizes: set) -> int:
        """Put *groups* in place of what was known about files of *sizes*.

        A comparison that read one more drive finds larger versions of groups
        already listed; adding them would list the same files twice. A group
        that did not change stays the object it was, with its AI answer.
        Returns how many groups are new or different.
        """
        def copies(entity):
            return frozenset(row["path"] for row in entity.duplicate_locations)

        new = {copies(group): group for group in groups}
        kept, same = [], set()
        for entity in self._entities:
            if entity.entity_type == "duplicate_group" and any(
                    row["size_bytes"] in sizes for row in entity.duplicate_locations):
                found = new.get(copies(entity))
                if found is None or found.path != entity.path or found.risk != entity.risk:
                    continue
                same.add(copies(entity))
            kept.append(entity)
        added = [group for key, group in new.items() if key not in same]
        if not added and len(kept) == len(self._entities):
            return 0
        self._entities = kept + added
        self._later.has_groups = True
        self._keep_later()
        self._entity_dict_dirty = True
        self._invalidate_path_index()
        self.ui_refresh.emit()
        return len(added)

    def prepare_removal(self, paths) -> Removal:
        """Find what cleaning *paths* takes out of the raw findings.

        A scan of whole drives holds millions of them, so a cleanup calls this
        on its worker thread and hands the answer to remove_entities_by_path().
        It only reads.
        """
        cleaned = _Cleaned(paths)
        needed = set()
        for e in list(self._entities):
            members = e.removable_file_paths
            if members:
                left = [p for p in members if p not in cleaned]
                if len(left) != len(members):
                    needed.update(map(_norm_key, left))
        source = self._findings
        length = len(source)
        # Nearly every finding lies somewhere else. The start that the paths on
        # a drive have in common tells, without taking the finding's path apart.
        starts: dict[str, str] = {}
        stores = {_store_of(path) for path in cleaned.names} - {""}
        for path in cleaned.names | needed | stores:
            known = starts.get(path[:2])
            starts[path[:2]] = path if known is None else os.path.commonprefix((known, path))
        wanted = [(start, len(start)) for start in starts.values()]
        removed, left, by_path, kept_from, found = [], [], {}, 0, {}
        for i in range(length if wanted else 0):
            path = source[i].path
            for start, n in wanted:
                if path[:n].replace("\\", "/").lower() == start:
                    break
            else:
                continue
            if path in cleaned:
                removed.append(source[i])
                left.extend(source[kept_from:i])
                kept_from = i + 1
            elif needed and (key := _norm_key(path)) in needed:
                by_path[key] = source[i]
            elif stores and (key := _norm_key(path)) in stores:
                found[key] = source[i]
        left = left + source[kept_from:length] if removed else source
        return Removal(source, length, cleaned, removed, left, by_path, found)

    def remove_entities_by_path(self, paths: set, bytes_by_path: dict | None = None, *,
                                prepared: Removal | None = None) -> int:
        """Remove (or shrink) entities whose files were cleaned.

        Called after a successful Recycle Bin operation. An entity is dropped
        when its own path was cleaned OR when every file it stood for
        (``removable_file_paths`` — loose buckets, installer folders) is gone.
        A partially-cleaned bucket keeps the survivors so it doesn't vanish
        while files remain. Emits ui_refresh so connected screens update.

        *prepared* is prepare_removal() of the same paths. One made before the
        findings changed is not used.
        """
        normalized = _norm_key
        if (prepared is None or prepared.source is not self._findings
                or prepared.length != len(self._findings)
                or prepared.cleaned.names != _Cleaned(paths).names):
            prepared = self.prepare_removal(paths)
        norm = prepared.cleaned.names
        if not norm:
            return 0

        def cleaned(path):
            return path in prepared.cleaned

        moved_bytes = {normalized(p): size for p, size in (bytes_by_path or {}).items()}
        had_findings = bool(self._findings)
        removed_findings, findings_by_path = prepared.removed, prepared.by_path
        gone = removed_findings
        if not had_findings:
            # A large scan is reopened without its files. What the cleanup
            # recorded about each stands in for them.
            gone = [_Receipt(path, size) for path, size in moved_bytes.items() if path in norm]
        elif prepared.stores:
            # Files in .git have no finding. Their folder's measure holds them.
            unlisted = []
            for path, size in moved_bytes.items():
                store = prepared.stores.get(_store_of(path))
                if store is None or not store.undescended_files:
                    continue
                size = min(size, store.undescended_bytes)
                store.undescended_bytes -= size
                store.undescended_files -= 1
                self._total_size = max(0, self._total_size - size)
                self._cat_sizes[store.category] = max(
                    0, self._cat_sizes.get(store.category, 0) - size)
                unlisted.append(_Receipt(path, size))
            gone = removed_findings + unlisted
        # Each folder with a row -> what was removed below it.
        below: dict[str, list] = {normalized(e.path): [] for e in self._entities}
        for f in gone:
            path = normalized(f.path)
            above = path
            while above := above.rpartition("/")[0]:
                if above in below:
                    below[above].append((path, f))
        before = len(self._entities)
        kept: list = []
        for e in self._entities:
            ep = e.path.replace("\\", "/").lower().rstrip("/")
            if cleaned(ep):
                continue
            rfp = [p for p in getattr(e, "removable_file_paths", []) if p]
            changed = False
            if e.entity_type == "duplicate_group" and e.removable_duplicate_paths:
                remaining = [p for p in e.removable_duplicate_paths if not cleaned(p)]
                if not remaining:
                    continue
                if len(remaining) != len(e.removable_duplicate_paths):
                    removed_copies = len(e.removable_duplicate_paths) - len(remaining)
                    removed_copy_paths = {normalized(p) for p in e.removable_duplicate_paths
                                          if cleaned(p)}
                    locations = [row for row in e.duplicate_locations if not cleaned(row["path"])]
                    e.removable_duplicate_paths = remaining
                    e.duplicate_locations = locations
                    e.file_count = max(1, e.file_count - removed_copies)
                    if locations:
                        e.size_bytes = sum(row.get("size_bytes", 0) for row in locations)
                        e.dup_reclaimable = sum(row.get("size_bytes", 0) for row in locations
                                                if row["path"] in remaining)
                    else:
                        removed_bytes = sum(f.size_bytes for f in removed_findings
                                            if normalized(f.path) in removed_copy_paths)
                        e.size_bytes = max(0, e.size_bytes - removed_bytes)
                        e.dup_reclaimable = max(0, e.dup_reclaimable - removed_bytes)
                    base, separator, suffix = e.name.rpartition(" · ")
                    if separator and suffix.endswith(" copies"):
                        e.name = f"{base} · {e.file_count} copies"
                    changed = True
            elif rfp:
                remaining = [
                    p for p in rfp
                    if not cleaned(p)
                ]
                if not remaining:
                    continue  # every file this entity represented is gone
                if len(remaining) != len(rfp):
                    # Partial cleanup: keep the entity but drop cleaned files.
                    e.removable_file_paths = remaining
                    e.file_count = len(remaining)
                    changed = True
                    # ...and re-weigh it. The count was updated here but the
                    # size was not, so a bucket half of which had just been
                    # recycled still reported all of its original bytes — in
                    # its own row, in its category total and in the donut —
                    # until the next scan. Measured rather than scaled: the
                    # files that went are not necessarily the average ones.
                    removed_members = [normalized(p) for p in rfp if cleaned(p)]
                    receipts = all(p in moved_bytes for p in removed_members)
                    if all(normalized(p) in findings_by_path for p in remaining):
                        measured = sum(findings_by_path[normalized(p)].size_bytes for p in remaining)
                    elif receipts and not had_findings:
                        measured = None         # reopened: nothing to read the disk for
                    else:
                        measured = _measure_paths(remaining)
                    if measured is None and receipts:
                        measured = max(0, e.size_bytes - sum(moved_bytes[p] for p in removed_members))
                    if measured is not None:
                        e.size_bytes = measured
                        if hasattr(e, "reclaimable_bytes"):
                            e.reclaimable_bytes = min(
                                getattr(e, "reclaimable_bytes", measured), measured)
            else:
                # Folder-backed entities own their raw files except subtrees
                # already charged to separate nested entities.
                contained = {normalized(p) for p in e.contained_paths}
                own_removed, nested_removed = [], []
                for path, f in below.get(ep, ()):
                    above = path
                    while above not in contained and above != ep:
                        above = above.rpartition("/")[0]
                    (nested_removed if above in contained else own_removed).append(f)
                if own_removed:
                    e.size_bytes = max(0, e.size_bytes - sum(_on_disk_bytes(f) for f in own_removed))
                    e.file_count = max(0, e.file_count - sum(not f.is_dir for f in own_removed))
                    e.folder_count = max(0, e.folder_count - sum(f.is_dir for f in own_removed))
                    changed = True
                if nested_removed:
                    e.contained_bytes = max(0, e.contained_bytes - sum(_on_disk_bytes(f) for f in nested_removed))
                    e.contained_files = max(0, e.contained_files - sum(not f.is_dir for f in nested_removed))
                e.contained_paths = [p for p in e.contained_paths if not cleaned(p)]
            if changed:
                e.children_sample = [p for p in e.children_sample if not cleaned(p)]
                e.refresh_metrics()
            kept.append(e)
        self._entities = kept
        removed = before - len(self._entities)
        # Always purge matching raw findings so counts/caches stay consistent.
        self._findings = prepared.left
        self._known_paths = None
        for f in removed_findings:
            self._total_size = max(0, self._total_size - _on_disk_bytes(f))
            for counts, key, amount in ((self._cat_counts, f.category, 1),
                                        (self._cat_sizes, f.category, _on_disk_bytes(f)),
                                        (self._risk_counts, f.risk, 1)):
                counts[key] = max(0, counts.get(key, 0) - amount)
                if not counts[key]:
                    counts.pop(key, None)
        if not had_findings and moved_bytes:
            # Large restored Adaptive snapshots retain entity aggregates, not
            # raw rows. Use confirmed moved bytes without inventing raw files.
            self._total_size = max(0, self._total_size - sum(
                size for path, size in moved_bytes.items() if path in norm))
            self._cat_counts, self._cat_sizes, self._risk_counts = {}, {}, {}
            for entity in kept:
                cat = entity.category
                self._cat_counts[cat] = self._cat_counts.get(cat, 0) + 1
                self._cat_sizes[cat] = self._cat_sizes.get(cat, 0) + entity.size_bytes
                self._risk_counts[entity.risk] = self._risk_counts.get(entity.risk, 0) + 1
        if removed or norm:
            self._entity_dict_dirty = True
            self._dict_cache_dirty = True
            self._invalidate_path_index()
            self.ui_refresh.emit()
        return removed

    def program_removed(self, path: str, left, at: float, *,
                        prepared: Removal | None = None) -> dict | None:
        """Take the program in the folder *path* out: it was uninstalled.

        *left* is program_check.Left. What it says is still there comes back as
        a finding of its own ("rest"), with the same path. Returns what the
        program was, its whole size included, or None when it is not in these results.
        """
        from app.models.finding_case import PROGRAM_TYPES
        key = _norm_key(path)
        was = next((e for e in self._entities if e.entity_type in PROGRAM_TYPES
                    and not e.uninstalled_at and _norm_key(e.path) == key), None)
        if was is None:
            return None
        whole = was.size_bytes + was.contained_bytes
        around = [e for e in self._entities if key in map(_norm_key, e.contained_paths)]
        self.remove_entities_by_path({was.path}, {was.path: whole}, prepared=prepared)
        rest = None
        if left.there and left.files:
            rest = replace(
                was, risk="Review", size_bytes=left.size, file_count=left.files,
                folder_count=left.folders, contained_bytes=0, contained_files=0,
                contained_paths=[], children_sample=[], uninstall_string="",
                uninstall_scope="", uninstalled_at=at, ai_status="none", ai_explanation="",
                ai_advice="", ai_detailed={}, risk_reason=Reason(
                    "Left behind by a program that was uninstalled"))
            rest.refresh_metrics()
            self._entities = self._entities + [rest]
            # Its bytes are counted again, in every sum they were taken out of.
            for folder in around:
                folder.contained_paths = [*folder.contained_paths, was.path]
                folder.contained_bytes += left.size
                folder.contained_files += left.files
                folder.refresh_metrics()
            self._total_size += left.size
            for counts, name, amount in ((self._cat_counts, rest.category, 1),
                                         (self._cat_sizes, rest.category, left.size),
                                         (self._risk_counts, rest.risk, 1)):
                counts[name] = counts.get(name, 0) + amount
            self._presence.pop(item_key(rest), None)
            self._entity_dict_dirty = self._dict_cache_dirty = True
            self._invalidate_path_index()
            self.ui_refresh.emit()
        return {"path": was.path, "name": was.name, "size": whole,
                "category": was.category, "risk": was.risk, "rest": rest}

    @property
    def ai_explainer(self):
        return self._ai_explainer

    # ── AI integration ───────────────────────────────────────

    def set_settings_store(self, store):
        self._settings_store = store

    def set_ai_explainer(self, explainer):
        """Attach an AIExplainer instance and wire its signals."""
        self._ai_explainer = explainer
        explainer.finding_updated.connect(self._on_ai_finding_updated)
        explainer.log_line.connect(self.log_line.emit)
        if hasattr(explainer, "run_finished"):
            explainer.run_finished.connect(self._on_bulk_ai_finished)
            explainer.run_started.connect(self._on_bulk_ai_started)

    def _start_bulk_ai_run(self, run_mode):
        ai = self._ai_explainer
        self._bulk_ai_run = None
        self._pending_bulk_ai = (self._analysis_generation, self._session_id)
        ai._session_id = self._session_id
        ai.start(run_mode=run_mode)
        run = getattr(ai, "_run", None)
        if run is not None and ai.is_running:
            self._on_bulk_ai_started(run)
        if self._bulk_ai_run is None and not ai.is_running:
            self._pending_bulk_ai = None
        if (self._bulk_ai_run is None and self._current_phase == "ai_classification"
                and not ai.is_running):
            self._set_phase("complete", "storage analysis complete · AI not started")

    def _on_bulk_ai_started(self, run):
        context = (self._analysis_generation, self._session_id)
        if (self._pending_bulk_ai != context or self._current_phase != "ai_classification"
                or run is not self._ai_explainer._run or run.session_id != self._session_id
                or run.cancel.is_set()):
            return
        self._bulk_ai_run = (run, *context)
        self._pending_bulk_ai = None

    def _on_bulk_ai_finished(self, run):
        tracked = self._bulk_ai_run
        if (not tracked or tracked[0] is not run
                or tracked[1:] != (self._analysis_generation, self._session_id)
                or run.session_id != self._session_id):
            return
        self._bulk_ai_run = None
        if (self._current_phase != "ai_classification" or self._is_running
                or self._entity_detection_running):
            return
        if run.cancel.is_set():
            message = "storage analysis complete · AI cancelled"
        elif not run.completed:
            message = "storage analysis complete · AI queue did not complete"
        elif run.failed:
            message = f"storage analysis complete · AI finished with {run.failed} failed requests"
        else:
            message = "storage analysis complete · AI complete"
        self._set_phase("complete", message)
        self._keep_later()

    def _on_ai_finding_updated(self, finding):
        """Forward AIExplainer updates to the UI signal.

        Ignores stale results from a previous session by checking session_id
        on the AI explainer (if it carries one).
        """
        if self._ai_explainer and hasattr(self._ai_explainer, '_session_id'):
            if self._ai_explainer._session_id and self._ai_explainer._session_id != self._session_id:
                return  # stale result from old session
        self._dict_cache_dirty = True
        self._entity_dict_dirty = True
        if self._later.take_answers(finding):
            self._keep_later()
        self.ai_finding_updated.emit(finding)
        self.ui_refresh.emit()

    def start_ai_queue(self, run_mode: str = "new"):
        """Enqueue current findings/entities and start the AI explanation queue.
        
        Args:
            run_mode: "new" | "resume" | "restore" - controls AI cache behavior
        """
        if not self._ai_explainer or not self._settings_store:
            self.log_line.emit("[ai] unavailable · no AI explainer configured")
            return
        if not self._settings_store.get("ai_findings_enabled", True):
            self.log_line.emit("[ai] disabled · findings explanations off")
            return

        # Stamp session_id so stale results can be detected
        self._ai_explainer._session_id = self._session_id
        if self._scan_mode == "smart" and self._entities:
            count = len(self._entities)
            self.log_line.emit(f"[ai] enqueuing {count} entities for explanation")
            self._ai_explainer.enqueue_entities(list(self._entities))
        else:
            count = len(self._findings)
            self.log_line.emit(f"[ai] enqueuing {count} findings for explanation")
            self._ai_explainer.enqueue(list(self._findings))
        self._start_bulk_ai_run(run_mode)

    def stop_ai_queue(self):
        """Cancel AI explanation queue."""
        if self._ai_explainer:
            self._ai_explainer.stop()
        if self._after_duplicates is not None:
            self._after_duplicates = None
            self._set_phase("complete", "storage analysis complete · AI not started")
        if self._pending_bulk_ai == (self._analysis_generation, self._session_id):
            self._pending_bulk_ai = None
            if self._current_phase == "ai_classification":
                self._set_phase("complete", "storage analysis complete · AI cancelled before starting")

    def _grouping_done(self, message: str, explain: list | None):
        """Go on after grouping: duplicates first, then *explain*, then complete."""
        if self.duplicates_first and self._findings:
            self._after_duplicates = (self._analysis_generation, self._session_id,
                                      message, explain)
            self._set_phase("duplicates", f"{len(self._entities)} entities")
        elif explain:
            self._set_phase("ai_classification",
                            f"{len(self._entities)} entities · AI starting...")
            self._ai_explainer.enqueue_entities(explain)
            self._start_bulk_ai_run(self._run_mode)
        else:
            self._set_phase("complete", message)

    def finish_duplicates(self):
        """The comparison ended, however it did. Start what was waiting for it."""
        waiting, self._after_duplicates = self._after_duplicates, None
        self.duplicates_first = False
        if not waiting or waiting[:2] != (self._analysis_generation, self._session_id):
            return
        message, explain = waiting[2:]
        # The user could clean up, or turn explanations off, in the meantime.
        if explain and self._settings_store.get("ai_findings_enabled", True):
            here = {id(entity) for entity in self._entities}
            explain = [entity for entity in explain if id(entity) in here]
        else:
            explain = None
        self._grouping_done(message, explain)

    # ── Lifecycle ────────────────────────────────────────────

    def set_scan_mode(self, mode: str):
        """Set scan mode: 'smart' or 'all'."""
        self._scan_mode = mode

    def set_scan_roots(self, roots: list):
        """Record the root(s) for this scan (one folder/drive, or many drives)."""
        self._scan_roots = [r for r in (roots or []) if r]

    @property
    def scan_roots(self) -> list:
        return list(self._scan_roots)

    def _findings_under(self, root: str) -> list:
        """Findings whose path lives under *root* (drive-partition for detection)."""
        rn = root.replace("\\", "/").lower().rstrip("/")
        return [f for f in self._findings
                if f.path.replace("\\", "/").lower().startswith(rn)]

    def clear(self):
        """Clear all findings and caches."""
        self._save_later(now=True)
        self._analysis_generation += 1
        self._bulk_ai_run = self._pending_bulk_ai = self._after_duplicates = None
        self.stop_ai_queue()
        self._scan_error = ""
        self._findings.clear()
        gc_pause.results_cleared()
        self._dict_cache.clear()
        self._dict_cache_dirty = True
        self._entities.clear()
        self._entity_dict_cache.clear()
        self._entity_dict_dirty = True
        self._skipped_entries.clear()
        self._cat_counts.clear()
        self._cat_sizes.clear()
        self._risk_counts.clear()
        self._total_size = 0
        self._omitted_finding_count = 0
        self._scan_frontier = []
        self._resume_frontier = []
        self._scan_roots = []
        self._last_full_checkpoint = 0.0
        self._path_index = self._key_index = None
        self._raw_path_index = self._raw_key_index = None
        self._halted = False
        self._stopped = False
        self._pending_ui = False
        self._known_paths = None
        self._resume_baseline_count = 0
        self._restored_unchecked = False
        self._presence = {}
        self._session_id = str(uuid.uuid4())[:8]
        self._later = LaterResults(self._session_id)
        self._start_time = time.time()
        from app.services.entity_detector import CLASSIFIER_VERSION
        self._classifier_version = CLASSIFIER_VERSION

    @property
    def skipped_entries(self) -> list[dict]:
        """Return the list of structured skipped/protected entries."""
        return list(self._skipped_entries)

    @property
    def skipped_count(self) -> int:
        return len(self._skipped_entries)

    def add_skipped_entries(self, entries: list[dict]):
        """Receive a batch of skipped entries from ScanWorker and emit update signal."""
        self._skipped_entries.extend(entries)
        self.skipped_entries_updated.emit()

    def set_running(self, running: bool, target: str = ""):
        self._is_running = running
        if running:
            gc_pause.scan_started()
            self._target = target
            self._restored_unchecked = False
            self._halted = False
            self._stopped = False
            self._entity_detection_cancelled = False
            self._entity_detection_running = False
            self._current_phase = "filesystem"
            self._throttle.start()
            self._autosave.start()
            self._memory.started(self._current_phase)
            with self._save_lock:
                self._save_failures_announced.clear()   # a continued scan may warn again
            self.scan_started.emit(target)
        else:
            self._throttle.stop()
            self._autosave.stop()
            self._flush_ui()  # final flush
            self._forget_known_paths()
            if self._stopped or self._halted:
                self.scan_halted.emit()
                # For large scans, serialize findings off the main thread to avoid
                # blocking the UI for 30+ seconds while writing a multi-GB JSON file.
                if len(self._findings) > _LARGE_SCAN_THRESHOLD:
                    self._save_session_background("stopped", lightweight=False)
                else:
                    self._save_session("stopped")
            else:
                self.scan_finished.emit()

                # In smart mode, run entity detection before AI queue.
                # Skip re-detection if entities were restored from session and
                # the continuation scan added no new findings.
                if self._scan_mode == "smart":
                    if self._can_reuse_restored_entities():
                        self._reuse_restored_entities()
                    else:
                        self._resume_baseline_count = 0
                        self._run_entity_detection()
                else:
                    # All-files mode: skip to complete
                    self._set_phase("complete", "analysis complete")

    def _forget_known_paths(self):
        """Let go of the list of paths, without holding the window up.

        Freeing millions of texts at once takes 0.3 s in which no other thread
        runs, so a large list is emptied piece by piece on its own thread.
        """
        paths, self._known_paths = self._known_paths, None
        if paths and len(paths) > _LARGE_SCAN_THRESHOLD:
            def _empty():
                while paths:
                    paths.pop()
            threading.Thread(target=_empty, daemon=True).start()

    def halt(self):
        """Mark scan as halted — partial results preserved."""
        self._halted = True

    def fail_analysis(self, message: str):
        """Failure is incomplete work, never a successful empty result."""
        self._scan_error = message
        self.stop_all()
        self._entity_detection_running = False
        self._throttle.stop()
        self._autosave.stop()
        self._set_phase("stopped", f"Scan failed: {message} · partial results only")
        self.analysis_failed.emit(message)
        self.save_session_final("stopped", background_large=True)

    def stop_all(self):
        """Full stop: cancel scan worker, entity detection, AI queue, mark stopped."""
        # _is_running covers the filesystem walk only, and the walk has already
        # finished by the time grouping starts. Testing it alone meant a stop
        # during entity detection never set the stopped phase at all: Findings
        # read "entity_detection" forever and sat on "PREPARING STORAGE
        # OVERVIEW" for a scan that had ended minutes earlier, with no way
        # out and nothing on screen.
        #
        # AI classification is deliberately not in this test. Interrupting it
        # leaves the map itself complete — every file was visited and grouped,
        # only some explanations are missing — so sending a full storage map
        # back to the stopped screen would be a lie in the other direction.
        was_running = self._is_running
        was_detecting = self._entity_detection_running
        self._stopped = True
        self._halted = True
        
        # Cancel entity detection if running
        if self._entity_detection_running:
            self._entity_detection_cancelled = True
            self._entity_detection_running = False
            self.log_line.emit("[smart] entity detection cancelled")
        
        self.stop_ai_queue()
        self.log_line.emit("[ai] queue cancelled")
        
        if was_running or was_detecting:
            self._set_phase("stopped", "analysis stopped by user")
        self._memory.ended("stopped", len(self._findings))     # while files were compared or explained
        self.log_line.emit("[scan] stopped · partial results preserved")

    # ── Data ingestion ───────────────────────────────────────

    def add_findings(self, findings: list):
        """Add a batch of Finding objects. Incrementally updates caches."""
        known = self.known_paths
        for f in findings:
            norm = f.path.replace("\\", "/").lower()
            if norm in known:
                continue
            known.add(norm)
            self._findings.append(f)
            self._total_size += _on_disk_bytes(f)

            # Category
            cat = f.category
            self._cat_counts[cat] = self._cat_counts.get(cat, 0) + 1
            self._cat_sizes[cat] = self._cat_sizes.get(cat, 0) + _on_disk_bytes(f)

            # Risk
            risk = f.risk
            self._risk_counts[risk] = self._risk_counts.get(risk, 0) + 1

        self._dict_cache_dirty = True
        self._pending_ui = True
        self._invalidate_path_index()

    def find_by_path(self, path: str):
        """Return the live SmartEntity or Finding for *path*, or None.

        Used by on-demand "Ask AI" so the explainer mutates the same object the
        UI reads from. Entities take precedence over the raw finding at the
        same path, and are looked in first: they are thousands, the findings
        millions, and indexing those holds the window up for seconds.
        """
        if not path:
            return None
        path = path.replace("\\", "/").lower()
        if self._path_index is None:
            self._path_index = {e.path.replace("\\", "/").lower(): e for e in self._entities}
        found = self._path_index.get(path)
        if found is not None or not self._findings:
            return found
        if self._raw_path_index is None:
            self._raw_path_index = {f.path.replace("\\", "/").lower(): f
                                    for f in self._findings}
        return self._raw_path_index.get(path)

    def find_by_key(self, key: str):
        """The live item with this item key, or None.

        None as well when two items share the key: an answer written to the
        wrong one would be shown as a fact about it.
        """
        from app.models.item_key import AMBIGUOUS, index_by_key
        if not key:
            return None
        if self._key_index is None:
            self._key_index = index_by_key(self._entities)
        found = self._key_index.get(key)
        if found is None and key.endswith("|"):
            # A raw finding has no type, so only such a key can be one. There
            # can be millions: never index them for the key of an entity.
            if self._raw_key_index is None:
                self._raw_key_index = index_by_key(self._findings)
            found = self._raw_key_index.get(key)
        return None if found is AMBIGUOUS else found

    # ── still on disk? ────────────────────────────────────────

    def as_shown(self, item) -> dict:
        """*item* as a display dict, corrected by what is on disk now."""
        shown = item.to_dict()
        if not self._presence:
            return shown
        from app.services.still_there import overlay
        return overlay(shown, self._presence.get(item_key(item)))

    def look_for_missing(self, keys=None):
        """Check, off the UI thread, which items are still where they were.

        All of them when no *keys* are given: right after a saved scan is
        opened. A category asks again for its own rows each time it is opened.
        The live items are what is asked about, never the dicts on screen,
        which already leave out the files found missing last time.
        """
        from app.services.still_there import answer, question
        items = (self._entities or self._findings if keys is None
                 else filter(None, map(self.find_by_key, keys)))
        asked = [question(item) for item in items]
        generation = self._analysis_generation

        def _look():
            drives: dict = {}
            found = {}
            for one in asked:
                if generation != self._analysis_generation:
                    return
                if one[0]:
                    found[one[0]] = answer(one, drives)
            try:
                self._presence_found.emit(generation, found)
            except RuntimeError:
                pass         # the window closed while this was looking

        if asked:
            threading.Thread(target=_look, daemon=True, name="still-there").start()

    def _on_presence_found(self, generation: int, found: dict):
        from app.services.still_there import Presence
        if generation != self._analysis_generation:
            return
        changed = {key for key, presence in found.items()
                   if self._presence.get(key, Presence()) != presence}
        if not changed:
            return
        for key in changed:
            if found[key] == Presence():
                self._presence.pop(key, None)
            else:
                self._presence[key] = found[key]
        self._dict_cache_dirty = self._entity_dict_dirty = True
        self.presence_changed.emit(changed)

    # ── unchanged on disk? ────────────────────────────────────

    def look_for_changes(self):
        """Drop, off the UI thread, what the files on disk no longer bear out.

        After a saved scan is opened: a copy whose size or date is different is
        not known to be a copy, and an answer about files that have changed
        since is about something else. Cleanup checks again on its own.
        """
        groups = [e for e in self._entities if e.entity_type == "duplicate_group"]
        asked = []
        for (key, kind), row in self._later.answers.items():
            item = self.find_by_key(key)
            if item is not None and row.get("stamp"):
                asked.append((key, kind, row["stamp"], about(item)))
        generation = self._analysis_generation

        def _look():
            from app.services.duplicate_detector import without_copies
            from app.services.unchanged import changed_copies

            def over():
                return generation != self._analysis_generation
            found = []
            for group in groups:
                if over():
                    return
                if changed := changed_copies(group.duplicate_locations):
                    found.append((group, without_copies(group, changed)))
            stale = stale_answers(asked, over)
            if over() or not (found or stale):
                return
            try:
                self._changes_found.emit(generation, found, stale)
            except RuntimeError:
                pass         # the window closed while this was looking

        if groups or asked:
            threading.Thread(target=_look, daemon=True, name="unchanged").start()

    def _on_changes_found(self, generation: int, groups: list, stale: list):
        if generation != self._analysis_generation:
            return
        for key, kind in stale:
            item = self.find_by_key(key)
            if item is not None:
                forget_answer(item, kind)
                self.ai_finding_updated.emit(item)
            self._later.drop_answer(key, kind)
            if self._ai_explainer is not None:
                self._ai_explainer.outdated.add(
                    key + "|detailed" if kind == DETAILED else key)
        instead = {id(group): left for group, left in groups}
        if instead:
            self._entities = [entity for entity in (
                instead.get(id(entity), entity) for entity in self._entities)
                if entity is not None]
            for group, _left in groups:
                self._presence.pop(item_key(group), None)
            self._later.has_groups = True
        self.log_line.emit(f"[restore] files changed since: {len(groups)} duplicate "
                           f"group(s) and {len(stale)} AI answer(s) updated")
        self._keep_later()
        self._dict_cache_dirty = self._entity_dict_dirty = True
        self._invalidate_path_index()
        self.ui_refresh.emit()
        if instead:
            self.look_for_missing([item_key(left) for _g, left in groups if left])

    def _invalidate_path_index(self):
        self._path_index = self._key_index = None
        self._raw_path_index = self._raw_key_index = None

    def on_frontier_update(self, frontier: list):
        """Store the scanner's latest resume frontier (pending directories).

        Wired to ScanWorker.frontier_update. Kept in sync so periodic and final
        checkpoints can persist it — enabling a later resume to continue from
        here instead of re-walking the whole tree.
        """
        self._scan_frontier = list(frontier)

    # ── Throttled UI refresh ─────────────────────────────────

    def _flush_ui(self):
        if self._pending_ui:
            self._pending_ui = False
            self.ui_refresh.emit()

    # ── Accessors ────────────────────────────────────────────

    def findings_as_dicts(self) -> list[dict]:
        """Return findings as dicts, sorted by size descending. Cached.

        During active scan in Smart mode, returns empty list to avoid
        expensive serialization — the Findings screen should wait for
        entity detection to complete.
        """
        # During active scan in smart mode, don't serialize raw findings
        if self._is_running and self._scan_mode == "smart":
            return []

        if self._dict_cache_dirty:
            t0 = time.time()
            self._dict_cache = [self.as_shown(f) for f in self._findings]
            self._dict_cache.sort(key=lambda d: d["size_bytes"], reverse=True)
            self._dict_cache_dirty = False
            elapsed_ms = (time.time() - t0) * 1000
            if elapsed_ms > 200:
                self.log_line.emit(
                    f"[perf] findings_as_dicts: {len(self._findings):,} items in {elapsed_ms:.0f}ms"
                )
        return self._dict_cache

    def entities_as_dicts(self) -> list[dict]:
        """Return entities as dicts, sorted by size descending. Cached."""
        if self._entity_dict_dirty:
            t0 = time.time()
            self._entity_dict_cache = [self.as_shown(e) for e in self._entities]
            self._entity_dict_cache.sort(key=shown_bytes, reverse=True)
            self._entity_dict_dirty = False
            elapsed_ms = (time.time() - t0) * 1000
            if elapsed_ms > 50:
                self.log_line.emit(
                    f"[perf] entities_as_dicts: {len(self._entities)} entities in {elapsed_ms:.0f}ms"
                )
        return self._entity_dict_cache

    def display_items(self) -> list[dict]:
        """Return the appropriate items for the current scan mode."""
        if self._scan_mode == "smart" and self._entities:
            return self.entities_as_dicts()
        return self.findings_as_dicts()

    def findings_for_category(self, category: str, limit: int = 5_000) -> tuple:
        """Return (capped_dicts, total_count) for a category without full serialization.

        Iterates _findings directly so only matched items are converted to dicts.
        Safe to call on 2M+ finding sets where findings_as_dicts() would OOM.
        """
        if self._scan_mode == "smart" and self._entities:
            items = self.entities_as_dicts()
            cat_norm = category.strip().title()
            matched = [e for e in items if (e.get("category") or "Unknown").strip().title() == cat_norm]
            return matched[:limit], len(matched)

        cat_norm = category.strip().title()
        matched_dicts: list = []
        total = 0
        for f in self._findings:
            f_cat = (f.category or "Unknown").strip().title()
            if f_cat == cat_norm:
                total += 1
                if len(matched_dicts) < limit:
                    matched_dicts.append(self.as_shown(f))
        return matched_dicts, total

    def display_count(self) -> int:
        """Return the count of display items for the current mode."""
        if self._scan_mode == "smart" and self._entities:
            return len(self._entities)
        return len(self._findings)

    def category_summary(self) -> dict:
        """Return {category: {"count": int, "size_bytes": int}}."""
        if self._scan_mode == "smart" and self._entities:
            result = {}
            for e in self._entities:
                cat = e.category
                if cat not in result:
                    result[cat] = {"count": 0, "size_bytes": 0}
                result[cat]["count"] += 1
                result[cat]["size_bytes"] += (
                    self.as_shown(e)["size_bytes"] if self._presence else e.size_bytes)
            return result
        result = {}
        for cat in self._cat_counts:
            result[cat] = {
                "count": self._cat_counts[cat],
                "size_bytes": self._cat_sizes.get(cat, 0),
            }
        return result

    def risk_summary(self) -> dict:
        """Return {risk: count}."""
        if self._scan_mode == "smart" and self._entities:
            counts = {}
            for e in self._entities:
                counts[e.risk] = counts.get(e.risk, 0) + 1
            return counts
        return dict(self._risk_counts)

    # ── Smart entity detection ────────────────────────────────

    def _set_phase(self, phase: str, message: str = ""):
        """Set current scan phase and emit signal."""
        self._current_phase = phase
        if phase in ("complete", "stopped", "error"):
            gc_pause.scan_ended(len(self._findings) > _LARGE_SCAN_THRESHOLD)
            self._memory.ended(phase, len(self._findings))
        else:
            self._memory.stage(phase)
        self.scan_phase_changed.emit(phase, message)
        if message:
            self.log_line.emit(f"[scan] {phase}: {message}")

    def classifier_is_current(self) -> bool:
        """True when the results held here came from this build's classifier."""
        from app.services.entity_detector import CLASSIFIER_VERSION
        return self._classifier_version == CLASSIFIER_VERSION

    def restored_without_file_checks(self) -> bool:
        """True for restored results from which nothing can be cleaned up.

        Cleanup matches each file against the check the scan recorded for it.
        Results saved by an earlier version, and large scans saved as totals,
        hold no such checks, so only a new scan can make them cleanable.
        """
        return self._restored_unchecked and not self._is_running

    def holds_checked_session(self, session_id: str) -> bool:
        """True when *session_id* is the session held here, with file checks.

        Opening that session keeps these results instead of reading its saved
        file, so a note about the saved file would not apply.
        """
        return bool(session_id and session_id == self._session_id
                    and not self._restored_unchecked
                    and any(f.scan_stamp for f in self._findings))

    def results_age_seconds(self, now: float | None = None) -> float:
        """How long ago the scan behind these results started."""
        if not self._start_time:
            return 0.0
        return max(0.0, (now if now is not None else time.time()) - self._start_time)

    def _can_reuse_restored_entities(self) -> bool:
        """Whether a resumed scan may keep the verdicts it restored.

        Only when nothing new arrived *and* the verdicts came from this
        classifier. Otherwise a scan reopened from before a rule change would
        carry the old rule's verdicts forward untouched.
        """
        return (
            self.classifier_is_current()
            and bool(self._entities)
            and self._resume_baseline_count > 0
            and len(self._findings) == self._resume_baseline_count
        )

    def _reuse_restored_entities(self):
        """Skip entity detection when no new files arrived during a resume.

        The continuation scan deduped against known_paths, so if total_count
        equals the pre-restore baseline the filesystem is unchanged.  The
        entities loaded by restore_from_session are still valid — emit
        entities_ready so the Findings screen refreshes without re-detecting.
        """
        n = len(self._entities)
        self._resume_baseline_count = 0
        self._entity_detection_running = False
        self._entity_dict_dirty = True
        self.log_line.emit(
            f"[smart] resume: no new files found · reusing {n} restored entities"
        )
        self._grouping_done(f"{n} entities · resumed from session", None)
        self.entities_ready.emit()

    def _run_entity_detection(self):
        """Run entity detection in a background thread to avoid blocking the UI."""
        if self._entity_detection_cancelled:
            return
        
        self._entity_detection_running = True
        self._set_phase("entity_detection", "grouping storage into semantic entities…")
        self.log_line.emit("[smart] starting entity detection in background…")
        
        t = threading.Thread(target=self._entity_detection_worker,
                             args=(self._analysis_generation,), daemon=True)
        self._entity_threads.add(t)
        try:
            t.start()
        except Exception:
            self._entity_threads.discard(t)
            self._entity_detection_running = False
            raise

    def _entity_detection_worker(self, generation: int | None = None):
        """Background worker for entity detection — runs off UI thread."""
        from app.services.entity_detector import detect_entities
        if generation is None:
            generation = self._analysis_generation

        def progress_fn(phase: str, grouped_files: int, ungrouped_files: int, entities_created: int, coverage_pct: int = 0):
            """Emit progress updates via signal for UI consumption."""
            self.entity_progress.emit(phase, grouped_files, ungrouped_files, entities_created, coverage_pct)

        try:
            t0 = time.time()
            _extra_monoliths = []
            if self._settings_store:
                _extra_monoliths = self._settings_store.get(
                    "scan.monolith_patterns", []
                ) or []

            # The detector groups relative to a single root (depth is computed
            # as path-minus-root). A multi-drive scan therefore can't be fed one
            # root — D:/ paths wouldn't start with C:/ and would mis-group. Run
            # detection once per drive over that drive's findings, then merge;
            # drives are independent installs, so this is also the correct split.
            roots = [r for r in self._scan_roots if r] or [self._target]
            if len(roots) > 1:
                entities = []
                for root in roots:
                    if self._entity_detection_cancelled:
                        break
                    subset = self._findings_under(root)
                    if not subset:
                        continue
                    self.log_line.emit(
                        f"[smart] grouping {len(subset):,} items under {root}"
                    )
                    entities.extend(detect_entities(
                        subset, root,
                        log_fn=lambda msg: self.log_line.emit(msg),
                        progress_fn=progress_fn,
                        extra_monolith_patterns=_extra_monoliths,
                    ))
            else:
                entities = detect_entities(
                    self._findings,
                    roots[0],
                    log_fn=lambda msg: self.log_line.emit(msg),
                    progress_fn=progress_fn,
                    extra_monolith_patterns=_extra_monoliths,
                )

            elapsed = time.time() - t0
            if elapsed > 0.05:
                self.log_line.emit(f"[perf] entity detection: {elapsed*1000:.1f}ms")
            
            if self._entity_detection_cancelled:
                self.log_line.emit("[smart] entity detection cancelled")
                return
            
            # CRITICAL: Deliver results to main thread via signal (NOT QTimer from worker!)
            # QueuedConnection ensures _on_entity_results_delivered runs on main thread
            _log.debug(f"[thread] entity worker finished · emitting results signal · {len(entities)} entities")
            self._entity_results_internal.emit(generation, entities)
            
        except Exception as e:
            self.log_line.emit(f"[smart] entity detection error: {e}")
            import traceback
            self.log_line.emit(f"[smart] traceback: {traceback.format_exc()}")
            # Emit error state to main thread
            self._entity_failed_internal.emit(generation, str(e))

    def _on_entity_failure(self, generation: int, message: str):
        if generation == self._analysis_generation:
            self.fail_analysis(message)

    def _on_entity_results_delivered(self, generation: int, entities: list):
        """Slot for _entity_results_internal signal — runs on main thread.
        
        This receives entity results from the worker thread via queued signal,
        then stores them and applies to ScanState on the main thread.
        """
        import threading
        # A stopped detector can finish after History has replaced its state,
        # or after a new scan has reset the shared cancellation flag. Only the
        # generation that launched it may commit results or report a failure.
        if generation != self._analysis_generation:
            return
        current_thread = threading.current_thread().name
        _log.debug(f"[thread] _on_entity_results_delivered on: {current_thread}")
        
        # Store the entities on the main thread (safe for UI access)
        self._pending_entities = entities
        
        _log.debug(f"[thread] entities delivered to main thread · {len(entities)} entities")
        
        # Now apply results (will emit entities_ready on main thread)
        self._apply_entity_results()

    def _apply_entity_results(self):
        """Apply entity detection results on the main thread.
        
        LIFECYCLE: entity detection complete → entities stored → entities_ready emitted
                  → Findings refreshes → AI queue starts (independent of UI)
        """
        import threading
        import traceback
        current_thread = threading.current_thread().name
        
        try:
            _log.debug("[smart] ========== _apply_entity_results START ==========")
            _log.debug(f"[thread] _apply_entity_results on: {current_thread}")
            _log.debug("[smart] [LIFECYCLE] Step 1: Entity detection results on main thread")
            
            # A cancel that arrives after the detector finished used to
            # discard the finished result. Reported from a real run: the feed
            # read "semantic grouping complete · 1684 entities created · 102%
            # coverage" and then "entity detection cancelled", and all 1,684
            # were dropped on the floor because the flag was set between the
            # worker's emit and this slot running on the main thread.
            #
            # The worker returns without emitting when it notices the cancel
            # itself, so anything that reaches here is a completed grouping of
            # the findings collected so far. That is precisely the partial map
            # worth keeping. What must not happen is the rest of the pipeline:
            # a stopped run does not go on to spend minutes in the model.
            cancelled = self._entity_detection_cancelled

            entities = getattr(self, "_pending_entities", None)
            if entities is None:
                if cancelled:
                    self.log_line.emit("[smart] entity detection was cancelled, aborting")
                else:
                    self.log_line.emit("[smart] ERROR: _pending_entities is None - CRITICAL BUG")
                self._entity_detection_running = False
                return

            if cancelled and not entities:
                self.log_line.emit("[smart] entity detection was cancelled, aborting")
                self._entity_detection_running = False
                return
            
            n_entities = len(entities)
            _log.debug(f"[smart] [LIFECYCLE] Step 2: Received {n_entities} entities from detector")
            
            if n_entities == 0:
                self.log_line.emit("[smart] ERROR: no entities received, showing empty state")
                self._entity_detection_running = False
                self._set_phase("complete", "no entities found")
                _log.debug("[smart] [LIFECYCLE] Step 8: Emitting entities_ready (empty)")
                self.entities_ready.emit()
                _log.debug("[smart] [LIFECYCLE] Step 9: entities_ready emitted (empty)")
                return
            
            # Resume: carry AI explanations from the previously restored entities
            # onto freshly re-detected ones (matched by stable cache_key) so we
            # don't re-run the LLM for entities that didn't change. This
            # complements the on-disk AI cache and also covers the case where a
            # run was interrupted before that cache was ever written.
            if self._run_mode == "resume" and self._entities:
                prior = {e.cache_key: e for e in self._entities}
                carried = 0
                for e in entities:
                    old = prior.get(e.cache_key)
                    if (old and getattr(old, "ai_explanation", "")
                            and e.ai_status in ("none", "pending", "")):
                        e.ai_status = old.ai_status or "ready"
                        e.ai_explanation = old.ai_explanation
                        e.ai_model = old.ai_model
                        e.ai_language = old.ai_language
                        e.ai_advice = old.ai_advice
                        e.ai_error = old.ai_error
                        carried += 1
                    if old and old.ai_detailed.get("text") and not e.ai_detailed:
                        e.ai_detailed = saved_detail(old.ai_detailed)
                if carried:
                    self.log_line.emit(
                        f"[smart] resume: reused AI explanations for {carried} "
                        f"unchanged entities"
                    )

            # Store entities
            _log.debug("[smart] [LIFECYCLE] Step 3: Storing semantic entities to ScanState...")
            self._entities = entities
            # These verdicts are this build's, whatever the session was
            # restored from - set here, where they replace the old ones, so a
            # detection cancelled half-way leaves the old version standing.
            from app.services.entity_detector import CLASSIFIER_VERSION
            self._classifier_version = CLASSIFIER_VERSION
            self._pending_entities = None
            self._entity_dict_dirty = True
            self._invalidate_path_index()
            self._entity_detection_running = False
            
            total_size = sum(e.size_bytes for e in entities)
            _log.debug(f"[smart] [LIFECYCLE] Step 4: Entities committed to ScanState · {n_entities} entities · {_human_size(total_size)}")
            
            # AI explains only entities that are visible in Findings (post-processed list)
            explainable = [e for e in entities if getattr(e, 'risk', '') not in ('Protected', 'Safe')]

            _log.debug("[ai] [LIFECYCLE] Step 5: Preparing AI queue...")
            _log.debug(f"[ai]    Total entities: {len(entities)}")
            _log.debug(f"[ai]    Explainable entities: {len(explainable)}")
            
            # AI starts only after grouping is complete
            ai_will_start = False
            skip_reason = None
            
            if cancelled:
                skip_reason = "analysis stopped"
            elif not self._ai_explainer:
                skip_reason = "AI explainer not configured"
            elif not self._settings_store:
                skip_reason = "settings not loaded"
            elif not self._settings_store.get("ai_findings_enabled", True):
                skip_reason = "findings explanations disabled"
            elif not explainable:
                skip_reason = "no explainable entities"
            elif self._ai_explainer.is_running:
                skip_reason = "queue already running"
            else:
                ai_will_start = True
            
            if ai_will_start:
                model = self._settings_store.get("ai_model", "unknown")
                # "ai_language" is a field on Finding/SmartEntity, never a
                # settings key — this line logged the default on every run.
                lang = self._settings_store.get("ai_explanation_language", "English")
                _log.debug("[ai] [LIFECYCLE] Step 6a: Starting AI classification")
                _log.debug(f"[ai]    Queue size: {len(explainable)} entities")
                _log.debug(f"[ai]    Model: {model}")
                _log.debug(f"[ai]    Language: {lang}")
                self._grouping_done(f"{n_entities} entities", explainable)
            else:
                _log.debug(f"[ai] [LIFECYCLE] Step 6a: AI skipped · {skip_reason}")
                # Stopped stays stopped. Marking it complete would present a
                # map built from a walk that never finished as a whole one.
                if cancelled:
                    self._set_phase("stopped", f"{n_entities} entities · {skip_reason}")
                else:
                    self._grouping_done(f"{n_entities} entities · {skip_reason}", None)
            
            # CRITICAL: Emit entities_ready to trigger Findings dashboard refresh
            _log.debug("[smart] [LIFECYCLE] Step 7: Emitting entities_ready signal...")
            # Note: receivers() is not available in PySide6 SignalInstance
            _log.debug(f"[thread] entities_ready emit on: {current_thread}")
            self.entities_ready.emit()
            _log.debug("[smart] [LIFECYCLE] Step 8: entities_ready signal emitted SUCCESSFULLY")
            _log.debug(f"[thread] ScanState now has {self.entity_count} entities")
            _log.debug("[smart] ========== _apply_entity_results COMPLETE ==========")
            
        except Exception as e:
            # CRITICAL: Never silently fail — always log and set error state
            error_msg = f"[smart] ERROR during entity commit: {e}"
            self.log_line.emit(error_msg)
            self.log_line.emit(f"[smart] traceback: {traceback.format_exc()}")
            
            # Set phase to error so UI knows something went wrong
            self._set_phase("error", f"entity commit failed: {e}")
            
            # Still emit entities_ready with whatever state we have so UI isn't stuck
            # This prevents the loading screen from hanging forever
            _log.debug("[smart] [LIFECYCLE] ERROR: Emitting entities_ready despite error to unblock UI")
            self.entities_ready.emit()

        finally:
            # Detection is over however this method exits, so the flag comes
            # down here rather than on each path.
            #
            # Two paths did not clear it. The early return when
            # _pending_entities is None, and this method's own except - which
            # exists to unblock the UI and cleared everything except the one
            # flag that keeps it blocked. is_analysis_active is read straight
            # off it, and the language switch is refused before it ever
            # consults _busy_reason():
            #
            #     busy = ("an analysis is running"
            #             if self._scan_state.is_analysis_active
            #             else self._busy_reason())
            #
            # so a leak here refuses every later language change, with a
            # reason that is not true, until the app is restarted.
            self._entity_detection_running = False

    # ── Session persistence ──────────────────────────────────

    def _aggregates_snapshot(self) -> dict:
        """Copy the category/risk/size aggregates for a snapshot.

        Must be called on the thread that owns the aggregates (the main thread,
        where add_findings mutates them). A background save that iterated the
        live dicts would raise "dictionary changed size during iteration" the
        moment the scanner recorded a new category mid-save — and the save
        thread swallows exceptions, so the autosave would silently do nothing.
        """
        return {
            "risk_counts": dict(self._risk_counts),
            "cat_totals": {c: {"count": n, "size_bytes": self._cat_sizes.get(c, 0)}
                           for c, n in list(self._cat_counts.items())},
            "total_size": self._total_size,
        }

    def _build_snapshot(self, status: str, lightweight: bool = False,
                        findings: list = None, entities: list = None,
                        frontier: list = None, aggregates: dict = None) -> dict:
        from app.state.session_store import build_snapshot

        # Callers on a background thread pass stable list snapshots so we never
        # touch the live lists (which the scanner is mutating) here.
        findings = self._findings if findings is None else findings
        entities = self._entities if entities is None else entities
        frontier = self._scan_frontier if frontier is None else frontier
        if aggregates is None:
            aggregates = self._aggregates_snapshot()
        results_at = time.time()

        # Entities are ALWAYS persisted: they are what the Findings screen
        # shows, and there are a few hundred of them even for a whole drive.
        entities_dicts = [e.to_dict() for e in entities]

        # Raw findings are not. A full C:/ scan holds ~1.6M of them, and writing
        # them produced 1.6 GB session files (17 GB across the retained
        # history). Reopening one then parsed that JSON and rebuilt 1.6M objects
        # on the UI thread, which froze the app for minutes.
        #
        # Nothing the user looks at needs them: Findings renders entities. They
        # only helped a resume skip already-seen paths, and the scan frontier
        # already prevents re-walking finished directories — so above the
        # threshold they are omitted and the snapshot says so.
        findings_omitted = len(findings) > _LARGE_SCAN_THRESHOLD
        findings_dicts = [] if findings_omitted else [f.to_dict(for_storage=True) for f in findings]
        # The measured .git subtree is not part of Finding.to_dict; without it
        # a restored scan's total lost those bytes again. Only the few findings
        # that have one carry the keys.
        for f, fd in zip(() if findings_omitted else findings, findings_dicts):
            if getattr(f, "undescended_bytes", 0):
                fd["undescended_bytes"] = f.undescended_bytes
                fd["undescended_files"] = f.undescended_files

        # Use entity-based aggregates when semantic entities are available —
        # raw _risk_counts and _cat_counts reflect individual files, not groups.
        if entities:
            e_risk: dict[str, int] = {}
            e_cat: dict[str, dict] = {}
            for e in entities:
                e_risk[e.risk] = e_risk.get(e.risk, 0) + 1
                cat = e.category
                if cat not in e_cat:
                    e_cat[cat] = {"count": 0, "size_bytes": 0}
                e_cat[cat]["count"] += 1
                e_cat[cat]["size_bytes"] += e.size_bytes
            risk_totals = e_risk
            cat_totals = e_cat
        else:
            risk_totals = aggregates["risk_counts"]
            cat_totals = aggregates["cat_totals"]

        snapshot = build_snapshot(
            session_id=self._session_id,
            target=self._target,
            scan_mode=self._scan_mode,
            status=status,
            start_time=self._start_time,
            scanned_count=len(findings),
            total_size=aggregates["total_size"],
            category_totals=cat_totals,
            risk_totals=risk_totals,
            findings_dicts=findings_dicts,
            entities_dicts=entities_dicts,
            scan_frontier=frontier,
            findings_omitted=findings_omitted,
            classifier_version=self._classifier_version or None,
            scan_roots=list(self._scan_roots),
        )
        snapshot["scan_error"] = self._scan_error
        snapshot["results_at"] = results_at     # what comes later is in later_<id>.json
        return snapshot

    def _reserve_save(self) -> tuple[threading.Event, threading.Event]:
        with self._save_lock:
            previous = self._save_tail
            done = threading.Event()
            self._save_tail = done
        return previous, done

    def _save_session(self, status: str) -> bool:
        """Save now, on this thread. False when the scan was not fully saved."""
        from app.state.session_store import (
            append_to_history, report_save_failure, save_session, take_last_save_failure)
        previous, done = self._reserve_save()
        previous.wait()
        ok, session_id = False, self._session_id
        try:
            data = self._build_snapshot(status)
            data["ai_counts"] = self.ai_counts()
            ok = save_session(data) is not False
            if status in ("completed", "stopped"):
                ok = append_to_history(data) is not False and ok
        except Exception as exc:
            # Best-effort: this runs on Stop and while the app closes, so it
            # must not raise. It must not vanish either.
            ok = False
            report_save_failure(f"saving the {status} scan", exc)
        finally:
            done.set()
        if not ok:
            self._announce_save_failure("progress" if status == "running" else "result",
                                        session_id, take_last_save_failure())
        return ok

    def _announce_save_failure(self, kind: str, session_id: str, detail: str):
        """Tell the window, once per run and kind. Safe from any thread."""
        self.last_save_failure = detail
        with self._save_lock:
            if (session_id, kind) in self._save_failures_announced:
                return
            self._save_failures_announced.add((session_id, kind))
        try:
            self.save_failed.emit(kind, detail)
        except RuntimeError:
            pass        # already deleted while the app closes

    def _autosave_session(self):
        """Periodic auto-save during active scan — always off the UI thread.

        Always a lightweight save. For a SMALL scan that still serializes full
        findings (cheap). For a LARGE scan it writes only the frontier + summary
        and skips the raw findings — re-encoding ~1M+ findings to JSON on a timer
        starves the UI thread through the GIL even when done in a worker, causing
        a multi-second freeze every couple of minutes.

        Large snapshots omit raw findings even on Stop/close/completion; their
        resume action explicitly rescans the roots. Completed Adaptive scans
        retain grouped entities. Small snapshots retain findings and frontier.
        """
        if not self._is_running:
            return
        self._save_session_background("running", lightweight=True)

    def _save_session_background(self, status: str, lightweight: bool = True,
                                 append_history: bool = False, interim: bool = False):
        """Save session in a background thread to avoid blocking UI.

        *interim*: another save of the same results follows, so a failure of
        this one does not mean that the scan is lost.

        Snapshots the findings/entities list references on the *caller's* thread
        (a GIL-atomic ``list()`` copy) so the worker serializes a stable view
        and never races with the scanner appending findings on the main thread.
        Saves commit in request order, including their history updates. A slow
        autosave therefore cannot finish after a newer final snapshot.
        """
        findings_snap = list(self._findings)
        entities_snap = list(self._entities)
        frontier_snap = list(self._scan_frontier)
        aggregates_snap = self._aggregates_snapshot()
        metadata_snap = dict(session_id=self._session_id, target=self._target,
                             scan_mode=self._scan_mode, start_time=self._start_time,
                             scan_roots=list(self._scan_roots),
                             classifier_version=self._classifier_version or None,
                             scan_error=self._scan_error, results_at=time.time(),
                             ai_counts=self.ai_counts())
        previous, done = self._reserve_save()

        def _bg_save():
            previous.wait()
            ok = False
            from app.state.session_store import (
                append_to_history, report_save_failure, save_session, take_last_save_failure)
            try:
                data = self._build_snapshot(status, lightweight=lightweight,
                                            findings=findings_snap,
                                            entities=entities_snap,
                                            frontier=frontier_snap,
                                            aggregates=aggregates_snap)
                data.update(metadata_snap)
                ok = save_session(data) is not False
                if append_history and status in ("completed", "stopped"):
                    ok = append_to_history(data) is not False and ok
            except Exception as exc:
                ok = False
                report_save_failure(f"saving the {status} scan in the background", exc)
            finally:
                done.set()
                with self._save_lock:
                    self._save_threads.discard(threading.current_thread())
            if not ok:
                self._announce_save_failure(
                    "progress" if interim or status == "running" else "result",
                    metadata_snap["session_id"], take_last_save_failure())

        t = None
        try:
            t = threading.Thread(target=_bg_save, daemon=True)
            with self._save_lock:
                self._save_threads.add(t)
            t.start()
        except Exception:
            # Keep the chain ordered even if the thread could not be started.
            # Otherwise a later save could overtake its still-writing predecessor.
            previous.wait()
            done.set()
            with self._save_lock:
                self._save_threads.discard(t)
            raise

    def wait_for_saves(self, timeout: float = 5.0) -> bool:
        """Block until in-flight background saves finish. Returns True if all did.

        Called from shutdown: these are daemon threads, so without this the
        interpreter would kill a running save on exit and drop the session the
        user just stopped. Bounded so a stuck write can't hang the close.
        """
        deadline = time.monotonic() + timeout
        self._save_later(now=True)
        with self._save_lock:
            pending = list(self._save_threads)
        for t in pending:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            t.join(remaining)
        return not any(t.is_alive() for t in pending)

    def ai_counts(self) -> tuple[int, int, int]:
        """(explained, asked about, in progress) for this scan, manual asks too."""
        items = self._entities or (
            self._findings if len(self._findings) <= _LARGE_SCAN_THRESHOLD else ())
        return self._later.ai_counts(list(items))

    def _keep_later(self):
        """Something was added to results that may be saved already: save it soon."""
        self._later.dirty = True
        self._later_timer.start()

    def _save_later(self, now: bool = False):
        """Write what came after the scan was saved, off the UI thread.

        While the AI goes through a whole scan only the stamps are taken: the
        file is written once at the end, or *now*, when the results go away.
        """
        self._later_timer.stop()
        if not self._later.dirty or not self._later.session_id:
            return
        write = now or self._current_phase != "ai_classification"
        self._later.dirty = not write
        explained, asked, waiting = self.ai_counts()
        # What is still being asked is lost if Podbye closes now, so a file does
        # not call it "in progress".
        work = self._later.save(list(self._entities), write,
                                (explained, max(explained, asked - waiting), 0))

        def _run():
            try:
                work()
            finally:
                with self._save_lock:
                    self._save_threads.discard(threading.current_thread())
        thread = threading.Thread(target=_run, daemon=True, name="later-results")
        with self._save_lock:
            self._save_threads.add(thread)
        thread.start()

    def save_results_so_far(self):
        """Put a grouped scan on disk before a stage that can take long.

        Without the History entry, which counts one run each time it is made.
        """
        self._save_session_background("completed", lightweight=False, interim=True)

    def save_session_final(self, status: str = "completed",
                           background_large: bool = False) -> bool | None:
        """Save session on scan complete or app close. Called externally.

        False when it was not fully saved, None when it is still being saved.

        On scan completion (background_large=True) a big scan is written off the
        UI thread so the app doesn't freeze while serialising a large snapshot
        twice. App-close keeps the default synchronous save so it finishes
        before the process exits.
        """
        if background_large and len(self._findings) > _LARGE_SCAN_THRESHOLD:
            self._save_session_background(status, lightweight=False, append_history=True)
            return None
        return self._save_session(status)

    def restore_saved_results(self, data: dict):
        """Replace the displayed results after the caller has stopped the outgoing run."""
        phase = "complete" if data.get("status", "completed") == "completed" else "stopped"
        if data.get("session_id") == self.session_id and self.current_phase == phase:
            return
        self._run_mode = "restore"
        self.clear()
        self.restore_from_session(data)
        self._restored_unchecked = bool(
            self._findings or self._entities or self._omitted_finding_count
        ) and not any(f.scan_stamp for f in self._findings)
        self._set_phase(phase)
        self.session_restored.emit()
        self.look_for_missing()
        self.look_for_changes()

    def restore_from_session(self, data: dict):
        """Restore findings/entities from a saved session snapshot.

        Populates findings list, aggregation caches, and entities from the
        saved dicts.  After calling this, the UI can show restored findings
        immediately.
        """
        self._analysis_generation += 1
        self._bulk_ai_run = self._pending_bulk_ai = None
        self._save_later(now=True)
        self._session_id = data.get("session_id", str(uuid.uuid4())[:8])
        self._later = LaterResults(self._session_id, data.get("later"))
        self._target = data.get("target", "")
        self._scan_mode = data.get("scan_mode", "smart")
        self._start_time = data.get("start_time", time.time())
        self._classifier_version = int(data.get("classifier_version", 1) or 1)
        self._scan_error = data.get("scan_error", "") or ""
        # Directories the interrupted scan never reached — handed to the next
        # ScanWorker so it continues from here instead of re-walking everything.
        self._scan_roots = list(data.get("scan_roots", []) or [])
        self._resume_frontier = ([] if data.get("findings_omitted")
                                 else list(data.get("scan_frontier", []) or []))

        # Restore findings
        for fd in data.get("findings", []):
            try:
                f = _finding_from_dict(fd)
                self._findings.append(f)
                self._total_size += _on_disk_bytes(f)

                cat = f.category
                self._cat_counts[cat] = self._cat_counts.get(cat, 0) + 1
                self._cat_sizes[cat] = self._cat_sizes.get(cat, 0) + _on_disk_bytes(f)
                risk = f.risk
                self._risk_counts[risk] = self._risk_counts.get(risk, 0) + 1
            except (KeyError, TypeError):
                continue

        # Restore entities (for smart mode)
        for ed in data.get("entities", []):
            try:
                e = _entity_from_dict(ed)
                self._entities.append(e)
            except (KeyError, TypeError):
                continue

        # Results from a classifier whose later rules need only a row's path
        # and saved verdict are re-judged here, so they can be cleaned up
        # without a rescan. The session file is not rewritten; older results
        # keep their version and the cleanup gate still refuses them.
        from app.services.entity_detector import (
            CLASSIFIER_VERSION, fold_saved_editor_data, migrate_saved_verdicts,
            name_saved_env_parts, separate_saved_rows)
        separate_saved_rows(self._entities)
        fold_saved_editor_data(self._entities)
        name_saved_env_parts(self._entities)
        if self._classifier_version != CLASSIFIER_VERSION:
            changed = migrate_saved_verdicts(
                self._classifier_version, self._entities, self._findings)
            if changed is not None:
                self.log_line.emit(
                    f"[restore] results from classifier {self._classifier_version} "
                    f"re-judged by classifier {CLASSIFIER_VERSION}: {changed} row(s) changed")
                self._classifier_version = CLASSIFIER_VERSION
                if changed:
                    self._risk_counts = {}
                    for f in self._findings:
                        self._risk_counts[f.risk] = self._risk_counts.get(f.risk, 0) + 1

        # A large scan does not persist its raw findings (see _build_snapshot),
        # so the aggregates the loop above would have accumulated are empty.
        # Seed them from the snapshot's own totals instead — without this the
        # restored session reports "0 B" scanned and an empty category table.
        if not self._findings and data.get("scanned_count"):
            self._omitted_finding_count = int(data["scanned_count"])
            self._total_size = int(data.get("total_size", 0) or 0)
            for cat, info in (data.get("category_totals") or {}).items():
                if isinstance(info, dict):
                    self._cat_counts[cat] = int(info.get("count", 0) or 0)
                    self._cat_sizes[cat] = int(info.get("size_bytes", 0) or 0)
            for risk, count in (data.get("risk_totals") or {}).items():
                if isinstance(count, (int, float)):
                    self._risk_counts[risk] = int(count)

        # What was cleaned up since is not in the saved file. Before anything is
        # shown, and before a resumed scan counts what it starts from.
        for row in data.get("uninstalled") or ():
            self.program_removed(row["path"], row["left"], row["at"])
        if cleaned := data.get("cleaned"):
            self.remove_entities_by_path(set(cleaned), bytes_by_path=cleaned)

        # Record baseline so a continuation scan can detect "no new files"
        # and skip redundant entity re-detection (see set_running / _reuse_restored_entities).
        self._resume_baseline_count = len(self._findings)

        self._dict_cache_dirty = True
        self._entity_dict_dirty = True
        self._invalidate_path_index()
        self.ui_refresh.emit()

        # Emit entities_ready so Findings screen refreshes with restored data
        # This is needed when opening Findings from Home (Open Findings button)
        if self._entities or self._findings:
            self.entities_ready.emit()
