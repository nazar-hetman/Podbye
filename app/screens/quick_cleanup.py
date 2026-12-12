"""Quick Cleanup screen — real browser/temp/cache detection and Recycle Bin cleanup."""
from __future__ import annotations

import os
import time
import threading
import uuid
from dataclasses import replace

from PySide6.QtCore import Qt, Signal, QTimer
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import (
    QCheckBox, QFrame, QHBoxLayout, QLabel, QMessageBox, QPushButton,
    QScrollArea, QSizePolicy, QVBoxLayout, QWidget,
)

from app.models.finding import _format_size, split_size
from app.screens.cleanup_dialog import cleanup_unavailable, remaining_temp_selection, temp_exclusions
from app.widgets.controls import ElidedLabel, style_container, TacticalCheckBox
from app.services.cleanup_engine import (
    CleanupWorker, ScopeCaptureWorker,
    count_verification_failures)
from app.services.cleanup_result_classifier import (
    STATE_ALREADY_CLEAN,
    STATE_FAILED,
    STATE_IN_USE,
    STATE_PARTIAL,
    STATE_SKIPPED,
    STATE_SUCCESS,
    CleanupAssessment,
    assess_cleanup_counts,
)
from app.services.quick_cleanup_detector import QuickCleanupCategory, QuickCleanupDetector
from app.themes.theme_manager import get_palette, theme_signaller
from app.widgets.panels import Panel, SectionHeader, apply_tactical_label
from app.widgets.pills import Badge
from app.i18n import tr, tr_count


_IDLE     = "idle"
_SCANNING = "scanning"
_READY    = "ready"
_VERIFYING = "verifying"
_CLEANING = "cleaning"
_DONE     = "done"


# ── Static explanations (one per category key) ────────────────────

_EXPLANATIONS: dict[str, str] = {
    "user_temp": "Only verified .tmp files at least seven days old can be selected.",
    "browser_cache": "Browser cache is shown for analysis only. Clear the cache in the browser settings.",
}

_EXPLANATION_FALLBACK = (
    "These files will be sent to the Recycle Bin, where they can be restored "
    "if needed."
)



# ── Category row ──────────────────────────────────────────────────


# The hand-painted copy that used to live here is now shared — Settings and
# the dialogs were drawing a different checkbox entirely.
_SelectionCheckBox = TacticalCheckBox


class _CategoryRow(QFrame):
    clicked = Signal()
    _VALUE_WIDTH = 88
    _STATUS_WIDTH = 132

    def __init__(self, cat: QuickCleanupCategory, on_toggle, parent=None):
        super().__init__(parent)
        self._cat = cat
        self._expanded = False
        self._hovered = False
        self._focused = False
        self._assessment: CleanupAssessment | None = None
        self.setObjectName("CategoryRow")
        self.setFocusPolicy(Qt.StrongFocus)
        self.setCursor(Qt.PointingHandCursor)
        self.setMinimumHeight(52)

        lay = QHBoxLayout(self)
        lay.setContentsMargins(10, 8, 12, 8)
        lay.setSpacing(10)

        self._check = _SelectionCheckBox()
        self._eligible = (cat.key == "user_temp" and cat.risk == "Safe"
                          and bool(cat.paths) and not cleanup_unavailable("recycle", "temp_file"))
        self._check.setChecked(self._eligible)
        self._check.setEnabled(self._eligible)
        self._check.toggled.connect(on_toggle)
        self._check.toggled.connect(self._apply_state_style)
        self._check.setCursor(Qt.ArrowCursor)
        lay.addWidget(self._check)

        info = QVBoxLayout()
        info.setSpacing(2)

        title_row = QHBoxLayout()
        title_row.setSpacing(6)

        # The detector's labels are English keys; the locale files carry
        # them. Without tr() the category list was the only English left
        # on an otherwise translated screen.
        self._name_lbl = QLabel(tr(cat.label))
        self._name_lbl.setStyleSheet("font-size: 13px; font-weight: bold;")
        title_row.addWidget(self._name_lbl)

        self._items_lbl = ElidedLabel(tr("{n:,} items", n=cat.file_count))
        self._items_lbl.setObjectName("Muted")
        self._items_lbl.setStyleSheet("font-size: 11px;")
        title_row.addWidget(self._items_lbl, stretch=1)
        info.addLayout(title_row)

        subtitle = cat.subtitle if self._eligible else tr("Analysis only") + " · " + cat.subtitle
        self._sub_lbl = ElidedLabel(subtitle, mode=Qt.ElideMiddle)
        self._sub_lbl.setObjectName("Muted")
        self._sub_lbl.setStyleSheet("font-size: 10px; font-family: 'JetBrains Mono';")
        info.addWidget(self._sub_lbl)

        lay.addLayout(info, stretch=1)

        self._size_lbl = QLabel(cat.size_display)
        self._size_lbl.setStyleSheet(
            "font-size: 13px; font-family: 'JetBrains Mono'; font-weight: bold;"
        )
        self._size_lbl.setMinimumWidth(self._VALUE_WIDTH)
        self._size_lbl.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self._size_lbl.setWordWrap(False)
        lay.addWidget(self._size_lbl)

        self._expand_icon = QLabel("▸")
        self._expand_icon.setObjectName("Dim")
        self._expand_icon.setStyleSheet("font-size: 10px;")
        self._expand_icon.setFixedWidth(12)
        self._expand_icon.setAlignment(Qt.AlignCenter)
        lay.addWidget(self._expand_icon)

        self._apply_state_style()

    def show_confirmed_files(self, category):
        self._cat = category
        self._set_metric_text(category.size_display)
        self._items_lbl.setText(tr("{n:,} items", n=category.file_count))

    def _set_metric_text(self, text: str, status_mode: bool = False):
        self._size_lbl.setText(text)
        self._size_lbl.setMinimumWidth(
            self._STATUS_WIDTH if status_mode else self._VALUE_WIDTH
        )

    def mousePressEvent(self, event):
        self.setFocus(Qt.MouseFocusReason)
        # Only emit click if the checkbox wasn't hit
        checkbox_rect = self._check.geometry()
        if not checkbox_rect.contains(event.position().toPoint()):
            self.clicked.emit()
        super().mousePressEvent(event)

    def enterEvent(self, event):
        self._hovered = True
        self._apply_state_style()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hovered = False
        self._apply_state_style()
        super().leaveEvent(event)

    def focusInEvent(self, event):
        self._focused = True
        self._apply_state_style()
        super().focusInEvent(event)

    def focusOutEvent(self, event):
        self._focused = False
        self._apply_state_style()
        super().focusOutEvent(event)

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Space):
            self.clicked.emit()
            event.accept()
            return
        super().keyPressEvent(event)

    def set_expanded(self, expanded: bool):
        self._expanded = expanded
        self._expand_icon.setText("▾" if expanded else "▸")
        self._apply_state_style()

    @property
    def is_checked(self) -> bool:
        return self._eligible and self._check.isChecked()

    @property
    def category(self) -> QuickCleanupCategory:
        return self._cat

    @property
    def assessment(self) -> CleanupAssessment | None:
        return self._assessment

    def set_interactive(self, enabled: bool):
        self._check.setEnabled(enabled and self._eligible)
        self.setCursor(Qt.PointingHandCursor if enabled else Qt.ArrowCursor)

    def _apply_state_style(self):
        p = get_palette()
        bg = p.get("panel", "#141d18")
        hover_bg = p.get("tint_bg", "#0f1914")
        active_bg = p.get("panel_alt", "#18241e")
        border = p.get("border", "#213028")
        border_alt = p.get("border_alt", "#2b3d33")
        text = p.get("text", "#d6e2da")
        dim = p.get("text_dim", "#8a9b8f")
        faint = p.get("text_faint", "#57685e")

        row_bg = bg
        row_border = border

        if self._expanded:
            row_bg = active_bg
            row_border = border_alt
        elif self._hovered:
            row_bg = hover_bg
        elif self._focused:
            row_border = border_alt

        # Selected/expanded rows get an accent left edge for clear readability.
        edge = p.get("accent", "#7cc596") if self._expanded else row_border
        self.setStyleSheet(
            f"QFrame#CategoryRow {{"
            f"background: {row_bg};"
            f"border: 1px solid {row_border};"
            f"border-left: 2px solid {edge};"
            f"border-radius: 2px;"
            f"}}"
        )
        self._expand_icon.setStyleSheet(f"font-size: 10px; color: {dim};")
        self._name_lbl.setStyleSheet(
            f"font-size: 13px; font-weight: bold; color: {text};"
        )
        self._items_lbl.setStyleSheet(f"font-size: 11px; color: {dim};")
        self._sub_lbl.setStyleSheet(
            f"font-size: 10px; font-family: 'JetBrains Mono'; color: {faint};"
        )
        self._check.update()

    def show_result(self, assessment: CleanupAssessment):
        p = get_palette()
        safe   = p.get("safe", "#7cc596")
        warn   = p.get("review", "#d8b46a")
        danger = p.get("risk", "#d68a78")
        dim    = p.get("text_dim", "#8a9b8f")
        self._assessment = assessment

        if assessment.state not in (STATE_PARTIAL, STATE_IN_USE, STATE_FAILED, STATE_SKIPPED):
            status_color = safe
        elif assessment.state == STATE_FAILED:
            status_color = danger
        else:
            status_color = warn

        self._set_metric_text(assessment.short_label, status_mode=True)
        self._size_lbl.setStyleSheet(
            f"font-size: 11px; font-family: 'JetBrains Mono'; "
            f"font-weight: bold; color: {status_color};"
        )
        self._items_lbl.setText(assessment.item_label)
        self._items_lbl.setStyleSheet(f"font-size: 11px; color: {status_color};")

        if assessment.state == STATE_FAILED:
            self._name_lbl.setStyleSheet(f"font-size: 13px; font-weight: bold; color: {danger};")
        elif assessment.state in (STATE_PARTIAL, STATE_IN_USE, STATE_SKIPPED):
            self._name_lbl.setStyleSheet(f"font-size: 13px; font-weight: bold; color: {warn};")
        else:
            self._name_lbl.setStyleSheet(f"font-size: 13px; font-weight: bold; color: {dim};")


