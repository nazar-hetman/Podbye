from __future__ import annotations

"""Analyze screen — folder scanning with real progress and AI explanations."""

import os
import time

from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QGridLayout, QLabel, QPushButton,
    QFrame, QProgressBar, QScrollArea, QFileDialog,
    QAbstractItemView,
)
from PySide6.QtCore import Qt, QTimer, Signal, QEvent, QSignalBlocker
from PySide6.QtGui import QColor, QFontMetrics

from app.widgets.panels import Panel
from app.widgets.panels import apply_tactical_label
from app.widgets.controls import (style_container, TacticalComboBox,
                                  ElidedLabel)
from app.widgets.tables import create_table, set_row, RowHighlightDelegate
from app.widgets.feeds import OperatorFeed
from app.models.finding import _format_size
from app.i18n import tr, tr_count


# ── Pipeline stages ─────────────────────────────────────────────

def _get_stages_all():
    return [
        (tr("Enumerate paths"), "paths"),
        (tr("Scan & categorize"), "scan"),
        (tr("Risk estimation"), "risk"),
        (tr("AI explanation"), "ai"),
    ]

def _get_stages_smart():
    return [
        (tr("Enumerate paths"), "paths"),
        (tr("Scan & categorize"), "scan"),
        (tr("Entity detection"), "entity"),
        (tr("Duplicate comparison"), "duplicates"),
        (tr("AI explanations"), "ai"),
    ]

from app.themes.theme_manager import rgba as _rgba


def _chip_styles() -> dict:
    """Return chip QSS map for the active theme."""
    from app.themes.theme_manager import get_palette
    p = get_palette()
    border  = p.get("border",      "#213028")
    border_alt = p.get("border_alt", "#2b3d33")
    faint   = p.get("text_faint",  "#57685e")
    dim     = p.get("text_dim",    "#8a9b8f")
    review  = p.get("review",      "#d8b46a")
    safe    = p.get("safe",        "#7cc596")
    risk    = p.get("risk",        "#d68a78")
    review_soft = p.get("review_soft", "#2c2516")
    safe_soft = p.get("safe_soft", "#1c2e22")
    risk_soft = p.get("risk_soft", "#2e1f1c")
    # A finished stage is a status, not something to press. "active" keeps its
    # fill because it is the one stage actually doing work and should draw the
    # eye; "done" drops to a bare tinted border, which is what separates a
    # label from a button. It reads worst on Paper, where safe_soft is a solid
    # tan panel and a row of finished stages looked like a row of buttons.
    #
    # Borders use rgba(), never a hex alpha suffix. "#7cc596" + "70" makes an
    # eight-digit hex, and Qt reads those as #AARRGGBB — so the old "done"
    # border was not a faded green at all but rgb(197,150,112), a muddy tan
    # that belonged to no palette. Same for the "failed" border.
    return {
        "idle":    f"background: transparent; border: 1px solid {border};      padding: 4px 12px; color: {faint};",
        "pending": f"background: transparent; border: 1px solid {border_alt};   padding: 4px 12px; color: {dim};",
        "active":  f"background: {review_soft}; border: 1px solid {review};      padding: 4px 12px; color: {review};",
        "done":    f"background: transparent; border: 1px solid {_rgba(safe, 0.45)}; padding: 4px 12px; color: {safe};",
        "failed":  f"background: transparent; border: 1px solid {_rgba(risk, 0.55)}; padding: 4px 12px; color: {risk};",
    }


class _PipelineChip(QFrame):
    """A stage chip with icon prefix and optional metric subtitle."""

    def __init__(self, label: str, state: str = "idle", parent=None):
        super().__init__(parent)
        self.setFixedHeight(46)
        self._label = label
        self._state = state

        row = QHBoxLayout(self)
        row.setContentsMargins(0, 2, 0, 2)
        row.setSpacing(0)
        lay = QVBoxLayout()
        lay.setSpacing(0)
        row.addLayout(lay, stretch=1)
        self.action: QPushButton | None = None

        self._lbl = QLabel()
        lay.addWidget(self._lbl)

        self._metric = QLabel()
        self._metric.setStyleSheet(
            "font-family: 'JetBrains Mono'; font-size: 9px; background: transparent; "
            "border: none; color: inherit; padding: 0;"
        )
        self._metric.setVisible(False)
        lay.addWidget(self._metric)

        self._apply(state)

    def add_action(self, text: str, tip: str, slot):
        """A small button in the card, hidden until its stage can use it."""
        self.action = QPushButton(text)
        self.action.setCursor(Qt.PointingHandCursor)
        self.action.setToolTip(tip)
        self.action.clicked.connect(lambda _checked=False: slot())
        self.action.hide()
        self.layout().addWidget(self.action, alignment=Qt.AlignVCenter)
        self._apply(self._state)

    def _apply(self, state: str):
        self._state = state
        prefix = {"done": "✓", "active": "●", "pending": "·", "failed": "✕", "idle": "–"}.get(state, "–")
        self._lbl.setText(f" {prefix}  {self._label}")
        styles = _chip_styles()
        style_container(self, styles.get(state, styles["idle"]))
        from app.themes.theme_manager import get_palette
        p = get_palette()
        _state_color = {
            "done":    p.get("safe",       "#7cc596"),
            "active":  p.get("review",     "#d8b46a"),
            "failed":  p.get("risk",       "#d68a78"),
            "pending": p.get("text_faint", "#57685e"),
            "idle":    p.get("text_faint", "#57685e"),
        }
        metric_color = _state_color.get(state, p.get("text_faint", "#57685e"))
        label_color = p.get("text_dim", "#8a9b8f") if state == "pending" else metric_color
        self._lbl.setStyleSheet(
            f"font-size: 11px; background: transparent; border: none; "
            f"color: {label_color}; padding: 4px 12px;")
        self._metric.setStyleSheet(
            f"font-family: 'JetBrains Mono'; font-size: 9px; background: transparent; "
            f"border: none; color: {metric_color}; padding: 0;"
        )
        if self.action is not None:
            self.action.setStyleSheet(
                f"QPushButton {{ background: transparent; color: {metric_color}; "
                f"border: 1px solid {_rgba(metric_color, 0.55)}; border-radius: 2px; "
                f"padding: 2px 8px; font-size: 10px; min-height: 0; }}"
                f"QPushButton:hover, QPushButton:focus {{ border-color: {metric_color}; "
                f"background: {_rgba(metric_color, 0.15)}; }}")

    def set_state(self, state: str, metric: str = ""):
        self._apply(state)
        if metric:
            self._metric.setText(f"  {metric}")
            self._metric.setVisible(True)
        else:
            self._metric.setVisible(False)


# ── Progress bar helpers ────────────────────────────────────────

def _bar_qss(color: str) -> str:
    from app.themes.theme_manager import get_palette
    bg = get_palette().get("bg_deep", "#080d0a")
    return (
        f"QProgressBar {{ border: none; background: {bg}; "
        f"height: 4px; min-height: 4px; max-height: 4px; }}"
        f"QProgressBar::chunk {{ background: {color}; }}"
    )


def _make_progress(color: str = None) -> QProgressBar:
    from app.themes.theme_manager import get_palette
    if color is None:
        color = get_palette().get("accent", "#7cc596")
    bar = QProgressBar()
    bar.setRange(0, 100)
    bar.setValue(0)
    bar.setFixedHeight(4)
    bar.setTextVisible(False)
    bar.setStyleSheet(_bar_qss(color))
    return bar


def _set_indeterminate(bar: QProgressBar, color: str = None):
    """Switch bar to indeterminate (pulsing) mode."""
    from app.themes.theme_manager import get_palette
    if color is None:
        color = get_palette().get("accent", "#7cc596")
    bar.setRange(0, 0)
    bar.setFixedHeight(4)
    bar.setStyleSheet(_bar_qss(color))


def _set_determinate(bar: QProgressBar, value: int, color: str = None):
    """Switch bar back to determinate mode at given 0-100 value."""
    from app.themes.theme_manager import get_palette
    if color is None:
        color = get_palette().get("accent", "#7cc596")
    bar.setRange(0, 100)
    bar.setValue(value)
    bar.setFixedHeight(4)
    bar.setStyleSheet(_bar_qss(color))


# ═══════════════════════════════════════════════════════════════

# The elapsed / current-path column on the progress row. Fixed so live
# scan updates cannot change the geometry around them.
_ELAPSED_COL_WIDTH = 260


# What the grouping is doing, by the name its worker gives the step.
_GROUPING_STAGES = {
    "started":          "Detecting applications…",
    "known_dirs":       "Detecting known directories…",
    "applications":     "Detecting applications…",
    "browser_profiles": "Grouping browser profiles…",
    "cache_folders":    "Grouping cache and temp folders…",
    "protected_paths":  "Grouping system files…",
    "content_grouping": "Grouping media folders…",
    "grouping":         "Grouping remaining folders…",
    "unknown_sweep":    "Sweeping remaining folders…",
    "complete":         "Grouping complete",
}


