"""Cleanup confirmation modal — shown before any deletion takes place.

Flow:
  1. User reviews summary, risk breakdown, and path list.
  2. If Review/Protected-level items are in the selection, the user must type a
     confirmation phrase before the action button activates.
  3. On confirm → CleanupWorker runs in background; dialog shows progress.
  4. On finish → result summary shown; "Close" button dismisses dialog.
"""
from __future__ import annotations

import os
from copy import deepcopy
import re

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QFrame, QScrollArea, QWidget, QCheckBox, QProgressBar,
    QSpacerItem, QSizePolicy,
)

from app.widgets.controls import ElidedLabel, TacticalCheckBox
from app.models.finding import _format_size
from app.models.deletion_scope import deletion_scope_bytes, files_listed_apart
from app.models.duplicate_copies import inspection_only
from app.models.stored_text import shown_name
from app.models.risk import (
    is_protected, normalize_risk, risk_fg as _risk_fg, risk_sort_index,
)
from app.i18n import tr, tr_count
from app.themes.theme_manager import get_palette
from app.services.cleanup_engine import (
    SCOPE_REASONS, CleanupWorker, ScopeCaptureWorker, capture_cleanup_scope_inline,
    count_verification_failures)
from app.services.folder_look import Seen
from app.services.keep_list import is_kept
from app.services.recycle_bin import quiet_edit_note
from app.services.cleanup_result_classifier import assess_cleanup_counts, listed_apart_text


# How many target paths the plan lists before it says "and N more". The list
# scrolls inside a fixed box, so this is about the cost of building rows, not
# about how much the user is allowed to see.
_PREVIEW_ROWS = 200


def _elide_middle(text: str, limit: int) -> str:
    """Shorten *text* from the middle, keeping both ends readable.

    File names collide at the front (setup-1.exe, setup-2.exe) and carry their
    extension at the back, so trimming either end alone loses the part that
    tells two items apart.
    """
    if limit <= 1 or len(text) <= limit:
        return text
    keep = limit - 1
    head = (keep + 1) // 2
    return text[:head] + "…" + text[len(text) - (keep - head):]


def _is_drive_root_path(path: str) -> bool:
    """True for a bare drive root such as 'C:/', 'C:\\', or 'C:'."""
    stripped = path.replace("\\", "/").strip().rstrip("/")
    return bool(re.fullmatch(r"[A-Za-z]:", stripped))


def _is_review_tier(target: dict) -> bool:
    """True for items that need an explicit opt-in before deletion.

    Review-risk items and 'uncertain' content (Unknown / mixed / personal
    folders, flagged review_only) require the acknowledgment checkbox; plain
    Safe / Optional items do not.
    """
    if normalize_risk(target.get("risk")) == "Review":
        return True
    return target.get("actionability") == "review_only"


def _file_size(path: str) -> int:
    """Bytes on disk, or 0 when the file cannot be measured.

    0 is the honest answer for a path that has since gone: it contributes
    nothing to the "will be sent" total, which is what removing it will free.
    """
    try:
        return os.path.getsize(path)
    except OSError:
        return 0


def _unknown_folder_size(item: dict) -> bool:
    from app.models.deletion_scope import is_folder_backed

    # Raw scans store directory entries separately from their descendants.
    # Zero own bytes does not measure the directory's cleanup scope.
    return (item.get("is_dir", False) and is_folder_backed(item)
            and (not item.get("entity_type") or not item.get("size_bytes")))


def _preview_size(items: list, size_of) -> str:
    if any(_unknown_folder_size(item) for item in items):
        return tr("Size unknown")
    return _format_size(size_of(items))


def _duplicate_target_sizes(item: dict) -> dict[str, int]:
    sizes: dict[str, int] = {}
    for loc in item.get("duplicate_locations") or []:
        if not isinstance(loc, dict):
            continue
        path = loc.get("path")
        if path:
            sizes[path] = int(loc.get("size_bytes", 0) or 0)
    return sizes


def _cleanup_targets_for_item(item: dict, *, measure=True) -> list[dict]:
    """Return concrete filesystem targets for one selected finding.

    Duplicate groups are special: their display path is only the keeper /
    representative item, so cleanup must use explicit removable duplicate files.
    Older saved duplicate groups that do not carry those paths are manual-review
    only.
    """
    if is_protected(item.get("risk")) or inspection_only(item):
        return []
    # Kept by the user. Checked here as well as in the engine because this is
    # where the *plan* is built: a kept item must never be counted, sized or
    # listed as something about to be deleted.
    if is_kept(item.get("path", "")):
        return []
    # Note: review_only items (personal/mixed/unknown) ARE returned here — the
    # dialog gates them behind an explicit "delete review items" acknowledgment
    # rather than refusing them outright. Only Protected is never deletable.

    # Grouped / loose buckets carry the actual files they stand for. Expand to
    # per-file targets so cleanup never recycles the bucket's display path
    # (which can be the scan root or a drive root).
    # Same normalisation the Files tab applies before showing this list: a
    # whitespace-only entry is not a file, and a repeat would be attempted —
    # and reported — twice.
    # The drive-root screen below applies to a folder-backed entity. It has to
    # apply here too: this branch produced a target of "C:/" from a file list
    # containing one, and "never offer a drive root as a target" is not a rule
    # that can hold on one of two paths through the same function.
    from app.models.deletion_scope import file_paths_of
    file_paths = list(dict.fromkeys(
        p for p in file_paths_of(item) if not _is_drive_root_path(p)))
    if "cleanup_selected_paths" in item and not file_paths:
        return []
    if file_paths and item.get("entity_type") != "duplicate_group":
        targets = []
        for path in file_paths:
            target = dict(item)
            target["path"] = path
            target["name"] = os.path.basename(path) or item.get("name", "")
            target["is_dir"] = False
            target["removable_file_paths"] = []
            target.pop("cleanup_selected_paths", None)
            target.pop("_folder_members", None)
            # Each file weighs what it weighs. dict(item) copies the *bucket's*
            # size onto every one of its members, so a nine-file selection out
            # of a 240 MB folder was announced as "9 item(s) · 2.1 GB will be
            # sent to the Recycle Bin" — the entity's size, nine times over, on
            # the last screen before anything is deleted. The duplicate branch
            # below already looked its sizes up per path; this one did not.
            target["size_bytes"] = _file_size(path) if measure else 0
            target["reclaimable_bytes"] = target["size_bytes"]
            targets.append(target)
        return targets

    if item.get("entity_type") != "duplicate_group":
        path = item.get("path", "")
        # Safety net: never offer a drive root (C:/) or empty path as a target.
        if not path or _is_drive_root_path(path):
            return []

        # A folder that holds a separately listed finding does not own it. The
        # whole folder used to be handed to the shell, which took that finding
        # with it — bytes charged to another row, removed without being
        # counted anywhere the user could see.
        from app.models.deletion_scope import excluded_paths

        keep = excluded_paths(item)
        if not keep:
            return [item]

        # One display target, carrying the exclusions already counted out of its size.
        target = dict(item)
        target["cleanup_exclude_paths"] = list(keep)
        return [target]

    paths = [p for p in item.get("removable_duplicate_paths") or [] if p]
    if not paths:
        return []

    sizes = _duplicate_target_sizes(item)
    targets = []
    for path in paths:
        target = dict(item)
        target["path"] = path
        target["name"] = os.path.basename(path) or item.get("name", "")
        target["is_dir"] = False
        target["size_bytes"] = sizes.get(path, 0)
        target["cleanup_source_type"] = "duplicate_group"
        target["cleanup_source_path"] = item.get("path", "")
        targets.append(target)
    return targets


# ── Dialog ────────────────────────────────────────────────────────