# ── Screen ────────────────────────────────────────────────────────


def _skips_of(result) -> tuple:
    """(skipped paths, {path: not-recyclable reason}) from a CleanupResult."""
    skipped = (set(result.skipped_protected)
               | set(getattr(result, "skipped_kept", []) or [])
               | set(getattr(result, "skipped_cloud", []) or [])
               | set(getattr(result, "unattempted", ())))
    refused = dict(getattr(result, "skipped_not_recyclable", {}) or {})
    for path in getattr(result, "unattempted", ()):
        refused.pop(path, None)  # A follow-up has a more recent outcome.
    return skipped, refused


def _category_result_paths(categories: list, result) -> dict:
    """Assign concrete outcomes to their most specific category root once.

    Keep exclusions can expand a queued folder into child operations. Those
    children, rather than an untouched parent, are the units in the result.
    """
    def key(path):
        return os.path.abspath(path).replace("\\", "/").lower().rstrip("/")

    roots = {}
    for cat in categories:
        for path in cat.paths:
            roots.setdefault(key(path), cat.key)
    outcomes = dict.fromkeys(
        list(result.succeeded) + list(result.failed) + list(result.in_use)
        + list(result.skipped_protected) + list(getattr(result, "skipped_kept", []))
        + list(getattr(result, "skipped_cloud", []))
        + list(getattr(result, "unattempted", ()))
        + list(getattr(result, "skipped_not_recyclable", {})))
    assigned = {cat.key: [] for cat in categories}
    covered_roots = set()
    for path in outcomes:
        normalized = key(path)
        owner = None
        while normalized:
            if normalized in roots:
                covered_roots.add(normalized)
                if owner is None:
                    owner = roots[normalized]
            normalized = normalized.rsplit("/", 1)[0] if "/" in normalized else ""
        if owner is not None:
            assigned[owner].append(path)
    for cat in categories:
        for path in dict.fromkeys(cat.paths):
            root = key(path)
            if root not in covered_roots:
                assigned[cat.key].append(path)
    return assigned


def _interrupted(assessment, result, pending: int):
    """A skipped action is not necessarily protected, or a successful cleanup."""
    label = tr("Cleanup cancelled") if result.cancelled else tr("Cleanup finished with issues")
    detail = (tr("The selection has changed. Scan again before cleaning up.")
              if result.session_changed else label)
    if assessment.failed_count or assessment.in_use_count:
        detail += "\n\n" + assessment.explanation_text
    summary = tr("Not attempted") + f" · {pending:,}" if pending else label
    return replace(
        assessment, state=STATE_PARTIAL if assessment.succeeded_count else STATE_SKIPPED,
        short_label=tr("partly cleaned") if assessment.succeeded_count else label,
        breakdown_label=summary, item_label=summary,
        summary_key_label=tr("Not attempted") if pending else tr("Status"),
        summary_value=f"{pending:,}" if pending else label,
        explanation_text=detail,
    )


def category_outcomes(categories: list, result) -> list:
    """[(category, bytes_moved, assessment)] for each cleaned category.

    Everything is read per path from the worker's result. The bytes used to
    be the run's total split by item count, and the assessment was built
    without the skips - so a category whose every item was protected, kept
    or refused by the bin read "already clean".
    """
    succeeded_set = set(result.succeeded)
    in_use_set = set(result.in_use)
    failed_set = set(result.failed)
    skipped, refused = _skips_of(result)
    moved_by_path = getattr(result, "bytes_by_path", {}) or {}
    gone = set(getattr(result, "not_recycled", []) or [])
    assigned = _category_result_paths(categories, result)
    pending = set(getattr(result, "unattempted", ()))
    out = []
    for cat in categories:
        paths = assigned[cat.key]
        cat_ok = [p for p in paths if p in succeeded_set]
        cat_refused = {p: refused[p] for p in paths if p in refused}
        reasons = set(cat_refused.values())
        assessment = assess_cleanup_counts(
            succeeded_count=len(cat_ok),
            in_use_count=sum(1 for p in paths if p in in_use_set),
            failed_count=sum(1 for p in paths if p in failed_set),
            skipped_count=sum(1 for p in paths if p in skipped),
            not_recyclable_count=len(cat_refused),
            not_recyclable_reason=reasons.pop() if len(reasons) == 1 else "",
            category_key=cat.key,
            category_label=cat.label,
            all_recoverable=not any(p in gone for p in cat_ok),
            verification_failed_count=count_verification_failures(
                [p for p in paths if p in failed_set], getattr(result, "errors_by_path", {})),
        )
        cat_pending = sum(p in pending for p in paths)
        if cat_pending or (not pending and (result.cancelled or result.session_changed)):
            assessment = _interrupted(assessment, result, cat_pending)
        out.append((cat, sum(moved_by_path.get(p, 0) for p in cat_ok), assessment))
    return out


def history_items(categories: list, result) -> list:
    """The per-item rows Quick Cleanup writes to History, with what each moved."""
    moved_by_path = getattr(result, "bytes_by_path", {}) or {}
    assigned = _category_result_paths(categories, result)
    items = []
    for cat in categories:
        for path in assigned[cat.key]:
            items.append({
                "path":     path,
                "name":     cat.label,
                "size":     moved_by_path.get(path, 0),
                "risk":     cat.risk,
                "policy_code": cat.policy_code,
                "category": cat.label,
            })
    return items