class AnalyzeScreen(QWidget):
    
    # Signal emitted when user clicks a category row in Partial Findings
    # Carries the category name to filter Findings dashboard
    category_clicked = Signal(str)
    duplicate_activity_changed = Signal()

    def __init__(self, scan_state=None, parent=None):
        super().__init__(parent)
        self._scan_state = scan_state
        self._worker = None
        self._dup_worker = None
        self._dup_context = None
        self._dup_progress = None
        self._dup_memory = None      # of the last comparison: _start_duplicate_detection
        self._grouping_context = None
        self._start_time = 0.0
        self._selected_folder = ""
        self._scan_roots: list[str] = []   # >1 only for "Scan all drives"
        self._state_log_connected = False
        self._ai_connected = False
        self._hover_row = -1
        self._selected_pf_row = -1

        self._elapsed_timer = QTimer(self)
        self._elapsed_timer.setInterval(1000)
        self._elapsed_timer.timeout.connect(self._tick_elapsed)

        self._ai_poll = QTimer(self)
        self._ai_poll.setInterval(800)
        self._ai_poll.timeout.connect(self._tick_ai_progress)

        # Real entity progress tracking
        self._entity_processed = 0
        self._entity_total = 0
        self._entity_phase = ""
        
        # Pipeline state tracking for proper button state management
        # States: idle, scanning_filesystem, grouping_entities, comparing_duplicates,
        # ai_classifying, complete, stopped
        self._pipeline_state = "idle"
        self._filesystem_complete = False
        self._grouping_complete = False
        self._ai_complete = False
        self._last_ai_snapshot = (0, 0, 0, 0)

        self._build_ui()
        from app.themes.theme_manager import theme_signaller
        theme_signaller().theme_changed.connect(self._rebuild_styles)

    def set_scan_state(self, scan_state):
        self._scan_state = scan_state
        if scan_state:
            scan_state.analysis_failed.connect(self._on_analysis_failed)
            scan_state.scan_phase_changed.connect(self._on_shared_phase_changed)
            scan_state.session_restored.connect(self._restore_view_from_state)
            scan_state.session_restored.connect(self._duplicate_stage.refresh)
        self._restore_view_from_state()

    def _on_shared_phase_changed(self, phase, _message):
        if phase == "complete" and self._pipeline_state == "ai_classifying":
            self._on_ai_queue_finished()
        elif phase == "complete" and self._pipeline_state == "comparing_duplicates":
            self._finish_without_ai()

    def _on_analysis_failed(self, message: str):
        self._stop_scan()
        self._set_badge(tr("Failed"), "partial_halted")
        self._sub.setText(tr("Scan failed · partial results only"))
        self._feed.add_line(f"[error] {message}")

    def _restore_view_from_state(self):
        """Render results the shared state already holds.

        Changing the UI language rebuilds every screen, so a fresh Analyze
        screen is handed a ScanState that still contains a finished scan. The
        table is only filled by live scan signals, so without this the screen
        came up blank while Findings — which re-reads the state when shown —
        still listed everything, exactly as if the results had been lost.
        """
        state = self._scan_state
        if state is None or state.is_running or state.current_phase not in ("complete", "stopped"):
            return
        self._feed.clear()
        self._pipeline_state = "idle"
        self._filesystem_complete = self._grouping_complete = self._ai_complete = False
        self._last_ai_snapshot = (0, 0, 0, 0)
        self._selected_pf_row = -1
        self._selected_folder = state.target
        self._scan_roots = list(state._scan_roots)
        self._refresh_folder_button()
        self._btn_scan.setEnabled(bool(state.target))
        self._btn_scan.setText(tr("Start scan"))
        self._update_drive_readout()
        with QSignalBlocker(self._mode_combo):
            self._mode_combo.setCurrentIndex(self._mode_combo.findData(state.scan_mode))
        self._rebuild_chips()
        self._ai_bar.setValue(0)
        self._ai_queue_lbl.clear()
        self._btn_retry_ai.hide()
        self._current_path_lbl.clear()
        count = state.scanned_count
        self._count_lbl.setText(f"{count:,}")
        self._size_lbl.setText(state.total_size_str)
        self._elapsed_lbl.setText("—")
        self._update_partial_table()
        self._refresh_header_meta()
        if state.current_phase == "complete":
            self._pipeline_state = "complete"
            self._filesystem_complete = self._grouping_complete = self._ai_complete = True
            self._rebuild_chips()
            self._chips[0].set_state("done", f"{count:,}")
            self._chips[1].set_state("done", f"{count:,}")
            self._chips[2].set_state("done", f"{state.entity_count if state.scan_mode == 'smart' else count:,}")
            items = state.entities if state.scan_mode == "smart" else state.findings
            statuses = [getattr(item, "ai_status", "none") for item in items]
            if "cancelled" in statuses:
                metric = tr("Stopped")
            elif "failed" in statuses:
                metric = tr("Failed")
            elif "ready" in statuses:
                metric = str(statuses.count("ready"))
            else:
                metric = tr("Not run")
            self._chips[-1].set_state("done", metric)
            self._show_duplicate_chip()
            self._show_duplicate_bar()
            self._scan_bar.setValue(100)
            self._scan_prog_lbl.setText("100%")
            self._ai_prog_lbl.setText(metric)
            self._sub.setText(tr("Scan complete · {count:,} items · {size}",
                                 count=count, size=state.total_size_str))
            self._set_badge(tr("Complete"), "completed")
        else:
            self._pipeline_state = "halted"
            self._scan_bar.setValue(0)
            self._scan_prog_lbl.setText("—")
            self._show_duplicate_bar()
            self._ai_prog_lbl.setText("—")
            self._sub.setText(tr("Scan stopped · partial results only"))
            self._set_badge(tr("Stopped"), "partial_halted")
        self._refresh_idle_telemetry()
        self._layout_pipeline()
        self._update_findings_title()

    def _apply_mode_combo_style(self):
        from app.themes.theme_manager import get_palette
        p = get_palette()
        self._mode_combo.apply_reference_style(p, compact=True)

    def _apply_target_field_style(self):
        from app.themes.theme_manager import get_palette
        p = get_palette()
        all_active = len(getattr(self, "_scan_roots", []) or []) > 1
        # Folder half dims its text when no folder is chosen — unless "ALL" is
        # the active target, in which case the folder half is the inactive one.
        folder_selected = bool(self._selected_folder) and not all_active
        text_color = p.get("text", "#d6e2da") if folder_selected else p.get("text_dim", "#8a9b8f")
        panel_alt = p.get("panel_alt", "#18241e")
        panel_hover = p.get("panel_hover", "#1d2c25")
        border_alt = p.get("border_alt", "#2b3d33")
        border_hover = p.get("border_hover", "#3a5648")
        accent = p.get("accent", "#7cc596")

        # The container owns the border + background of the whole field.
        self._target_field.setStyleSheet(
            f"QFrame#TargetField {{"
            f"background-color: {panel_alt};"
            f"border: 1px solid {border_hover if all_active else border_alt};"
            f"border-radius: 2px;"
            f"}}"
        )
        # Folder zone: flat, borderless, left-aligned text. min-height:0 keeps it
        # from inheriting the global button min-height and overflowing the field.
        self._btn_folder.setStyleSheet(
            f"QPushButton#TargetFolderBtn {{"
            f"background: transparent; border: none; min-height: 0;"
            f"color: {text_color};"
            f"padding: 0 10px; font-size: 11px; font-family: 'JetBrains Mono';"
            f"text-align: left;"
            f"}}"
            f"QPushButton#TargetFolderBtn:hover {{ color: {p.get('text', '#d6e2da')}; }}"
        )
        # ALL chip: flat, with a left divider. Fills with the accent when it is
        # the active target so all-drives selection is obvious.
        if all_active:
            chip_bg, chip_fg = accent, p.get("on_accent", "#070c09")
        else:
            chip_bg, chip_fg = "transparent", p.get("text_dim", "#8a9b8f")
        self._btn_scan_all.setStyleSheet(
            f"QPushButton#TargetAllChip {{"
            f"background-color: {chip_bg}; min-height: 0;"
            f"border: none; border-left: 1px solid {border_alt};"
            f"color: {chip_fg};"
            f"font-size: 10px; font-weight: 600; font-family: 'JetBrains Mono';"
            f"letter-spacing: 1px; padding: 0;"
            f"border-top-right-radius: 2px; border-bottom-right-radius: 2px;"
            f"}}"
            f"QPushButton#TargetAllChip:hover {{"
            f"color: {chip_fg if all_active else p.get('text', '#d6e2da')};"
            f"background-color: {chip_bg if all_active else panel_hover};"
            f"}}"
        )

    def _rebuild_styles(self, theme_key: str = ""):
        from app.themes.theme_manager import get_palette
        p = get_palette()
        safe_color = p.get("safe", "#7cc596")
        dup_color = p.get("optional", "#6e93a8")
        review_color = p.get("review", "#d8b46a")
        faint_color = p.get("text_faint", "#57685e")
        self._scan_label.setStyleSheet(
            f"font-family: 'Silkscreen', 'JetBrains Mono'; font-size: 8px; letter-spacing: 2px; color: {safe_color};"
        )
        self._dup_label.setStyleSheet(
            f"font-family: 'Silkscreen', 'JetBrains Mono'; font-size: 8px; letter-spacing: 2px; color: {dup_color};"
        )
        self._ai_label.setStyleSheet(
            f"font-family: 'Silkscreen', 'JetBrains Mono'; font-size: 8px; letter-spacing: 2px; color: {review_color};"
        )
        self._scan_bar.setStyleSheet(_bar_qss(safe_color))
        self._dup_bar.setStyleSheet(_bar_qss(dup_color))
        self._ai_bar.setStyleSheet(_bar_qss(review_color))
        mono_faint = f"font-family: 'JetBrains Mono'; font-size: 10px; color: {faint_color};"
        self._scan_prog_lbl.setStyleSheet(mono_faint)
        self._dup_prog_lbl.setStyleSheet(mono_faint)
        self._ai_prog_lbl.setStyleSheet(mono_faint)
        for chip in self._chips:
            chip._apply(chip._state)
        self._apply_target_field_style()
        self._apply_mode_combo_style()
        self._apply_panel_header_frames()

    # ─── UI Build ────────────────────────────────────────────

    def _build_ui(self):
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        style_container(scroll, "border: none;")

        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setContentsMargins(22, 16, 22, 22)
        layout.setSpacing(10)

        # ─── Screen header ───
        self._header_layout = QHBoxLayout()
        header = self._header_layout
        header.setSpacing(10)
        title_col = QVBoxLayout()
        title_col.setSpacing(2)
        title = QLabel(tr("ANALYZE"))
        apply_tactical_label(title, font_size=16, letter_spacing=4)
        title_col.addWidget(title)
        self._sub = ElidedLabel(tr("Select a folder target to begin"))
        self._sub.setObjectName("Dim")
        self._sub.setStyleSheet("font-size: 12px;")
        title_col.addWidget(self._sub)
        # Drive capacity / type readout for the selected target (psutil-backed).
        self._drive_lbl = ElidedLabel("")
        self._drive_lbl.setObjectName("Muted")
        self._drive_lbl.setStyleSheet("font-size: 11px;")
        self._drive_lbl.setVisible(False)
        title_col.addWidget(self._drive_lbl)
        header.addLayout(title_col, stretch=1)

        # Target control: one field-like unit — the container (a QFrame) owns
        # the border and background; the two flat buttons inside are borderless
        # zones of equal height, so nothing can overflow or misalign. A wide
        # folder picker plus an inline "ALL" chip that selects every fixed drive.
        self._target_field = QFrame()
        self._target_field.setObjectName("TargetField")
        self._target_field.setFixedSize(256, 32)
        tf_lay = QHBoxLayout(self._target_field)
        tf_lay.setContentsMargins(1, 1, 1, 1)
        tf_lay.setSpacing(0)

        self._btn_folder = QPushButton()
        self._btn_folder.setObjectName("TargetFolderBtn")
        self._btn_folder.setCursor(Qt.PointingHandCursor)
        self._btn_folder.setMinimumHeight(30)
        self._btn_folder.clicked.connect(self._pick_folder)
        tf_lay.addWidget(self._btn_folder, stretch=1)

        self._btn_scan_all = QPushButton(tr("ALL"))
        self._btn_scan_all.setObjectName("TargetAllChip")
        self._btn_scan_all.setCursor(Qt.PointingHandCursor)
        # Polish "WSZYSTKIE" needs more room than the original ALL chip.
        self._btn_scan_all.setFixedSize(76, 30)
        self._btn_scan_all.setToolTip(
            tr("Scan every internal (fixed) drive at once. "
               "Removable and network drives are skipped.")
        )
        self._btn_scan_all.clicked.connect(self._pick_all_drives)
        tf_lay.addWidget(self._btn_scan_all)

        header.addWidget(self._target_field, alignment=Qt.AlignVCenter)

        # Scan mode selector
        self._mode_combo = TacticalComboBox()
        self._mode_combo.addItem(tr("Adaptive scan"), "smart")
        self._mode_combo.addItem(tr("All files"), "all")
        # Neither mode skips anything; they differ in how results are grouped.
        self._mode_combo.setItemData(
            0, tr("Groups files into apps, projects and folders you can act on. "
                  "Nothing is skipped."), Qt.ToolTipRole)
        self._mode_combo.setItemData(
            1, tr("Lists every file and folder on its own, without grouping."),
            Qt.ToolTipRole)
        self._mode_combo.setCurrentIndex(0)
        self._mode_combo.setFixedWidth(188)
        self._mode_combo.setMinimumHeight(32)
        self._apply_mode_combo_style()
        self._mode_combo.currentIndexChanged.connect(self._on_mode_changed)
        header.addWidget(self._mode_combo, alignment=Qt.AlignVCenter)

        self._btn_scan = QPushButton(tr("Start scan"))
        self._btn_scan.setObjectName("Primary")
        self._btn_scan.setCursor(Qt.PointingHandCursor)
        self._btn_scan.setEnabled(False)
        self._btn_scan.setFixedWidth(140)
        self._btn_scan.setMinimumHeight(32)
        self._btn_scan.clicked.connect(self._on_scan_btn)
        self._scan_active = False  # tracks whether we are currently scanning
        self._resuming = False     # set True by resume_scan to skip clear()
        self._scan_offset = 0     # restored finding count for resume counter display
        # Only while duplicates are compared. As wide as the longer of its two
        # words, so that Stop beside it stays where it is.
        self._btn_pause = QPushButton(tr("Resume"))
        self._btn_pause.setCursor(Qt.PointingHandCursor)
        self._btn_pause.setMinimumHeight(32)
        self._btn_pause.ensurePolished()
        width = self._btn_pause.sizeHint().width()
        self._btn_pause.setText(tr("Pause"))
        self._btn_pause.setFixedWidth(max(width, self._btn_pause.sizeHint().width()))
        self._btn_pause.clicked.connect(self._on_pause_btn)
        self._btn_pause.hide()
        header.addWidget(self._btn_pause, alignment=Qt.AlignVCenter)
        header.addWidget(self._btn_scan, alignment=Qt.AlignVCenter)

        layout.addLayout(header)

        # ─── Pipeline + progress panel ───
        from app.themes.theme_manager import get_palette as _gp
        _p = _gp()

        pipe_panel = Panel()
        pipe_lay = pipe_panel.with_layout(vertical=True, margins=(14, 10, 14, 10), spacing=8)

        # Scan progress bar
        scan_prog_row = QHBoxLayout()
        scan_prog_row.setSpacing(8)
        self._scan_label = QLabel(tr("SCAN"))
        self._scan_label.setStyleSheet(f"font-family: 'Silkscreen', 'JetBrains Mono'; font-size: 8px; letter-spacing: 2px; color: {_p.get('safe', '#7cc596')};")
        scan_prog_row.addWidget(self._scan_label)
        self._scan_bar = _make_progress(_p.get("safe", "#7cc596"))
        scan_prog_row.addWidget(self._scan_bar, stretch=1)
        self._scan_prog_lbl = QLabel("")
        self._scan_prog_lbl.setStyleSheet(f"font-family: 'JetBrains Mono'; font-size: 10px; color: {_p.get('text_faint', '#57685e')};")
        self._scan_prog_lbl.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        scan_prog_row.addWidget(self._scan_prog_lbl)
        pipe_lay.addLayout(scan_prog_row)

        # Duplicate comparison progress bar
        dup_prog_row = QHBoxLayout()
        dup_prog_row.setSpacing(8)
        self._dup_label = QLabel(tr("DUPLICATES"))
        self._dup_label.setStyleSheet(f"font-family: 'Silkscreen', 'JetBrains Mono'; font-size: 8px; letter-spacing: 2px; color: {_p.get('optional', '#6e93a8')};")
        dup_prog_row.addWidget(self._dup_label)
        self._dup_bar = _make_progress(_p.get("optional", "#6e93a8"))
        dup_prog_row.addWidget(self._dup_bar, stretch=1)
        self._dup_prog_lbl = QLabel("")
        self._dup_prog_lbl.setStyleSheet(f"font-family: 'JetBrains Mono'; font-size: 10px; color: {_p.get('text_faint', '#57685e')};")
        self._dup_prog_lbl.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        dup_prog_row.addWidget(self._dup_prog_lbl)
        pipe_lay.addLayout(dup_prog_row)

        # AI progress bar
        ai_prog_row = QHBoxLayout()
        ai_prog_row.setSpacing(8)
        self._ai_label = QLabel(tr("AI"))
        self._ai_label.setStyleSheet(f"font-family: 'Silkscreen', 'JetBrains Mono'; font-size: 8px; letter-spacing: 2px; color: {_p.get('review', '#d8b46a')};")
        # One width for the three, so that the bars start in line. Translated
        # captions differ in length, and QSS fonts count only once polished.
        captions = (self._scan_label, self._dup_label, self._ai_label)
        for caption in captions:
            caption.ensurePolished()
        caption_width = max(caption.sizeHint().width() for caption in captions)
        for caption in captions:
            caption.setFixedWidth(caption_width)
        ai_prog_row.addWidget(self._ai_label)
        self._ai_bar = _make_progress(_p.get("review", "#d8b46a"))
        ai_prog_row.addWidget(self._ai_bar, stretch=1)
        self._ai_prog_lbl = QLabel("")
        self._ai_prog_lbl.setStyleSheet(f"font-family: 'JetBrains Mono'; font-size: 10px; color: {_p.get('text_faint', '#57685e')};")
        self._ai_prog_lbl.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        ai_prog_row.addWidget(self._ai_prog_lbl)
        # The same at the other end, for whatever these three can come to say.
        self._dup_prog_lbl.ensurePolished()
        metrics = QFontMetrics(self._dup_prog_lbl.font())
        figure_width = max(90, *(metrics.horizontalAdvance(word) + 2 for word in (
            tr("Paused"), tr("Skipped"), tr("Stopped"), tr("Not run"), tr("Failed"),
            tr("Skipped (by setting)"))))
        for figure in (self._scan_prog_lbl, self._dup_prog_lbl, self._ai_prog_lbl):
            figure.setFixedWidth(figure_width)
        pipe_lay.addLayout(ai_prog_row)

        # Metrics + pipeline chips row
        top_row = QHBoxLayout()
        top_row.setSpacing(8)
        self._metrics_grid = QGridLayout()
        self._metrics_grid.setHorizontalSpacing(8)
        self._metrics_grid.setVerticalSpacing(8)
        self._metrics_grid.addLayout(top_row, 0, 0)

        # Every widget in this row is to the RIGHT of a number that grows a
        # digit at a time - "—", then "1,234", then "123,456". A plain QLabel
        # re-reports its size hint on each of those, so the suffix, the size,
        # and the whole chip strip slid sideways several times a second while
        # a scan ran, and resizing the window during one made it worse because
        # the stretch redistributed on top of it. Reserving the width the
        # largest realistic count needs costs nothing and stops all of it.
        self._count_lbl = QLabel("—")
        self._count_lbl.setStyleSheet("font-family: 'JetBrains Mono'; font-size: 20px; font-weight: bold;")
        # QSS fonts are applied lazily. Measuring before polish reserves the
        # small default font's width, then clips the visible 20px counter.
        self._count_lbl.ensurePolished()
        self._count_lbl.setMinimumWidth(
            QFontMetrics(self._count_lbl.font()).horizontalAdvance("9,999,999"))
        top_row.addWidget(self._count_lbl)
        self._items_suffix = QLabel(tr("items"))
        self._items_suffix.setObjectName("Dim")
        self._items_suffix.setStyleSheet("font-family: 'JetBrains Mono'; font-size: 11px; padding-bottom: 2px;")
        top_row.addWidget(self._items_suffix)

        self._size_lbl = QLabel("")
        self._size_lbl.setObjectName("Dim")
        self._size_lbl.setStyleSheet("font-family: 'JetBrains Mono'; font-size: 11px; padding-bottom: 2px;")
        # Same reason as the count: "· 1.2 GB" and "· 999.9 GB" are different
        # widths, and the chips sit immediately after it.
        self._size_lbl.setMinimumWidth(
            QFontMetrics(self._size_lbl.font()).horizontalAdvance("· 999.9 GB"))
        top_row.addWidget(self._size_lbl)
        top_row.addSpacing(14)

        # Pipeline chips
        self._chips_container = QGridLayout()
        self._chips_container.setSpacing(6)
        self._chips_holder = QWidget()
        self._chips_holder.setLayout(self._chips_container)
        self._chips_container.setContentsMargins(0, 0, 0, 0)
        self._chips: list[_PipelineChip] = []
        self._rebuild_chips()
        self._metrics_grid.addWidget(self._chips_holder, 0, 1)
        self._metrics_grid.setColumnStretch(2, 1)

        # Elapsed
        time_col = QVBoxLayout()
        time_col.setSpacing(0)
        self._elapsed_hdr = QLabel(tr("ELAPSED"))
        self._elapsed_hdr.setObjectName("Muted")
        self._elapsed_hdr.setStyleSheet("font-family: 'Silkscreen', 'JetBrains Mono'; font-size: 7px; letter-spacing: 1px;")
        self._elapsed_hdr.setAlignment(Qt.AlignRight)
        time_col.addWidget(self._elapsed_hdr)
        self._elapsed_lbl = QLabel("00:00:00")
        self._elapsed_lbl.setObjectName("Dim")
        self._elapsed_lbl.setStyleSheet("font-family: 'JetBrains Mono'; font-size: 12px; font-weight: 500;")
        self._elapsed_lbl.setAlignment(Qt.AlignRight)
        time_col.addWidget(self._elapsed_lbl)
        # ElidedLabel, not QLabel: this shows the file being scanned, so its
        # text changes every few milliseconds and its length is whatever the
        # path happens to be. A plain QLabel makes the elapsed column as wide
        # as the longest path it has seen, and because that column sits after
        # the stretch, its left edge jumped on every progress tick. Eliding
        # accepts the width it is given instead of demanding one.
        self._current_path_lbl = ElidedLabel("")
        self._current_path_lbl.setObjectName("Muted")
        self._current_path_lbl.setStyleSheet("font-family: 'JetBrains Mono'; font-size: 9px;")
        self._current_path_lbl.setAlignment(Qt.AlignRight)
        # Capped on the label as well as on the column. An ignored horizontal
        # policy lets the layout hand this any width, and it was still being
        # given more than the column it sits in - so the cap goes where the
        # text is, not only where the box is.
        self._current_path_lbl.setMaximumWidth(_ELAPSED_COL_WIDTH)
        time_col.addWidget(self._current_path_lbl)
        # Fixed, so the column cannot resize as its contents change. Wide
        # enough for a useful amount of path; the elapsed clock is narrower
        # and simply right-aligns within it.
        time_holder = QWidget()
        time_holder.setFixedWidth(_ELAPSED_COL_WIDTH)
        time_holder.setLayout(time_col)
        self._metrics_grid.addWidget(time_holder, 0, 3)
        self._metrics_row = top_row
        self._time_holder = time_holder

        pipe_lay.addLayout(self._metrics_grid)

        # Under its stage: which drives a finished comparison left out, and
        # how to go on. Findings says the same above its duplicates.
        from app.widgets.duplicate_strip import DuplicateStrip
        self._duplicate_stage = DuplicateStrip(self)
        self.duplicate_activity_changed.connect(self._duplicate_stage.refresh)
        self.duplicate_activity_changed.connect(self._show_duplicate_chip)
        self.duplicate_activity_changed.connect(self._show_duplicate_bar)
        self.duplicate_activity_changed.connect(self._show_duplicate_buttons)
        self.duplicate_activity_changed.connect(self._show_duplicate_skip)
        pipe_lay.addWidget(self._duplicate_stage)
        self._pipeline_content = content
        content.installEventFilter(self)
        layout.addWidget(pipe_panel)

        # ─── Two-column: Partial Findings | Operator Feed ───
        two_col = QHBoxLayout()
        two_col.setSpacing(10)

        # Left panel: Partial Findings
        pf_panel = Panel()
        pf_lay = pf_panel.with_layout(vertical=True, margins=(12, 10, 12, 10), spacing=6)

        self._pf_hdr_frame = QFrame()
        self._pf_hdr_frame.setFixedHeight(24)
        pf_hdr = QHBoxLayout(self._pf_hdr_frame)
        pf_hdr.setContentsMargins(0, 0, 0, 0)
        pf_hdr.setSpacing(8)
        self._pf_title = QLabel(tr("PARTIAL FINDINGS"))
        self._pf_title.setStyleSheet("font-family: 'Silkscreen', 'JetBrains Mono'; font-size: 9px; letter-spacing: 2px;")
        pf_hdr.addWidget(self._pf_title)
        # Gives way to the counts beside it, which are longer in most languages.
        self._pf_sub = ElidedLabel(tr("// Waiting for scan"))
        self._pf_sub.setObjectName("Muted")
        self._pf_sub.setStyleSheet("font-family: 'JetBrains Mono'; font-size: 9px;")
        pf_hdr.addWidget(self._pf_sub, stretch=1)
        self._pf_count = QLabel("")
        self._pf_count.setObjectName("Dim")
        self._pf_count.setStyleSheet("font-family: 'JetBrains Mono'; font-size: 10px;")
        pf_hdr.addWidget(self._pf_count)
        pf_lay.addWidget(self._pf_hdr_frame)
        self._pf_hdr_sep = QFrame()
        self._pf_hdr_sep.setFixedHeight(1)
        pf_lay.addWidget(self._pf_hdr_sep)

        columns = [(tr("CATEGORY"), -1), (tr("ITEMS"), 70), (tr("SIZE"), 90)]
        # align_right mirrors the set_row() call that fills this table.
        self._pf_table = create_table(columns, 0, align_right=[1, 2])
        self._pf_table.setMinimumHeight(200)
        # Make rows clickable with unified row hover/selection.
        self._pf_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self._pf_table.setSelectionMode(QAbstractItemView.NoSelection)
        self._pf_table.setCursor(Qt.PointingHandCursor)
        self._pf_table.setMouseTracking(True)
        self._pf_table.viewport().setMouseTracking(True)
        self._pf_table.setFocusPolicy(Qt.NoFocus)
        self._pf_table.setAlternatingRowColors(False)
        self._pf_table.setStyleSheet(
            "QTableWidget { border: none; background: transparent; }"
            "QTableWidget::item { border: none; padding: 0px 10px; }"
            "QTableWidget::item:hover { background: transparent; }"
            "QTableWidget::item:selected { background: transparent; }"
            "QTableWidget::item:focus { outline: none; }"
        )
        # Row hover/selection has to be painted by a delegate: the theme styles
        # QTableWidget::item, which makes item.setBackground() a no-op.
        self._pf_delegate = RowHighlightDelegate(self._pf_row_color, self._pf_table)
        self._pf_table.setItemDelegate(self._pf_delegate)
        self._pf_viewport = self._pf_table.viewport()
        self._pf_viewport.installEventFilter(self)
        self._pf_table.cellEntered.connect(self._on_partial_cell_hover)
        self._pf_table.cellClicked.connect(self._on_category_row_clicked)
        pf_lay.addWidget(self._pf_table)

        two_col.addWidget(pf_panel, stretch=1)

        # Right panel: Operator Feed
        feed_panel = Panel()
        feed_lay = feed_panel.with_layout(vertical=True, margins=(12, 10, 12, 10), spacing=6)

        self._of_hdr_frame = QFrame()
        self._of_hdr_frame.setFixedHeight(24)
        of_hdr = QHBoxLayout(self._of_hdr_frame)
        of_hdr.setContentsMargins(0, 0, 0, 0)
        of_hdr.setSpacing(8)
        of_title = QLabel(tr("OPERATOR FEED"))
        of_title.setStyleSheet("font-family: 'Silkscreen', 'JetBrains Mono'; font-size: 9px; letter-spacing: 2px;")
        of_hdr.addWidget(of_title)
        of_sub = QLabel(tr("// stdout"))
        of_sub.setObjectName("Muted")
        of_sub.setStyleSheet("font-family: 'JetBrains Mono'; font-size: 9px;")
        of_hdr.addWidget(of_sub)
        of_hdr.addStretch()
        self._btn_retry_ai = QPushButton(tr("Retry failed"))
        self._btn_retry_ai.setObjectName("Ghost")
        self._btn_retry_ai.setCursor(Qt.PointingHandCursor)
        self._btn_retry_ai.setStyleSheet("font-size: 10px; padding: 2px 8px;")
        self._btn_retry_ai.setVisible(False)
        self._btn_retry_ai.clicked.connect(self._retry_failed_ai)
        of_hdr.addWidget(self._btn_retry_ai)
        self._ai_queue_lbl = QLabel("")
        self._ai_queue_lbl.setObjectName("Dim")
        self._ai_queue_lbl.setStyleSheet("font-family: 'JetBrains Mono'; font-size: 10px;")
        of_hdr.addWidget(self._ai_queue_lbl)
        feed_lay.addWidget(self._of_hdr_frame)
        self._of_hdr_sep = QFrame()
        self._of_hdr_sep.setFixedHeight(1)
        feed_lay.addWidget(self._of_hdr_sep)

        self._feed = OperatorFeed(show_header=False)
        feed_lay.addWidget(self._feed)

        two_col.addWidget(feed_panel, stretch=1)

        layout.addLayout(two_col, stretch=1)

        scroll.setWidget(content)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(scroll)
        self._apply_panel_header_frames()
        self._refresh_folder_button()
        self._refresh_header_meta()
        self._refresh_idle_telemetry()

    # ─── Helpers ──────────────────────────────────────────────

    def _current_scan_mode(self) -> str:
        return self._mode_combo.currentData() or "smart"

    def _apply_panel_header_frames(self):
        from app.themes.theme_manager import get_palette
        border = get_palette().get("border", "#213028")
        for frame in (self._pf_hdr_frame, self._of_hdr_frame):
            style_container(frame, "background: transparent; border: none;")
        sep_qss = f"background: {border}; border: none;"
        self._pf_hdr_sep.setStyleSheet(sep_qss)
        self._of_hdr_sep.setStyleSheet(sep_qss)

    def _rebuild_chips(self):
        """Rebuild pipeline chips to match the current scan mode."""
        progress = getattr(self, "_chip_progress", {})
        if self._pipeline_state == "idle":
            progress = {}
        else:
            progress.update({key: (chip._state, chip._metric.text().strip())
                             for key, chip in zip(getattr(self, "_chip_keys", []), self._chips)})
        self._chip_progress = progress
        # Clear existing
        for chip in self._chips:
            self._chips_container.removeWidget(chip)
            chip.hide()   # removeWidget alone leaves it drawn
            chip.deleteLater()
        self._chips.clear()

        mode = self._current_scan_mode()
        if self._scan_state and self._scan_state.scanned_count:
            mode = self._scan_state.scan_mode
        stages = _get_stages_smart() if mode == "smart" else _get_stages_all()
        self._chip_keys = [key for _, key in stages]
        for column, (label, key) in enumerate(stages):
            chip = _PipelineChip(label, "idle")
            if key == "duplicates":
                chip.add_action(tr("Skip"), tr("Skip the duplicate comparison and go on "
                                               "with the scan"), self._skip_duplicates)
            if key in progress:
                chip.set_state(*progress[key])
            self._chips.append(chip)
            self._chips_container.addWidget(chip, 0, column)
        self._pipeline_arrangement = None
        self._show_duplicate_skip()

    def _layout_pipeline(self):
        if not hasattr(self, "_time_holder"):
            return
        room = max(1, self.width() - 90)
        widths = [chip.sizeHint().width() for chip in self._chips]
        stages_width = sum(widths) + 6 * max(0, len(widths) - 1)
        stacked = (stages_width + self._metrics_row.sizeHint().width()
                   + self._time_holder.width() + 24 > room)
        columns = next((n for n in (len(widths), 3) if sum(
            max(widths[i::n], default=0) for i in range(n)) + 6 * (n - 1) <= room), 2)
        arrangement = (stacked, columns)
        if arrangement == getattr(self, "_pipeline_arrangement", None):
            return
        self._pipeline_arrangement = arrangement
        self._metrics_grid.removeWidget(self._chips_holder)
        if stacked:
            self._metrics_grid.addWidget(self._chips_holder, 1, 0, 1, 4)
        else:
            self._metrics_grid.addWidget(self._chips_holder, 0, 1)
        for index, chip in enumerate(self._chips):
            self._chips_container.removeWidget(chip)
            self._chips_container.addWidget(chip, index // columns, index % columns)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._layout_pipeline()
        self._fit_header()

    def _fit_header(self):
        """Room for Pause in a small window: the mode cannot be changed until
        the comparison ends, so its box gives way. All of them together pushed
        the screen past the window's edge, and Stop with it."""
        if hasattr(self, "_btn_pause"):
            self._mode_combo.setVisible(self._btn_pause.isHidden() or self.width() >= 1100)

    def _on_mode_changed(self, _index):
        self._rebuild_chips()
        self._refresh_header_meta()

    @staticmethod
    def _compact_text(text: str, max_len: int) -> str:
        if len(text) <= max_len:
            return text
        if max_len <= 3:
            return text[:max_len]
        return f"{text[:max_len - 1]}…"

    @staticmethod
    def _compact_path_display(path: str, max_len: int = 32) -> str:
        clean = path.replace("\\", "/").rstrip("/")
        if len(clean) <= max_len:
            return clean
        parts = [p for p in clean.split("/") if p]
        if len(parts) >= 3:
            root = parts[0]
            tail = "/".join(parts[-2:])
            candidate = f"{root}/.../{tail}"
            if len(candidate) <= max_len:
                return candidate
        keep = max(8, max_len // 2 - 2)
        return f"{clean[:keep]}...{clean[-keep:]}"

    def _format_folder_button_text(self) -> str:
        if not self._selected_folder:
            return tr("Select folder...")
        return self._compact_path_display(self._selected_folder, 34)

    def _refresh_folder_button(self):
        self._btn_folder.setText(self._format_folder_button_text())
        self._btn_folder.setToolTip(self._selected_folder or tr("Choose a scan target folder."))
        self._apply_target_field_style()

    def _header_status_meta_text(self) -> str:
        """Quiet sub-detail below the status badge.

        The badge carries the single operational state (Idle / Scanning /
        AI Active / Complete / …). This line never repeats that label — it
        shows only live AI queue counts, and is blank otherwise.
        """
        done, total, active, failed = self._last_ai_snapshot
        pending = max(total - done - active - failed, 0)
        if self._pipeline_state == "ai_classifying" and (active > 0 or pending > 0):
            parts = []
            if active > 0:
                parts.append(tr("{count} active", count=active))
            parts.append(tr("{count} pending", count=pending))
            return self._compact_text(" · ".join(parts), 24)
        return ""

    def _refresh_header_meta(self):
        return

    def _update_findings_title(self):
        """"Partial" is a claim about the run, so it has to follow the run.

        The table is genuinely partial while the pipeline is working, and the
        heading warns you not to trust the totals yet. Once the pipeline is
        complete those totals are final and the warning is simply wrong — it
        was still there on a finished scan, telling the user their results were
        incomplete. A stopped or halted run keeps the old title, because there
        the findings really are partial.
        """
        complete = self._pipeline_state == "complete"
        self._pf_title.setText(tr("FINDINGS") if complete else tr("PARTIAL FINDINGS"))

    def _mark_ai_skipped(self):
        """AI never ran, so there is no progress to report — not 0% of it.

        "0%" beside a stage chip that says "skipped" reads as a job that stalled
        before it started. An em dash is the same thing this screen already
        shows when the queue turns out to be empty.
        """
        self._ai_bar.setValue(0)
        self._ai_prog_lbl.setText("—")

    def _refresh_idle_telemetry(self):
        is_idle = self._pipeline_state == "idle"
        self._scan_prog_lbl.setVisible(not is_idle)
        self._dup_prog_lbl.setVisible(not is_idle)
        self._ai_prog_lbl.setVisible(not is_idle)
        self._elapsed_hdr.setVisible(not is_idle)
        self._elapsed_lbl.setVisible(not is_idle)
        self._current_path_lbl.setVisible(not is_idle)
        self._count_lbl.setVisible(not is_idle)
        self._items_suffix.setVisible(not is_idle)
        self._size_lbl.setVisible(not is_idle)
        if is_idle:
            self._current_path_lbl.clear()
            self._scan_prog_lbl.clear()
            self._show_duplicate_bar()
            self._ai_prog_lbl.clear()

    def focus_target_picker(self):
        """Move keyboard focus to the target selector."""
        self._btn_folder.setFocus(Qt.FocusReason.TabFocusReason)

    def prepare_new_scan(self):
        """Reset Analyze into a ready state for picking a fresh target."""
        if self.duplicate_activity():
            return
        if self._scan_state and not self._scan_state.is_running:
            self._scan_state.clear()
        self._selected_folder = ""
        self._scan_roots = []
        self._resuming = False
        self._pipeline_state = "idle"
        self._filesystem_complete = False
        self._grouping_complete = False
        self._ai_complete = False
        self._last_ai_snapshot = (0, 0, 0, 0)
        self._sub.setText(tr("Select a folder target to begin"))
        self._btn_scan.setEnabled(False)
        self._btn_scan.setText(tr("Start scan"))
        self._refresh_folder_button()
        self._update_drive_readout()
        self._refresh_header_meta()
        self._refresh_idle_telemetry()
        self.focus_target_picker()

    def eventFilter(self, obj, event):
        if (obj is getattr(self, "_pipeline_content", None)
                and event.type() == QEvent.LayoutRequest):
            self._layout_pipeline()
        # Compared with the viewport kept at installation, never fetched
        # through the table: this filter also sees events while the screen is
        # torn down, and then the table can hand back a pointer to a viewport
        # already freed. Wrapping that pointer was a native crash.
        if obj is getattr(self, "_pf_viewport", None):
            if event.type() == QEvent.Leave:
                self._hover_row = -1
                self._refresh_partial_table_row_styles()
            elif event.type() == QEvent.MouseMove:
                try:
                    pos = event.position().toPoint()
                except AttributeError:
                    pos = event.pos()
                index = self._pf_table.indexAt(pos)
                row = index.row() if index.isValid() else -1
                if row != self._hover_row:
                    self._hover_row = row
                    self._refresh_partial_table_row_styles()
        return super().eventFilter(obj, event)

    def _on_partial_cell_hover(self, row: int, _col: int):
        if row != self._hover_row:
            self._hover_row = row
            self._refresh_partial_table_row_styles()

    def _pf_row_color(self, row: int):
        """Background for one category row, or None to leave it untinted.

        Read by RowHighlightDelegate on every repaint, so hover and the clicked
        row survive the table being rebuilt underneath them mid-scan.
        """
        from app.themes.theme_manager import get_palette
        p = get_palette()
        if row == self._selected_pf_row:
            return QColor(p.get("accent_soft", "#1b2e22"))
        if row == self._hover_row:
            # panel_hover is a visibly distinct surface; tint_bg was so close to
            # the panel background that the highlight was imperceptible.
            return QColor(p.get("panel_hover", "#1d2c25"))
        return None

    def _refresh_partial_table_row_styles(self):
        if not hasattr(self, "_pf_table") or self._pf_table is None:
            return
        self._pf_table.viewport().update()

    # ─── Actions ─────────────────────────────────────────────

    def _pick_folder(self):
        folder = QFileDialog.getExistingDirectory(
            self, "Select scan target", "",
            QFileDialog.ShowDirsOnly | QFileDialog.DontResolveSymlinks,
        )
        if folder:
            self._selected_folder = folder
            self._scan_roots = []  # single-folder scan — clear any all-drives selection
            self._sub.setText(tr("Folder selected · choose mode and start"))
            self._btn_scan.setEnabled(True)
            self._refresh_folder_button()
            self._refresh_header_meta()
            self._update_drive_readout()
            self._feed.add_line(f"[scan] target selected: {folder}")

    def _pick_all_drives(self):
        """Select every fixed drive as the scan target."""
        from app.services import drives
        from app.models.finding import _format_size
        fixed = [d for d in drives.list_drives() if d.kind == "Fixed"]
        if not fixed:
            # No psutil / no classifiable drives — fall back to the current drive.
            self._feed.add_line("[scan] no fixed drives detected — pick a folder instead")
            self._sub.setText(tr("Could not detect fixed drives · choose a folder"))
            return
        self._scan_roots = [d.mountpoint for d in fixed]
        self._selected_folder = tr("All drives")
        total = sum(d.total for d in fixed)
        used = sum(d.used for d in fixed)
        letters = ", ".join(d.mountpoint.rstrip("\\/") for d in fixed)
        self._sub.setText(tr("All fixed drives selected · choose mode and start"))
        self._btn_scan.setEnabled(True)
        self._refresh_folder_button()
        self._refresh_header_meta()
        self._drive_lbl.setText(tr(
            "{drives} · {count} fixed drives · {used} used of {total}",
            drives=letters, count=len(fixed),
            used=_format_size(used), total=_format_size(total),
        ))
        self._drive_lbl.setVisible(True)
        self._feed.add_line(f"[scan] target: all fixed drives ({letters})")

    def _update_drive_readout(self):
        """Show the target drive's type and capacity (psutil-backed, optional)."""
        if not self._selected_folder:
            self._drive_lbl.setText("")
            self._drive_lbl.setVisible(False)
            return
        from app.services import drives
        from app.models.finding import _format_size
        info = drives.summarize(self._selected_folder)
        if not info:
            self._drive_lbl.setVisible(False)
            return
        drive = info.mountpoint.rstrip("\\/") or info.mountpoint
        self._drive_lbl.setText(tr(
            "{drive} · {kind} · {free} free of {total}",
            drive=drive, kind=tr(info.kind),
            free=_format_size(info.free), total=_format_size(info.total),
        ))
        self._drive_lbl.setVisible(True)

    def _on_scan_btn(self):
        """Toggle between Start and Stop."""
        if self._scan_active:
            self._stop_scan()
        elif self.duplicate_activity():
            self.stop_duplicates()      # one asked for after the scan
        else:
            self._start_scan()

    def _on_pause_btn(self):
        if self.duplicate_activity():
            self.pause_duplicates(not self._dup_worker.is_paused)

    def _show_duplicate_buttons(self):
        """Pause while duplicates are compared, and a Stop that ends it."""
        busy = bool(self.duplicate_activity()) and not self._dup_worker.is_off
        self._btn_pause.setVisible(busy)
        self._fit_header()
        if not busy:
            return
        worker = self._dup_worker
        self._btn_pause.setText(tr("Resume") if worker.is_paused else tr("Pause"))
        self._btn_pause.setEnabled(not worker.cancel_requested)
        if worker.cancel_requested and not worker.skip_requested:
            self._set_scan_button_stopping()
        elif not self._scan_active and self._btn_scan.text() != tr("Stop"):
            self._update_scan_button_state(tr("Stop"))

    def _start_scan(self):
        if not self._selected_folder or not self._scan_state:
            return
        # Never two scans at once. The button is disabled while the previous
        # worker winds down, but a disabled button is a UI state and this is
        # the invariant — reachable by keyboard, by a queued click, or by any
        # future caller of this method.
        if self._scan_worker_alive():
            self._feed.add_line("[scan] still stopping the previous run")
            return
        if self.duplicate_activity():
            return

        from app.services.scanner import ScanWorker

        # Set scan mode
        mode = self._current_scan_mode()
        if not self._resuming:
            self._scan_state.set_scan_mode(mode)
        self._rebuild_chips()

        # Reset UI — skip clear when resuming (state already restored)
        if not self._resuming:
            self._scan_state.clear()
            # Fresh scan: set run_mode to "new" for clean AI state
            self._scan_state._run_mode = "new"
            # Drop the previous scan's category rows right away so they don't
            # linger on screen until the new scan produces entities.
            self._pf_table.setRowCount(0)
            self._selected_pf_row = -1
            self._pf_count.setText("")
        else:
            # Resume: set run_mode to "resume" to allow cache reuse
            self._scan_state._run_mode = "resume"
        # Capture restored count before resetting UI — for resume the counter
        # should start at the previously-found count, not at 0.
        self._scan_offset = self._scan_state.total_count if self._scan_state else 0

        self._resuming = False
        # Tell ScanState the root(s) so entity detection partitions per drive.
        # Set after clear() (which resets roots) so an all-drives scan keeps them.
        self._scan_state.set_scan_roots(self._scan_roots or [self._selected_folder])
        self._scan_state.set_running(True, self._selected_folder)
        self._set_badge(tr("Scanning"), "running")

        self._scan_active = True
        self._entity_processed = 0
        self._entity_total = 0
        self._last_ai_snapshot = (0, 0, 0, 0)

        # Initialize pipeline state
        self._pipeline_state = "scanning_filesystem"
        self._filesystem_complete = False
        self._grouping_complete = False
        self._ai_complete = False
        self._last_ai_snapshot = (0, 0, 0, 0)

        # Finalization tracking (fail-safe against infinite finalizing)
        self._finalization_started = 0.0
        self._finalization_warned = False

        self._update_scan_button_state()  # Set to Stop (red)
        self._refresh_idle_telemetry()
        self._btn_folder.setEnabled(False)
        self._mode_combo.setEnabled(False)
        # When scanning a whole drive we know the denominator up front (on-disk
        # used space), so the scan bar can show a real % by size. For sub-folder
        # targets the volume's used space is meaningless → stay indeterminate.
        self._scan_byte_budget = self._compute_byte_budget(self._selected_folder)
        if self._scan_byte_budget > 0:
            _set_determinate(self._scan_bar, 0, "#7cc596")
            self._scan_prog_lbl.setText("0%")
        else:
            _set_indeterminate(self._scan_bar, "#7cc596")
            self._scan_prog_lbl.setText("...")
        self._show_duplicate_bar()
        self._ai_bar.setValue(0)
        self._ai_prog_lbl.setText("0%")
        self._ai_queue_lbl.setText("")
        count_start = f"{self._scan_offset:,}" if self._scan_offset else "0"
        self._count_lbl.setText(count_start)
        self._size_lbl.setText("")
        self._pf_sub.setText(tr("// Updating live"))
        mode_label = tr("Adaptive scan running") if mode == "smart" else tr("Full scan running")
        self._sub.setText(mode_label)
        self._refresh_header_meta()

        # Set pipeline chips
        for chip in self._chips:
            chip.set_state("pending")
        self._chips[0].set_state("active")

        # Connect entity detection signals for smart mode
        if mode == "smart":
            self._grouping_context = self._scan_state.session_context
            try:
                self._scan_state.entities_ready.connect(self._on_entities_ready)
                self._scan_state.entity_progress.connect(self._on_entity_progress)
            except RuntimeError:
                pass

        # Start elapsed timer
        self._start_time = time.time()
        self._elapsed_timer.start()

        # Connect throttled UI refresh
        self._scan_state.ui_refresh.connect(self._on_ui_refresh)

        # Connect scan_state log lines to feed (once)
        if not self._state_log_connected:
            self._scan_state.log_line.connect(self._on_state_log)
            self._state_log_connected = True

        # Create and start worker (pass known paths for resume dedup).
        skip = set(self._scan_state.known_paths) if self._scan_state else set()
        store = getattr(self._scan_state, "_settings_store", None)
        cross_volumes = bool(store.get("scan_cross_volumes", False)) if store else False
        # On resume, hand the worker the frontier from the interrupted run so it
        # continues from there instead of re-walking the whole tree. The frontier
        # is only populated by restore_from_session (cleared on a fresh clear()),
        # so it's a reliable resume signal even after self._resuming was reset.
        # Consume it so a later fresh scan can't inherit a stale frontier.
        resume_stack = list(self._scan_state.resume_frontier) if self._scan_state else []
        if self._scan_state:
            self._scan_state._resume_frontier = []
        # Parented to this screen so the app-close shutdown sweep (which finds
        # live workers via findChildren(QThread)) can halt and wait for it. An
        # unparented scan thread is invisible there and would still be running
        # when the process tears down — the exact "QThread: Destroyed while
        # thread is still running" abort that sweep exists to prevent.
        # Multi-root only for "Scan all drives"; a single folder passes roots=None
        # so the worker behaves exactly as before.
        roots = self._scan_roots or None
        # Retire the previous worker before its reference is overwritten. A
        # finished-but-never-joined QThread terminates the process when it is
        # destroyed, and reassigning this attribute is what drops the last
        # reference to it.
        from app.services.workers import retire_worker
        retire_worker(self._worker)
        self._worker = ScanWorker(self._selected_folder, skip_paths=skip,
                                  cross_volumes=cross_volumes,
                                  resume_stack=resume_stack,
                                  roots=roots,
                                  parent=self)
        self._worker.batch_ready.connect(self._on_batch)
        self._worker.progress.connect(self._on_progress)
        self._worker.log.connect(self._on_worker_log)
        self._worker.skipped.connect(self._on_skipped_batch)
        self._worker.finished_scan.connect(self._on_scan_finished)
        self._worker.frontier_update.connect(self._scan_state.on_frontier_update)
        self._worker.start()

    def _stop_scan(self):
        """Full stop: cancel filesystem scan + entity detection + AI queue, preserve partial results."""
        self._feed.add_line("[scan] stop requested")
        if self._pipeline_state == "comparing_duplicates":
            # The scan is whole and grouped. Only the extras end here.
            self._stop_duplicate_detection()
            self._scan_state.stop_ai_queue()
            return
        
        # Set pipeline state to stopped
        self._pipeline_state = "stopped"
        self._filesystem_complete = False
        self._grouping_complete = False
        self._ai_complete = False
        
        # CRITICAL: Stop the elapsed timer immediately when user stops
        self._elapsed_timer.stop()
        self._ai_poll.stop()
        
        if self._worker:
            self._worker.halt()
        self._stop_duplicate_detection()
        if self._scan_state:
            self._scan_state.stop_all()
        
        # Disconnect entity detection signals so late-firing callbacks don't confuse stopped state
        self._disconnect_grouping()

        # Reset AI connection flag so next scan reconnects signals properly
        self._ai_connected = False

        # The button reports "Stopping…" until the worker has actually exited;
        # _on_scan_finished puts it back to Start. _btn_folder already waits for
        # the same signal — opening the folder dialog while the worker thread is
        # still alive causes a freeze on slow/large drives.
        self._scan_active = False
        if self._scan_worker_alive():
            self._set_scan_button_stopping()
            # The header said "Adaptive scan running" throughout the stopping
            # window, directly above a button reading "Stopping…". It is only
            # corrected in _on_scan_finished, which by definition has not run
            # yet — so the one moment the two disagreed was the moment the user
            # was watching them.
            self._sub.setText(tr("Stopping the scan · partial results are kept"))
        else:
            self._reset_scan_button()
        _set_determinate(self._scan_bar, 0, "#8a9b8f")
        self._scan_prog_lbl.setText(tr("Stopped"))
        self._show_duplicate_bar()
        self._refresh_idle_telemetry()
        self._refresh_header_meta()

    def _set_badge(self, text: str, variant: str):
        """Update the status badge in place without changing layout."""
        self._refresh_header_meta()

    def _update_scan_button_state(self, text: str = ""):
        """Set button to Stop state (red) during active scan."""
        self._btn_scan.setText(text or tr("Stop scan"))
        self._btn_scan.setObjectName("Danger")
        self._btn_scan.setStyleSheet("")
        self._btn_scan.setEnabled(True)
        self._refresh_header_meta()

    def _set_scan_button_stopping(self):
        """Stopping is a state, not an instant.

        halt() only sets a flag; the worker notices it between directory
        entries, which on a slow or very wide directory is not immediate. The
        button used to jump straight back to "Start scan", enabled, while that
        thread was still alive — so it both reported a finished stop that had
        not finished, and invited a second scan on top of the first.
        _start_scan() had no guard against that.

        The folder button next to it already waits for _on_scan_finished for
        exactly this reason ("opening the folder dialog while the worker thread
        is still alive causes a freeze on slow/large drives"). Starting another
        scan is the worse version of that, and it was the one left unguarded.
        """
        self._btn_scan.setText(tr("Stopping…"))
        self._btn_scan.setEnabled(False)
        self._refresh_header_meta()

    def _scan_worker_alive(self) -> bool:
        worker = getattr(self, "_worker", None)
        try:
            return bool(worker is not None and worker.isRunning())
        except RuntimeError:
            return False        # the C++ side is already gone

    def _reset_scan_button(self):
        """Reset button to Start state (green) when scan is complete."""
        self._scan_active = False
        self._btn_scan.setText(tr("Start scan"))
        self._btn_scan.setObjectName("Primary")
        self._btn_scan.setStyleSheet("")  # Reset to theme default
        self._btn_scan.setEnabled(True)
        self._show_duplicate_buttons()      # a comparison can outlast the AI
        self._refresh_idle_telemetry()
        self._refresh_header_meta()

    def _on_entity_progress(self, phase: str, grouped_files: int, ungrouped_files: int, entities_created: int, coverage_pct: int = 0):
        """Handle entity detection progress updates.

        Uses real grouped_files / total_discovered_files for the progress bar
        — no artificial weighting. The bar switches from indeterminate to
        determinate as soon as entity detection begins.
        """
        if (not self._scan_active or not self._scan_state
                or self._grouping_context != self._scan_state.session_context):
            return

        total_files = self._scan_state.total_count if self._scan_state else 0

        stage_text = tr(_GROUPING_STAGES.get(phase, "Grouping storage…"))

        if phase == "complete":
            self._grouping_complete = True
            _set_determinate(self._scan_bar, 100, "#7cc596")
            self._scan_prog_lbl.setText("100%")
            self._chips[2].set_state(
                "done", tr("{count:,} grouped results", count=entities_created))
            self._feed.add_line(f"[smart] Entity Detection complete · {entities_created} entities · {coverage_pct}% coverage")
        else:
            # Real progress: grouped_files out of total discovered files
            if total_files > 0:
                real_pct = min(99, int(100 * grouped_files / total_files))
                _set_determinate(self._scan_bar, real_pct, "#7cc596")
                count_label = f"{grouped_files:,} / {total_files:,}"
                self._scan_prog_lbl.setText(f"{real_pct}%")
            else:
                # Total not yet known — stay indeterminate
                _set_indeterminate(self._scan_bar, "#7cc596")
                count_label = tr("{count:,} grouped", count=grouped_files)
                self._scan_prog_lbl.setText("...")

            chip_detail = tr(
                "{stage} · {count} · {results:,} grouped results",
                stage=stage_text, count=count_label, results=entities_created,
            )
            self._chips[2].set_state("active", chip_detail)

    # ─── Worker callbacks ────────────────────────────────────

    def _on_batch(self, findings):
        if self._scan_state:
            self._scan_state.add_findings(findings)

    def _compute_byte_budget(self, target: str) -> int:
        """On-disk used bytes of the target volume — but only for a drive root.

        Returns total-minus-free for the volume when *target* is a drive root
        (e.g. C:\\), which is the natural denominator for a "% of the disk
        scanned" bar. For sub-folder targets the whole-volume usage is not a
        meaningful denominator, so return 0 and the bar stays indeterminate.
        """
        try:
            tail = os.path.splitdrive(os.path.normpath(target))[1]
            if tail not in ("", "\\", "/", os.sep):
                return 0  # sub-folder target — no meaningful total
            import shutil
            return shutil.disk_usage(target).used
        except (OSError, ValueError):
            return 0

    def _update_scan_size_progress(self):
        """Drive the scan bar by on-disk bytes scanned vs. the volume's used
        space. Clamped to 99% (we legitimately skip protected/system space, so
        it never naturally reaches 100); the final snap to 100 happens when the
        filesystem phase completes.
        """
        budget = getattr(self, "_scan_byte_budget", 0)
        if budget <= 0 or not self._scan_state:
            return
        scanned = self._scan_state.total_size
        pct = min(99, int(100 * scanned / budget))
        _set_determinate(self._scan_bar, pct, "#7cc596")
        self._scan_prog_lbl.setText(f"{pct}%")

    def _on_ui_refresh(self):
        """Called by ScanState throttle timer (~400ms) — safe to update UI."""
        self._update_partial_table()
        # Update live scan metrics on chips
        if self._scan_state:
            count = self._scan_state.total_count
            size = self._scan_state.total_size_str
            self._count_lbl.setText(f"{count:,}")
            self._size_lbl.setText(f"· {size}")
        # Move the scan bar by size while the filesystem walk is running.
        if self._scan_active and not self._grouping_complete:
            self._update_scan_size_progress()

    def _on_progress(self, count, current_path):
        """Filesystem discovery progress — total is unknown, so bar stays indeterminate.

        We show live discovery counts and the current path instead of a fake percentage.
        count is new files found by the worker; _scan_offset is the restored baseline.
        """
        total = count + getattr(self, "_scan_offset", 0)
        self._count_lbl.setText(f"{total:,}")
        short = current_path[-55:] if len(current_path) > 55 else current_path
        self._current_path_lbl.setText(short)

        # Drive-root scans show a real % by size; sub-folder scans have no
        # known total, so the bar stays indeterminate and we show the count.
        if getattr(self, "_scan_byte_budget", 0) > 0:
            self._update_scan_size_progress()
        else:
            self._scan_prog_lbl.setText(f"{total:,}")

        # Chip transitions
        if count > 0 and self._chips[0]._state == "active":
            self._chips[0].set_state("done", f"{total:,}")
            self._chips[1].set_state("active")
        elif count > 0 and self._chips[1]._state == "active":
            self._chips[1].set_state("active", tr("{count:,} items", count=total))

        # Log milestones to feed (not every batch)
        if count > 0 and count % 10_000 == 0:
            elapsed = time.time() - self._start_time
            rate = int(count / max(elapsed, 0.01))
            size_str = self._scan_state.total_size_str if self._scan_state else ""
            self._feed.add_line(
                f"[scan] {count:,} items scanned · {size_str} · {rate:,}/s"
            )

    def _on_skipped_batch(self, entries: list):
        """Receive structured skipped/protected entries from ScanWorker."""
        if not self._scan_state or not entries:
            return
        self._scan_state.add_skipped_entries(entries)
        # Emit one feed line per unique reason (no path spam)
        from collections import Counter
        by_reason = Counter(e.get("reason", "Unknown") for e in entries)
        for reason, count in by_reason.items():
            self._feed.add_line(f"[protected] {reason}: {count} item(s) skipped")

    # ── Background work ───────────────────────────────────────────

    def busy_reason(self) -> str:
        if self._scan_worker_alive():
            return tr("a scan is running")
        if self.duplicate_activity():
            return tr("duplicates are being compared")
        return ""

    def duplicate_activity(self) -> str:
        from app.services.duplicate_detector import READING
        from app.services.workers import _is_running
        from app.widgets.duplicate_strip import drive_name, share

        worker, progress = self._dup_worker, self._dup_progress
        if worker is None or not _is_running(worker):
            return ""
        if worker.cancel_requested:
            return tr("Stopping duplicate comparison…")
        if worker.is_paused:
            return tr("Duplicate comparison paused")
        if progress is None:
            return tr("Duplicate comparison")
        if progress.phase == READING:
            return tr("Duplicate comparison · {drive} {percent}%",
                      drive=drive_name(progress.drive), percent=int(100 * share(progress)))
        return tr("Duplicate comparison · {done:,}/{total:,}",
                  done=progress.files, total=progress.total_files)

    # What the strip shows, and what its buttons and those above do.

    def duplicate_work(self) -> tuple:
        return self._dup_worker, self._dup_progress

    def duplicate_result(self) -> tuple:
        """(Result, drive asked for, groups it added) for the results on screen."""
        memory = self._dup_memory
        if (memory is None or self._scan_state is None
                or memory["context"] != self._scan_state.session_context):
            return None, "", 0
        return memory["result"], memory["asked"], memory["added"]

    def can_compare(self) -> bool:
        return bool(self._scan_state and self._scan_state.findings
                    and not self._scan_state.is_running and self._dup_worker is None)

    def pause_duplicates(self, pause: bool):
        if self._dup_worker is not None:
            (self._dup_worker.pause if pause else self._dup_worker.resume)()
            self.duplicate_activity_changed.emit()

    def stop_duplicates(self):
        self._stop_duplicate_detection()

    def _show_duplicate_skip(self):
        """Only in the scan's own stage. One asked for later has Stop."""
        if "duplicates" in self._chip_keys:
            self._chips[self._chip_keys.index("duplicates")].action.setVisible(
                self._pipeline_state == "comparing_duplicates"
                and bool(self.duplicate_activity()) and not self._dup_worker.cancel_requested
                and not self._dup_worker.is_off)

    def _skip_duplicates(self):
        """End the comparison and nothing else: the AI explanations are next."""
        if (self._pipeline_state != "comparing_duplicates" or not self.duplicate_activity()
                or self._dup_worker.cancel_requested):
            return
        self._feed.add_line("[dedup] " + tr("Skipping the rest of the comparison · "
                                            "the scan goes on"))
        self._dup_worker.skip()
        self.duplicate_activity_changed.emit()

    def _show_duplicate_chip(self):
        """The stage's own figure: how far it is, or how it ended."""
        if "duplicates" not in self._chip_keys:
            return
        chip = self._chips[self._chip_keys.index("duplicates")]
        if self.duplicate_activity():
            from app.widgets.duplicate_strip import stage_figure
            worker, progress = self.duplicate_work()
            chip.set_state("active", tr("Stopping…") if worker.cancel_requested
                           else tr("Paused") if worker.is_paused else stage_figure(progress))
            return
        if self._pipeline_state not in ("complete", "ai_classifying", "stopped"):
            return
        from app.services.duplicate_detector import DONE, OFF, SKIPPED
        result = self.duplicate_result()[0]
        groups = sum(e.entity_type == "duplicate_group" for e in self._scan_state.entities)
        chip.set_state("done", tr("Skipped (by setting)")
                       if result is not None and result.outcome == OFF
                       else tr("Skipped") if result is not None and result.outcome == SKIPPED
                       else tr("Stopped") if result is not None and result.outcome != DONE
                       else tr("Skipped") if result is not None and result.skipped and not groups
                       else tr_count("{count:,} duplicate groups", groups, singular="1 duplicate group", count=groups)
                       if result is not None or groups else tr("Not run"))

    def _show_duplicate_bar(self):
        value, text = self._duplicate_bar_state()
        self._dup_bar.setValue(value)
        self._dup_prog_lbl.setText(text)

    def _duplicate_bar_state(self) -> tuple[int, str]:
        """(percent, label) of the duplicate comparison, whatever the run is doing."""
        if self._pipeline_state == "idle":
            return 0, ""
        if self.duplicate_activity() and not self._dup_worker.is_off:
            from app.widgets.duplicate_strip import hashed_share
            worker, progress = self.duplicate_work()
            percent = int(100 * hashed_share(progress))
            paused = worker.is_paused and not worker.cancel_requested
            return percent, tr("Paused") if paused else f"{percent}%"
        if self._dup_worker is not None and not self.duplicate_activity():
            # It has ended, its result is on the way. Not a moment for "0%".
            return self._dup_bar.value(), self._dup_prog_lbl.text()
        if "duplicates" not in self._chip_keys:
            return 0, tr("Skipped")             # All files has no such stage
        if self._pipeline_state in ("scanning_filesystem", "grouping_entities"):
            return 0, tr("Skipped (by setting)") if self._duplicate_mode() == "off" else "0%"
        if self.duplicate_activity():
            return 0, tr("Skipped (by setting)")
        from app.services.duplicate_detector import DONE, OFF, SKIPPED
        result = self.duplicate_result()[0]
        if result is not None:
            if result.outcome == OFF:
                return 0, tr("Skipped (by setting)")
            if result.outcome == SKIPPED:
                return self._dup_bar.value(), tr("Skipped")
            if result.outcome != DONE:
                return self._dup_bar.value(), tr("Stopped")
            if result.skipped:
                return 0, tr("Skipped")
            return 100, "100%"
        if self._pipeline_state in ("stopped", "halted"):
            return 0, "—"
        if any(e.entity_type == "duplicate_group" for e in self._scan_state.entities):
            return 100, "100%"                  # reopened with what was found
        return 0, tr("Not run")

    def compare_drive(self, drive: str):
        """Read *drive* as well, which the automatic comparison left out."""
        result = self.duplicate_result()[0]
        if result is not None:
            self._start_duplicate_detection(result.read | {drive}, asked=drive)

    def compare_again(self):
        """Go on after a stop. What was read before is not read again."""
        result, asked, _added = self.duplicate_result()
        if result is not None:
            self._start_duplicate_detection(result.read, asked=asked,
                                            mode=self._dup_memory["mode"])

    def _stop_duplicate_detection(self):
        from app.services.workers import _is_running, _request_stop

        worker = self._dup_worker
        if worker is not None and _is_running(worker):
            _request_stop(worker)
            self.duplicate_activity_changed.emit()
        return worker

    def stop_background_work(self, timeout_ms: int = 3000) -> bool:
        from app.services.workers import stop_worker

        worker = self._stop_duplicate_detection()
        scanner_stopped = stop_worker(self._worker, timeout_ms)
        # History and UI rebuild must wait for the owner to join this worker.
        # A timeout leaves it parented to Analyze and still visibly active.
        duplicate_stopped = worker is None or worker.wait(timeout_ms)
        return scanner_stopped and duplicate_stopped

    def _disconnect_grouping(self):
        if self._grouping_context is None:
            return
        self._grouping_context = None
        if self._scan_state is not None:
            for signal, slot in ((self._scan_state.entities_ready, self._on_entities_ready),
                                 (self._scan_state.entity_progress, self._on_entity_progress)):
                try:
                    signal.disconnect(slot)
                except (RuntimeError, TypeError):
                    pass

    def _on_worker_log(self, line):
        """Log from ScanWorker — show in feed."""
        self._feed.add_line(line)

    def _on_state_log(self, line):
        """Log from ScanState (AI queue etc.) — show in feed."""
        self._feed.add_line(line)

    def _on_scan_finished(self):
        error = getattr(self._worker, "error", "")
        if error:
            self._scan_state.fail_analysis(error)
            self._scan_state.set_running(False)
            return
        # NOTE: Don't stop elapsed timer here - entity detection may still be running
        # Timer will stop when pipeline truly completes (in _on_entities_ready or _on_ai_queue_finished)
        try:
            self._scan_state.ui_refresh.disconnect(self._on_ui_refresh)
        except RuntimeError:
            pass

        was_stopped = self._scan_state.stopped if self._scan_state else False
        halted = self._scan_state.halted if self._scan_state else False
        count = self._scan_state.total_count if self._scan_state else 0
        size_str = self._scan_state.total_size_str if self._scan_state else "0 B"
        mode = self._current_scan_mode()

        # Finalize scan chips (first two always done)
        self._chips[0].set_state("done", f"{count:,}")
        self._chips[1].set_state("done", f"{count:,}")

        # Filesystem scan complete — but entity detection may still be running
        # Don't set to 100% yet; entity detection phase will take it 30% → 100%
        # Keep current progress (max 30%) until entity detection completes

        # Final scan summary in feed
        elapsed = time.time() - self._start_time
        rate = int(count / max(elapsed, 0.01))
        self._feed.add_line(
            f"[scan] complete · {count:,} items · {size_str} · "
            f"{rate:,}/s · {elapsed:.1f}s"
        )

        if was_stopped:
            self._set_badge(tr("Stopped"), "partial_halted")
            for chip in self._chips[2:]:
                if chip._state not in ("done",):
                    chip.set_state("failed")
        elif halted:
            self._set_badge(tr("Halted"), "partial_halted")
        else:
            # Mark filesystem as complete
            self._filesystem_complete = True
            
            if mode == "smart":
                self._pipeline_state = "grouping_entities"
                self._chips[2].set_state("active", tr("Grouping results…"))
                self._set_badge(tr("Scanning"), "running")
                self._feed.add_line("[scan] filesystem complete · starting entity grouping…")
                self._scan_state.duplicates_first = True
                # Switch bar from indeterminate to determinate at 0%
                # Entity detection will drive it to 100% with real file counts
                _set_determinate(self._scan_bar, 0, "#7cc596")
                self._scan_prog_lbl.setText("0%")
            else:
                self._chips[2].set_state("done")
                # All-files mode: scan is fully complete now
                self._filesystem_complete = True
                self._grouping_complete = True  # No grouping in all-files mode
                self._ai_complete = not (self._scan_state and self._scan_state.ai_explainer)  # AI may still run
                self._pipeline_state = "ai_classifying" if not self._ai_complete else "complete"
                _set_determinate(self._scan_bar, 100, "#7cc596")
                self._scan_prog_lbl.setText("100%")
                # Only reset button if AI is not running
                if self._ai_complete:
                    self._reset_scan_button()

        if was_stopped or halted:
            self._sub.setText(tr("Scan stopped · partial results preserved"))
        else:
            self._sub.setText(
                tr("Scan complete · {count:,} items · {size}").format(
                    count=count, size=size_str
                )
            )
        self._pf_sub.setText(tr("// Scan stopped") if was_stopped else (tr("// Scan halted") if halted else tr("// Scan complete")))
        self._refresh_header_meta()

        # Don't reset button here for smart mode — entity detection is still running
        # Button reset happens in:
        #   - _on_entities_ready() for smart mode
        #   - Here for all-files mode (handled above)
        #   - _stop_scan() when user stops
        if mode != "smart" or was_stopped or halted:
            # Only reset button for all-files mode or if stopped/halted
            self._reset_scan_button()
        # For smart mode that completed normally, button stays as "Stop" until entities ready

        if self._scan_state:
            self._scan_state.set_running(False)
            self._update_partial_table()
            self._wire_ai_signals()

            # For smart mode, AI starts after entity detection completes
            # (handled in _on_entities_ready via start_ai_queue).
            ai = self._scan_state.ai_explainer
            if ai and ai.is_running:
                self._activate_ai_ui(mode)
            elif mode != "smart":
                # All-files mode: no entity detection and no AI queue, so
                # neither _on_entities_ready nor _on_ai_queue_finished will ever
                # fire. Finish the pipeline here or the elapsed timer ticks
                # forever and the state stays stuck in "ai_classifying".
                self._chips[-1].set_state("done", tr("Not run"))
                self._mark_ai_skipped()
                self._ai_complete = True
                self._pipeline_state = "complete"
                self._update_findings_title()
                self._elapsed_timer.stop()
                self._ai_poll.stop()
                if not was_stopped and not halted:
                    self._set_badge(tr("Complete"), "completed")
                    self._scan_state.save_session_final("completed", background_large=True)

        # Re-enable folder/mode controls only after set_running(False) completes
        # so the user can't open the folder dialog while cleanup is still in flight.
        self._btn_folder.setEnabled(True)
        self._mode_combo.setEnabled(True)

        # Hand the finished worker back to Qt. It is parented to this screen, so
        # dropping our reference alone would leave the C++ object (and the
        # findings it still holds) alive for the life of the screen, piling up
        # one dead QThread per scan.
        #
        # retire_worker first, and that is load-bearing: finished_scan is
        # emitted as the last statement *inside* run(), so the thread has not
        # returned when this slot runs. deleteLater() on a QThread that is
        # still running destroys it mid-flight — std::terminate, 0xC0000409,
        # no traceback. Reproduced by scanning a drive, stopping, scanning
        # again and closing the window. The wait joins a thread that is
        # microseconds from returning, so it costs nothing.
        if self._worker is not None:
            from app.services.workers import retire_worker
            retire_worker(self._worker)
            self._worker.deleteLater()
            self._worker = None

    def _wire_ai_signals(self):
        """Connect AI explainer signals (idempotent)."""
        if self._ai_connected:
            return
        ai = self._scan_state.ai_explainer if self._scan_state else None
        if not ai:
            return
        try:
            ai.queue_finished.connect(self._on_ai_queue_finished)
            ai.queue_progress.connect(self._on_ai_progress)
            self._ai_connected = True
        except RuntimeError:
            pass

    def _activate_ai_ui(self, mode: str = None):
        """Set up AI progress display when queue starts."""
        if mode is None:
            mode = self._current_scan_mode()
        self._chips[-1].set_state("active")
        self._set_badge(tr("AI Active"), "running")
        self._ai_poll.start()

    def _on_entities_ready(self):
        """Called when entity detection finishes in smart mode."""
        # History publishes the same signal to refresh Findings. Only a
        # grouping run started by this Analyze screen may start a comparison.
        if not self._scan_state or self._grouping_context is None:
            return
        context = self._grouping_context
        self._disconnect_grouping()
        if (context != self._scan_state.session_context
                or getattr(self.window(), "_shutting_down", False)):
            return

        entity_count = self._scan_state.entity_count
        stopped = self._scan_state.current_phase == "stopped"

        self._grouping_complete = True
        self._pipeline_state = "stopped" if stopped else "comparing_duplicates"
        self._chips[2].set_state(
            "done", tr("{count:,} grouped results", count=entity_count))
        if not stopped:
            _set_determinate(self._scan_bar, 100, "#7cc596")
            self._scan_prog_lbl.setText("100%")
        self._update_partial_table()
        self._feed.add_line(f"[smart] {entity_count} semantic entities ready")

        if stopped:
            # A stopped run now commits the grouping it finished, so this slot
            # fires for it too. Everything below assumes a whole scan: it would
            # bar the progress at 100%, badge the run Complete, start duplicate
            # detection over a partial file list, and — worst — call
            # save_session_final("completed"), overwriting the preserved
            # "stopped" session that Resume needs to continue from.
            self._feed.add_line(
                f"[smart] stopped · {entity_count} entities from a partial scan")
            self._reset_scan_button()
            return

        self._start_duplicate_detection(mode=self._duplicate_mode())
        if self._dup_worker is None:
            self._duplicate_stage_over()        # nothing to compare
            self._show_duplicate_bar()
        else:
            self._scan_state.save_results_so_far()

    def _duplicate_stage_over(self):
        """Compared, stopped or given up: the run goes on to the AI either way."""
        self._wire_ai_signals()
        self._scan_state.finish_duplicates()
        if self._pipeline_state != "comparing_duplicates":
            return                              # it reported itself complete
        ai = self._scan_state.ai_explainer
        if ai and ai.is_running:
            self._pipeline_state = "ai_classifying"
            self._activate_ai_ui("smart")
            self._feed.add_line("[ai] AI classification in progress…")
        else:
            self._finish_without_ai()

    def _finish_without_ai(self):
        self._ai_complete = True
        self._pipeline_state = "complete"
        self._update_findings_title()
        self._chips[-1].set_state("done", tr("Not run"))
        self._mark_ai_skipped()
        self._set_badge(tr("Complete"), "completed")
        self._elapsed_timer.stop()
        self._feed.add_line(
            f"[smart] analysis complete · {self._scan_state.entity_count} entities")
        self._reset_scan_button()
        self._scan_state.save_session_final("completed", background_large=True)

    def _duplicate_mode(self) -> str:
        """Which drives a scan compares: "fast", "all" or "off"."""
        store = getattr(self._scan_state, "_settings_store", None)
        mode = store.get("duplicate_drives", "fast") if store else "fast"
        return mode if mode in ("all", "off") else "fast"

    def _start_duplicate_detection(self, include=(), asked: str = "", mode: str = "fast"):
        """Compare large files in the background, after grouping or on request.

        *include* names the slow drives to read as well. The run that follows a
        scan has none, only the *mode* from Settings: reading a USB drive in
        full is the user's call.
        """
        if (not self._scan_state or self._dup_worker is not None
                or getattr(self.window(), "_shutting_down", False)):
            return
        from app.services.duplicate_detector import DuplicateDetector
        findings = self._scan_state.findings
        if not findings:
            return
        threshold = 10
        store = getattr(self._scan_state, "_settings_store", None)
        if store:
            threshold = store.get("scan/dedup_threshold_mb", 10)
        context = self._scan_state.session_context
        if self._dup_memory is None or self._dup_memory["context"] != context:
            self._dup_memory = {"context": context, "known": {}, "result": None,
                                "asked": "", "added": 0}
        self._dup_memory["asked"] = asked
        self._dup_memory["mode"] = mode
        self._dup_worker = DuplicateDetector(
            findings, threshold_mb=threshold, parent=self, include=include,
            known=self._dup_memory["known"], mode=mode)
        self._dup_context = context
        self._dup_progress = None
        self._dup_worker.log_line.connect(self._feed.add_line)
        self._dup_worker.log_instead.connect(self._feed.replace_line)
        self._dup_worker.finished_with.connect(self._on_dup_result)
        self._dup_worker.progress.connect(self._on_dup_progress)
        self._dup_worker.finished.connect(self._on_dup_finished)
        self._dup_worker.start()
        self.duplicate_activity_changed.emit()

    def _on_dup_result(self, result):
        """Take over what was found, unless other results are open by now."""
        worker = self.sender()
        if (worker is None or worker is not self._dup_worker or self._scan_state is None
                or self._scan_state.session_context != self._dup_context
                or getattr(self.window(), "_shutting_down", False)):
            return
        self._dup_memory["result"] = result
        self._dup_memory["added"] = self._scan_state.set_duplicate_groups(
            result.groups, result.sizes)

    def _on_dup_progress(self, progress):
        if self.sender() is self._dup_worker and self.duplicate_activity():
            self._dup_progress = progress
            self.duplicate_activity_changed.emit()

    def _on_dup_finished(self, worker=None):
        worker = self.sender() if worker is None else worker
        if worker is None or worker is not self._dup_worker:
            return
        # Qt's finished signal can precede native thread-local cleanup.
        # Keep the owner and retry until wait confirms the thread is joined.
        if not worker.wait(0):
            QTimer.singleShot(25, self, lambda: self._on_dup_finished(worker))
            return
        from app.services.workers import retire_worker
        retire_worker(worker)
        self._dup_worker = None
        self._dup_context = self._dup_progress = None
        worker.deleteLater()
        closing = getattr(self.window(), "_shutting_down", False)
        if self._pipeline_state == "comparing_duplicates" and not closing:
            self._duplicate_stage_over()
        if not self._scan_active and not closing:
            self._reset_scan_button()
            self._btn_scan.setEnabled(bool(self._selected_folder))
        self.duplicate_activity_changed.emit()

    def _on_ai_queue_finished(self):
        """Called when the AI explanation queue finishes."""
        ai = self._scan_state.ai_explainer if self._scan_state else None
        if ai and ai.is_running:
            return
        self._ai_poll.stop()
        if not self._scan_active:
            # An out-of-band queue — e.g. a manual per-item "Ask AI" raised from
            # Findings after the run already completed. Don't re-finalize the
            # pipeline, re-badge it, or re-serialize the whole session.
            self._refresh_header_meta()
            return
        self._tick_ai_progress()  # final update
        self._chips[-1].set_state("done")
        self._ai_bar.setValue(100)
        self._ai_prog_lbl.setText("100%")
        if ai and ai._cancel.is_set():
            self._chips[-1].set_state("done", tr("Stopped"))
            self._ai_bar.setValue(int(100 * ai._total_done / max(1, ai._total_queued)))
            self._ai_prog_lbl.setText(tr("Stopped"))
        elif ai and getattr(ai, "_run", None) and not ai._run.completed:
            self._chips[-1].set_state("done", tr("Not run"))
            self._ai_bar.setValue(0)
            self._ai_prog_lbl.setText(tr("Not run"))
        
        # Mark AI as complete
        self._ai_complete = True
        
        # Explicit operator feed log
        self._feed.add_line("[ai] AI classification finished")
        
        # Only mark COMPLETE and reset button if grouping is also done
        if self._grouping_complete:
            self._pipeline_state = "complete"
            self._update_findings_title()
            self._set_badge(tr("Complete"), "completed")
            self._elapsed_timer.stop()  # Stop timer - pipeline truly complete
            self._feed.add_line("[smart] pipeline complete")
            self._reset_scan_button()  # All phases complete - reset button
            if self._scan_state:
                self._scan_state.save_session_final("completed", background_large=True)
        else:
            # Grouping still in progress - don't show COMPLETE yet
            self._feed.add_line("[ai] AI classification finished · waiting for entity grouping...")
        self._refresh_header_meta()
        
        if self._scan_state and self._scan_state.ai_explainer:
            try:
                self._scan_state.ai_explainer.queue_finished.disconnect(self._on_ai_queue_finished)
            except RuntimeError:
                pass
            self._ai_connected = False

    def _retry_failed_ai(self):
        """Re-enqueue entities/findings whose AI explanation failed."""
        if not self._scan_state:
            return
        ai = self._scan_state.ai_explainer
        if not ai:
            return
        entities = getattr(self._scan_state, '_entities', [])
        failed = [e for e in entities if getattr(e, 'ai_status', '') == 'failed']
        if not failed:
            return
        for e in failed:
            e.ai_status = 'none'
            e.ai_explanation = ''
            e.ai_error = ''
        self._scan_state._entity_dict_dirty = True
        self._btn_retry_ai.setVisible(False)
        ai.enqueue_entities(failed)
        if not ai.is_running:
            run_mode = getattr(self._scan_state, '_run_mode', 'new') or 'new'
            ai.start(run_mode=run_mode)
        self._activate_ai_ui()
        self._wire_ai_signals()
        self._ai_poll.start()
        self._feed.add_line(f"[ai] retrying {len(failed)} failed explanation(s)")

    def _tick_elapsed(self):
        elapsed = int(time.time() - self._start_time)
        h = elapsed // 3600
        m = (elapsed % 3600) // 60
        s = elapsed % 60
        self._elapsed_lbl.setText(f"{h:02d}:{m:02d}:{s:02d}")
        self._refresh_header_meta()

    def _on_ai_progress(self, done: int, total: int, active: int, failed: int):
        """Live telemetry from AI queue_progress signal."""
        self._update_ai_display(done, total, active, failed)

    def _tick_ai_progress(self):
        """Poll AI explainer state and update progress bar + telemetry."""
        if not self._scan_state or not self._scan_state.ai_explainer:
            return
        ai = self._scan_state.ai_explainer
        self._update_ai_display(
            ai._total_done, ai._total_queued,
            ai._active_count, ai._total_failed
        )

    def _update_ai_display(self, done: int, total: int, active: int, failed: int):
        """Update AI progress bar and telemetry labels."""
        self._last_ai_snapshot = (done, total, active, failed)
        if total > 0:
            pct = int(100 * done / total)
            self._ai_bar.setValue(pct)
            self._ai_prog_lbl.setText(f"{pct}%")
            pending = total - done - active - failed
            parts = [
                tr("{count} active", count=active),
                tr("{count} pending", count=max(pending, 0)),
            ]
            if failed > 0:
                parts.append(tr("{count} unavailable", count=failed))
            self._ai_queue_lbl.setText(" · ".join(parts))
            self._chips[-1].set_state("active", f"{done}/{total}")
            # Show retry button when there are failures and queue is idle
            self._btn_retry_ai.setVisible(failed > 0 and active == 0)
        else:
            self._ai_prog_lbl.setText("—")
            self._ai_queue_lbl.setText("")
        self._refresh_header_meta()

    def _update_partial_table(self):
        """Update Partial Findings panel with current data."""
        if not self._scan_state:
            return

        mode = self._current_scan_mode()
        entity_count = self._scan_state.entity_count

        # During active smart scan, only show counts — don't rebuild category
        # table. Clear any rows left from a previous scan so stale categories
        # don't linger until the new scan's entities are detected.
        if self._scan_active and mode == "smart" and entity_count == 0:
            total_items = self._scan_state.total_count
            self._pf_table.setRowCount(0)
            self._selected_pf_row = -1
            self._pf_count.setText(tr(
                "{count:,} filesystem items · {size}",
                count=total_items, size=self._scan_state.total_size_str,
            ))
            self._pf_sub.setText(tr("// Scanning — categories after entity detection"))
            return

        summary = self._scan_state.category_summary()

        if mode == "smart" and entity_count > 0:
            self._pf_count.setText(tr(
                "{entities} entities · {raw:,} raw items · {size}",
                entities=entity_count, raw=self._scan_state.scanned_count,
                size=self._scan_state.total_size_str))
            # A stopped run reaches here too now that its grouping is kept.
            # These are the categories of what was visited, not of the drive.
            self._pf_sub.setText(
                tr("// Partial — analysis was stopped")
                if self._scan_state.current_phase == "stopped"
                else tr("// Semantic grouping complete"))
        else:
            self._pf_count.setText(tr(
                "{count:,} filesystem items · {size}",
                count=self._scan_state.scanned_count,
                size=self._scan_state.total_size_str,
            ))
            self._pf_sub.setText(tr("// Raw file mode"))

        cats = sorted(summary.items(), key=lambda x: x[1]["size_bytes"], reverse=True)
        self._pf_table.setRowCount(len(cats))
        if self._selected_pf_row >= len(cats):
            self._selected_pf_row = -1
        for i, (cat, info) in enumerate(cats):
            set_row(self._pf_table, i, [
                tr(cat),
                f"{info['count']:,}",
                _format_size(info["size_bytes"]),
            ], align_right=[1, 2])
            self._pf_table.item(i, 0).setData(Qt.UserRole, cat)
        self._refresh_partial_table_row_styles()

    def _on_category_row_clicked(self, row, col):
        """Emit category name when a Partial Findings row is clicked."""
        if row < 0 or row >= self._pf_table.rowCount():
            return
        self._selected_pf_row = row
        self._pf_table.clearSelection()
        self._pf_table.setCurrentCell(-1, -1)
        self._refresh_partial_table_row_styles()
        cat_item = self._pf_table.item(row, 0)
        if cat_item:
            self.category_clicked.emit(cat_item.data(Qt.UserRole) or cat_item.text())

    # ─── Resume ──────────────────────────────────────────────

    def resume_scan(self, session_data: dict):
        """Resume an interrupted scan from saved session data.

        1. Restore previous findings into ScanState (dedup via known_paths).
        2. Set the target folder.
        3. Start a new scan that will skip already-known paths.
        4. After scan, AI queue picks up only unanalyzed items.
        """
        if not self._scan_state or self.duplicate_activity():
            return

        target = session_data.get("target", "")
        mode = session_data.get("scan_mode", "smart")
        if not target:
            return

        self._selected_folder = target
        self._scan_roots = list(session_data.get("scan_roots", []) or [])
        if not self._scan_roots and target in ("All drives", tr("All drives"), "Усі диски"):
            # Older multi-drive snapshots kept only a translated display label.
            from app.services.drives import list_drives
            self._scan_roots = [d.mountpoint for d in list_drives() if d.kind == "Fixed"]
        self._sub.setText(tr("Folder selected · ready to analyze"))
        self._btn_scan.setEnabled(True)
        self._refresh_folder_button()
        self._update_drive_readout()
        self._refresh_header_meta()

        # Set mode in combo
        for i in range(self._mode_combo.count()):
            if self._mode_combo.itemData(i) == mode:
                self._mode_combo.setCurrentIndex(i)
                break

        # Restore state first
        self._scan_state.set_scan_mode(mode)
        self._scan_state.clear()
        rescan = bool(session_data.get("findings_omitted") or
                      (session_data.get("scan_frontier") and not session_data.get("findings")))
        if not rescan:
            self._scan_state.restore_from_session(session_data)
        else:
            self._feed.add_line("[resume] per-file results were not saved; rescanning all selected roots")

        count = self._scan_state.total_count
        size_str = self._scan_state.total_size_str
        self._feed.add_line(f"[resume] restored {count:,} findings · {size_str}")
        self._feed.add_line(f"[resume] continuing scan on {target}")
        self._update_partial_table()

        # Start a continuation scan — _resuming flag prevents clear()
        self._resuming = not rescan
        self._start_scan()

    def set_target(self, target: str, *, roots=None, start=True):
        """Pre-fill the scan target (called from History re-run)."""
        self._selected_folder = target
        self._scan_roots = list(roots or [])
        if not self._scan_roots and target in ("All drives", tr("All drives"), "Усі диски"):
            from app.services.drives import list_drives
            self._scan_roots = [d.mountpoint for d in list_drives() if d.kind == "Fixed"]
        self._sub.setText(tr("Folder selected · ready to analyze"))
        self._btn_scan.setEnabled(True)
        self._refresh_folder_button()
        self._update_drive_readout()
        self._refresh_header_meta()
        self._feed.add_line(f"[history] re-run target: {target}")
        self._resuming = False
        if start:
            self._start_scan()
