"""Quick Cleanup screen — real browser/temp/cache detection and Recycle Bin cleanup."""
from __future__ import annotations

import os
import time
from dataclasses import replace

from PySide6.QtCore import Qt, Signal, QTimer
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import (
    QCheckBox, QFrame, QHBoxLayout, QLabel, QMessageBox, QPushButton,
    QScrollArea, QSizePolicy, QVBoxLayout, QWidget,
)

from app.models.finding import _format_size, split_size
from app.widgets.controls import ElidedLabel, style_container, TacticalCheckBox
from app.services.cleanup_engine import (
    CleanupWorker, ScopeCaptureWorker, capture_cleanup_scope_inline,
    count_verification_failures)
from app.services.cleanup_result_classifier import (
    STATE_ALREADY_CLEAN,
    STATE_FAILED,
    STATE_IN_USE,
    STATE_NOT_RECYCLABLE,
    STATE_PARTIAL,
    STATE_SUCCESS,
    CleanupAssessment,
    assess_cleanup_counts,
    kept_on_disk_text,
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
    "user_temp": (
        "Temporary files that Windows and applications leave behind — partial "
        "downloads, installer scratch space and app buffers. Only items nothing "
        "has touched for at least a week are included, so work still in "
        "progress is left alone. A file that is still in use simply stays where "
        "it is."
    ),
    "browser_cache": (
        "Web assets your browser downloaded and stored locally so pages load faster "
        "on repeat visits. Clearing the cache does not affect bookmarks, saved "
        "passwords, cookies, or browsing history. Your browser will simply "
        "re-download assets as you browse, and the cache will rebuild over time."
    ),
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
        self._check.setChecked(True)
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

        self._sub_lbl = ElidedLabel(cat.subtitle, mode=Qt.ElideMiddle)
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
        return self._check.isChecked()

    @property
    def category(self) -> QuickCleanupCategory:
        return self._cat

    @property
    def assessment(self) -> CleanupAssessment | None:
        return self._assessment

    def set_interactive(self, enabled: bool):
        self._check.setEnabled(enabled)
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

        if assessment.state not in (STATE_PARTIAL, STATE_IN_USE, STATE_FAILED):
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
        elif assessment.state in (STATE_PARTIAL, STATE_IN_USE):
            self._name_lbl.setStyleSheet(f"font-size: 13px; font-weight: bold; color: {warn};")
        else:
            self._name_lbl.setStyleSheet(f"font-size: 13px; font-weight: bold; color: {dim};")


# ── Screen ────────────────────────────────────────────────────────


def _skips_of(result) -> tuple:
    """(skipped paths, {path: not-recyclable reason}) from a CleanupResult."""
    skipped = (set(result.skipped_protected)
               | set(getattr(result, "skipped_kept", []) or [])
               | set(getattr(result, "skipped_cloud", []) or []))
    refused = dict(getattr(result, "skipped_not_recyclable", {}) or {})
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
        + list(getattr(result, "unattempted", []))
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


def _capacity_note(sizes: dict) -> str:
    """What to expect when *sizes* ({path: bytes}) fit the bin only in turns."""
    from app.models.detail_actions import (
        TOGETHER_TOO_LARGE, in_turns_text, together_outlook)
    outlook = together_outlook([
        {"path": path, "size_bytes": size, "is_dir": os.path.isdir(path)}
        for path, size in sizes.items()])
    return in_turns_text(outlook) if outlook.fit == TOGETHER_TOO_LARGE else ""


def category_outcomes(categories: list, result, sizes: dict | None = None) -> list:
    """[(category, bytes_moved, assessment)] for each cleaned category.

    *sizes* is what was measured for each item, to say how big the ones that
    stayed are.

    Everything is read per path from the worker's result. The bytes used to
    be the run's total split by item count, and the assessment was built
    without the skips - so a category whose every item was protected, kept
    or refused by the bin read "already clean".
    """
    succeeded_set = set(result.succeeded)
    in_use_set = set(result.in_use)
    failed_set = set(result.failed)
    uncertain = (set(getattr(result, "unverified", ()))
                 | set(getattr(result, "mismatched", ())))
    mismatched_set = set(getattr(result, "mismatched", ()))
    pending = set(getattr(result, "unattempted", ()))
    skipped, refused = _skips_of(result)
    moved_by_path = getattr(result, "bytes_by_path", {}) or {}
    gone = set(getattr(result, "not_recycled", []) or [])
    assigned = _category_result_paths(categories, result)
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
            # Mismatches have their own line; only other uncertain items here.
            unverified=not (uncertain - mismatched_set).isdisjoint(paths),
            unattempted_count=len(pending.intersection(paths)),
            verification_failed_count=count_verification_failures(
                [p for p in paths if p in failed_set], getattr(result, "errors_by_path", {})),
            mismatched_count=sum(1 for p in paths if p in mismatched_set),
        )
        if stayed := kept_on_disk_text(cat_refused, sizes or {}):
            assessment.explanation_text += "\n\n" + stayed
        out.append((cat, sum(moved_by_path.get(p, 0) for p in cat_ok), assessment))
    return out