class QuickCleanupScreen(QWidget):
    navigate_to = Signal(str)
    cleanup_finished = Signal(object)

    def __init__(self, parent=None, *, analysis_busy=None):
        super().__init__(parent)
        self._state = _IDLE
        self._cancel_requested = False
        self._revision = 0
        self._invalidated = threading.Event()
        self._run_id = uuid.uuid4().hex
        self._publishing = False
        self._analysis_busy = analysis_busy or (lambda: False)
        self._rows: list[_CategoryRow] = []
        self._sep_frames: list[QFrame] = []
        self._expanded_index: int = -1
        self._detector: QuickCleanupDetector | None = None
        self._worker: CleanupWorker | None = None
        self._scope_worker: ScopeCaptureWorker | None = None
        self._settings_store = None
        self._cleanup_start_time: float = 0.0
        self._cleaning_plan: list[tuple[_CategoryRow, QuickCleanupCategory]] = []
        self._theme_checks: list[QLabel] = []
        self._row_assessments: dict[str, CleanupAssessment] = {}

        self._build_ui()
        theme_signaller().theme_changed.connect(self._on_theme_changed)
        # The emptier outlives this screen, so the screen subscribes to it
        # rather than holding it. A screen rebuilt mid-empty picks the state
        # back up from is_emptying() on its first refresh.
        from app.services import bin_emptier
        bin_emptier.signaller().finished.connect(self._on_bin_emptied)

    def set_settings_store(self, store):
        self._settings_store = store

    # ── UI ────────────────────────────────────────────────────────

    def _build_ui(self):
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        style_container(scroll, "border: none;")

        content = QWidget()
        main_lay = QVBoxLayout(content)
        main_lay.setContentsMargins(22, 16, 22, 22)
        main_lay.setSpacing(12)

        # ── Header ────────────────────────────────────────────────
        header = QHBoxLayout()
        header.setSpacing(14)

        title_col = QVBoxLayout()
        title_col.setSpacing(2)
        title = QLabel(tr("QUICK CLEANUP"))
        apply_tactical_label(title, font_size=16, letter_spacing=4)
        title_col.addWidget(title)
        self._subtitle_lbl = QLabel(tr("scanning for safe categories…"))
        self._subtitle_lbl.setObjectName("Dim")
        self._subtitle_lbl.setStyleSheet("font-size: 12px;")
        self._subtitle_lbl.setWordWrap(True)
        title_col.addWidget(self._subtitle_lbl)
        header.addLayout(title_col, stretch=1)

        actions = QHBoxLayout()
        actions.setSpacing(8)

        self._sel_badge = Badge(tr("0 selected"), "status")
        # No minimum width. It used to be held at 136px, a hair wider than the
        # Clean button beside it, so a status label sat in the action row at
        # button width and button spacing and read as a third button — one
        # that did nothing when clicked. Badge.minimumSizeHint already
        # guarantees the text fits in every language, so the badge can size to
        # its own content, which is what tells the eye it is not a control.
        self._sel_badge.setAlignment(Qt.AlignCenter)
        self._sel_badge.setVisible(False)
        actions.addWidget(self._sel_badge)
        # Breathing room between the status and the controls it describes, so
        # the two buttons group together rather than reading as three peers.
        actions.addSpacing(8)

        self._btn_rescan = QPushButton(tr("↻ Scan"))
        self._btn_rescan.setCursor(Qt.PointingHandCursor)
        self._btn_rescan.setEnabled(False)
        self._btn_rescan.setMinimumWidth(88)
        self._btn_rescan.clicked.connect(self._start_scan)
        actions.addWidget(self._btn_rescan)

        self._btn_clean = QPushButton(tr("Scanning…"))
        self._btn_clean.setObjectName("Primary")
        self._btn_clean.setEnabled(False)
        self._btn_clean.setCursor(Qt.PointingHandCursor)
        self._btn_clean.setMinimumWidth(132)
        self._btn_clean.clicked.connect(self._on_clean_clicked)
        actions.addWidget(self._btn_clean)

        header.addLayout(actions)

        main_lay.addLayout(header)

        # ── Body ──────────────────────────────────────────────────
        body = QHBoxLayout()
        body.setSpacing(12)

        # LEFT: categories
        left_panel = Panel()
        left_lay = left_panel.with_layout(vertical=True, margins=(16, 14, 16, 14), spacing=6)

        self._left_hdr_frame = QFrame()
        self._left_hdr_frame.setFixedHeight(24)
        left_hdr = QHBoxLayout(self._left_hdr_frame)
        left_hdr.setContentsMargins(0, 0, 0, 0)
        sh = SectionHeader(tr("Categories"))
        apply_tactical_label(sh, font_size=9, letter_spacing=2)
        left_hdr.addWidget(sh)
        # Paths and changing result text must never widen the scroll content.
        self._cat_summary_lbl = ElidedLabel(tr("// scanning…"))
        self._cat_summary_lbl.setObjectName("Muted")
        self._cat_summary_lbl.setStyleSheet("font-family: 'JetBrains Mono'; font-size: 9px;")
        left_hdr.addWidget(self._cat_summary_lbl, stretch=1)
        left_lay.addWidget(self._left_hdr_frame)
        self._left_hdr_sep = QFrame()
        self._left_hdr_sep.setFixedHeight(1)
        left_lay.addWidget(self._left_hdr_sep)

        self._scan_placeholder = QLabel(tr("Scanning for reclaimable categories…"))
        self._scan_placeholder.setObjectName("Dim")
        self._scan_placeholder.setStyleSheet("font-size: 12px; padding: 12px 0;")
        left_lay.addWidget(self._scan_placeholder)

        self._rows_widget = QWidget()
        self._rows_layout = QVBoxLayout(self._rows_widget)
        self._rows_layout.setContentsMargins(0, 0, 0, 0)
        self._rows_layout.setSpacing(6)
        left_lay.addWidget(self._rows_widget)

        # ── Selected-category explanation ────────────────────────
        # Reserved bottom section inside Safe Categories so the
        # overall module stays structurally stable.
        self._exp_panel = QFrame()
        self._exp_panel.setFixedHeight(126)
        exp_lay = QVBoxLayout(self._exp_panel)
        exp_lay.setContentsMargins(12, 10, 12, 10)
        exp_lay.setSpacing(5)

        exp_hdr = QHBoxLayout()
        exp_hdr.setSpacing(8)
        self._exp_hdr_lbl = QLabel(tr("EXPLANATION"))
        self._exp_hdr_lbl.setObjectName("Muted")
        self._exp_hdr_lbl.setStyleSheet(
            "font-family: 'Silkscreen', 'JetBrains Mono'; font-size: 8px; letter-spacing: 1px;"
        )
        exp_hdr.addWidget(self._exp_hdr_lbl)
        self._exp_name_lbl = ElidedLabel()
        self._exp_name_lbl.setObjectName("Dim")
        self._exp_name_lbl.setStyleSheet("font-family: 'JetBrains Mono'; font-size: 10px;")
        exp_hdr.addWidget(self._exp_name_lbl, stretch=1)
        exp_lay.addLayout(exp_hdr)

        self._exp_text_lbl = QLabel()
        self._exp_text_lbl.setWordWrap(True)
        self._exp_text_lbl.setAlignment(Qt.AlignTop | Qt.AlignLeft)
        self._exp_text_lbl.setStyleSheet("font-size: 12px; line-height: 1.5;")
        self._exp_scroll = QScrollArea()
        self._exp_scroll.setWidgetResizable(True)
        self._exp_scroll.setFixedHeight(72)
        self._exp_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._exp_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        style_container(self._exp_scroll, "border: none; background: transparent;")
        self._exp_scroll.setWidget(self._exp_text_lbl)
        exp_lay.addWidget(self._exp_scroll)

        self._empty_lbl = QLabel(
            tr("No reclaimable categories found.\nYour temp folders and browser caches appear empty.")
        )
        self._empty_lbl.setObjectName("Dim")
        self._empty_lbl.setStyleSheet("font-size: 12px; padding: 12px 0;")
        self._empty_lbl.setAlignment(Qt.AlignTop)
        self._empty_lbl.setWordWrap(True)
        self._empty_lbl.setVisible(False)
        left_lay.addWidget(self._empty_lbl)
        # Explanation sits directly under the last category row as an
        # integrated details section. Hidden until a category is selected,
        # so the panel ends right after the last row.
        left_lay.addWidget(self._exp_panel)
        # Absorb the column's spare height here rather than letting the rows
        # take it. _CategoryRow sets only a minimum height, so with nothing at
        # the bottom to soak up the surplus the rows stretched to fill the
        # panel — and then gave the space straight back the moment the
        # explanation claimed it, shrinking every row from 72px to 52px as a
        # side effect of opening a details panel below them.
        left_lay.addStretch()
        self._reset_explanation()

        left_panel.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Maximum)
        body.addWidget(left_panel, stretch=4, alignment=Qt.AlignTop)

        # RIGHT: summary + results
        right_panel = Panel()
        right_lay = right_panel.with_layout(
            vertical=True, margins=(16, 14, 16, 14), spacing=6
        )

        self._right_hdr_frame = QFrame()
        self._right_hdr_frame.setFixedHeight(24)
        wc_hdr = QHBoxLayout(self._right_hdr_frame)
        wc_hdr.setContentsMargins(0, 0, 0, 0)
        self._right_section_lbl = SectionHeader(tr("Will Clean"))
        apply_tactical_label(self._right_section_lbl, font_size=9, letter_spacing=2)
        wc_hdr.addWidget(self._right_section_lbl)
        self._wc_sub = ElidedLabel(tr("// scanning"))
        self._wc_sub.setObjectName("Muted")
        self._wc_sub.setStyleSheet("font-family: 'JetBrains Mono'; font-size: 9px;")
        wc_hdr.addWidget(self._wc_sub, stretch=1)
        right_lay.addWidget(self._right_hdr_frame)
        self._right_hdr_sep = QFrame()
        self._right_hdr_sep.setFixedHeight(1)
        right_lay.addWidget(self._right_hdr_sep)

        self._total_hdr = QLabel(tr("TOTAL RECLAIMABLE"))
        self._total_hdr.setObjectName("Muted")
        self._total_hdr.setStyleSheet(
            "font-family: 'Silkscreen', 'JetBrains Mono'; font-size: 8px; letter-spacing: 1px;"
        )
        right_lay.addWidget(self._total_hdr)

        total_val_row = QHBoxLayout()
        total_val_row.setSpacing(4)
        total_val_row.setAlignment(Qt.AlignBottom)
        self._total_num = QLabel("—")
        self._total_num.setStyleSheet(
            "font-family: 'JetBrains Mono'; font-size: 32px; font-weight: bold;"
        )
        total_val_row.addWidget(self._total_num)
        self._total_unit = QLabel("")
        self._total_unit.setObjectName("Dim")
        self._total_unit.setStyleSheet(
            "font-family: 'JetBrains Mono'; font-size: 14px; padding-bottom: 4px;"
        )
        total_val_row.addWidget(self._total_unit)
        total_val_row.addStretch()
        right_lay.addLayout(total_val_row)

        self._info_key_labels: dict[str, QLabel] = {}
        self._info_rows: dict[str, QLabel] = {}
        for key, label in [
            ("items",      tr("items selected")),
            ("categories", tr("categories")),
            ("duration",   tr("est. duration")),
        ]:
            row = QHBoxLayout()
            row.setSpacing(8)
            kl = QLabel(label)
            kl.setObjectName("Dim")
            kl.setStyleSheet("font-size: 12px;")
            kl.setWordWrap(True)
            row.addWidget(kl, stretch=1)
            vl = QLabel("—")
            vl.setStyleSheet("font-family: 'JetBrains Mono'; font-size: 12px;")
            vl.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
            vl.setWordWrap(True)
            row.addWidget(vl, stretch=2)
            right_lay.addLayout(row)
            self._info_key_labels[key] = kl
            self._info_rows[key] = vl

        right_lay.addSpacing(4)
        self._progress_lbl = ElidedLabel()
        self._progress_lbl.setObjectName("Dim")
        self._progress_lbl.setStyleSheet("font-family: 'JetBrains Mono'; font-size: 11px;")
        self._progress_lbl.setVisible(False)
        right_lay.addWidget(self._progress_lbl)
        self._permanent_candidates = {}
        self._btn_permanent = QPushButton(tr("Review permanent deletion…"))
        self._btn_permanent.setObjectName("Subtle")
        self._btn_permanent.hide()
        self._btn_permanent.clicked.connect(self._review_permanent)
        right_lay.addWidget(self._btn_permanent)

        # Results breakdown (visible after done)
        self._breakdown_sep = QFrame()
        self._breakdown_sep.setFixedHeight(1)
        self._breakdown_sep.setStyleSheet(
            f"background: {get_palette().get('border', '#213028')};"
        )
        self._breakdown_sep.setVisible(False)
        right_lay.addWidget(self._breakdown_sep)

        self._breakdown_hdr = QLabel(tr("PER CATEGORY"))
        self._breakdown_hdr.setObjectName("Muted")
        self._breakdown_hdr.setStyleSheet(
            "font-family: 'Silkscreen', 'JetBrains Mono'; font-size: 8px; letter-spacing: 1px;"
        )
        self._breakdown_hdr.setVisible(False)
        right_lay.addWidget(self._breakdown_hdr)

        self._breakdown_container = QWidget()
        self._breakdown_layout = QVBoxLayout(self._breakdown_container)
        self._breakdown_layout.setContentsMargins(0, 2, 0, 0)
        self._breakdown_layout.setSpacing(3)
        self._breakdown_container.setVisible(False)
        right_lay.addWidget(self._breakdown_container)

        self._recovery_lbl = QLabel(
            tr("Moved items are in the Recycle Bin and can be restored from there.")
        )
        self._recovery_lbl.setObjectName("Dim")
        self._recovery_lbl.setStyleSheet("font-size: 11px;")
        self._recovery_lbl.setWordWrap(True)
        self._recovery_lbl.setVisible(False)
        right_lay.addWidget(self._recovery_lbl)

        right_lay.addSpacing(6)

        # Guarantees
        g_hdr = SectionHeader(tr("Guarantees"))
        g_hdr.setStyleSheet(
            "font-family: 'Silkscreen', 'JetBrains Mono'; font-size: 9px; letter-spacing: 2px; padding: 0;"
        )
        right_lay.addWidget(g_hdr)

        self._theme_checks = []
        for text in [
            tr("Temp files and browser caches only — no documents, no app settings."),
            tr("Protected paths cannot be selected here, ever."),
            tr("Items go to the Recycle Bin and can be restored from there."),
        ]:
            g_row = QHBoxLayout()
            g_row.setSpacing(8)
            g_row.setAlignment(Qt.AlignTop)
            check_dot = QLabel("✓")
            check_dot.setStyleSheet(
                f"font-size: 11px; color: {get_palette().get('safe', '#7cc596')}; "
                "background: transparent; border: none;"
            )
            check_dot.setFixedWidth(14)
            self._theme_checks.append(check_dot)
            g_row.addWidget(check_dot)
            g_text = QLabel(text)
            g_text.setStyleSheet("font-size: 12px;")
            g_text.setWordWrap(True)
            g_row.addWidget(g_text, stretch=1)
            right_lay.addLayout(g_row)
            right_lay.addSpacing(2)

        # ── Recycle Bin ───────────────────────────────────────────
        # Cleaning here MOVES files to the Recycle Bin, and a move on the same
        # volume frees nothing. Without this block a user cleans 1.5 GB, sees
        # no change in free space, and cleans again next week — one real
        # machine had 16.7 GB sitting in the bin across 795 items. Emptying
        # stays their own explicit decision; the number just has to be visible.
        right_lay.addSpacing(8)
        self._bin_sep = QFrame()
        self._bin_sep.setFixedHeight(1)
        self._bin_sep.setStyleSheet(
            f"background: {get_palette().get('border', '#213028')};")
        right_lay.addWidget(self._bin_sep)
        right_lay.addSpacing(6)

        self._bin_hdr = QLabel(tr("IN THE RECYCLE BIN"))
        self._bin_hdr.setObjectName("Muted")
        self._bin_hdr.setStyleSheet(
            "font-family: 'Silkscreen', 'JetBrains Mono'; font-size: 8px; "
            "letter-spacing: 1px;")
        right_lay.addWidget(self._bin_hdr)

        self._bin_lbl = QLabel("—")
        self._bin_lbl.setStyleSheet(
            "font-family: 'JetBrains Mono'; font-size: 13px; font-weight: bold;")
        right_lay.addWidget(self._bin_lbl)

        self._bin_note = QLabel(
            tr("Cleaning moves files here, which does not free disk space on "
               "its own. Emptying the bin is what gives the space back — and "
               "it cannot be undone."))
        self._bin_note.setObjectName("Dim")
        self._bin_note.setStyleSheet("font-size: 11px;")
        self._bin_note.setWordWrap(True)
        right_lay.addWidget(self._bin_note)

        self._btn_empty_bin = QPushButton(tr("Empty Recycle Bin"))
        self._btn_empty_bin.setObjectName("Subtle")
        self._btn_empty_bin.setCursor(Qt.PointingHandCursor)
        self._btn_empty_bin.setStyleSheet("font-size: 11px; padding: 5px 12px;")
        self._btn_empty_bin.clicked.connect(self._on_empty_recycle_bin)
        right_lay.addWidget(self._btn_empty_bin, alignment=Qt.AlignLeft)

        right_lay.addSpacing(4)
        switch_row = QHBoxLayout()
        switch_row.setSpacing(6)
        switch_lbl = QLabel(tr("Need deeper review?"))
        switch_lbl.setObjectName("Dim")
        switch_lbl.setStyleSheet("font-size: 11px;")
        switch_lbl.setWordWrap(True)
        switch_row.addWidget(switch_lbl)
        self._btn_switch_analyze = QPushButton(tr("Open Analyze →"))
        self._btn_switch_analyze.setObjectName("LinkButton")
        self._btn_switch_analyze.setCursor(Qt.PointingHandCursor)
        self._btn_switch_analyze.setStyleSheet(
            "padding: 0px; font-size: 11px; font-family: 'JetBrains Mono';"
        )
        self._btn_switch_analyze.clicked.connect(
            lambda: self.navigate_to.emit("Analyze")
        )
        switch_row.addWidget(self._btn_switch_analyze)
        switch_row.addStretch()
        right_lay.addLayout(switch_row)

        right_panel.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Maximum)
        body.addWidget(right_panel, stretch=3, alignment=Qt.AlignTop)
        self._left_panel = left_panel
        self._right_panel = right_panel

        # Both panels are top-aligned and content-sized: Will Clean keeps its
        # own height when the explanation expands the Safe Categories panel.
        main_lay.addLayout(body)
        main_lay.addStretch()

        scroll.setWidget(content)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        outer.addWidget(scroll, stretch=1)
        self._apply_quick_cleanup_styles()

    def _apply_quick_cleanup_styles(self):
        p = get_palette()
        header_border = p.get("border", "#213028")
        for frame in (self._left_hdr_frame, self._right_hdr_frame):
            frame.setStyleSheet(
                "background: transparent; border: none;"
            )
        sep_qss = f"background: {header_border}; border: none;"
        self._left_hdr_sep.setStyleSheet(sep_qss)
        self._right_hdr_sep.setStyleSheet(sep_qss)
        self._exp_panel.setStyleSheet(
            f"background: {p.get('panel_alt', '#18241e')};"
            f"border: none;"
        )
        self._btn_rescan.setStyleSheet(
            "QPushButton {"
            f"background: {p.get('panel_alt', '#18241e')};"
            f"border: 1px solid {p.get('border_alt', '#2b3d33')};"
            f"color: {p.get('text', '#d6e2da')};"
            "padding: 7px 14px; font-size: 12px; font-weight: 500; min-height: 28px; border-radius: 2px;"
            "}"
            "QPushButton:hover {"
            f"background: {p.get('panel_hover', '#1d2c25')};"
            f"border-color: {p.get('border_hover', '#3a5648')};"
            "}"
            "QPushButton:pressed {"
            f"background: {p.get('tint_bg', '#0f1914')};"
            "}"
            "QPushButton:disabled {"
            f"background: {p.get('bg_deep', '#080d0a')};"
            f"border-color: {p.get('border', '#213028')};"
            f"color: {p.get('text_faint', '#57685e')};"
            "}"
        )

    # ── Auto-scan ─────────────────────────────────────────────────

    def showEvent(self, event):
        super().showEvent(event)
        self.refresh_recycle_bin()
        if self._state == _IDLE:
            self._start_scan()

    # ── Scan lifecycle ────────────────────────────────────────────

    def _advance_revision(self):
        self._invalidated.set()
        self._invalidated = threading.Event()
        self._revision += 1

    def _active_sender(self, worker):
        # Bound slots keep delivery on the GUI thread. Retiring a worker
        # cannot retract the signals it already queued on that thread.
        source = self.sender()
        return (source is None or
                (source is worker and source.quick_revision == self._revision))

    def invalidate_after_cleanup(self):
        if self._publishing:
            return
        if self._state == _CLEANING:
            # Stop issuing actions, but let the worker report any actions
            # already completed. Its receipt belongs to the old session.
            self._invalidated.set()
            self._cancel_cleanup()
            return
        self._advance_revision()
        self._permanent_candidates.clear()
        self._btn_permanent.hide()
        if self._state == _DONE:
            return
        self._state = _IDLE
        for row in self._rows:
            row._check.setChecked(False)
            row.set_interactive(False)
        self._btn_clean.setEnabled(False)
        self._btn_clean.setText(tr("Analysis only"))
        self._btn_rescan.setEnabled(True)
        self._subtitle_lbl.setText(tr("Scan again before cleaning up"))
        self._update_summary()

    def _publish(self, result):
        self._publishing = True
        try:
            self.cleanup_finished.emit(result)
        finally:
            self._publishing = False

    def _start_scan(self):
        if self._state == _CLEANING:
            return
        from app.services.workers import retire_worker
        self._advance_revision()
        self._run_id = uuid.uuid4().hex
        retire_worker(self._detector)
        retire_worker(self._scope_worker)
        self._scope_worker = None

        self._state = _SCANNING
        self._scan_errors = []
        self._expanded_index = -1
        self._row_assessments.clear()
        self._clear_rows()
        self._hide_results_panel()

        self._subtitle_lbl.setText(tr("scanning for safe categories…"))
        self._btn_rescan.setEnabled(False)
        self._subtitle_lbl.setToolTip("")
        self._btn_clean.setText(tr("Scanning…"))
        self._btn_clean.setEnabled(False)
        self._sel_badge.setVisible(False)
        self._cat_summary_lbl.setText(tr("// scanning…"))
        self._scan_placeholder.setVisible(True)
        self._empty_lbl.setVisible(False)
        self._reset_explanation()
        self._wc_sub.setText(tr("// scanning"))
        self._right_section_lbl.setText(tr("Will Clean"))
        self._total_hdr.setText(tr("TOTAL RECLAIMABLE"))
        self._total_num.setStyleSheet(
            "font-family: 'JetBrains Mono'; font-size: 32px; font-weight: bold;"
        )
        self._total_num.setText("—")
        self._total_unit.setText("")
        self._info_key_labels["items"].setText(tr("items selected"))
        self._info_key_labels["categories"].setText(tr("categories"))
        self._info_key_labels["duration"].setText(tr("est. duration"))
        for v in self._info_rows.values():
            v.setText("—")
            v.setStyleSheet("font-family: 'JetBrains Mono'; font-size: 12px;")
        self._progress_lbl.setVisible(False)

        self._detector = QuickCleanupDetector(parent=self)
        self._detector.quick_revision = self._revision
        self._detector.category_found.connect(self._on_category_found)
        self._detector.finished.connect(self._on_scan_done)
        self._detector.failed.connect(self._on_scan_failed)
        self._detector.start()

    # ── Recycle Bin ───────────────────────────────────────────────

    def refresh_recycle_bin(self):
        """Show what is sitting in the bin, waiting to actually be freed."""
        from app.services import bin_emptier
        from app.services.recycle_bin import recycle_bin_status

        if bin_emptier.is_emptying():
            # Querying mid-empty returns a number that is already wrong, and
            # showing a falling count invites a second click on a button that
            # is doing the thing already.
            self._bin_lbl.setText(tr("Emptying Recycle Bin…"))
            self._btn_empty_bin.setEnabled(False)
            self._bin_note.setVisible(False)
            return

        size_bytes, items = recycle_bin_status()
        self._bin_bytes = size_bytes
        has_content = size_bytes > 0 or items > 0
        self._bin_lbl.setText(
            tr("{size} · {n:,} items", size=_format_size(size_bytes), n=items)
            if has_content else tr("Empty"))
        unavailable = cleanup_unavailable("empty_bin")
        self._btn_empty_bin.setEnabled(has_content and not unavailable)
        self._btn_empty_bin.setToolTip(unavailable)
        # The nudge only makes sense when there is something to reclaim.
        self._bin_note.setVisible(has_content)

    def _on_empty_recycle_bin(self):
        from PySide6.QtWidgets import QMessageBox
        from app.services import bin_emptier
        from app.services.recycle_bin import recycle_bin_status

        if bin_emptier.is_emptying() or cleanup_unavailable("empty_bin"):
            return

        size_bytes, items = recycle_bin_status()
        if not (size_bytes or items):
            self.refresh_recycle_bin()
            return
        # Emptying the whole bin requires confirmation and defaults to No.
        reply = QMessageBox.question(
            self, tr("Empty Recycle Bin"),
            tr("Permanently delete all {n:,} items in the Recycle Bin and "
               "free {size}?\n\n"
               "This empties the whole Recycle Bin — including anything you "
               "deleted yourself, not only what Podbye moved there. It cannot "
               "be undone.",
               n=items, size=_format_size(size_bytes)),
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        )
        if reply != QMessageBox.Yes:
            return
        # Off the UI thread, and owned by the service rather than by this
        # widget: a language change or a screen swap must not be able to end a
        # shell call that is midway through deleting files.
        bin_emptier.start()
        self.refresh_recycle_bin()
        self._update_summary()

    # ── Background work ───────────────────────────────────────────

    def _on_bin_emptied(self, ok: bool, message: str):
        """Signalled by the service, possibly on a screen that did not start it."""
        self.refresh_recycle_bin()
        self._update_summary()
        if not ok:
            from PySide6.QtWidgets import QMessageBox
            QMessageBox.warning(self, tr("Empty Recycle Bin"), message)

    def busy_reason(self) -> str:
        """Why this screen must not be torn down right now, or "".

        A deletion in flight is the important case: rebuilding the shell for a
        language change destroys this screen, and with it the running
        CleanupWorker — which crashes the process outright.
        """
        from app.services import bin_emptier
        reason = bin_emptier.busy_reason()
        if reason:
            return reason
        if self._worker is not None and self._worker.isRunning():
            return tr("a cleanup is removing files")
        if self._scope_worker is not None and self._scope_worker.isRunning():
            return tr("a cleanup is being checked")
        if self._detector is not None and self._detector.isRunning():
            return tr("a quick scan is running")
        return ""

    def stop_background_work(self, timeout_ms: int = 3000) -> bool:
        from app.services import bin_emptier
        from app.services.workers import stop_all

        # No timeout, and before the others. timeout_ms is a cancellation
        # budget - stop, or be cut loose from your parent - and neither half
        # of that is available for a shell call with no cancel handle. Cutting
        # this one loose is the crash, not the escape from it.
        self._advance_revision()
        bin_emptier.wait()
        return stop_all(self._worker, self._detector, self._scope_worker, timeout_ms=timeout_ms)

    def _clear_rows(self):
        # hide(), not setParent(None): unparenting stops the outgoing row
        # painting over the new list, but it also promotes it to a top-level
        # *window* — the same pattern in the Startups list put a row on screen
        # as a blank 200x64 frame. Hiding stops the paint and keeps it a child
        # until the deferred delete runs.
        for sep in self._sep_frames:
            sep.hide()
            sep.deleteLater()
        for row in self._rows:
            row.hide()
            row.deleteLater()
        self._rows.clear()
        self._sep_frames.clear()
        self._reset_explanation()

    def _hide_results_panel(self):
        self._permanent_candidates.clear()
        self._btn_permanent.hide()
        self._breakdown_sep.setVisible(False)
        self._breakdown_hdr.setVisible(False)
        self._breakdown_container.setVisible(False)
        self._recovery_lbl.setVisible(False)
        while self._breakdown_layout.count():
            item = self._breakdown_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.hide()   # hide, then delete — never unparent a live widget
                widget.deleteLater()

    # ── Category arrival ──────────────────────────────────────────

    def _on_category_found(self, cat: QuickCleanupCategory):
        if not self._active_sender(self._detector):
            return
        self._scan_placeholder.setVisible(False)
        idx = len(self._rows)

        row = _CategoryRow(cat, self._on_checkbox_changed, parent=self._rows_widget)
        row.clicked.connect(lambda i=idx: self._on_row_clicked(i))
        self._rows_layout.addWidget(row)
        self._rows.append(row)

        self._update_summary()

    # ── Explanation toggle ────────────────────────────────────────

    def _reset_explanation(self):
        """Collapse the explanation so Safe Categories ends after the last row."""
        self._exp_panel.hide()

    def _populate_explanation(self, idx: int):
        """Fill the details panel for row *idx* from that row's current state.

        Split out of _on_row_clicked because the same panel has to be rebuilt
        when the cleanup finishes: a panel opened while files were still moving
        shows the category explanation, and once there is a result to report it
        must become that result rather than sit there stale.
        """
        cat = self._rows[idx].category
        self._exp_name_lbl.setText(f"· {tr(cat.label)}")
        assessment = self._rows[idx].assessment
        if self._state == _DONE and assessment is not None:
            self._exp_hdr_lbl.setText(tr("WHAT HAPPENED & HOW TO FINISH"))
            self._exp_text_lbl.setText(assessment.explanation_text)
            # Result explanations carry why + step-by-step actions, so give
            # them room to show without hiding the steps below the fold. Fixed,
            # not content-sized: a long error must scroll inside the panel and
            # never push the panel taller, which would move the rows above it.
            self._exp_scroll.setFixedHeight(150)
            self._exp_panel.setFixedHeight(204)
        else:
            self._exp_hdr_lbl.setText(tr("EXPLANATION"))
            text = tr(_EXPLANATIONS.get(cat.key, _EXPLANATION_FALLBACK))
            if cat.excluded_counts:
                from app.i18n import cleanup_reason
                text += "\n" + tr("Excluded files: {n:,} · {size}",
                                  n=sum(cat.excluded_counts.values()),
                                  size=_format_size(cat.excluded_bytes))
                text += "\n" + " · ".join(f"{cleanup_reason(k)} ({v:,})"
                                          for k, v in sorted(cat.excluded_counts.items()))
            self._exp_text_lbl.setText(text)
            self._exp_scroll.setFixedHeight(72)
            self._exp_panel.setFixedHeight(126)
        self._exp_text_lbl.setStyleSheet("font-size: 12px; line-height: 1.5;")
        self._exp_panel.show()

    def _on_row_clicked(self, idx: int):
        # Reading is not writing. Cleanup used to refuse to open an
        # explanation while it ran, which is exactly when someone wants to
        # know what is being moved — and the selection it was protecting is
        # already locked by the checkboxes being disabled.
        if self._expanded_index == idx:
            # Deselect — explanation section reverts to its inactive state.
            self._rows[idx].set_expanded(False)
            self._expanded_index = -1
            self._reset_explanation()
            return

        # Deselect previous, select new — populate the explanation in place.
        if self._expanded_index >= 0:
            self._rows[self._expanded_index].set_expanded(False)
        self._rows[idx].set_expanded(True)
        self._populate_explanation(idx)
        self._expanded_index = idx

    # ── Scan done ─────────────────────────────────────────────────

    def _sync_panel_heights(self):
        """Equalise the two containers at their no-explanation height.

        Both panels start at the same height; selecting a category expands
        only Safe Categories above this baseline — Will Clean stays put."""
        if not hasattr(self, "_left_panel"):
            return
        self._left_panel.setMinimumHeight(0)
        self._right_panel.setMinimumHeight(0)
        base = max(
            self._left_panel.sizeHint().height(),
            self._right_panel.sizeHint().height(),
        )
        self._left_panel.setMinimumHeight(base)
        self._right_panel.setMinimumHeight(base)

    def _on_scan_failed(self, message: str):
        if not self._active_sender(self._detector):
            return
        self._scan_errors.append(message)

    def _on_scan_done(self):
        if not self._active_sender(self._detector):
            return
        self._state = _READY
        if getattr(self, "_scan_errors", []):
            self._scan_placeholder.setVisible(False)
            self._subtitle_lbl.setText(tr("Quick scan incomplete · some categories could not be checked. Rescan to retry."))
            self._subtitle_lbl.setToolTip("\n".join(self._scan_errors))
            self._btn_rescan.setEnabled(True)
            if self._rows:
                self._update_summary()
            else:
                self._btn_clean.setEnabled(False)
                self._btn_clean.setText(tr("Scan failed"))
                self._cat_summary_lbl.setText(tr("Scan failed"))
                self._wc_sub.setText(tr("Scan failed"))
            return

        if not self._rows:
            self._scan_placeholder.setVisible(False)
            self._empty_lbl.setVisible(True)
            self._subtitle_lbl.setText(tr("no reclaimable categories found"))
            self._btn_clean.setText(tr("Nothing to clean"))
            self._btn_clean.setEnabled(False)
            self._btn_rescan.setEnabled(True)
            self._wc_sub.setText(tr("// empty"))
            self._cat_summary_lbl.setText(tr("// empty"))
            self._total_num.setText("0")
            self._total_unit.setText("MB")
            QTimer.singleShot(0, self, self._sync_panel_heights)
            return

        self._subtitle_lbl.setText(tr("Click a category to learn more"))
        self._btn_rescan.setEnabled(True)
        self._update_summary()
        QTimer.singleShot(0, self, self._sync_panel_heights)

    # ── Summary ───────────────────────────────────────────────────

    def _on_checkbox_changed(self):
        if self._state in (_CLEANING, _DONE):
            return
        self._update_summary()

    def _update_summary(self):
        if self._state == _DONE:
            return  # bin notifications must not replace outcomes with scan estimates
        unavailable = cleanup_unavailable("recycle", "temp_file")
        selected = [] if unavailable else [r for r in self._rows if r.is_checked]
        total_bytes = sum(r.category.size_bytes for r in selected)
        total_items = len({p for r in selected for p in r.category.paths})
        n_sel, n_total = len(selected), len(self._rows)

        self._sel_badge.set_badge(
            tr("{n} of {total} selected", n=n_sel, total=n_total), "status")
        self._sel_badge.setVisible(n_total > 0)
        size_str = _format_size(total_bytes) if selected else "0 MB"
        self._cat_summary_lbl.setText(tr("// {n} selected · {size} ready",
                                         n=n_sel, size=size_str))

        num_str, unit_str = split_size(total_bytes)
        self._total_num.setText(num_str)
        self._total_unit.setText(unit_str)

        self._info_rows["items"].setText(f"{total_items:,}")
        self._info_rows["categories"].setText(tr("{n} of {total}", n=n_sel, total=n_total))

        if total_items > 0:
            est = max(1, total_items // 1500)
            self._info_rows["duration"].setText(
                f"~ {est}s" if est < 60 else f"~ {est // 60}m {est % 60}s"
            )
        else:
            self._info_rows["duration"].setText("—")

        self._wc_sub.setText(tr("// scanning") if self._state == _SCANNING else "// summary")

        from app.services import bin_emptier
        if bin_emptier.is_emptying() and self._state == _READY:
            # Refusing on click is the guard; this is so the button does not
            # invite the click in the first place.
            self._btn_clean.setText(tr("Emptying Recycle Bin…"))
            self._btn_clean.setEnabled(False)
        elif unavailable and self._state == _READY:
            self._subtitle_lbl.setText(unavailable)
            self._btn_clean.setText(tr("Analysis only"))
            self._btn_clean.setEnabled(False)
        elif selected and self._state == _READY:
            self._btn_clean.setText(tr("Clean {size}").format(size=_format_size(total_bytes)))
            self._btn_clean.setEnabled(True)
        elif self._state == _READY:
            self._btn_clean.setText(tr("Select categories"))
            self._btn_clean.setEnabled(False)

    # ── Cleanup ───────────────────────────────────────────────────

    def _cancel_cleanup(self):
        self._cancel_requested = True
        self._worker.cancel()
        self._btn_clean.setEnabled(False)
        self._btn_clean.setText(tr("Cancelling…"))

    def _on_clean_clicked(self):
        # Same reason as the Findings path: a cleanup recycles files, and the
        # bin cannot be filled and emptied at once without the two counts
        # disagreeing about what is in there.
        from app.services import bin_emptier
        if self._state == _CLEANING:
            self._cancel_cleanup()
            return
        if self._state == _VERIFYING:
            self._cancel_scope_check()
            return
        if (self._state != _READY or bin_emptier.is_emptying()
                or cleanup_unavailable("recycle", "temp_file")):
            return
        if self._analysis_busy():
            self._subtitle_lbl.setText(tr("Scan again before cleaning up"))
            return

        plan = [(row, replace(row.category, paths=list(row.category.paths),
                              scan_scope=dict(row.category.scan_scope)))
                for row in self._rows if row.is_checked]
        all_paths = list(dict.fromkeys(path for _, cat in plan for path in cat.paths))
        if not all_paths:
            return
        # Never re-create S0 at click time. Authority is the selected
        # category's explicit, immutable subset of observed files.
        self._state = _VERIFYING
        self._verify_plan = (plan, all_paths)
        scan_scope = {p: cat.scan_scope.get(p) for _, cat in plan for p in cat.paths}
        self._selection_scopes = [
            {"path": cat.paths[0], "removable_file_paths": list(cat.paths), "risk": cat.risk,
             "rule_id": cat.rule_id, "policy_code": cat.policy_code, "is_dir": False}
            for _, cat in plan
        ]
        for row in self._rows:
            row.set_interactive(False)
        self._btn_rescan.setEnabled(False)
        self._btn_clean.setText(tr("Cancel check"))
        self._btn_clean.setEnabled(True)
        self._progress_lbl.setText(tr("Checking what will be removed…"))
        self._progress_lbl.setVisible(True)
        from app.services.workers import retire_worker
        retire_worker(self._scope_worker)
        self._scope_worker = ScopeCaptureWorker(
            all_paths, scan_scope=scan_scope, selection_scopes=self._selection_scopes)
        self._scope_worker.quick_revision = self._revision
        self._scope_worker.progress.connect(self._on_scope_progress)
        self._scope_worker.captured.connect(self._on_scope_captured)
        self._scope_worker.start()

    def _on_scope_progress(self, entries: int):
        if not self._active_sender(self._scope_worker):
            return
        if self._state == _VERIFYING:
            self._progress_lbl.setText(tr(
                "Checking what will be removed… {n:,} entries checked", n=entries))

    def _cancel_scope_check(self):
        from app.services.workers import stop_worker
        self._advance_revision()
        stop_worker(self._scope_worker)
        self._end_scope_check()

    def _end_scope_check(self):
        """Return from verification to the selection, unchanged."""
        self._state = _READY
        self._progress_lbl.setVisible(False)
        self._btn_rescan.setEnabled(True)
        for row in self._rows:
            row.set_interactive(True)
        self._update_summary()

    def _on_scope_captured(self, approved_scope):
        if not self._active_sender(self._scope_worker):
            return
        from app.services import bin_emptier
        if self._state != _VERIFYING or approved_scope.cancelled:
            return
        plan, all_paths = self._verify_plan
        revision = self._revision
        self._end_scope_check()
        if bin_emptier.is_emptying() or any(row not in self._rows for row, _ in plan):
            return
        files = [f for group in approved_scope.plans.values() for f in group]
        remaining = []
        if approved_scope.reasons and len(plan) == 1 and plan[0][1].key == "user_temp":
            remaining = remaining_temp_selection(approved_scope, self._selection_scopes)
            if remaining:
                row, cat = plan[0]
                all_paths = remaining[0]["cleanup_selected_paths"]
                cat = replace(cat, paths=all_paths, size_bytes=remaining[0]["size_bytes"],
                              file_count=len(all_paths),
                              scan_scope={p: cat.scan_scope.get(p) for p in all_paths})
                plan = [(row, cat)]
                self._selection_scopes = [dict(remaining[0], path=all_paths[0],
                                               removable_file_paths=all_paths)]
        if ((approved_scope.reasons and not remaining) or not files or approved_scope.cloud_paths
                or any(f.risk != "Safe" or f.profile != "temp_file"
                       or f.provider or f.keeper for f in files)
                or {f.path for f in files} != set(all_paths)):
            from app.i18n import cleanup_reason
            self.invalidate_after_cleanup()
            self._subtitle_lbl.setText(tr("The selection has changed. Scan again before cleaning up."))
            details = "\n".join(f"{cleanup_reason(code)}  {path}"
                                for path, code in approved_scope.reasons.items())
            self._subtitle_lbl.setToolTip(details)
            self._progress_lbl.setText(details.split("\n", 1)[0] or tr("Scan again before cleaning up"))
            self._progress_lbl.setVisible(True)
            return
        store = self._settings_store
        if remaining or store is None or store.get("confirm_risky_cleanup", True):
            dialog = QMessageBox(self)
            dialog.setWindowTitle(tr("Confirm Cleanup"))
            dialog.setTextFormat(Qt.PlainText)
            dialog.setText(tr("{n} item(s) · {size} will be sent to the Recycle Bin",
                              n=len(files), size=_format_size(sum(f.size for f in files))))
            info = "\n".join(f"{tr(cat.label)} · {_format_size(cat.size_bytes)}" for _, cat in plan)
            details = "\n".join(all_paths)
            if remaining:
                warning, heading, reasons = temp_exclusions(approved_scope)
                info = "\n".join((warning, info, heading))
                details += "\n\n" + heading + "\n" + "\n".join(reasons)
            dialog.setInformativeText(info)
            dialog.setDetailedText(details)
            move = dialog.addButton(tr("Move to Recycle Bin"), QMessageBox.AcceptRole)
            move.setMinimumWidth(180)
            cancel = dialog.addButton(QMessageBox.Cancel)
            dialog.setDefaultButton(cancel)
            dialog.setEscapeButton(cancel)
            dialog.exec()
            if dialog.clickedButton() is not move:
                return
            if (self._state != _READY or bin_emptier.is_emptying()
                    or any(row not in self._rows for row, _ in plan)):
                return

        if revision != self._revision or self._analysis_busy():
            return
        if remaining:
            row, cat = plan[0]
            row.show_confirmed_files(cat)
            self._update_summary()
        temp_paths = {path for _, cat in plan if cat.key == "user_temp" for path in cat.paths}
        temp_scan_scope = {path: token for _, cat in plan if cat.key == "user_temp"
                           for path, token in cat.scan_scope.items() if path in temp_paths}
        self._state = _CLEANING
        self._cancel_requested = False
        self._cleaning_plan = plan
        self._cleanup_start_time = time.monotonic()

        # An open explanation stays open. Closing it here was the other half
        # of the same refusal: press Clean and the thing you were reading
        # vanished, with no way to bring it back until the run ended.

        self._btn_clean.setEnabled(True)
        self._btn_clean.setText(tr("Cancel"))
        self._btn_rescan.setEnabled(False)
        for row in self._rows:
            row.set_interactive(False)

        total_items = len(all_paths)
        self._progress_lbl.setText(tr("Moving 0 / {total:,}…", total=total_items))
        self._progress_lbl.setVisible(True)
        self._wc_sub.setText(tr("// cleaning"))

        from app.services.workers import retire_worker
        retire_worker(self._worker)
        invalidated = self._invalidated
        self._worker = CleanupWorker(
            paths=all_paths,
            mode=CleanupWorker.MODE_RECYCLE,
            approved_scope=approved_scope,
            session_is_current=lambda: not invalidated.is_set(),
            selection_scopes=self._selection_scopes,
            temp_paths=temp_paths,
            temp_scan_scope=temp_scan_scope,
            parent=self,
        )
        self._worker.quick_revision = self._revision
        self._worker.progress.connect(self._on_cleanup_progress)
        self._worker.finished.connect(self._on_cleanup_done)
        self._worker.start()

    def _on_cleanup_progress(self, done: int, total: int, path: str):
        if not self._active_sender(self._worker):
            return
        if path:
            name = os.path.basename(path) or path
            self._progress_lbl.setText(tr("Moving {done} / {total:,} — {name}",
                                          done=done + 1, total=total, name=name))
        else:
            self._progress_lbl.setText(tr("Finalising… ({n:,} processed)", n=total))

    def _on_cleanup_done(self, result):
        if self._state == _DONE or not self._active_sender(self._worker):
            return
        self._state = _DONE
        self._cleanup_elapsed = time.monotonic() - self._cleanup_start_time
        self._render_result(result)
        self._record_id = ""
        if not self._write_history(result):
            self._progress_lbl.setText(tr("Could not save all cleanup information to History."))
            self._progress_lbl.setVisible(True)
        if self._invalidated.is_set():
            self.invalidate_after_cleanup()
            return
        self._publish(result)
        if self._cancel_requested:
            # Advance after the one outstanding receipt. No permanent retry
            # (or second receipt) can be armed by a cancelled run.
            self.invalidate_after_cleanup()
            return
        self._permanent_candidates = (dict(getattr(result, "permanent_candidates", {}))
                                      if self._record_id else {})
        self._btn_permanent.setVisible(bool(self._permanent_candidates)
                                       and not cleanup_unavailable("permanent_retry", "temp_file"))

    def _render_result(self, result):
        """Show *result*. Called again, merged, after a permanent follow-up."""
        elapsed = self._cleanup_elapsed
        while self._breakdown_layout.count():
            old = self._breakdown_layout.takeAt(0).widget()
            if old is not None:
                old.hide()
                old.deleteLater()

        n_ok  = len(result.succeeded)
        n_in_use = len(result.in_use)
        n_fail = len(result.failed)
        freed = result.total_bytes_freed
        p     = get_palette()
        skipped, refused = _skips_of(result)
        reasons = set(refused.values())
        overall = assess_cleanup_counts(
            succeeded_count=n_ok,
            in_use_count=n_in_use,
            failed_count=n_fail,
            skipped_count=len(skipped),
            not_recyclable_count=len(refused),
            not_recyclable_reason=reasons.pop() if len(reasons) == 1 else "",
            category_label="Quick Cleanup",
            all_recoverable=not getattr(result, "not_recycled", None),
            verification_failed_count=count_verification_failures(
                result.failed, getattr(result, "errors_by_path", {})),
        )

        interrupted = result.cancelled or result.session_changed or bool(result.unattempted)
        if interrupted:
            overall = _interrupted(overall, result, len(result.unattempted))
        self.refresh_recycle_bin()
        self._right_section_lbl.setText(tr("Results"))
        elapsed_str = f"{elapsed:.0f}s" if elapsed < 60 else f"{elapsed / 60:.1f}m"
        self._wc_sub.setText(overall.breakdown_label if interrupted
                             else tr("// done in {elapsed}", elapsed=elapsed_str))

        safe_color = p.get("safe", "#7cc596")
        warn_color = p.get("review", "#d8b46a")
        danger_color = p.get("risk", "#d68a78")
        # Moving to the bin frees nothing until the bin is emptied, and this
        # screen says so a few lines further down. Items deleted permanently
        # are not in the bin, so they are not counted as moved there.
        gone = set(getattr(result, "not_recycled", []) or [])
        sizes = getattr(result, "bytes_by_path", {}) or {}
        gone_bytes = sum(sizes.get(path, 0) for path in gone)
        freed = max(freed - gone_bytes, 0)
        self._total_hdr.setText(tr("MOVED TO RECYCLE BIN"))
        self._total_num.setStyleSheet(
            f"font-family: 'JetBrains Mono'; font-size: 32px; "
            f"font-weight: bold; color: {safe_color};"
        )
        freed_num, freed_unit = split_size(freed)
        self._total_num.setText(freed_num)
        self._total_unit.setText(freed_unit)

        self._info_key_labels["items"].setText(tr("items moved"))
        n_ok = max(n_ok - len(gone), 0)
        self._info_key_labels["categories"].setText(overall.summary_key_label)
        self._info_key_labels["duration"].setText(tr("DURATION") if interrupted else tr("completed in"))

        self._info_rows["items"].setText(f"{n_ok:,}")
        if overall.state == STATE_FAILED:
            self._info_rows["categories"].setStyleSheet(
                f"font-family: 'JetBrains Mono'; font-size: 12px; color: {danger_color};"
            )
            self._info_rows["categories"].setText(overall.summary_value)
        elif overall.state in (STATE_PARTIAL, STATE_IN_USE, STATE_SKIPPED):
            self._info_rows["categories"].setStyleSheet(
                f"font-family: 'JetBrains Mono'; font-size: 12px; color: {warn_color};"
            )
            self._info_rows["categories"].setText(overall.summary_value)
        else:
            self._info_rows["categories"].setStyleSheet(
                f"font-family: 'JetBrains Mono'; font-size: 12px; color: {safe_color};"
            )
            self._info_rows["categories"].setText(overall.summary_value)
        self._info_rows["duration"].setText(elapsed_str)
        self._progress_lbl.setVisible(False)

        # Per-category breakdown, read per path from the worker's result.
        cat_rows: list[tuple] = []
        outcomes = category_outcomes([cat for _, cat in self._cleaning_plan], result)
        for (row, cat), (_, cat_freed, assessment) in zip(self._cleaning_plan, outcomes):
            self._row_assessments[cat.key] = assessment
            cat_rows.append((cat.label, cat_freed, assessment))
            row.show_result(assessment)

        for label, cat_freed, assessment in cat_rows:
            b_row = QHBoxLayout()
            b_row.setSpacing(6)

            dot = QLabel("●")
            if assessment.state == STATE_FAILED:
                dot.setStyleSheet(f"font-size: 9px; color: {danger_color};")
            elif assessment.state in (STATE_PARTIAL, STATE_IN_USE, STATE_SKIPPED):
                dot.setStyleSheet(f"font-size: 9px; color: {warn_color};")
            else:
                dot.setStyleSheet(f"font-size: 9px; color: {safe_color};")
            dot.setFixedWidth(12)
            b_row.addWidget(dot)

            name_lbl = QLabel(label)
            name_lbl.setStyleSheet("font-size: 11px;")
            name_lbl.setWordWrap(True)
            b_row.addWidget(name_lbl, stretch=1)

            freed_lbl = QLabel(_format_size(cat_freed) if cat_freed > 0 else "—")
            freed_lbl.setStyleSheet(
                f"font-family: 'JetBrains Mono'; font-size: 11px; color: {safe_color};"
            )
            freed_lbl.setAlignment(Qt.AlignRight)
            b_row.addWidget(freed_lbl)

            status_lbl = QLabel(assessment.breakdown_label)
            status_lbl.setWordWrap(True)
            if assessment.state == STATE_FAILED:
                status_lbl.setStyleSheet(f"font-size: 10px; color: {danger_color};")
            elif assessment.state in (STATE_PARTIAL, STATE_IN_USE, STATE_SKIPPED):
                status_lbl.setStyleSheet(f"font-size: 10px; color: {warn_color};")
            else:
                status_lbl.setStyleSheet(f"font-size: 10px; color: {safe_color};")
            b_row.addWidget(status_lbl)

            container = QWidget()
            container.setLayout(b_row)
            self._breakdown_layout.addWidget(container)

        self._breakdown_sep.setVisible(True)
        self._breakdown_hdr.setVisible(True)
        self._breakdown_container.setVisible(True)
        # Only a promise the result supports: nothing removed for good.
        self._recovery_lbl.setVisible(
            bool(result.succeeded) and not getattr(result, "not_recycled", None))

        # A panel opened during the run is showing the category explanation.
        # Now that the row carries a result, rebuild it in place rather than
        # leaving the user reading what was true before the cleanup started.
        if self._expanded_index >= 0:
            self._populate_explanation(self._expanded_index)

        self._btn_clean.setText(tr("Cleanup cancelled") if result.cancelled
                                else self._completion_label(overall.state))
        self._btn_clean.setEnabled(False)
        self._btn_rescan.setEnabled(True)

        n_cleaned = sum(1 for _, _, assessment in cat_rows if assessment.state == STATE_SUCCESS)
        if interrupted:
            self._subtitle_lbl.setText(overall.explanation_text.splitlines()[0])
        elif overall.state in (STATE_PARTIAL, STATE_IN_USE) and n_in_use:
            self._subtitle_lbl.setText(tr(
                "{cleaned} categories cleaned · {locked} files still in use — "
                "steps to finish are shown below",
                cleaned=n_cleaned, locked=n_in_use))
        elif overall.state in (STATE_PARTIAL, STATE_FAILED):
            self._subtitle_lbl.setText(tr(
                "{cleaned} categories cleaned · some items need attention — "
                "details are shown below", cleaned=n_cleaned))
        else:
            self._subtitle_lbl.setText(tr(
                "{cleaned} categories cleaned · {size} moved to the Recycle Bin",
                cleaned=n_cleaned, size=_format_size(freed)))
        self._sel_badge.setVisible(False)

        self._cat_summary_lbl.setText(overall.breakdown_label if interrupted else tr(
            "{cleaned} categories cleaned · {size} moved to the Recycle Bin",
            cleaned=n_cleaned, size=_format_size(freed)))

        # Proactively surface WHY a category didn't fully clean and HOW to fix
        # it. A beginner won't know to click a row to find the "close the
        # browser" guidance, so auto-expand the first category needing
        # attention and reveal its result explanation in place.
        attention_states = (STATE_PARTIAL, STATE_IN_USE, STATE_FAILED, STATE_SKIPPED)
        attention_idx = next(
            (i for i, r in enumerate(self._rows)
             if r.assessment is not None and r.assessment.state in attention_states),
            -1,
        )
        if attention_idx >= 0 and attention_idx != self._expanded_index:
            self._on_row_clicked(attention_idx)
        if gone:
            self._progress_lbl.setText(tr("{count} item(s) · {size} permanently deleted",
                                          count=len(gone), size=_format_size(gone_bytes)))
            self._progress_lbl.setVisible(True)

    def _review_permanent(self):
        from app.screens.permanent_cleanup import PermanentCleanupDialog, permanent_result_summary
        from app.services import bin_emptier

        if (self._state != _DONE or not self._permanent_candidates or not self._record_id
                or bin_emptier.is_emptying() or self._analysis_busy()
                or cleanup_unavailable("permanent_retry", "temp_file")):
            return
        if self._worker is not None:
            self._worker.wait()
        invalidated = self._invalidated
        dialog = PermanentCleanupDialog(
            self._permanent_candidates, session_id="quick_cleanup", parent=self,
            session_is_current=lambda: not invalidated.is_set(),
            follow_up_of=self._record_id, run_id=self._run_id,
        )
        dialog.exec()
        retry = dialog.result
        history_saved = dialog.history_saved
        dialog.deleteLater()
        if retry is None:
            return
        self._permanent_candidates.clear()
        self._btn_permanent.hide()
        from app.services.cleanup_engine import merge_permanent_followup
        self._publish(retry)
        self._last_result = merge_permanent_followup(self._last_result, retry)
        self._render_result(self._last_result)
        self.refresh_recycle_bin()
        notes = [self._progress_lbl.full_text()] if self._progress_lbl.isVisible() else []
        notes.append(permanent_result_summary(retry))
        if not history_saved:
            notes.append(tr("Could not save all cleanup information to History."))
        self._progress_lbl.setText("\n".join(notes))
        self._progress_lbl.setVisible(True)

    @staticmethod
    def _completion_label(state: str) -> str:
        """What to call the outcome on the button.

        "Complete" is reserved for a run that left nothing to deal with.
        Anything in use, failed or skipped is finished, not complete — the
        screen prints steps still to carry out directly below this button, and
        calling that state complete makes the user resolve the contradiction.

        "Already clean" belongs with success: there was nothing to do and
        nothing was left undone.
        """
        if state in (STATE_SUCCESS, STATE_ALREADY_CLEAN):
            return tr("Cleanup complete")
        return tr("Cleanup finished")

    def _write_history(self, result) -> bool:
        self._last_result = result
        try:
            from app.state.session_store import new_cleanup_record_id, save_cleanup_record
            items = history_items([cat for _, cat in self._cleaning_plan],
                                  result)
            record_id = new_cleanup_record_id()
            saved = save_cleanup_record(
                session_id="quick_cleanup",
                items=items,
                result=result,
                mode=CleanupWorker.MODE_RECYCLE,
                record_id=record_id, run_id=self._run_id,
            )
            self._record_id = record_id if saved else ""
            return saved
        except Exception:
            return False

    # ── Theme ─────────────────────────────────────────────────────

    def _on_theme_changed(self, _key: str = ""):
        if not hasattr(self, "_breakdown_sep"):
            return
        p = get_palette()
        safe_color   = p.get("safe",   "#7cc596")
        border_color = p.get("border", "#213028")

        check_qss = (
            f"font-size: 11px; color: {safe_color}; background: transparent; border: none;"
        )
        for c in self._theme_checks:
            c.setStyleSheet(check_qss)

        sep_qss = f"background: {border_color};"
        for sep in self._sep_frames:
            sep.setStyleSheet(sep_qss)
        self._breakdown_sep.setStyleSheet(sep_qss)
        for row in self._rows:
            row._apply_state_style()
        self._apply_quick_cleanup_styles()