class CleanupConfirmDialog(QDialog):
    """Modal confirmation + progress dialog for Recycle Bin cleanup.

    Args:
        items: list of finding dicts (must have 'path', 'name', 'risk', 'size_bytes').
        scan_state: optional ScanState reference for post-cleanup entity removal.
        session_id: optional session ID for cleanup-record persistence.
        log_fn: optional callable(str) for operator-feed logging.
        also: checked files the scan measured without listing them (.git).
        parent: parent widget.
    """

    def __init__(self, items: list, scan_state=None, session_id: str = "",
                 log_fn=None, auto_confirm: bool = False, parent=None,
                 session_context=None, capacity_note: str = "", also=()):
        super().__init__(parent)
        self._auto_confirm = auto_confirm
        self._capacity_note = capacity_note
        self.setWindowTitle(tr("Confirm Cleanup"))
        self.setModal(True)
        self.setMinimumWidth(560)
        self.setMaximumWidth(760)

        self._items = items = deepcopy(items)
        self._scan_state = scan_state
        self._observations = getattr(scan_state, "findings", None)
        if also and self._observations is not None:
            self._observations = Seen(self._observations, also)
        self._session_context = (session_context if session_context is not None
                                 else getattr(scan_state, "session_context", None))
        self._session_id = session_id or (self._session_context[0] if self._session_context else "")
        self._log_fn = log_fn or (lambda msg: None)
        self._worker: CleanupWorker | None = None
        self._result = None

        # Partition selected findings by canonical risk.
        self._kept = [f for f in items if is_kept(f.get("path", ""))]
        self._protected = [f for f in items if normalize_risk(f.get("risk")) == "Protected"]
        self._review    = [f for f in items if normalize_risk(f.get("risk")) == "Review"]
        self._optional  = [f for f in items if normalize_risk(f.get("risk")) == "Optional"]
        self._safe      = [f for f in items if normalize_risk(f.get("risk")) == "Safe"]

        # Expand selected findings into concrete file/folder targets, then split
        # them into "safe to remove now" vs "review/uncertain" (needs an opt-in).
        all_targets = []
        self._manual_review = []
        for f in items:
            targets = _cleanup_targets_for_item(f, measure=self._observations is None)
            if targets:
                all_targets.extend(targets)
            elif f.get("entity_type") == "duplicate_group" and not is_protected(f.get("risk")):
                self._manual_review.append(f)

        self._safe_targets = [t for t in all_targets if not _is_review_tier(t)]
        self._review_targets = [t for t in all_targets if _is_review_tier(t)]

        # Review items are armed by default — the user explicitly selected them,
        # so there is no opt-in tick. A confirmation dialog is still shown (this
        # dialog), unless the user has turned that off via "Don't ask again".
        self._review_ack = True

        # Cloud-synced items (subset of all targets — deletion propagates to cloud)
        self._cloud = [t for t in all_targets if t.get("cloud_sync_provider")]
        self._cloud_ack = False

        # What a ticked folder leaves because a row that is not ticked lists it.
        rows = getattr(scan_state, "entities_as_dicts", None)
        self._apart = files_listed_apart(items, rows() if rows else [])
        self._excludes = {f["path"]: list(f["cleanup_exclude_paths"])
                          for f in all_targets if f.get("cleanup_exclude_paths")}
        # Fingerprinted off the UI thread: a large folder can take a while,
        # and confirming is not possible until every target has been checked.
        self._approved_scope = None
        self._scope_worker = None
        self._confirm_pending = False
        self._nothing_fits = False
        # The way on when no bin would take anything, as indexes into *items*,
        # for the screen that opened this once it has closed.
        self.for_good: list[int] = []
        self.pick_files: int | None = None
        self._way_on: list[int] = []
        self._build_ui()
        self._start_scope_capture([f["path"] for f in all_targets])

    # ── Armed target set ──────────────────────────────────────────

    def _may_skip_confirmation(self) -> bool:
        """True when turning confirmation off is allowed to apply here.

        Only a selection made entirely of Safe and Optional items, outside any
        cloud-sync folder, with no duplicate group left for manual review.
        "Don't ask again" once meant every later cleanup started unasked -
        Review items, personal folders and OneDrive files included - and the
        cloud acknowledgment was never read on that route. Those always ask.
        """
        return (bool(self._safe_targets)
                and not (self._observations is not None and
                         any(t.get("is_dir", True) for t in self._safe_targets))
                and not self._review_targets
                and not self._cloud
                and not self._manual_review
                and not any(_unknown_folder_size(t) for t in self._safe_targets))

    def _is_session_current(self) -> bool:
        if self._scan_state is None:
            return True
        return (self._session_context is not None
                and not getattr(self._scan_state, "is_running", False)
                and self._session_id == self._session_context[0]
                and all(item.get("_session_context", self._session_context) == self._session_context
                        for item in self._items)
                and self._scan_state.session_context == self._session_context)

    def _armed_targets(self) -> list:
        """Files that will actually be removed given the current acknowledgments."""
        targets = list(self._safe_targets)
        if self._review_ack:
            targets += self._review_targets
        return targets

    # ── UI construction ───────────────────────────────────────────

    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(24, 22, 24, 22)
        root.setSpacing(0)

        # Everything here that describes what *will* happen. Once it has
        # happened these stop being true, so they are collected on the way in
        # and taken down in one go when the result arrives — see
        # _present_as_result(). Before that fix the finished dialog stacked
        # "203 items · 13.1 GB will be sent" directly above "135 moved · 42
        # issues": the plan and the outcome, contradicting each other, in one
        # scroll.
        self._confirm_only: list = []
        self._confirm_spacers: list = []

        def _confirm_gap(px: int):
            """A gap that belongs to the confirmation, and goes down with it.

            addSpacing() plants a fixed spacer that outlives the widget it was
            meant to separate, so hiding the risk panel, the review list and
            the "don't ask again" tick still left ~30px of nothing between the
            result headline and the issue list.
            """
            spacer = QSpacerItem(0, px, QSizePolicy.Minimum, QSizePolicy.Fixed)
            root.addItem(spacer)
            self._confirm_spacers.append(spacer)

        # ── Header ───────────────────────────────────────────────
        self._header_lbl = QLabel(tr("Move to Recycle Bin"))
        self._header_lbl.setStyleSheet(
            "font-family: 'JetBrains Mono'; font-size: 15px; font-weight: bold; "
            "letter-spacing: 1px; margin-bottom: 4px;"
        )
        root.addWidget(self._header_lbl)

        self._sub_lbl = QLabel("")
        self._sub_lbl.setObjectName("Dim")
        self._sub_lbl.setStyleSheet("font-size: 12px; margin-bottom: 14px;")
        self._sub_lbl.setWordWrap(True)
        root.addWidget(self._sub_lbl)

        if self._apart:
            apart_lbl = QLabel(listed_apart_text(self._apart))
            apart_lbl.setStyleSheet("font-size: 12px; margin-bottom: 10px;")
            apart_lbl.setWordWrap(True)
            root.addWidget(apart_lbl)
            self._confirm_only.append(apart_lbl)

        self._scope_lbl = QLabel("")
        self._scope_lbl.setObjectName("Dim")
        self._scope_lbl.setStyleSheet("font-size: 11px; margin-bottom: 10px;")
        self._scope_lbl.setWordWrap(True)
        self._scope_lbl.setVisible(False)
        root.addWidget(self._scope_lbl)
        self._confirm_only.append(self._scope_lbl)

        self._capacity_lbl = QLabel(self._capacity_note)
        self._capacity_lbl.setObjectName("Dim")
        self._capacity_lbl.setStyleSheet("font-size: 12px; margin-bottom: 10px;")
        self._capacity_lbl.setWordWrap(True)
        self._capacity_lbl.setVisible(bool(self._capacity_note))
        root.addWidget(self._capacity_lbl)
        self._confirm_only.append(self._capacity_lbl)

        # ── Risk breakdown ────────────────────────────────────────
        risk_frame = QFrame()
        risk_frame.setObjectName("PanelAlt")
        risk_layout = QVBoxLayout(risk_frame)
        risk_layout.setContentsMargins(14, 10, 14, 10)
        risk_layout.setSpacing(4)

        for label, bucket, color in [
            (tr("Protected"),  self._protected, _risk_fg("Protected")),
            (tr("Review"),     self._review,    _risk_fg("Review")),
            (tr("Optional"),   self._optional,  _risk_fg("Optional")),
            (tr("Safe"),       self._safe,      _risk_fg("Safe")),
        ]:
            if not bucket:
                continue
            size = _preview_size(bucket, lambda items: sum(deletion_scope_bytes(f) for f in items))
            row = QHBoxLayout()
            dot = QLabel("●")
            dot.setStyleSheet(f"color: {color}; font-size: 10px;")
            row.addWidget(dot)
            lbl = QLabel(tr_count("{label} — {n} items · {size}", len(bucket),
                                  singular="{label} — {n} item · {size}",
                                  label=label, n=len(bucket), size=size))
            lbl.setStyleSheet("font-size: 12px;")
            if label == "Protected":
                lbl.setStyleSheet(
                    f"font-size: 12px; color: {color};"
                )
            row.addWidget(lbl, stretch=1)
            risk_layout.addLayout(row)

        root.addWidget(risk_frame)
        self._confirm_only.append(risk_frame)
        _confirm_gap(10)

        # ── Protected exclusion note ──────────────────────────────
        if self._protected:
            prot_lbl = QLabel(tr(
                "⚠  {n} protected item(s) will be skipped — system-critical "
                "paths are never deleted.", n=len(self._protected)))
            prot_lbl.setStyleSheet(
                f"font-size: 11px; color: {_risk_fg('Protected')}; padding: 6px 0;"
            )
            prot_lbl.setWordWrap(True)
            root.addWidget(prot_lbl)
            self._confirm_only.append(prot_lbl)
            _confirm_gap(6)

        if self._kept:
            kept_lbl = QLabel(tr(
                "{n} item(s) you are keeping were left out of this cleanup.",
                n=len(self._kept)))
            kept_lbl.setStyleSheet(
                f"font-size: 11px; color: {_risk_fg('Optional')}; padding: 6px 0;")
            kept_lbl.setWordWrap(True)
            root.addWidget(kept_lbl)
            self._confirm_only.append(kept_lbl)
            _confirm_gap(6)

        if self._manual_review:
            manual_lbl = QLabel(tr(
                "{n} duplicate group(s) need manual review. No cleanup target "
                "was queued because explicit removable duplicate files were not "
                "captured.", n=len(self._manual_review)))
            manual_lbl.setStyleSheet(
                f"font-size: 11px; color: {_risk_fg('Review')}; padding: 6px 0;"
            )
            manual_lbl.setWordWrap(True)
            root.addWidget(manual_lbl)
            self._confirm_only.append(manual_lbl)
            _confirm_gap(6)

        # ── Cloud-sync warning (requires explicit acknowledgment) ────
        self._cloud_cb: QCheckBox | None = None
        if self._cloud:
            providers = sorted({f.get("cloud_sync_provider", "Cloud") for f in self._cloud})
            provider_str = " / ".join(providers)
            cloud_frame = QFrame()
            cloud_frame.setObjectName("PanelAlt")
            cloud_layout = QVBoxLayout(cloud_frame)
            cloud_layout.setContentsMargins(14, 10, 14, 10)
            cloud_layout.setSpacing(6)

            _pal = get_palette()
            _cloud_color = _pal.get("optional", "#6e93a8")
            cloud_hdr = QLabel(tr("⇧  Cloud-synced items ({provider})",
                                  provider=provider_str))
            cloud_hdr.setStyleSheet(
                f"font-size: 12px; font-weight: bold; color: {_cloud_color};")
            cloud_layout.addWidget(cloud_hdr)

            cloud_warn = QLabel(tr_count(
                "{n} item(s) are inside a cloud-sync folder. Deletion will "
                "propagate to your cloud account and all synced devices.",
                len(self._cloud), n=len(self._cloud)))
            cloud_warn.setStyleSheet(f"font-size: 11px; color: {_pal.get('text_dim', '#8a9b8f')};")
            cloud_warn.setWordWrap(True)
            cloud_layout.addWidget(cloud_warn)

            self._cloud_cb = TacticalCheckBox(
                tr("I understand this will delete files from my cloud account")
            )
            self._cloud_cb.setStyleSheet("font-size: 11px;")
            self._cloud_cb.toggled.connect(self._update_confirm_btn)
            cloud_layout.addWidget(self._cloud_cb)

            root.addWidget(cloud_frame)
            self._confirm_only.append(cloud_frame)
            _confirm_gap(10)

        # ── Scrollable preview of every armed target ─────────────────
        # It used to list the review-tier targets only, so a selection of 384
        # items showed four counts and a partial list. Reported as: it is
        # unclear what exactly he is deleting. Every path that will be touched
        # is here, riskiest first.
        self._preview_rows = []
        preview = sorted(
            self._armed_targets(),
            key=lambda t: (-risk_sort_index(normalize_risk(t.get("risk"))),
                           -int(t.get("size_bytes", 0) or 0)))
        if preview:
            list_header = QLabel(tr("Selected targets ({count}):", count=len(preview)))
            list_header.setObjectName("Dim")
            list_header.setStyleSheet("font-size: 11px; margin-bottom: 4px;")
            root.addWidget(list_header)
            self._confirm_only.append(list_header)
            if any(_unknown_folder_size(item) for item in preview):
                folder_note = QLabel(tr("Folder targets include their contents. "
                                        "Protected and kept paths are checked before cleanup."))
                folder_note.setWordWrap(True)
                root.addWidget(folder_note)
                self._confirm_only.append(folder_note)

            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
            scroll.setStyleSheet("QScrollArea { border: none; }")

            container = QWidget()
            c_layout = QVBoxLayout(container)
            c_layout.setContentsMargins(0, 0, 0, 0)
            c_layout.setSpacing(2)

            for f in preview[:_PREVIEW_ROWS]:
                path = os.path.normpath(f.get("path", "") or "—")
                # The PATH, not just the name. This dialog is the last thing
                # between the user and a deletion, and "Adobe Photoshop 2024"
                # does not say which copy or where it lives. Elided in the
                # middle so the drive and the leaf both stay visible, with the
                # whole thing in the tooltip.
                row_line = (
                    f"{tr(normalize_risk(f.get('risk')))}   {path}"
                    f"   ·   {_preview_size([f], lambda items: items[0].get('size_bytes', 0))}"
                )
                if self._observations is not None:
                    row_line = f"{tr(normalize_risk(f.get('risk')))}   {path}"
                row_lbl = ElidedLabel(row_line, mode=Qt.ElideMiddle)
                # Stated explicitly, so it is there whether or not the line was
                # cut. Elsewhere a label offers its text on hover only when it
                # is too narrow to show it — repeating something already
                # readable is noise. This is the list you confirm a deletion
                # from, and being able to check the exact path of every row the
                # same way, without judging first whether it looks truncated,
                # is worth the redundancy.
                self._preview_rows.append((f, row_lbl))
                row_lbl.setToolTip(row_line)
                row_lbl.setStyleSheet("font-family: 'JetBrains Mono'; font-size: 10px;")
                c_layout.addWidget(row_lbl)

            if len(preview) > _PREVIEW_ROWS:
                more_lbl = QLabel(tr("  … and {n} more",
                                     n=len(preview) - _PREVIEW_ROWS))
                more_lbl.setObjectName("Dim")
                more_lbl.setStyleSheet("font-size: 10px;")
                c_layout.addWidget(more_lbl)

            c_layout.addStretch()
            scroll.setWidget(container)
            # Fit the content instead of always reserving the cap: a single
            # review item was given a 79px box to sit 13px of text in, leaving
            # a hole in the middle of the dialog.
            scroll.setMaximumHeight(140)
            scroll.setFixedHeight(min(140, container.sizeHint().height() + 4))
            root.addWidget(scroll)
            self._confirm_only.append(scroll)
            _confirm_gap(8)

        # ── "Don't ask again" (only where it can apply) ───────────────
        # Offered for a selection of Safe and Optional items outside any
        # cloud folder, because that is all it can ever skip: a selection with
        # a Review or cloud-synced item is always confirmed. Stored as the
        # existing confirm_risky_cleanup setting, reversible in Settings.
        self._dont_ask_cb: QCheckBox | None = None
        if self._may_skip_confirmation():
            self._dont_ask_cb = TacticalCheckBox(
                tr("Don't ask again for Safe and Optional items")
            )
            self._dont_ask_cb.setStyleSheet("font-size: 12px;")
            root.addWidget(self._dont_ask_cb)
            _confirm_gap(10)

        # ── Progress area (hidden until worker starts) ────────────
        self._progress_frame = QFrame()
        self._progress_frame.setVisible(False)
        prog_layout = QVBoxLayout(self._progress_frame)
        prog_layout.setContentsMargins(0, 0, 0, 0)
        prog_layout.setSpacing(4)

        self._progress_lbl = QLabel(tr("Preparing…"))
        self._progress_lbl.setObjectName("Dim")
        self._progress_lbl.setStyleSheet(
            "font-family: 'JetBrains Mono'; font-size: 11px;"
        )
        prog_layout.addWidget(self._progress_lbl)

        # A moving bar, because the item counter alone does not move. Recycling
        # one large folder is a single item, so the counter sat at "1 / 1" for
        # the whole operation while the dialog refused to close — indis-
        # tinguishable from a hang, which is exactly how it was reported.
        self._progress_bar = QProgressBar()
        self._progress_bar.setTextVisible(False)
        self._progress_bar.setFixedHeight(6)
        prog_layout.addWidget(self._progress_bar)

        # The item currently being moved. With one entry per line the label
        # above can stay a stable "Moving 3 of 12", and this shows the movement.
        self._progress_path_lbl = QLabel("")
        self._progress_path_lbl.setObjectName("Dim")
        self._progress_path_lbl.setStyleSheet(
            "font-family: 'JetBrains Mono'; font-size: 10px;"
        )
        self._progress_path_lbl.setWordWrap(False)
        prog_layout.addWidget(self._progress_path_lbl)

        root.addWidget(self._progress_frame)

        # ── Issue list (hidden until there is something in it) ────
        # "42 unexpected issue(s) need attention" is not something a user can
        # act on. Which 42, and why, is. The paths live behind a chevron so a
        # clean run stays a two-line dialog, and Copy list exists because the
        # next step for a locked file usually happens outside Podbye.
        self._issues_frame = QFrame()
        self._issues_frame.setVisible(False)
        iss_layout = QVBoxLayout(self._issues_frame)
        iss_layout.setContentsMargins(0, 8, 0, 0)
        iss_layout.setSpacing(4)

        iss_head = QHBoxLayout()
        iss_head.setSpacing(8)
        self._btn_issues = QPushButton("")
        self._btn_issues.setObjectName("Subtle")
        self._btn_issues.setCursor(Qt.PointingHandCursor)
        self._btn_issues.setStyleSheet(
            "QPushButton { background: transparent; border: none; "
            "text-align: left; font-size: 11px; padding: 0; }")
        self._btn_issues.clicked.connect(self._toggle_issues)
        iss_head.addWidget(self._btn_issues, stretch=1)
        self._btn_copy_issues = QPushButton(tr("Copy list"))
        self._btn_copy_issues.setObjectName("Subtle")
        self._btn_copy_issues.setCursor(Qt.PointingHandCursor)
        self._btn_copy_issues.setStyleSheet("font-size: 10px; padding: 2px 10px;")
        self._btn_copy_issues.clicked.connect(self._copy_issue_list)
        iss_head.addWidget(self._btn_copy_issues)
        iss_layout.addLayout(iss_head)

        self._issues_scroll = QScrollArea()
        self._issues_scroll.setWidgetResizable(True)
        self._issues_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._issues_scroll.setStyleSheet("QScrollArea { border: none; }")
        self._issues_scroll.setVisible(False)
        self._issues_body = QWidget()
        self._issues_body_layout = QVBoxLayout(self._issues_body)
        self._issues_body_layout.setContentsMargins(0, 2, 0, 0)
        self._issues_body_layout.setSpacing(2)
        self._issues_scroll.setWidget(self._issues_body)
        iss_layout.addWidget(self._issues_scroll)

        self._issues: list[tuple[str, str, str]] = []   # (reason, path, detail)
        self._issue_colors: dict[str, str] = {}
        self._issues_open = False
        root.addWidget(self._issues_frame)

        # Below the issue list, and quieter than it. This is the "what to do
        # about it" prose, and it is written per failure *class*, not per file
        # — bold, above the paths, it read as the answer while the three
        # specific paths underneath read as a footnote. It is the other way
        # round. It is also a sibling of the progress frame rather than a
        # child: a result is not progress, and parented inside it inherited
        # that frame's visibility and never appeared at all.
        self._result_lbl = QLabel("")
        self._result_lbl.setObjectName("Dim")
        self._result_lbl.setStyleSheet("font-size: 11px; margin-top: 10px;")
        self._result_lbl.setWordWrap(True)
        self._result_lbl.setVisible(False)
        root.addWidget(self._result_lbl)

        # ── Button row ────────────────────────────────────────────
        root.addSpacing(10)
        btn_row = QHBoxLayout()
        # Without this the two buttons sit against each other: the default
        # layout spacing is a couple of pixels at some styles and DPI
        # settings, and "Cancel" and "Move to Recycle Bin" read as one
        # control on the last screen before a deletion.
        btn_row.setSpacing(10)
        btn_row.addStretch()

        # For a folder too large as a whole, with files in it that are not.
        self._btn_fit = QPushButton(tr("Select what fits"))
        self._btn_fit.setObjectName("Subtle")
        self._btn_fit.setAutoDefault(False)
        self._btn_fit.hide()
        self._btn_fit.clicked.connect(self._select_what_fits)
        btn_row.addWidget(self._btn_fit)

        # For what the Recycle Bin could not take. Asks again, separately.
        self._btn_permanent = QPushButton(tr("Delete permanently…"))
        self._btn_permanent.setObjectName("Subtle")
        self._btn_permanent.setAutoDefault(False)
        self._btn_permanent.hide()
        self._btn_permanent.clicked.connect(self._review_permanent)
        btn_row.addWidget(self._btn_permanent)

        # Minimum, not fixed: these widths were measured against the English
        # labels, and a fixed width clips every language whose word is longer
        # (Ukrainian "Скасувати" needs 94px in the 90px this used to pin).
        self._btn_cancel = QPushButton(tr("Cancel"))
        self._btn_cancel.setObjectName("Subtle")
        self._btn_cancel.setMinimumWidth(90)
        self._btn_cancel.clicked.connect(self._on_cancel)
        btn_row.addWidget(self._btn_cancel)

        self._btn_confirm = QPushButton(tr("Move to Recycle Bin"))
        self._btn_confirm.setObjectName("Primary")
        self._btn_confirm.setMinimumWidth(180)
        self._btn_confirm.clicked.connect(self._on_confirm)
        btn_row.addWidget(self._btn_confirm)

        root.addLayout(btn_row)

        # Set initial sub-label + confirm button state
        self._update_sub_label()
        self._update_confirm_btn()

        # When the user has turned confirmation off, skip straight to the move
        # (still showing progress/result in this dialog) instead of asking.
        if (self._auto_confirm and self._armed_targets()
                and self._may_skip_confirmation()):
            # Dress the dialog as progress *before* it is shown. It used to open
            # wearing its full confirmation face — title "Confirm Cleanup", a
            # "Don't ask again" tick, an armed "Move to Recycle Bin" button —
            # and then start deleting a frame later, so the user watched a
            # question they were never given the chance to answer.
            self._present_as_progress()
            QTimer.singleShot(0, self, self._on_confirm)

    def _present_as_progress(self):
        """Re-label the dialog as the operation it is about to perform.

        Only the asking parts go: the risk breakdown and the item counts stay,
        because "what is being removed right now" is exactly what a user wants
        to read while it happens — and Cancel stays live, since the worker
        checks for it between items.
        """
        self.setWindowTitle(tr("Moving to Recycle Bin"))
        self._header_lbl.setText(tr("Moving to Recycle Bin"))
        self._btn_confirm.setVisible(False)
        if self._dont_ask_cb:
            self._dont_ask_cb.setVisible(False)
        self._progress_frame.setVisible(True)

    def _present_as_result(self, headline: str, subline: str):
        """Swap the dialog from "what will happen" to "what happened".

        One state at a time. The risk breakdown, the review list, the cloud
        acknowledgment and the "will be sent" line all describe a plan; the
        moment the worker finishes they describe a plan that is no longer
        pending, and leaving them on screen above the outcome asked the user
        to work out which half was current.
        """
        self.setWindowTitle(headline)
        self._header_lbl.setText(headline)
        self._sub_lbl.setText(subline)
        for w in self._confirm_only:
            w.setVisible(False)
        for spacer in self._confirm_spacers:
            spacer.changeSize(0, 0, QSizePolicy.Minimum, QSizePolicy.Fixed)
        self.layout().invalidate()
        if self._dont_ask_cb:
            self._dont_ask_cb.setVisible(False)
        if self._cloud_cb:
            self._cloud_cb.setVisible(False)
        # Deliberately no adjustSize() here. The dialog is only half rebuilt at
        # this point — the result text and the issue list are still to come —
        # and resizing to the half-built state pinned a geometry the eight-line
        # explanation then had to fit inside, so it was squeezed out of the
        # dialog entirely. _on_finished resizes once, at the end.

    # ── Issue list ────────────────────────────────────────────────

    def _populate_issues(self, result, followup=None):
        """Turn the failure counts into named paths with a reason each."""
        errors = dict(getattr(result, "errors_by_path", {}) or {})
        deleted_now = set(followup.succeeded) if followup else set()
        self._issues = []
        self._issue_colors = {}
        # Ordered worst-first: an irreversible deletion is the one line here a
        # user must not scroll past, and a protected skip — which is Podbye
        # working correctly — is the one they can ignore.
        for path in getattr(result, "not_recycled", []) or []:
            reason = tr("Deleted permanently")
            self._issue_colors[reason] = _risk_fg("Protected")
            self._issues.append((
                reason, path,
                tr("Deleted permanently after your separate confirmation")
                if path in deleted_now else
                tr("Too large for the Recycle Bin — this cannot be restored")))
        # Right after the irreversible line, because it is the same hazard
        # answered correctly: these are the items Podbye refused to destroy.
        for path, why in (getattr(result, "skipped_not_recyclable", {}) or {}).items():
            if path in deleted_now:
                continue
            reason = tr("Kept on disk")
            self._issue_colors[reason] = _risk_fg("Review")
            self._issues.append((
                reason, path,
                tr("This selection cannot be recycled as a group. Select fewer files.")
                if why == "batch_capacity" else
                tr("The Recycle Bin has no room left after what was just moved. "
                   "Empty it, then remove this.")
                if why == "bin_full" else
                tr("The Recycle Bin is turned off for this drive, so removing "
                   "it would have been permanent")
                if why == "bin_disabled" else
                tr("Recycle Bin settings could not be verified. Nothing was removed. Open this drive's Recycle Bin Properties and set a custom size, then retry.")
                if why == "policy_unknown" else
                tr("This drive's file system is not supported for cleanup in "
                   "this version. Nothing was removed.")
                if why == "filesystem_unsupported" else
                tr("This drive has no Recycle Bin, so removing it would have "
                   "been permanent")
                if why == "no_recycle_bin" else
                tr("Too large for the Recycle Bin, so removing it would have "
                   "been permanent")))
        from app.services.cleanup_engine import verification_messages
        verification = verification_messages()
        for path in result.failed:
            raw = errors.get(path) or ""
            # A refusal by Podbye's own pre-removal check is not a Windows
            # failure, and says so.
            reason = tr("Not verified") if raw in verification else tr("Failed")
            self._issue_colors[reason] = _risk_fg("Review" if raw in verification else "Protected")
            self._issues.append((reason, path, tr(raw) if raw else tr("Unexpected error")))
        for path in getattr(result, "unattempted", ()):
            reason = tr("Not attempted")
            self._issue_colors[reason] = _risk_fg("Review")
            self._issues.append((reason, path, tr(errors.get(path) or "Not attempted")))
        for path in result.in_use:
            reason = tr("In use")
            self._issue_colors[reason] = _risk_fg("Review")
            # Sentence first, code second. A locked file is an *expected*
            # outcome with a known cause, and "SHFileOperationW error 0x0020"
            # -- which is what the raw error actually says -- tells the person
            # reading it nothing they can act on. The code is kept after it so
            # Copy list still carries something diagnosable.
            detail = tr("A running program is holding this file open")
            raw = errors.get(path)
            if raw:
                detail = f"{detail}  ({raw})"
            self._issues.append((reason, path, detail))
        from app.services.cleanup_engine import MANUAL_REVIEW_REASONS
        manual = set(MANUAL_REVIEW_REASONS.values())
        for path in result.skipped_protected:
            raw = errors.get(path) or ""
            reason = tr("Review manually") if raw in manual else tr("Protected")
            self._issue_colors[reason] = _risk_fg("Optional")
            self._issues.append((
                reason, path,
                tr(raw) if raw else tr("System-critical path — never deleted")))
        # Listed apart from Protected: this one is the user's own instruction,
        # and it can be taken back from Settings, which the other cannot.
        for path in getattr(result, "skipped_kept", []):
            reason = tr("Keep")
            self._issue_colors[reason] = _risk_fg("Optional")
            self._issues.append((
                reason, path,
                tr("You are keeping this — remove the mark in Settings to "
                   "clean it")))
        # Refused by the worker because the cloud acknowledgment was not
        # given. Nothing was touched; the reason says what would unlock it.
        for path in getattr(result, "skipped_cloud", []):
            reason = tr("Cloud-synced")
            self._issue_colors[reason] = _risk_fg("Review")
            self._issues.append((
                reason, path,
                tr("Left in place — removing it would also delete it from "
                   "your cloud account, and that was not confirmed")))

        while self._issues_body_layout.count():
            item = self._issues_body_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.hide()
                w.deleteLater()

        if not self._issues:
            self._issues_frame.setVisible(False)
            return

        pal = get_palette()
        dim = pal.get("text_dim", "#8a9b8f")
        # One column for the reason so the paths line up under each other. Run
        # together in a single label they started at three different offsets,
        # which is the one thing a monospaced list is supposed to prevent.
        metrics = QLabel().fontMetrics()
        reason_w = max((metrics.horizontalAdvance(r) for r in self._issue_colors), default=0) + 12
        for reason, path, detail in self._issues[:200]:
            row = QWidget()
            rl = QHBoxLayout(row)
            rl.setContentsMargins(0, 0, 0, 0)
            rl.setSpacing(8)
            reason_lbl = QLabel(reason)
            reason_lbl.setFixedWidth(reason_w)
            reason_lbl.setStyleSheet(
                f"font-family: 'JetBrains Mono'; font-size: 10px; "
                f"color: {self._issue_colors.get(reason, dim)};")
            rl.addWidget(reason_lbl)
            lbl = ElidedLabel(path, mode=Qt.ElideMiddle)
            lbl.setStyleSheet(
                f"font-family: 'JetBrains Mono'; font-size: 10px; color: {dim};")
            lbl.setToolTip(f"{path}\n{detail}")
            rl.addWidget(lbl, stretch=1)
            self._issues_body_layout.addWidget(row)
        if len(self._issues) > 200:
            more = QLabel(tr("  … and {n} more", n=len(self._issues) - 200))
            more.setObjectName("Dim")
            more.setStyleSheet("font-size: 10px;")
            self._issues_body_layout.addWidget(more)
        self._issues_body_layout.addStretch()

        self._issues_frame.setVisible(True)
        self._update_issues_button()

    def _update_issues_button(self):
        self._btn_issues.setText(
            ("▼  " if self._issues_open else "▶  ")
            + tr_count("{n} items need attention", len(self._issues),
                       singular="{n} item needs attention", n=len(self._issues)))

    def _toggle_issues(self):
        self._issues_open = not self._issues_open
        self._issues_scroll.setVisible(self._issues_open)
        if self._issues_open:
            self._issues_scroll.setFixedHeight(
                min(160, self._issues_body.sizeHint().height() + 4))
        self._update_issues_button()
        self.adjustSize()

    def _copy_issue_list(self):
        """Put the paths on the clipboard — the fix usually happens elsewhere."""
        from PySide6.QtWidgets import QApplication
        text = "\n".join(f"{reason}\t{path}\t{detail}"
                         for reason, path, detail in self._issues)
        clip = QApplication.clipboard()
        if clip is not None:
            clip.setText(text)
        # Restored, so a second copy gets the same confirmation as the first —
        # a button stuck on "Copied" says nothing about the click just made.
        self._btn_copy_issues.setText(tr("Copied"))
        QTimer.singleShot(
            1500, self,
            lambda: self._btn_copy_issues.setText(tr("Copy list")))

    # ── Event handlers ────────────────────────────────────────────

    def _update_sub_label(self):
        """Describe what the confirm button will actually remove right now."""
        from app.models.deletion_scope import union_scope_bytes

        armed = self._armed_targets()
        # Not a plain sum of size_bytes. That is each entity's *exclusive*
        # share — what it contributes to a category total — while recycling a
        # folder takes the nested rows subtracted from it as well. This screen
        # is the last thing shown before anything is destroyed, so it states
        # the scope, and counts a nested selection once rather than twice.
        if self._observations is not None and self._approved_scope is None:
            self._sub_lbl.setText(tr("Checking what will be removed…"))
            return
        if not armed:
            self._sub_lbl.setText(tr("Nothing to remove."))
            return
        if any(_unknown_folder_size(target) for target in armed):
            text = tr_count("{n} items will be sent to the Recycle Bin", len(armed),
                            singular="{n} item will be sent to the Recycle Bin", n=len(armed))
            text += " · " + tr("Size unknown")
        else:
            text = tr_count("{n} items · {size} will be sent to the Recycle Bin", len(armed),
                            singular="{n} item · {size} will be sent to the Recycle Bin",
                            n=len(armed), size=_format_size(union_scope_bytes(armed)))
        if self._review_targets:
            text += tr_count("  ·  includes {n} review/uncertain item(s)",
                             len(self._review_targets), n=len(self._review_targets))
        self._sub_lbl.setText(text)

    # ── Scope verification ────────────────────────────────────────

    def _start_scope_capture(self, paths: list):
        capture = (capture_cleanup_scope_inline(paths, self._excludes)
                   if self._observations is None else None)
        if capture is not None:
            self._on_scope_captured(capture)
            return
        self._scope_worker = ScopeCaptureWorker(paths, self._excludes, observations=self._observations)
        self._scope_worker.progress.connect(self._on_scope_progress)
        self._scope_worker.captured.connect(self._on_scope_captured)
        self._scope_lbl.setText(tr("Checking what will be removed…"))
        self._scope_lbl.setVisible(True)
        self._update_confirm_btn()
        self._scope_worker.start()

    def _on_scope_progress(self, entries: int):
        if self._approved_scope is None:
            self._scope_lbl.setText(tr("Checking what will be removed… {n:,} entries checked",
                                       n=entries))
            if self._confirm_pending:
                self._progress_lbl.setText(self._scope_lbl.text())

    def _on_scope_captured(self, capture):
        if capture.cancelled:
            return
        self._approved_scope = capture.snapshot()
        if not capture.file_count:
            self._show_nothing_eligible(capture)
            return
        if self._observations is not None:
            from app.models.detail_actions import recycle_forecast
            forecast = recycle_forecast(capture, [t["path"] for t in self._armed_targets()])
            for target, label in self._preview_rows:
                key = os.path.abspath(target["path"])
                size = (_format_size(forecast.sizes[key]) if key in forecast.sizes
                        else tr("Size unknown"))
                if key in forecast.left:
                    size += " · " + tr("Does not fit")
                line = f"{tr(normalize_risk(target.get('risk')))}   {os.path.normpath(target['path'])}   ·   {size}"
                label.setText(line)
                label.setToolTip(line)
            self._nothing_fits = forecast.nothing_fits
            if forecast.left:
                self._capacity_lbl.setText((forecast.warning() + " " + self._capacity_note).strip())
                self._capacity_lbl.show()
            self._sub_lbl.setText(forecast.headline() if forecast.left else tr_count(
                "{n} items · {size} will be sent to the Recycle Bin", capture.file_count,
                singular="{n} item · {size} will be sent to the Recycle Bin",
                n=capture.file_count, size=_format_size(capture.file_bytes)))
        unverified = list(capture.reasons)
        if unverified:
            self._scope_lbl.setText(tr_count(
                "{n} item(s) could not be verified and will be left in place. "
                "Each is listed with its reason after the cleanup.",
                len(unverified), n=len(unverified)))
        else:
            self._scope_lbl.clear()
        if capture.folders:
            self._scope_lbl.setText((self._scope_lbl.text() + "\n" + tr(
                "Only files go to the Recycle Bin, and each is checked first. "
                "Folders stay in place.")).strip())
        if capture.file_count:
            # Applies to single files too: Windows resolves each path again
            # after Podbye's checks.
            self._scope_lbl.setText((self._scope_lbl.text() + "\n" + tr(
                "If another program replaces a file during cleanup, Windows may "
                "recycle the replacement instead. Check the Recycle Bin before "
                "emptying it.")).strip())
            if note := quiet_edit_note(f.path for group in capture.files.values() for f in group):
                self._scope_lbl.setText(self._scope_lbl.text() + "\n" + note)
        self._scope_lbl.setVisible(bool(self._scope_lbl.text()))
        if self._nothing_fits:
            # The auto-confirm route dressed the dialog as progress.
            self._confirm_pending = False
            self.setWindowTitle(tr("Nothing to move"))
            self._header_lbl.setText(tr("Nothing to move"))
            self._progress_frame.setVisible(False)
            self._btn_confirm.setVisible(True)
            self._offer_a_way_on(forecast)
        # Capture replaces a short progress label with several wrapped notices.
        # Fit them at the current dialog width before enabling confirmation.
        self.layout().invalidate()
        required_height = self.layout().totalHeightForWidth(self.width())
        self.resize(self.width(), max(self.height(), required_height))
        self._update_confirm_btn()
        if self._confirm_pending:
            self._confirm_pending = False
            self._on_confirm()

    def _offer_a_way_on(self, forecast):
        """No bin would take any of it: choose files that fit, or delete for good.

        What fits comes first, and permanent deletion only where nothing does.
        It is offered for what passes the gate Findings has for it; the planner
        behind the question then checks each item again.
        """
        from app.models.deletion_scope import is_folder_backed
        from app.models.detail_actions import only_permanent_now
        from app.models.finding_case import WHOLE_FOLDER, can_tick
        roomy = next((i for i, item in enumerate(self._items)
                      if os.path.abspath(item.get("path") or ".") in forecast.room
                      and is_folder_backed(item) and can_tick(item)
                      and not item.get(WHOLE_FOLDER)), None)     # all of it was asked for
        note = ""
        if roomy is not None:
            self._way_on = [roomy]
            self._btn_fit.show()
            note = tr("Some files in {name} fit on their own. Choose which ones to move; "
                      "everything else stays.", name=shown_name(self._items[roomy]) or
                      os.path.basename(self._items[roomy]["path"]))
        elif self._scan_state is not None:
            self._way_on = only_permanent_now(self._items, forecast)
            if self._way_on:
                self._btn_permanent.show()
                note = (tr("Items that can only be deleted permanently: {n}.",
                           n=f"{len(self._way_on):,}") + " "
                        + tr("Podbye asks first. A permanent deletion can't be undone."))
        # Not the note about moving in turns: nothing here moves at all.
        self._capacity_lbl.setText("\n".join(filter(None, (forecast.warning(), note))))
        self._btn_cancel.setDefault(True)
        self._btn_cancel.setFocus()

    def _select_what_fits(self):
        if self._way_on and self._is_session_current():
            self.pick_files = self._way_on[0]
        self.reject()

    def _show_nothing_eligible(self, capture):
        """The check approved no file: say why, and offer nothing to start.

        Saved results reach here with no file that matches the scan: an
        earlier version saved no per-file checks, and a compact save drops the
        per-file rows. Confirming used to stay possible and ran a cleanup that
        could only report every item as not verified.
        """
        reasons = set(capture.reasons.values())
        if reasons & {"not_checked", "changed"} and self._results_lack_file_checks():
            text = tr("These files could not be matched to the scan, so nothing "
                      "can be moved. Results saved by an earlier version of "
                      "Podbye, or saved in compact form after a large scan, do "
                      "not include the file checks cleanup needs. Scan again, "
                      "then clean up from the new results.")
        elif reasons & {"not_checked", "changed"} or not reasons and any(
                not os.path.lexists(path) for paths in self._excludes.values() for path in paths):
            # Or something listed separately inside a folder is gone: then the
            # folder is not as it was scanned, and none of it is touched.
            # Results that do carry file checks: blaming an earlier version
            # here was wrong. Live caches are the usual case.
            text = tr("None of these files still match the scan, so nothing can be "
                      "moved. They may have changed since the scan, often because an "
                      "app is still using them. Close that app, scan again, then "
                      "clean up from the new results.")
        elif reasons:
            text = "\n".join(
                [tr("None of these files could be verified, so nothing can be moved.")]
                + ["• " + tr(SCOPE_REASONS[why]) for why in sorted(reasons)
                   if why in SCOPE_REASONS])
        else:
            text = tr("This selection contains no files. Folders stay in place, "
                      "so there is nothing to move.")
            if self._apart:
                text = listed_apart_text(self._apart)
        self.setWindowTitle(tr("Nothing to move"))
        self._header_lbl.setText(tr("Nothing to move"))
        self._sub_lbl.setText(tr("Nothing in this selection can be moved to the Recycle Bin."))
        self._scope_lbl.setText(text)
        self._scope_lbl.setVisible(True)
        self._btn_cancel.setText(tr("Close"))
        # The auto-confirm route dressed the dialog as progress and may have
        # queued a confirm; neither has anything to run.
        self._confirm_pending = False
        self._progress_frame.setVisible(False)
        self._update_confirm_btn()
        self._btn_confirm.setVisible(False)
        # Everything else on the page describes a move that will not happen:
        # the risk counts, selected targets and their list, the
        # cloud acknowledgment. Only the explanation stays.
        for widget in self._confirm_only:
            if widget is not self._scope_lbl:
                widget.setVisible(False)
        for spacer in self._confirm_spacers:
            spacer.changeSize(0, 0, QSizePolicy.Minimum, QSizePolicy.Fixed)
        for box in (self._dont_ask_cb, self._cloud_cb):
            if box is not None:
                box.setVisible(False)
        # The dialog was sized for the plan; the rescan instruction is longer
        # than the line it replaces and was clipped at that size.
        self.layout().invalidate()
        self.adjustSize()

    def _results_lack_file_checks(self) -> bool:
        """True for results that hold no per-file checks: saved or compact ones."""
        if self._observations is None:
            return False  # nothing was matched against a scan
        check = getattr(self._scan_state, "restored_without_file_checks", None)
        if callable(check):
            return bool(check())
        return not any(getattr(f, "scan_stamp", b"") for f in (self._observations or ()))

    def _stop_scope_capture(self):
        from app.services.workers import stop_worker
        if self._scope_worker is not None:
            stop_worker(self._scope_worker)

    def _update_confirm_btn(self):
        """Enable confirm only when something is armed and cloud ack (if any) is set."""
        armed = self._armed_targets()
        scope = getattr(self, "_approved_scope", None)
        if not armed or scope is None or not scope.file_count or self._nothing_fits:
            self._btn_confirm.setEnabled(False)
            return
        cloud_ok = (not self._cloud) or bool(self._cloud_cb and self._cloud_cb.isChecked())
        self._btn_confirm.setEnabled(cloud_ok)

    def _on_cancel(self):
        self._stop_scope_capture()
        if self._worker and self._worker.isRunning():
            self._worker.cancel()
            self._btn_cancel.setEnabled(False)
            # Cancellation takes effect between items, so the item in flight
            # still has to finish — keep the bar sweeping until it does.
            self._progress_bar.setRange(0, 0)
            self._progress_lbl.setText(tr("Cancelling…"))
            return
        self.reject()

    def _on_confirm(self):
        """Start the cleanup worker on the currently-armed target set."""
        if not self._is_session_current():
            self.reject()
            return
        self._armed = self._armed_targets()
        if not self._armed:
            return
        if self._approved_scope is None:
            # The auto-confirm route arrives before verification has finished.
            self._confirm_pending = True
            self._progress_frame.setVisible(True)
            self._progress_bar.setRange(0, 0)
            self._progress_lbl.setText(self._scope_lbl.text())
            return
        if not self._approved_scope.file_count or self._nothing_fits:
            # Nothing was approved for removal; _show_nothing_eligible said why.
            # Or no Recycle Bin would take any of it, which the headline says.
            # Also the auto-confirm route's queued call when the check
            # finished first.
            return
        # Persist "Don't ask again" before starting — reversible in Settings.
        if self._dont_ask_cb and self._dont_ask_cb.isChecked():
            store = getattr(self._scan_state, "_settings_store", None)
            if store is not None:
                try:
                    store.set_and_save("confirm_risky_cleanup", False)
                except Exception:
                    pass
        self._btn_confirm.setEnabled(False)
        self._btn_confirm.setText(tr("Moving…"))
        if self._dont_ask_cb:
            self._dont_ask_cb.setEnabled(False)
        if self._cloud_cb:
            self._cloud_cb.setEnabled(False)

        # The title says what is going on until the outcome is known.
        self.setWindowTitle(tr("Moving to Recycle Bin"))
        self._header_lbl.setText(tr("Moving to Recycle Bin"))

        # Show progress area. A single item gets an indeterminate bar: there is
        # no meaningful fraction to show, and one big folder is precisely the
        # case where a static "1 / 1" looked frozen.
        total = self._approved_scope.file_count       # the worker counts files too
        self._progress_frame.setVisible(True)
        self._progress_bar.setRange(0, 0 if total <= 1 else total)
        self._progress_bar.setValue(0)
        self._progress_path_lbl.setText("")
        self._progress_lbl.setText(
            tr("Moving to the Recycle Bin…") if total <= 1
            else tr("Moving 0 / {total}…", total=total))

        paths = [f["path"] for f in self._armed]
        # The cloud acknowledgment travels to the worker, which refuses any
        # path in a cloud-sync folder without it. Checked here from the box
        # itself, so a path that reaches _on_confirm without the button - the
        # auto-confirm route - carries no permission it was never given.
        allow_cloud = bool(self._cloud_cb is not None
                           and self._cloud_cb.isChecked())
        state, context = self._scan_state, self._session_context
        self._worker = CleanupWorker(
            paths=paths,
            mode=CleanupWorker.MODE_RECYCLE,
            exclude_by_path=self._excludes,
            approved_scope=self._approved_scope,
            allow_cloud=allow_cloud,
            selection_scopes=self._items,
            session_is_current=(lambda: state.session_context == context and
                                not getattr(state, "is_running", False)) if state is not None else None,
            parent=self,
            afterwards=getattr(state, "prepare_removal", None),
        )
        self._worker.progress.connect(self._on_progress)
        self._worker.log_line.connect(self._log_fn)
        self._worker.finished.connect(self._on_finished)
        self._worker.start()

    def _on_progress(self, done: int, total: int, path: str):
        """Worker progress: *done* items finished, *path* is the one starting now.

        The count used to be reported as ``done + 1``, which announced an item
        as moved before the move was attempted — so the last line the user saw
        on a failure named the item that had actually succeeded.
        """
        if path:
            if total > 1:
                self._progress_bar.setRange(0, total)
                self._progress_bar.setValue(done)
                self._progress_lbl.setText(tr(
                    "Moving {done} / {total}…", done=done, total=total))
            self._progress_path_lbl.setText(
                _elide_middle(os.path.basename(path) or path, 52))
        else:
            # Everything was handled. What is left is to take it off the scan.
            self._progress_bar.setRange(0, max(total, 1))
            self._progress_bar.setValue(max(total, 1))
            self._progress_path_lbl.setText("")
            self._progress_lbl.setText(tr("Updating the scan results…"))

    def _on_finished(self, result):
        self._result = result
        if getattr(result, "session_changed", False) and not result.succeeded:
            self.reject()
            return
        self._permanent_followup = None
        armed = getattr(self, "_armed", self._armed_targets())

        # Post-cleanup: remove entities from scan state
        if self._scan_state and result.succeeded and self._is_session_current():
            try:
                # A duplicate group's source is the keeper, not a removed
                # path. ScanState retires the group from its remaining copies.
                self._scan_state.remove_entities_by_path(
                    set(result.succeeded), bytes_by_path=getattr(result, "bytes_by_path", {}),
                    prepared=getattr(self._worker, "follow_up", None))
            except Exception:
                pass

        # Write cleanup history record
        try:
            from app.state.session_store import new_cleanup_record_id, save_cleanup_record
            self._record_id = new_cleanup_record_id()
            history_saved = save_cleanup_record(
                session_id=self._session_id,
                items=[
                    {
                        "path": f["path"],
                        "name": f.get("name", ""),
                        "size": f.get("size_bytes", 0),
                        "risk": f.get("risk", ""),
                        "category": f.get("category", ""),
                    }
                    for f in armed
                ],
                result=result,
                mode=CleanupWorker.MODE_RECYCLE,
                record_id=self._record_id,
                listed_apart_count=self._apart,
            )
        except Exception:
            history_saved = False
        # Last: the title is drawn at once, the rest only when this returns.
        self._show_outcome()
        if not history_saved:
            self._record_id = ""
            self._result_notes.extend(("", tr("Could not save all cleanup information to History.")))
            self._result_lbl.setText("\n".join(self._result_notes))

        # Switch buttons: hide Cancel, change Confirm to Close.
        # setVisible(True) is load-bearing — _present_as_progress() hid this
        # button on the way in, and re-enabling and relabelling it is not the
        # same as showing it. Without this the finished dialog had no button at
        # all: the only way out was the titlebar ✕, on the one dialog that
        # reports what was just deleted.
        self._btn_cancel.setVisible(False)
        self._btn_confirm.setVisible(True)
        self._btn_confirm.setEnabled(True)
        self._btn_confirm.setText(tr("Close"))
        self._btn_confirm.clicked.disconnect()
        self._btn_confirm.clicked.connect(self.accept)
        self._btn_permanent.setVisible(bool(getattr(result, "permanent_candidates", {})
                                            and self._is_session_current()))

        # Resize once, now that the dialog is finally in its finished state:
        # the plan is hidden, the result text is set and the issue list exists.
        self.adjustSize()

    def _show_outcome(self):
        """State what happened, from the result and any permanent follow-up.

        Called again after a permanent deletion, so the headline, the counts
        and the issue list describe the items as they are now rather than as
        the Recycle Bin left them.
        """
        result = self._result
        followup = getattr(self, "_permanent_followup", None)
        deleted_now = set(followup.succeeded) if followup else set()
        n_in_use = len(result.in_use)
        n_fail = len(result.failed)
        n_skip = (len(result.skipped_protected)
                  + len(getattr(result, "skipped_kept", []))
                  + len(getattr(result, "skipped_cloud", [])))
        # Items the bin refused are their own kind of skip. Counting them with
        # nothing at all was how a refused 15 GB folder came back as "there was
        # nothing removable left": every counter was zero, so the assessment
        # reported an empty category instead of a protection that had worked.
        not_recyclable = {path: why for path, why in
                          (getattr(result, "skipped_not_recyclable", {}) or {}).items()
                          if path not in deleted_now}
        reasons = set(not_recyclable.values())
        failed = result.failed
        errors = dict(getattr(result, "errors_by_path", {}) or {})
        # Items Windows itself removed without the bin (legacy behaviour the
        # engine now refuses) and items the user then chose to delete are both
        # gone for good, but only the first is a warning.
        gone_by_windows = [p for p in getattr(result, "not_recycled", []) if p not in deleted_now]
        sizes = getattr(result, "bytes_by_path", {}) or {}
        recycled = [p for p in result.succeeded
                    if p not in deleted_now and p not in set(gone_by_windows)]
        # Podbye's fixed protection and content it cannot vouch for are
        # different outcomes: the second is the user's to review and remove.
        # An unexplained skip reads as protected, as the issue list shows it.
        from app.services.cleanup_engine import MANUAL_REVIEW_REASONS, PROTECTED_REASONS
        manual = set(MANUAL_REVIEW_REASONS.values())
        protected = set(PROTECTED_REASONS.values())
        skipped_reasons = [errors.get(p) or "" for p in result.skipped_protected]
        n_review = sum(1 for why in skipped_reasons if why in manual)
        n_protected = sum(1 for why in skipped_reasons
                          if why in protected or not why)
        assessment = assess_cleanup_counts(
            succeeded_count=len(recycled) + len(deleted_now) + len(gone_by_windows),
            in_use_count=n_in_use,
            failed_count=n_fail,
            skipped_count=n_skip,
            protected_count=n_protected,
            review_count=n_review,
            not_recyclable_count=len(not_recyclable),
            # One reason names itself; a mixed batch falls back to the generic
            # wording rather than claiming a cause that fits only some of it.
            not_recyclable_reason=reasons.pop() if len(reasons) == 1 else "",
            category_label="Selected items",
            retry_label="the cleanup",
            all_recoverable=not (gone_by_windows or deleted_now),
            # Uncertain items other than mismatches, which get their own line.
            unverified=bool(set(getattr(result, "unverified", ()))
                            - set(getattr(result, "mismatched", ()))),
            unattempted_count=len(getattr(result, "unattempted", ())),
            verification_failed_count=count_verification_failures(failed, errors),
            # Items whose receipt named a different file than the one checked.
            # They are never offered for permanent deletion; the filter only
            # keeps the count honest if a merged result ever says otherwise.
            mismatched_count=len([p for p in getattr(result, "mismatched", ())
                                  if p not in deleted_now]),
        )

        lines = []
        if recycled:
            lines.append(tr_count(
                "✓  {count} items · {freed} moved to the Recycle Bin", len(recycled),
                singular="✓  {count} item · {freed} moved to the Recycle Bin",
                count=len(recycled), freed=_format_size(sum(sizes.get(p, 0) for p in recycled))))
        if deleted_now or gone_by_windows:
            gone = list(deleted_now) + gone_by_windows
            lines.append(tr("{count} item(s) · {size} permanently deleted",
                            count=len(gone), size=_format_size(sum(sizes.get(p, 0) for p in gone))))
        if not lines and not getattr(result, "unverified", ()):
            lines.append(tr("No items were moved"))

        cancelled = getattr(result, "cancelled", False) or bool(followup and followup.cancelled)
        # The outcome is stated once, in the dialog's own header and subtitle,
        # instead of being appended under a plan that is no longer pending.
        # The individual paths behind each count live in the issue list below,
        # so they are not summarised as numbers a second time here.
        self._present_as_result(
            tr("Cleanup cancelled") if cancelled
            else tr("Cleanup finished with issues") if (n_in_use or n_fail or n_skip
                                                        or not_recyclable or getattr(result, "unattempted", ()))
            else tr("Cleanup complete"),
            "\n".join(lines),
        )
        self._populate_issues(result, followup)

        parts = []
        if gone_by_windows:
            parts.append(tr(
                "!  {n} item(s) were too large for the Recycle Bin and were "
                "removed permanently — these cannot be restored",
                n=len(gone_by_windows),
            ))
            parts.append("")
        if cancelled and not getattr(result, "unverified", ()):
            parts.append(tr("Cleanup stopped. Items already moved remain in the Recycle Bin."))
        else:
            parts.append(assessment.explanation_text)
        if self._apart and recycled:
            parts.append(listed_apart_text(self._apart))
        if getattr(result, "retained_folders", ()):
            parts.append(tr("Only files go to the Recycle Bin. Folders stay in place."))
        self._result_notes = parts
        self._result_lbl.setText("\n".join(parts))
        self._result_lbl.setVisible(True)
        self._progress_lbl.setVisible(False)
        # The bar is finished with too — leaving an indeterminate one sweeping
        # under the result text reads as "still working".
        self._progress_bar.setVisible(False)
        self._progress_path_lbl.setVisible(False)

    def _review_permanent(self):
        from app.screens.permanent_cleanup import PermanentCleanupDialog, permanent_result_summary
        from app.services import bin_emptier

        if self._nothing_fits and self._result is None:
            # Nothing was moved, so there is no result to follow up on.
            if self._way_on and self._is_session_current() and not bin_emptier.is_emptying():
                self.for_good = list(self._way_on)
                self.reject()
            return
        if (not self._result or not self._result.permanent_candidates
                or not self._is_session_current() or bin_emptier.is_emptying()):
            return
        if self._worker is not None:
            self._worker.wait()
        dialog = PermanentCleanupDialog(
            self._result.permanent_candidates, session_id=self._session_id,
            session_is_current=self._is_session_current, parent=self,
            follow_up_of=getattr(self, "_record_id", ""), items=self._items,
            found=self._result, afterwards=getattr(self._scan_state, "prepare_removal", None),
        )
        dialog.exec()
        retry = dialog.result
        history_saved, prepared = dialog.history_saved, dialog.follow_up
        dialog.deleteLater()
        if retry is None:
            return
        self._btn_permanent.hide()
        from app.services.cleanup_engine import merge_permanent_followup
        self._result = merge_permanent_followup(self._result, retry)
        self._permanent_followup = retry
        if self._scan_state and retry.succeeded and self._is_session_current():
            try:
                self._scan_state.remove_entities_by_path(
                    set(retry.succeeded), bytes_by_path=retry.bytes_by_path,
                    prepared=prepared)
            except Exception:
                pass
        self._show_outcome()
        note = permanent_result_summary(retry)
        if not history_saved:
            note += "\n" + tr("Could not save all cleanup information to History.")
        self._result_notes.extend(("", note))
        self._result_lbl.setText("\n".join(self._result_notes))
        self.adjustSize()

    # ── Prevent accidental close during operation ─────────────────

    def closeEvent(self, event):
        if self._worker and self._worker.isRunning():
            event.ignore()
        else:
            self._stop_scope_capture()
            super().closeEvent(event)

    def reject(self):
        self._stop_scope_capture()
        super().reject()

    def done(self, code):
        self._stop_scope_capture()
        super().done(code)

    def keyPressEvent(self, event):
        if (event.key() in (Qt.Key_Escape, Qt.Key_Return, Qt.Key_Enter)
                and self._worker and self._worker.isRunning()):
            event.ignore()
            return
        super().keyPressEvent(event)

    # ── Result accessor ───────────────────────────────────────────

    def cleanup_result(self):
        """Return the CleanupResult, or None if not yet completed."""
        return self._result