def _history_category_totals(categories: list, result) -> list[dict]:
    """Keep one row per cleaned category, credited with its successful receipts."""
    assigned = _category_result_paths(categories, result)
    succeeded = set(result.succeeded)
    moved_by_path = getattr(result, "bytes_by_path", {}) or {}
    totals = []
    for cat in categories:
        paths = [path for path in assigned[cat.key] if path in succeeded]
        if paths:
            totals.append({"category": cat.label, "count": len(paths),
                           "size": sum(moved_by_path.get(path, 0) for path in paths)})
    return totals

class QuickCleanupScreen(QWidget):
    navigate_to = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._state = _IDLE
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
        bin_emptier.signaller().measured.connect(self._on_bin_measured)
        self._scan_state = None
        self._bin_known: tuple[int, int] | None = None      # bytes, items
        self._empty_asked = False       # the button waits for a fresh number
        self._bin_timer = QTimer(self)
        self._bin_timer.setInterval(500)
        self._bin_timer.timeout.connect(self._update_bin_button)

    def set_settings_store(self, store):
        self._settings_store = store

    def set_scan_state(self, state):
        self._scan_state = state

    def _confirmations_off(self) -> bool:
        """The user's choice only; never changed here."""
        store = self._settings_store
        return store is not None and not store.get("confirm_risky_cleanup", True)

    def _update_replacement_note(self):
        note = getattr(self, "_replacement_note", None)
        if note is None:
            return
        note.setVisible(self._state in (_READY, _VERIFYING, _CLEANING)
                        and self._confirmations_off()
                        and any(r.is_checked for r in self._rows))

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
        sh = SectionHeader(tr("Safe Categories"))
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
        # Non-blocking disclosure for when confirmations are off and no
        # dialog will say it. The confirmation dialog carries it otherwise.
        self._replacement_note = QLabel(tr(
            "If another program replaces a file during cleanup, Windows may "
            "recycle the replacement instead. Check the Recycle Bin before "
            "emptying it."))
        self._replacement_note.setObjectName("Dim")
        self._replacement_note.setStyleSheet("font-size: 11px;")
        self._replacement_note.setWordWrap(True)
        self._replacement_note.setVisible(False)
        right_lay.addWidget(self._replacement_note)
        self._progress_lbl = ElidedLabel()
        self._progress_lbl.setObjectName("Dim")
        self._progress_lbl.setStyleSheet("font-family: 'JetBrains Mono'; font-size: 11px;")
        self._progress_lbl.setVisible(False)
        right_lay.addWidget(self._progress_lbl)
        self._permanent_candidates = {}
        self._item_sizes: dict = {}
        self._btn_permanent = QPushButton(tr("Delete permanently…"))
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
            # Only the tick is pinned to the top. Aligning the whole row
            # gave it its one-line height instead of the height its wrapped
            # text needs: the French guarantee lost its last line.
            check_dot = QLabel("✓")
            check_dot.setStyleSheet(
                f"font-size: 11px; color: {get_palette().get('safe', '#7cc596')}; "
                "background: transparent; border: none;"
            )
            check_dot.setFixedWidth(14)
            self._theme_checks.append(check_dot)
            g_row.addWidget(check_dot, 0, Qt.AlignTop)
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
        self._update_replacement_note()  # the setting may have changed in Settings
        if self._state == _IDLE:
            self._start_scan()

    # ── Scan lifecycle ────────────────────────────────────────────

    def _start_scan(self):
        if self._detector and self._detector.isRunning():
            self._detector.cancel()
            self._detector.wait(2000)

        self._state = _SCANNING
        self._scan_errors = []
        self._expanded_index = -1
        self._row_assessments.clear()
        self._clear_rows()
        self._hide_results_panel()

        self._subtitle_lbl.setText(tr("scanning for safe categories…"))
        self._btn_rescan.setEnabled(False)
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
        self._detector.category_found.connect(self._on_category_found)
        self._detector.finished.connect(self._on_scan_done)
        self._detector.failed.connect(self._on_scan_failed)
        self._detector.start()

    # ── Recycle Bin ───────────────────────────────────────────────

    def refresh_recycle_bin(self):
        """Show what is sitting in the bin, waiting to actually be freed."""
        from app.services import bin_emptier

        if bin_emptier.is_emptying():
            # Querying mid-empty returns a number that is already wrong, and
            # showing a falling count invites a second click on a button that
            # is doing the thing already.
            self._bin_known = None
            self._bin_lbl.setText(tr("Emptying Recycle Bin…"))
        else:
            if self._bin_known is None:
                self._bin_lbl.setText(tr("Checking the Recycle Bin…"))
            bin_emptier.measure()
        self._update_bin_button()

    def _on_bin_measured(self, status):
        from app.services import bin_emptier
        if bin_emptier.is_emptying():
            return
        self._bin_known = size_bytes, items = status
        self._bin_lbl.setText(
            tr("{size} · {n:,} items", size=_format_size(size_bytes), n=items)
            if size_bytes > 0 or items > 0 else tr("Empty"))
        self._update_bin_button()
        if self._empty_asked:
            self._empty_asked = False
            self._update_bin_button()
            self._confirm_empty(size_bytes, items)

    def _bin_blocked(self) -> str:
        """Why the bin must not be emptied right now, or ""."""
        if (self._state in (_VERIFYING, _CLEANING)
                or self._worker is not None and self._worker.isRunning()):
            return tr("You can empty the Recycle Bin when the cleanup is finished.")
        if self._scan_state is not None and (
                self._scan_state.is_analysis_active
                or self._scan_state.current_phase == "duplicates"):
            return tr("You can empty the Recycle Bin when the analysis is finished.")
        return ""

    def _update_bin_button(self):
        from app.services import bin_emptier
        blocked = self._bin_blocked()
        has_content = bool(self._bin_known and any(self._bin_known))
        self._btn_empty_bin.setEnabled(
            has_content and not blocked and not self._empty_asked
            and not bin_emptier.is_emptying())
        # The nudge only makes sense when there is something to reclaim.
        self._bin_note.setText(blocked or tr(
            "Cleaning moves files here, which does not free disk space on "
            "its own. Emptying the bin is what gives the space back — and "
            "it cannot be undone."))
        self._bin_note.setVisible(has_content)
        # Looks again until the other work is over; it ends on other screens.
        if blocked and self.isVisible():
            self._bin_timer.start()
        else:
            self._bin_timer.stop()

    def _on_empty_recycle_bin(self):
        """Ask for a fresh number first: the question must name what is lost."""
        from app.services import bin_emptier

        if bin_emptier.is_emptying() or self._bin_blocked() or self._empty_asked:
            return
        self._empty_asked = True
        self._bin_lbl.setText(tr("Checking the Recycle Bin…"))
        self._update_bin_button()
        bin_emptier.measure()

    def _confirm_empty(self, size_bytes: int, items: int):
        from PySide6.QtWidgets import QMessageBox
        from app.services import bin_emptier

        # The answer can take a while. Do not ask over another screen.
        if not (size_bytes or items) or self._bin_blocked() or not self.isVisible():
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
        if reply != QMessageBox.Yes or self._bin_blocked():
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
        self._bin_known = None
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
            self._exp_text_lbl.setText(tr(_EXPLANATIONS.get(cat.key, _EXPLANATION_FALLBACK)))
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
        self._scan_errors.append(message)

    def _on_scan_done(self):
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

        self._subtitle_lbl.setText(tr("Click a category to learn more · safe categories only"))
        self._btn_rescan.setEnabled(True)
        self._update_summary()
        QTimer.singleShot(0, self, self._sync_panel_heights)

    # ── Summary ───────────────────────────────────────────────────

    def _on_checkbox_changed(self):
        if self._state in (_CLEANING, _DONE):
            return
        self._update_summary()

    def _update_summary(self):
        self._update_replacement_note()
        if self._state == _DONE:
            return  # bin notifications must not replace outcomes with scan estimates
        selected = [r for r in self._rows if r.is_checked]
        total_bytes = sum(r.category.size_bytes for r in selected)
        # Files, as each row counts them: the folders that hold them are fewer.
        total_items = sum(r.category.file_count for r in selected)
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

        self._wc_sub.setText(tr("// scanning") if self._state == _SCANNING
                             else tr("// summary"))

        from app.services import bin_emptier
        if bin_emptier.is_emptying() and self._state == _READY:
            # Refusing on click is the guard; this is so the button does not
            # invite the click in the first place.
            self._btn_clean.setText(tr("Emptying Recycle Bin…"))
            self._btn_clean.setEnabled(False)
        elif selected and self._state == _READY:
            self._btn_clean.setText(tr("Clean {size}").format(size=_format_size(total_bytes)))
            self._btn_clean.setEnabled(True)
        elif self._state == _READY:
            self._btn_clean.setText(tr("Select categories"))
            self._btn_clean.setEnabled(False)

    # ── Cleanup ───────────────────────────────────────────────────

    def _on_clean_clicked(self):
        # Same reason as the Findings path: a cleanup recycles files, and the
        # bin cannot be filled and emptied at once without the two counts
        # disagreeing about what is in there.
        from app.services import bin_emptier
        if self._state == _CLEANING and self._worker is not None:
            self._worker.cancel()
            self._btn_clean.setEnabled(False)
            self._progress_lbl.setText(tr("Cancelling…"))
            return
        if self._state == _VERIFYING:
            self._cancel_scope_check()
            return
        if self._state != _READY or bin_emptier.is_emptying():
            return

        plan = [(row, replace(row.category, paths=list(row.category.paths),
                              scan_scope=row.category.scan_scope.copy()))
                for row in self._rows if row.is_checked]
        all_paths = list(dict.fromkeys(path for _, cat in plan for path in cat.paths))
        if not all_paths:
            return
        # Fingerprint what will be removed before asking. A large cache can
        # take a while, so past a brief inline attempt it moves off the UI
        # thread and Clean becomes Cancel meanwhile.
        self._state = _VERIFYING
        self._update_bin_button()
        self._verify_plan = (plan, all_paths)
        observations = None
        if any(cat.scan_files is not None for _, cat in plan):
            observations = (f for _, cat in plan for f in cat.scan_files or ())
        capture = capture_cleanup_scope_inline(all_paths) if observations is None else None
        if capture is not None:
            self._on_scope_captured(capture)
            return
        for row in self._rows:
            row.set_interactive(False)
        self._btn_rescan.setEnabled(False)
        self._btn_clean.setText(tr("Cancel check"))
        self._btn_clean.setEnabled(True)
        self._progress_lbl.setText(tr("Checking what will be removed…"))
        self._progress_lbl.setVisible(True)
        from app.services.workers import retire_worker
        retire_worker(self._scope_worker)
        self._scope_worker = ScopeCaptureWorker(all_paths, observations=observations)
        self._scope_worker.progress.connect(self._on_scope_progress)
        self._scope_worker.captured.connect(self._on_scope_captured)
        self._scope_worker.start()

    def _on_scope_progress(self, entries: int):
        if self._state == _VERIFYING:
            self._progress_lbl.setText(tr(
                "Checking what will be removed… {n:,} entries checked", n=entries))

    def _cancel_scope_check(self):
        from app.services.workers import stop_worker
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
        from app.services import bin_emptier
        if isinstance(self.sender(), ScopeCaptureWorker) and self.sender() is not self._scope_worker:
            return
        if self._state != _VERIFYING or approved_scope.cancelled:
            return
        plan, all_paths = self._verify_plan
        self._end_scope_check()
        if bin_emptier.is_emptying() or any(row not in self._rows for row, _ in plan):
            return
        temp_paths = {path for _, cat in plan if cat.key == "user_temp" for path in cat.paths}
        temp_scan_scope = {path: token for _, cat in plan if cat.key == "user_temp"
                           for path, token in cat.scan_scope.items() if path in temp_paths}

        self._item_sizes = {
            path: sum(f.size for f in approved_scope.files.get(os.path.abspath(path), ()))
            for path in all_paths}
        store = self._settings_store
        verified_scan = any(cat.scan_files is not None for _, cat in plan)
        if verified_scan and not approved_scope.file_count:
            self._progress_lbl.setText(tr("It was not verified before the cleanup was confirmed. Scan again and retry."))
            self._progress_lbl.setVisible(True)
            return
        from app.models.detail_actions import recycle_forecast
        forecast = recycle_forecast(approved_scope, all_paths)
        if (store is None or store.get("confirm_risky_cleanup", True) or forecast.left
                or (verified_scan and (approved_scope.folders or approved_scope.reasons))):
            dialog = QMessageBox(self)
            dialog.setWindowTitle(tr("Confirm Cleanup"))
            dialog.setTextFormat(Qt.PlainText)
            target_count = approved_scope.file_count if verified_scan else len(all_paths)
            target_size = (approved_scope.file_bytes if verified_scan
                           else sum(cat.size_bytes for _, cat in plan))
            dialog.setText(forecast.headline() if forecast.left else tr_count(
                "{n} items · {size} will be sent to the Recycle Bin", target_count,
                singular="{n} item · {size} will be sent to the Recycle Bin",
                n=target_count, size=_format_size(target_size)))
            info = "\n".join(f"{tr(cat.label)} · {_format_size(cat.size_bytes)}" for _, cat in plan)
            if verified_scan:
                info = "\n".join(tr(cat.label) for _, cat in plan)
            if approved_scope.folders:
                info += "\n\n" + tr(
                    "Only files go to the Recycle Bin, and each is checked first. "
                    "Folders stay in place.")
            if not self._confirmations_off():
                # With confirmations off, the screen's own note already says it.
                info += "\n\n" + tr(
                    "If another program replaces a file during cleanup, Windows may "
                    "recycle the replacement instead. Check the Recycle Bin before "
                    "emptying it.")
            if approved_scope.reasons:
                info += "\n\n" + tr_count(
                    "{n} item(s) could not be verified and will be left in place. "
                    "Each is listed with its reason after the cleanup.",
                    len(approved_scope.reasons), n=len(approved_scope.reasons))
            if forecast.left:
                info += "\n\n" + forecast.warning()
            if note := _capacity_note(self._item_sizes):
                info += "\n\n" + note
            for_good = (self._only_permanently(plan, approved_scope, forecast)
                        if forecast.nothing_fits else [])
            if for_good:
                info += "\n\n" + tr(
                    "Items that can only be deleted permanently: {n}.",
                    n=f"{len(for_good):,}") + " " + tr(
                    "Podbye asks first. A permanent deletion can't be undone.")
            dialog.setInformativeText(info)
            dialog.setDetailedText("\n".join(
                f"{path} · {tr('Does not fit')}" if os.path.abspath(path) in forecast.left else path
                for path in all_paths))
            move = dialog.addButton(tr("Move to Recycle Bin"), QMessageBox.AcceptRole)
            move.setMinimumWidth(180)
            move.setEnabled(not forecast.nothing_fits)
            delete = None
            if for_good:
                delete = dialog.addButton(tr("Delete permanently…"), QMessageBox.ActionRole)
                delete.setAutoDefault(False)
            cancel = dialog.addButton(QMessageBox.Cancel)
            dialog.setDefaultButton(cancel)
            dialog.setEscapeButton(cancel)
            dialog.exec()
            chosen = dialog.clickedButton()
            if chosen is None or chosen not in (move, delete):
                return
            if (self._state != _READY or bin_emptier.is_emptying()
                    or any(row not in self._rows for row, _ in plan)):
                return
            if chosen is delete:
                self._delete_for_good(plan, for_good, temp_paths, temp_scan_scope)
                return

        self._state = _CLEANING
        self._update_bin_button()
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

        self._worker = CleanupWorker(
            paths=all_paths,
            mode=CleanupWorker.MODE_RECYCLE,
            approved_scope=approved_scope,
            temp_paths=temp_paths,
            temp_scan_scope=temp_scan_scope,
            parent=self,
        )
        self._worker.progress.connect(self._on_cleanup_progress)
        self._worker.finished.connect(self._on_cleanup_done)
        self._worker.start()

    @staticmethod
    def _as_item(cat, path) -> dict:
        """*path* of *cat* as Findings would describe it."""
        from app.services.entity_detector import _is_protected_path
        norm = os.path.abspath(path).replace("\\", "/").rstrip("/").lower()
        return {
            "path": path, "name": os.path.basename(path) or path,
            "category": cat.label, "is_dir": os.path.isdir(path),
            "entity_type": "temp_folder" if cat.key == "user_temp" else "cache_folder",
            "risk": "Protected" if _is_protected_path(norm) else cat.risk,
        }

    def _only_permanently(self, plan, scope, forecast) -> list[dict]:
        """The items of *plan* that Findings would offer to delete for good.

        That the bin cannot take an item is not enough. It must pass the gate
        Findings uses (not kept, not Protected), and be wholly as the scan found
        it. What another row lists inside it is named, so that it stays. The
        planner then checks each one again, as it does for Findings.
        """
        from app.models.detail_actions import only_permanently

        def norm(path):
            return os.path.abspath(path).replace("\\", "/").rstrip("/").lower()

        listed = {norm(p): p for row in self._rows for p in row.category.paths}
        inside: dict[str, list] = {}
        for key, path in listed.items():
            above = key.rpartition("/")[0]
            while above:
                if above in listed:
                    inside.setdefault(above, []).append(path)
                above = above.rpartition("/")[0]
        changed = {scope.origins.get(key, key) for key in scope.omitted}
        items = {}
        for _, cat in plan:
            if cat.scan_files is None:
                continue            # nothing to match its files against
            for path in cat.paths:
                key = os.path.abspath(path)
                if key not in forecast.left or key in changed or path in items:
                    continue
                item = {
                    **self._as_item(cat, path), "size_bytes": forecast.sizes[key],
                    "contained_paths": inside.get(norm(path), []),
                }
                if only_permanently([item]):
                    items[path] = item
        return list(items.values())

    def _delete_for_good(self, plan, items, temp_paths, temp_scan_scope):
        """Ask about, and then delete, what no Recycle Bin can take."""
        from app.screens.permanent_cleanup import PermanentCleanupDialog
        from app.services.cleanup_engine import merge_permanent_followup
        dialog = PermanentCleanupDialog.for_findings(
            items, session_id="quick_cleanup", parent=self,
            observations=tuple(f for _, cat in plan for f in cat.scan_files or ()),
            temp_paths=temp_paths, temp_scan_scope=temp_scan_scope)
        dialog.exec()
        result, planned = dialog.result, dialog.planned
        history_saved, self._cleanup_elapsed = dialog.history_saved, dialog.elapsed
        dialog.deleteLater()
        if result is None:
            return
        self._state = _DONE
        self._cleaning_plan = plan
        self._record_id = ""
        for row in self._rows:
            row.set_interactive(False)
        self._update_replacement_note()
        self._last_result = merge_permanent_followup(planned, result)
        # What was selected and not offered is still there, not "already clean".
        offered = {item["path"] for item in items}
        self._last_result.unattempted += [
            path for path in dict.fromkeys(p for _, cat in plan for p in cat.paths)
            if path not in offered]
        self._show_permanent_result(result, history_saved)

    def _on_cleanup_progress(self, done: int, total: int, path: str):
        if path:
            name = os.path.basename(path) or path
            self._progress_lbl.setText(tr("Moving {done} / {total:,} — {name}",
                                          done=done, total=total, name=name))
        else:
            self._progress_lbl.setText(tr("Finalising… ({n:,} processed)", n=total))

    def _on_cleanup_done(self, result):
        self._state = _DONE
        self._update_replacement_note()
        self._cleanup_elapsed = time.monotonic() - self._cleanup_start_time
        self._render_result(result)
        self._record_id = ""
        if not self._write_history(result):
            self._progress_lbl.setText(tr("Could not save all cleanup information to History."))
            self._progress_lbl.setVisible(True)
        self._permanent_candidates = dict(getattr(result, "permanent_candidates", {}))
        self._btn_permanent.setVisible(bool(self._permanent_candidates))

    def _render_result(self, result):
        """Show *result*. Called again, merged, after a permanent follow-up."""
        # The user stopped the run: say so. Without this the outcome reads as
        # an ordinary finish and the unattempted items look like failures.
        cancelled = bool(getattr(result, "cancelled", False))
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
            # Uncertain items other than mismatches, which get their own line.
            unverified=bool(set(getattr(result, "unverified", ()))
                            - set(getattr(result, "mismatched", ()))),
            unattempted_count=len(getattr(result, "unattempted", ())),
            verification_failed_count=count_verification_failures(
                result.failed, getattr(result, "errors_by_path", {})),
            mismatched_count=len(getattr(result, "mismatched", ())),
        )

        self._bin_known = None
        self.refresh_recycle_bin()
        self._right_section_lbl.setText(tr("Results"))
        elapsed_str = f"{elapsed:.0f}s" if elapsed < 60 else f"{elapsed / 60:.1f}m"
        self._wc_sub.setText(tr("// done in {elapsed}", elapsed=elapsed_str))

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
        self._info_key_labels["duration"].setText(tr("completed in"))

        self._info_rows["items"].setText(f"{n_ok:,}")
        if overall.state == STATE_FAILED:
            self._info_rows["categories"].setStyleSheet(
                f"font-family: 'JetBrains Mono'; font-size: 12px; color: {danger_color};"
            )
            self._info_rows["categories"].setText(overall.summary_value)
        elif overall.state in (STATE_PARTIAL, STATE_IN_USE):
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
        retained = bool(getattr(result, "retained_folders", ()))
        self._progress_lbl.setVisible(retained)
        if retained:
            self._progress_lbl.setText(tr("Only files go to the Recycle Bin. Folders stay in place."))

        # Per-category breakdown, read per path from the worker's result.
        cat_rows: list[tuple] = []
        outcomes = category_outcomes([cat for _, cat in self._cleaning_plan], result,
                                     self._item_sizes)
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
            elif assessment.state in (STATE_PARTIAL, STATE_IN_USE):
                dot.setStyleSheet(f"font-size: 9px; color: {warn_color};")
            else:
                dot.setStyleSheet(f"font-size: 9px; color: {safe_color};")
            dot.setFixedWidth(12)
            b_row.addWidget(dot)

            name_lbl = QLabel(tr(label))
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
            elif assessment.state in (STATE_PARTIAL, STATE_IN_USE):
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
            bool(result.succeeded) and not getattr(result, "not_recycled", None)
            and not getattr(result, "unverified", ()))

        # A panel opened during the run is showing the category explanation.
        # Now that the row carries a result, rebuild it in place rather than
        # leaving the user reading what was true before the cleanup started.
        if self._expanded_index >= 0:
            self._populate_explanation(self._expanded_index)

        self._btn_clean.setText(self._completion_label(overall.state,
                                                       cancelled=cancelled))
        self._btn_clean.setEnabled(False)
        self._btn_rescan.setEnabled(True)

        n_cleaned = sum(1 for _, _, assessment in cat_rows if assessment.succeeded_count > 0)
        if cancelled:
            self._subtitle_lbl.setText(tr(
                "Cleanup cancelled · Moved to the Recycle Bin: {moved:,}. "
                "The rest are still in place.", moved=n_ok))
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

        self._cat_summary_lbl.setText(tr(
            "{cleaned} categories cleaned · {size} moved to the Recycle Bin",
            cleaned=n_cleaned, size=_format_size(freed)))

        # Proactively surface WHY a category didn't fully clean and HOW to fix
        # it. A beginner won't know to click a row to find the "close the
        # browser" guidance, so auto-expand the first category needing
        # attention and reveal its result explanation in place.
        attention_states = (STATE_PARTIAL, STATE_IN_USE, STATE_FAILED, STATE_NOT_RECYCLABLE)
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
        if getattr(result, "unverified", ()):
            self._subtitle_lbl.setText(overall.explanation_text)

    def _review_permanent(self):
        from app.screens.permanent_cleanup import PermanentCleanupDialog
        from app.services import bin_emptier

        if self._state != _DONE or not self._permanent_candidates or bin_emptier.is_emptying():
            return
        if self._worker is not None:
            self._worker.wait()
        dialog = PermanentCleanupDialog(
            self._permanent_candidates, session_id="quick_cleanup", parent=self,
            follow_up_of=getattr(self, "_record_id", ""), found=self._last_result,
            items=[self._as_item(cat, path) for _, cat in self._cleaning_plan
                   for path in cat.paths],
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
        self._last_result = merge_permanent_followup(self._last_result, retry)
        self._show_permanent_result(retry, history_saved)

    def _show_permanent_result(self, retry, history_saved):
        """Show the merged result, and say what the permanent deletion did."""
        from app.screens.permanent_cleanup import permanent_result_summary
        self._render_result(self._last_result)
        self.refresh_recycle_bin()
        notes = [self._progress_lbl.full_text()] if self._progress_lbl.isVisible() else []
        notes.append(permanent_result_summary(retry))
        if not history_saved:
            notes.append(tr("Could not save all cleanup information to History."))
        self._progress_lbl.setText("\n".join(notes))
        self._progress_lbl.setVisible(True)

    @staticmethod
    def _completion_label(state: str, cancelled: bool = False) -> str:
        """What to call the outcome on the button.

        "Complete" is reserved for a run that left nothing to deal with.
        Anything in use, failed or skipped is finished, not complete — the
        screen prints steps still to carry out directly below this button, and
        calling that state complete makes the user resolve the contradiction.

        A cancelled run is not "finished": the user stopped it, and items were
        left in place because nothing asked for them. Same wording the History
        badge and the permanent flow already use.

        "Already clean" belongs with success: there was nothing to do and
        nothing was left undone.
        """
        if cancelled:
            return tr("Cleanup cancelled")
        if state in (STATE_SUCCESS, STATE_ALREADY_CLEAN):
            return tr("Cleanup complete")
        return tr("Cleanup finished")

    def _write_history(self, result) -> bool:
        self._last_result = result
        try:
            from app.state.session_store import new_cleanup_record_id, save_cleanup_record
            categories = [cat for _, cat in self._cleaning_plan]
            record_id = new_cleanup_record_id()
            saved = save_cleanup_record(
                session_id="quick_cleanup",
                items=[{"path": path, "category": cat.label}
                       for cat in categories for path in cat.paths],
                cleaned_categories=_history_category_totals(categories, result),
                result=result,
                mode=CleanupWorker.MODE_RECYCLE,
                record_id=record_id,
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
