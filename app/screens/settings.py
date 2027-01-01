"""Settings screen — compact workstation configuration with instant apply."""

from __future__ import annotations

import os
import logging
import threading
from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QComboBox, QCheckBox, QLineEdit, QFrame, QRadioButton,
    QScrollArea, QSlider, QStackedWidget, QProgressBar, QLayout,
)
from PySide6.QtCore import Qt, Signal, QEvent, QObject, QTimer, QSignalBlocker

from app.widgets.panels import Panel, apply_tactical_label
from app.widgets.controls import (ElidedLabel, TacticalCheckBox,
                                  TacticalComboBox, style_container)
from app.themes.theme_manager import THEME_NAMES, THEME_KEYS, get_palette, theme_signaller
from app.i18n import (available_languages, display_name, explanation_languages,
                      tr, tr_count)
from app.services.ollama_client import LOCAL_ENDPOINT
from app.services.model_download import ModelDownload


# ─── Helpers ───────────────────────────────────────────────

def _contains_widget_type(widget: QWidget, widget_types: tuple[type, ...]) -> bool:
    if isinstance(widget, widget_types):
        return True
    return any(isinstance(child, widget_types) for child in widget.findChildren(QWidget))


# The label and its description share one column. 208px was narrow enough to
# wrap "Local finds a model server already running on this machine — Ollama, LM
# Studio or llama.cpp — on its usual port" onto five lines while the page had
# 1919px to work with and used a third of it. 320px is still a column — the
# fields stay where they are and nothing grows to fill the window — but the
# prose reads in half as many lines, and it fits the app's 1100px minimum
# window with room to spare.
_LABEL_COL_WIDTH = 320

# Helper text under a field is the same kind of prose and was in the same
# state, wrapped to whatever width the control above it happened to have.
_HELPER_MAX_WIDTH = 460

_ROW_SPACING = 14

# Where a description goes when the window is wide enough to put it beside the
# controls instead of under the label. Same measure as the label column, so the
# page reads as two prose columns rather than two arbitrary ones.
_DESC_COL_WIDTH = _LABEL_COL_WIDTH

# The control column the description column starts after. Wide enough for the
# widest row on any page — the model row, at 676px in every shipped language —
# so that every description begins at the same x instead of trailing whatever
# its own row happens to contain.
#
# It is a floor for the controls, never a cap: a row that needs more than this
# gets more, and moves its own description right rather than being squeezed to
# fit one. Nothing does today, in any state or language, including the one row
# whose control is sized by a message chosen at runtime — the connection
# status. That is an invariant rather than an accident, so it is asserted in
# test_settings_description_column rather than enforced here by capping a
# sentence that a reader in trouble needs all of.
_CONTROL_COL_WIDTH = 676

# Below this width the description goes back under its label: both prose
# columns and the control column, plus what the page costs around them.
# Measured, not estimated - 74px of page and panel margins, 8px of vertical
# scrollbar, and 6px of slack so that a small style change does not put the
# widest row one pixel past the edge. At 80 it was two pixels short and the AI
# section overflowed at exactly the breakpoint width in all six languages;
# test_settings_fits_its_viewport is what says so.
_ROW_CHROME = 88
_DESC_SIDE_MIN_WIDTH = (_LABEL_COL_WIDTH + _ROW_SPACING + _CONTROL_COL_WIDTH
                        + _ROW_SPACING + _DESC_COL_WIDTH + _ROW_CHROME)


def _ollama_model_help() -> str:
    return tr("Any Ollama model id works — gemma3:4b, llama3.2:3b, "
              "qwen2.5-coder:7b, gpt-oss:20b. Models can require several "
              "gigabytes of disk space, and nothing downloads until you "
              "press Download.")


class _RowLine(QObject):
    """Keeps a row's label, control and description on one line.

    The line is the control's first one: *first* names the widget that stands on
    it, for a control that goes on below it. The label is as tall as that line,
    and a description beside the control starts level with it. Asked again
    whenever the control's size may have changed, because a style sheet, a
    connection state or another language each change it.
    """

    _WHEN = (QEvent.LayoutRequest, QEvent.Show, QEvent.Resize,
             QEvent.StyleChange, QEvent.FontChange)

    def __init__(self, label: QLabel, desc: QLabel | None, control: QWidget, first=None):
        super().__init__(control)
        self._label, self._desc, self._control = label, desc, control
        self._first = first or control
        self._reserved = None
        for widget in {control, control if callable(first) else self._first}:
            widget.installEventFilter(self)
        self.align()

    def eventFilter(self, watched, event):
        if event.type() in self._WHEN:
            self.align()
        return False

    def height(self) -> int:
        first = self._first() if callable(self._first) else self._first
        if first is None or (first is not self._control and first.isHidden()):
            return 0
        if first.isVisible():
            return first.height()       # wrapped text makes it differ from the hint
        first.ensurePolished()
        return min(max(first.sizeHint().height(), first.minimumHeight()),
                   first.maximumHeight())

    def align(self):
        self._label.ensurePolished()
        line = max(self.height(), self._label.fontMetrics().height())
        if self._label.minimumHeight() != line:
            self._label.setFixedHeight(line)
        d = self._desc
        if d is None:
            return
        d.ensurePolished()
        beside = d.pb_label_col.indexOf(d) < 0
        top = max(0, (line - d.fontMetrics().height()) // 2) if beside else 0
        if d.contentsMargins().top() != top:
            d.setContentsMargins(0, top, 0, 0)
        # A QLabel in a box layout is offered its one-line size hint, so the
        # height its text needs is reserved here.
        # Asked without the previous minimum, which the answer would include.
        now = (d.text(), d.minimumWidth(), top, d.fontMetrics().height())
        if now != self._reserved:
            self._reserved = now
            d.setMinimumHeight(0)
            d.setMinimumHeight(d.heightForWidth(d.minimumWidth()))


def _setting_row(label_text: str, desc: str, widget: QWidget, first=None) -> QVBoxLayout:
    """A setting row: label, control and description on one line.

    *first* is what stands on the first line of a control that has several, or a
    function that returns it.
    """
    p = get_palette()
    outer = QVBoxLayout()
    outer.setSpacing(0)
    outer.setContentsMargins(0, 0, 0, 0)

    row = QHBoxLayout()
    row.setSpacing(_ROW_SPACING)

    # Label column
    label_col = QVBoxLayout()
    label_col.setSpacing(4)
    lbl = QLabel(label_text)
    lbl.setStyleSheet("font-size: 12px;")
    lbl.setFixedWidth(_LABEL_COL_WIDTH)
    label_col.addWidget(lbl)
    if desc:
        d = QLabel(desc)
        d.setObjectName("Dim")
        d.setStyleSheet("font-size: 11px;")
        d.setWordWrap(True)
        d.setFixedWidth(_LABEL_COL_WIDTH)
        d.setAlignment(Qt.AlignLeft | Qt.AlignTop)
        label_col.addWidget(d)
        outer.desc_label = d
    row.addLayout(label_col)

    has_embedded_field = _contains_widget_type(widget, (QLineEdit, QComboBox, QSlider))
    has_choice_group = _contains_widget_type(widget, (QCheckBox, QRadioButton))
    is_interactive = has_embedded_field or has_choice_group
    text_only = isinstance(widget, QLabel) and not has_embedded_field and not has_choice_group
    row.setAlignment(label_col, Qt.AlignTop)

    # The previous "SettingsFieldWell" QFrame painted a darker rectangle
    # around every dropdown / checkbox / radio group / helper hint, which
    # read as an out-of-place dark green box on every settings page. Drop
    # the wrapper entirely — fields sit directly in the row column on the
    # panel background, matching the cleaner look of Home / Quick Cleanup.
    if text_only and not is_interactive:
        widget.setStyleSheet(
            f"font-family: 'JetBrains Mono'; font-size: 11px; color: {p.get('text_dim', '#8a9b8f')};"
        )
    if desc:
        # The control goes in a holder so the description column can be given a
        # floor to start after without that floor touching the control itself.
        # The holder is only built for rows that have a description, so rows
        # without one keep exactly the layout they had.
        holder = QWidget()
        holder_lay = QHBoxLayout(holder)
        holder_lay.setContentsMargins(0, 0, 0, 0)
        holder_lay.setSpacing(0)
        holder_lay.addWidget(widget, 0, Qt.AlignLeft | Qt.AlignTop)
        holder_lay.addStretch()
        row.addWidget(holder, 0, Qt.AlignLeft | Qt.AlignTop)
        # Both homes, so _apply_description_layout can move it between them
        # without having to rebuild or duplicate the label.
        d.setProperty("pbDescription", True)
        d.pb_row = row
        d.pb_label_col = label_col
        d.pb_holder = holder
    else:
        row.addWidget(widget, 0, Qt.AlignLeft | Qt.AlignTop)
    row.addStretch()

    outer.addLayout(row)
    line = _RowLine(lbl, d if desc else None, widget, first)
    if desc:
        d.pb_line = line
    return outer


def _panel_title(title: str, subtitle: str = "") -> QHBoxLayout:
    """Panel header matching design: pixel title + mono subtitle."""
    row = QHBoxLayout()
    row.setSpacing(10)
    t = QLabel(title)
    apply_tactical_label(t, font_size=11, letter_spacing=2)
    row.addWidget(t)
    if subtitle:
        s = QLabel(f"// {subtitle}")
        s.setObjectName("Muted")
        s.setStyleSheet("font-family: 'JetBrains Mono'; font-size: 10px;")
        row.addWidget(s)
    row.addStretch()
    return row


# The AI page's form grid. The label column lives in _setting_row; these are
# the two columns to its right, so a value and its action land in the same
# place in every row of a panel rather than wherever the text happened to end.
_VALUE_COL_WIDTH = 280      # matches the endpoint input; a minimum, not a cap
_ACTION_COL_WIDTH = 100

# The whole action column, wide enough for the longest translated button label,
# so that whatever follows it starts in the same place in every language.
_ACTION_COL_FULL_WIDTH = 180
# Keep the model facts readable whether they sit beside or below the controls.
_FACTS_COL_MIN_WIDTH = 200
_FACTS_COL_MAX_WIDTH = 430
_MODEL_ROW_SPACING = 8
_MODEL_FACTS_SIDE_MIN_WIDTH = (_LABEL_COL_WIDTH + _ROW_SPACING + _VALUE_COL_WIDTH
                               + _ACTION_COL_FULL_WIDTH + _FACTS_COL_MIN_WIDTH
                               + 2 * _MODEL_ROW_SPACING + _ROW_CHROME)
# Scan's value blocks are prose rather than fields, so they get their own,
# wider column — one width for both, so the page has a single value edge.
_SCAN_VALUE_WIDTH = 360
# Wide enough for a real %APPDATA% path on one line; see _storage_row.
_PATH_VALUE_WIDTH = 560
# A floor, not a guarantee: a Qt style sheet's min-height beats setFixedHeight,
# so the theme has the last word on the rendered height. What this buys is that
# both buttons reach it the same way, instead of one carrying an inline
# min-height that overrode #Ghost's padding while the other did not.
# A floor, never a ceiling. setFixedHeight() here set the maximum too, and the
# theme's own padding (7px top and bottom, plus the font) puts a styled button's
# minimum at 44 — so Qt raised the minimum above the maximum and the widget
# painted 44px in a slot the layout had reserved 32 for. The bottom 6px of Test
# and Refresh were clipped, which is what "buttons partially visible" was.
_ACTION_HEIGHT = 32


def _divider() -> QFrame:
    """Dashed-style divider between setting rows."""
    f = QFrame()
    f.setFixedHeight(1)
    f.setStyleSheet("background: transparent; border-top: 1px dashed palette(mid);")
    return f


def _human_size(num_bytes: int) -> str:
    """Byte count in the largest unit that keeps it readable.

    Delegates rather than repeating the ladder: this copy silently stopped at
    GB and missed the boundary-rounding fix the shared formatter carries.
    """
    from app.models.finding import _format_size
    return _format_size(num_bytes)


def _dir_size(path: str) -> tuple[int, int]:
    """(total bytes, file count) under *path*, or (0, 0) if it does not exist.

    os.walk rather than a recursive glob: this runs against the session store,
    which has reached several gigabytes, and must not build a list of every
    entry before it can report anything.
    """
    total = 0
    count = 0
    if not path or not os.path.isdir(path):
        return 0, 0
    for root, _dirs, files in os.walk(path):
        for name in files:
            try:
                total += os.path.getsize(os.path.join(root, name))
                count += 1
            except OSError:
                pass
    return total, count


class _StorageResult(QObject):
    """Carries measured storage sizes from the background thread to the UI."""
    result = Signal(dict)


class _ModelFactsResult(QObject):
    """Carries /api/show output from the worker thread. (model name, facts)."""
    result = Signal(str, dict)


class _DeleteResult(QObject):
    """Carries a removal outcome. (DELETE_* code, detail, model name)."""
    result = Signal(str, str, str)


class _ConnectionResult(QObject):
    """Carries a probe result from the background thread to the UI.

    (status, backend, models, runtime_path) rather than a formatted message:
    the wording belongs in the UI so it can be translated and re-translated on
    a language switch, and so the status can drive more than just a label.
    """
    result = Signal(object, str, str, list, str, str)


# ─── Settings Screen ──────────────────────────────────────

_SECTIONS = [
    ("general",   "General"),
    ("ai",        "AI"),
    ("scan",      "Scan"),
    ("about",     "About"),
]

_SECTION_SUBS = {
    "general":   "appearance · language · window",
    "ai":        "local model · explanation · performance",
    "scan":      "safeguards · cleanup method",
    "about":     "build · storage · diagnostics",
}


def _format_bytes(n: int) -> str:
    """Bytes for the download UI, in the same units the library list uses.

    format_model_size returns "" for 0 - correct where a size is unknown and
    must not be shown, but a progress line reading "of" with a blank either
    side is worse than "0 B". Only this screen needs that distinction.
    """
    from app.services.ollama_client import format_model_size
    return format_model_size(int(n or 0)) or "0 B"


def _add_localized_enum_items(combo: TacticalComboBox, values: list[str]) -> None:
    """Show translated enum labels while retaining canonical stored values."""
    for value in values:
        combo.addItem(tr(value), value)


class SettingsScreen(QWidget):

    settings_saved = Signal()

    # Class attributes, so a resizeEvent arriving while __init__ is
    # still running finds them rather than an AttributeError. Each is
    # rebound per instance, never mutated in place.
    _rows_built = False
    _desc_labels = None
    _desc_beside = None

    def __init__(self, theme_callback=None, settings_store=None,
                 is_busy_callback=None, parent=None, download=None):
        super().__init__(parent)
        self._theme_callback = theme_callback
        self._store = settings_store
        self._is_busy_callback = is_busy_callback
        self._styled_panels: list[QFrame] = []
        self._styled_inputs: list[QLineEdit] = []
        self._styled_combos: list[TacticalComboBox] = []
        self._styled_checkboxes: list[QCheckBox] = []
        self._styled_radios: list[QRadioButton] = []
        self._conn_result = _ConnectionResult(self)
        self._connection_generation = 0
        self._management_backend = self._management_endpoint = ""
        self._download = download if download is not None else ModelDownload(self)
        self._pull_result = self._download
        self._facts_result = _ModelFactsResult(self)
        self._facts_result.result.connect(self._on_model_facts)
        self._delete_result = _DeleteResult(self)
        self._delete_result.result.connect(self._on_model_deleted)
        self._pull_result.progress.connect(self._on_pull_progress)
        self._pull_result.done.connect(self._on_pull_done)
        self._pull_busy = False
        # Whether the server has sent a byte total yet. Not inferred
        # from the bar: a fresh QProgressBar already reports a maximum
        # of 100, which would read as "a size is known" before one is.
        self._pull_saw_total = False
        self._conn_result.result.connect(self._on_probe_result)
        self._storage_result = _StorageResult(self)
        self._storage_result.result.connect(self._on_storage_sizes)
        self._storage_targets: dict[str, str] = {}
        self._storage_size_lbls: dict[str, QLabel] = {}
        self._slider_timers: list[QTimer] = []
        self._lang_dirty = False
        self._build_ui()
        self._load_from_store()
        self._download.changed.connect(self._restore_download)
        self._restore_download(completed=True)
        self._sync_model_management()
        theme_signaller().theme_changed.connect(self._refresh_local_styles)

    @property
    def _pull_thread(self):
        return self._download.thread

    @property
    def _pull_cancel(self):
        return self._download.cancelled

    @_pull_cancel.setter
    def _pull_cancel(self, value):
        if value:
            self._download.cancel()
        elif not self._download.is_running:
            self._download._cancel = threading.Event()

    def _restore_download(self, completed=False):
        job = self._download
        if job.is_running:
            self._pull_input.setText(job.model)
            self._show_pull_state(tr("starting…"), True)
            self._pull_bar.setRange(0, 0)
            if job.sized_progress:
                self._on_pull_progress(*job.sized_progress)
            if job.latest_progress:
                self._on_pull_progress(*job.latest_progress)
            if job.cancelled:
                self._pull_status_lbl.setText(tr("stopping…"))
                self._btn_cancel_pull.setEnabled(False)
        elif completed and job.result:
            from app.services import ollama_client as oc
            code, _ = job.result
            message = (tr("Model downloaded successfully") if code == oc.PULL_OK
                       else tr("Stopped monitoring the download. Ollama may keep partial data and resume it later.")
                       if code == oc.PULL_CANCELLED else tr("Model download failed"))
            self._show_pull_state(message, False)

    def busy_reason(self):
        return tr("Downloading model…") if self._download.is_running else ""

    def detach_download_view(self):
        """Rebuild the view without cancelling or consuming its owner's job."""
        self._invalidate_connection()
        for signal, slot in ((self._download.progress, self._on_pull_progress),
                             (self._download.done, self._on_pull_done),
                             (self._download.changed, self._restore_download)):
            try:
                signal.disconnect(slot)
            except (RuntimeError, TypeError):
                pass

    def set_settings_store(self, store):
        self._store = store
        self._load_from_store()
        # About caches the config path when it builds its rows, so a store that
        # arrives afterwards left that row reading "unavailable" with a dead
        # Open folder button. main.py passes the store to __init__ and never
        # hits this, but the setter is public and the failure is silent.
        targets = getattr(self, "_storage_targets", None)
        if targets is not None and store is not None:
            targets["config"] = str(getattr(store, "config_path", "") or "")
            lbl = getattr(self, "_config_path_lbl", None)
            if lbl is not None:
                lbl.setText(targets["config"] or tr("unavailable"))

    # ─── Persistence ────────────────────────────────────────

    def reload_close_behavior(self):
        """Sync the close-while-busy dropdown with the stored value.

        Called on load and when the screen is shown, so a change made through
        the close dialog's 'Don't ask again' is reflected here too.
        """
        close_behavior = self._store.get("close_behavior", "ask") if self._store else "ask"
        idx = self._close_behavior_combo.findData(close_behavior)
        if idx >= 0:
            self._close_behavior_combo.blockSignals(True)
            self._close_behavior_combo.setCurrentIndex(idx)
            self._close_behavior_combo.blockSignals(False)

    def _load_from_store(self):
        """Load persisted settings into UI widgets."""
        if not self._store:
            return
        self._invalidate_connection()
        # Restoring a preference must not replay its persistence callback.
        _restore_blockers = [QSignalBlocker(control) for control in (
            self._tone_combo, self._length_combo, self._ai_lang_combo, self._lang_combo,
            self._cb_findings, self._cb_startups, self._cb_risky_only,
            self._cb_confirm_risky, self._cb_cross_volumes)]
        # Endpoint mode + address. Radios are set with signals blocked so
        # restoring the saved state can't fire the toggle handler and overwrite
        # the very values being loaded.
        is_local = self._store.get("ai_endpoint_mode", "local") != "server"
        for rb in (self._rb_ep_local, self._rb_ep_server):
            rb.blockSignals(True)
        self._rb_ep_local.setChecked(is_local)
        self._rb_ep_server.setChecked(not is_local)
        for rb in (self._rb_ep_local, self._rb_ep_server):
            rb.blockSignals(False)
        self._endpoint_input.setText(self._store.get("ai_endpoint"))
        self._apply_endpoint_mode_state(is_local)
        # Signals blocked: restoring a saved value must not look like a user
        # edit and trigger the debounced write-back.
        for slider, key in ((self._timeout_slider, "ai_timeout"),
                            (self._concurrent_slider, "ai_max_concurrent")):
            slider.blockSignals(True)
            slider.setValue(self._store.get(key))
            slider.blockSignals(False)
        self._timeout_val.setText(f"{self._store.get('ai_timeout')} s")
        self._concurrent_val.setText(str(self._store.get("ai_max_concurrent")))

        # Tone
        tone = self._store.get("ai_tone")
        for i in range(self._tone_combo.count()):
            if self._tone_combo.itemData(i) == tone:
                self._tone_combo.setCurrentIndex(i)
                break

        # Length
        length = self._store.get("ai_length")
        for i in range(self._length_combo.count()):
            if self._length_combo.itemData(i) == length:
                self._length_combo.setCurrentIndex(i)
                break

        # AI explanation language
        ai_lang = self._store.get("ai_explanation_language", "English")
        for i in range(self._ai_lang_combo.count()):
            if self._ai_lang_combo.itemData(i) == ai_lang:
                self._ai_lang_combo.setCurrentIndex(i)
                break

        # Toggles
        self._cb_findings.setChecked(self._store.get("ai_findings_enabled", False))
        self._cb_startups.setChecked(self._store.get("ai_startups_enabled", False))
        self._cb_risky_only.setChecked(self._store.get("ai_explain_risky_only"))

        # Cleanup safety. Cleanup recycles by default; permanent deletion is
        # offered only per run, for items Windows refused to recycle.
        self._cb_confirm_risky.setChecked(self._store.get("confirm_risky_cleanup", True))
        self._cb_cross_volumes.setChecked(self._store.get("scan_cross_volumes", False))
        with QSignalBlocker(self._duplicates_combo):
            self._duplicates_combo.setCurrentIndex(max(0, self._duplicates_combo.findData(
                self._store.get("duplicate_drives", "fast"))))

        # Close-while-busy behavior
        self.reload_close_behavior()

        # UI language
        ui_lang = self._store.get("ui_language", "English")
        for i in range(self._lang_combo.count()):
            if self._lang_combo.itemData(i) == ui_lang:
                self._lang_combo.setCurrentIndex(i)
                break
        self._lang_dirty = False
        self._btn_apply_lang.setEnabled(False)

        # Theme chip — restore visual selection
        saved_theme = self._store.get("theme", "forest")
        for i, key in enumerate(THEME_KEYS):
            self._theme_btns[i].setChecked(key == saved_theme)

        # Saved model — show immediately without waiting for connection
        saved_model = self._store.get("ai_model", "")
        if saved_model:
            # Block signals: programmatic repopulation must not fire
            # currentTextChanged → _save_model and clobber the stored model.
            self._model_combo.blockSignals(True)
            try:
                self._model_combo.clear()
                # None, not 0: no server has been asked yet.
                self._model_combo.addItem(saved_model, None)
                self._model_combo.setCurrentIndex(0)
            finally:
                self._model_combo.blockSignals(False)
            self._conn_status_lbl.setText(tr("saved · not verified"))
            self._conn_status_lbl.setStyleSheet(
                f"font-family: 'JetBrains Mono'; font-size: 11px; color: {get_palette().get('review', '#d8b46a')};"
            )
        else:
            self._show_no_models()

        # Auto-test connection in background to refresh model list
        self._auto_test_connection()
        self._update_model_meta()
        self._update_library_summary()

    def _input_qss(self) -> str:
        p = get_palette()
        return (
            f"QLineEdit {{ background: {p.get('panel', '#141d18')}; "
            f"color: {p.get('text', '#d6e2da')}; border: 1px solid {p.get('border', '#25332b')}; "
            "padding: 4px 10px; min-height: 26px; border-radius: 2px; "
            "font-family: 'JetBrains Mono'; font-size: 11px; } "
            f"QLineEdit:hover {{ border-color: {p.get('border_hover', '#3a5648')}; background: {p.get('panel_hover', '#1d2c25')}; }} "
            f"QLineEdit:focus {{ border-color: {p.get('accent', '#7cc596')}; }}"
        )

    def _apply_combo_style(self, combo: TacticalComboBox):
        # Use the palette as-is so the combo's panel_alt matches the section
        # panel's panel_alt — no darker rectangle around the dropdown that
        # would read as an out-of-place "dark green box" on the AI page.
        combo.apply_reference_style(get_palette(), compact=True)
        combo.setSizeAdjustPolicy(QComboBox.AdjustToContentsOnFirstShow)
        if combo not in self._styled_combos:
            self._styled_combos.append(combo)

    def _utility_btn_qss(self) -> str:
        return "padding: 3px 10px; min-height: 26px; font-size: 11px;"

    def _toggle_indicator_qss(self, radio: bool = False) -> str:
        p = get_palette()
        size = 14 if radio else 15
        radius = 7 if radio else 2
        checked_bg = p.get("accent", "#7cc596")
        border = p.get("border_alt", "#2b3d33")
        hover = p.get("border_hover", "#3a5648")
        bg = p.get("panel", "#141d18")
        base = "QRadioButton" if radio else "QCheckBox"
        return (
            f"{base} {{ spacing: 8px; font-size: 11px; color: {p.get('text', '#d6e2da')}; }}"
            f"{base}::indicator {{ width: {size}px; height: {size}px; border-radius: {radius}px; "
            f"border: 1px solid {border}; background: {bg}; }}"
            f"{base}::indicator:hover {{ border-color: {hover}; }}"
            f"{base}::indicator:checked {{ border: 1px solid {checked_bg}; background: {checked_bg}; }}"
            f"{base}::indicator:unchecked {{ image: none; }}"
            f"{base}::indicator:checked {{ image: none; }}"
            f"{base}::indicator:checked:disabled {{ background: {checked_bg}; }}"
            f"{base}::indicator:disabled {{ border-color: {p.get('border', '#213028')}; }}"
        )

    def _style_checkbox(self, checkbox: QCheckBox):
        checkbox.setStyleSheet(self._toggle_indicator_qss(radio=False))
        if checkbox not in self._styled_checkboxes:
            self._styled_checkboxes.append(checkbox)

    def _style_radio(self, radio: QRadioButton):
        radio.setStyleSheet(self._toggle_indicator_qss(radio=True))
        if radio not in self._styled_radios:
            self._styled_radios.append(radio)

    def _helper_style(self) -> str:
        """Subdued guidance: smaller than a description, not fainter than one.

        This used text_faint, which is the colour a disabled control wears, and
        measured 3.3-3.9 against panel_alt on every theme where 4.5 is the bar
        for text this size. Guidance that is styled like something switched off
        is guidance nobody reads. Size still marks it as secondary.
        """
        p = get_palette()
        return f"font-size: 10px; color: {p.get('text_dim', '#8a9b8f')};"

    def _on_endpoint_mode_changed(self, _checked: bool = False):
        """Switch between the built-in local endpoint and a custom server one.

        The custom address lives in its own setting (``ai_server_endpoint``), so
        flipping to Local and back restores exactly what the user typed instead
        of discarding it. Only ``ai_endpoint`` — the address AI calls actually
        use — is repointed.
        """
        self._invalidate_connection()
        local = self._rb_ep_local.isChecked()
        self._save_value("ai_endpoint_mode", "local" if local else "server")
        if local:
            self._endpoint_input.setText(LOCAL_ENDPOINT)
            self._save_value("ai_endpoint", LOCAL_ENDPOINT)
        else:
            remembered = self._store.get("ai_server_endpoint", "") if self._store else ""
            self._endpoint_input.setText(remembered)
            self._save_value("ai_endpoint", remembered)
        self._apply_endpoint_mode_state(local)

    def _apply_endpoint_mode_state(self, local: bool):
        """Local mode shows the fixed address read-only; Server mode is editable."""
        self._endpoint_input.setEnabled(not local)

    def _on_endpoint_edited(self):
        """Validate and persist a hand-typed Server endpoint.

        The runtime refuses public addresses as a final safety backstop, but a
        Settings field should not silently save an address that can never be
        used.  Keep the last valid LAN address intact when validation fails.
        """
        from app.services.ollama_client import is_local_endpoint

        self._invalidate_connection()
        text = self._endpoint_input.text().strip()
        if not is_local_endpoint(text):
            remembered = self._store.get("ai_server_endpoint", "") if self._store else ""
            self._endpoint_input.setText(
                remembered if is_local_endpoint(remembered) else "")
            self._conn_status_lbl.setText(tr("refused · not a local address"))
            self._conn_hint_lbl.setText(tr(
                "Podbye only connects to this machine or your LAN, never to a cloud API."))
            self._conn_hint_lbl.setVisible(True)
            self._sync_connection_hint()
            return
        self._save_value("ai_endpoint", text)
        if self._rb_ep_server.isChecked():
            # Remember it separately so a Local round-trip doesn't lose it.
            self._save_value("ai_server_endpoint", text)

    def _model_level_label(self, size_bytes) -> str:
        """Size tier for the active model, or an honest blank when unknown.

        Three distinct states, and they used to collapse into one word, "small":
        None  — no server contacted yet, so nothing is known;
        0     — the server answered but reports no size (LM Studio, llama.cpp
                list models by id alone, so a 70B model was labelled small);
        n > 0 — a real figure from Ollama.
        """
        from app.services.ollama_client import format_model_size
        if size_bytes is None:
            return ""
        if size_bytes <= 0:
            return tr("local model • size not reported by this server")
        gb = size_bytes / (1024 ** 3)
        tier = tr("small") if gb < 4 else tr("medium") if gb < 10 else tr("large")
        return f"{tier} • {tr('local')} • ~{format_model_size(size_bytes)}"

    def _update_library_summary(self):
        # Counts what the server reported, not the dropdown: with the server
        # down the dropdown still holds the saved model, and "1 model
        # available" beside "Ollama installed but not running" contradicted
        # itself.
        count = getattr(self, "_server_model_count", None)
        if count is None:
            self._library_count_lbl.setText(tr("No server connected"))
            return
        self._library_count_lbl.setText(
            tr_count("{n} models available", count, singular="{n} model available", n=count))

    def _update_model_meta(self):
        idx = self._model_combo.currentIndex()
        if idx < 0:
            self._model_meta_lbl.setText("")
            return
        # None is meaningful here — "not asked yet" — so it must not be
        # coerced to 0, which means "the server told us it has no size".
        size_bytes = self._model_combo.itemData(idx, Qt.UserRole)
        self._model_meta_lbl.setText(self._model_level_label(size_bytes))
        # Removal only makes sense for something the server actually holds.
        # itemData is None for a model restored from settings but never
        # confirmed against a server, and that must not offer a Remove button.
        installed = size_bytes is not None
        if hasattr(self, "_btn_remove_model"):
            self._btn_remove_model.setVisible(installed and self._can_manage_models())
        self._sync_model_management()
        self._refresh_model_facts()

    def _refresh_model_facts(self):
        """Ask the server what it knows about the selected model.

        Off the UI thread: /api/show is a request, and a stopped server makes
        it wait for the timeout. Nothing is displayed unless the server said
        it - no defaults, no guesses from the name.
        """
        name = self._model_combo.currentText().strip()
        self._model_facts_lbl.setText("")
        self._model_facts_lbl.setVisible(False)
        if not self._can_manage_models():
            return
        if not name or self._model_combo.currentIndex() < 0:
            return
        endpoint = self._endpoint_input.text().strip()

        def _worker():
            from app.services.ollama_client import model_details
            facts = model_details(endpoint, name)
            try:
                self._facts_result.result.emit(name, facts)
            except RuntimeError:
                pass        # the screen went away while the request was open

        threading.Thread(target=_worker, daemon=True).start()

    def _on_model_facts(self, name: str, facts: dict):
        """Render only the fields Ollama returned."""
        if name != self._model_combo.currentText().strip():
            return          # the selection moved while the request was open
        parts = []
        if facts.get("parameter_size"):
            parts.append(tr("{n} parameters", n=facts["parameter_size"]))
        if facts.get("quantization"):
            parts.append(str(facts["quantization"]))
        if facts.get("family"):
            parts.append(str(facts["family"]))
        caps = facts.get("capabilities") or []
        if caps:
            parts.append(", ".join(str(c) for c in caps))
        self._model_facts_lbl.setText(" · ".join(parts))
        # Reserved once the text exists. Doing it at construction reserved the
        # height of an empty string, and a wrapped capability list then ran
        # past the bottom of its own row in the longer languages.
        self._model_facts_lbl.setMinimumHeight(
            self._model_facts_lbl.heightForWidth(_FACTS_COL_MIN_WIDTH))
        self._model_facts_lbl.setVisible(bool(parts))

    def _confirm_remove_model(self):
        """Ask first, naming the model and what it takes up."""
        if not self._can_manage_models():
            return
        from PySide6.QtWidgets import QMessageBox
        from app.services.ollama_client import format_model_size

        idx = self._model_combo.currentIndex()
        name = self._model_combo.currentText().strip()
        if idx < 0 or not name:
            return
        size_bytes = self._model_combo.itemData(idx, Qt.UserRole)
        size = format_model_size(size_bytes or 0)
        detail = (tr("This frees {size} on this machine.", size=size) if size
                  else tr("Its size is not reported by the server."))

        box = QMessageBox(self)
        box.setIcon(QMessageBox.Warning)
        box.setWindowTitle(tr("Remove model"))
        box.setText(tr("Remove {model}?", model=name))
        box.setInformativeText(
            detail + " "
            + tr("The model is deleted from Ollama. You can download it "
                 "again later."))
        box.setStandardButtons(QMessageBox.Yes | QMessageBox.Cancel)
        box.setDefaultButton(QMessageBox.Cancel)
        if box.exec() != QMessageBox.Yes:
            return
        self._remove_model(name)

    def _remove_model(self, name: str):
        """Delete off the UI thread, then re-read the library."""
        if not self._can_manage_models():
            return
        endpoint = self._endpoint_input.text().strip()
        self._btn_remove_model.setEnabled(False)
        self._conn_status_lbl.setText(tr("Removing model…"))

        def _worker():
            from app.services.ollama_client import delete_model
            code, detail = delete_model(endpoint, name)
            try:
                self._delete_result.result.emit(code, detail, name)
            except RuntimeError:
                pass

        threading.Thread(target=_worker, daemon=True).start()

    def _on_model_deleted(self, code: str, detail: str, name: str):
        from app.services import ollama_client as oc

        self._btn_remove_model.setEnabled(not self._pull_busy)
        self._sync_model_management()
        if code == oc.DELETE_OK:
            # The active model may be the one just removed. Clear the stored
            # choice rather than leave ai_model naming something that is gone -
            # the connection refresh below adopts whatever is really there,
            # and an empty value lets it, where a stale name would look valid.
            if self._store and self._store.get("ai_model", "") == name:
                self._save_value("ai_model", "")
            if not self._pull_busy:
                self._show_pull_state(tr("Model removed"), busy=False)
            self._test_connection()
            return

        message = {
            oc.DELETE_NOT_INSTALLED: tr("This model is not in the library."),
            oc.DELETE_NOT_FOUND: tr("This model is not in the library."),
            oc.DELETE_REFUSED: tr("Podbye only manages models on a local or LAN server."),
            oc.DELETE_OFFLINE: tr("No answer from the server. Nothing was removed."),
            oc.DELETE_UNSUPPORTED: tr("Model downloads and removal require an Ollama server."),
        }.get(code, tr("The server could not remove the model. Check the server and try again."))
        self._show_pull_error(message, detail, title=tr("Model removal failed"),
                              preserve_progress=True)
        # Whatever happened, show the library as it really is now.
        self._test_connection()

    def _save_value(self, key: str, value):
        if self._store:
            # Older lightweight stores used by integrations return None.  Only
            # an explicit False means the real store could not persist.
            if self._store.set_and_save(key, value) is False:
                self._show_persistence_error()
                return False
            self.settings_saved.emit()
        return True

    def _persist_slider(self, key: str, slider: QSlider):
        """Save *slider* under *key* on any change, debounced.

        sliderReleased alone only fires after a mouse drag of the handle. A value
        nudged with the arrow keys, the mouse wheel, or a click on the groove
        moved the label and was then silently lost on the next launch. The
        debounce keeps a drag from rewriting config.json on every pixel.
        """
        timer = QTimer(self)
        timer.setSingleShot(True)
        timer.setInterval(400)
        timer.timeout.connect(lambda: self._save_value(key, slider.value()))
        timer._settings_key = key
        timer._settings_slider = slider
        slider.valueChanged.connect(lambda _: timer.start())
        self._slider_timers.append(timer)

    def _flush_pending_sliders(self):
        """Persist a just-adjusted slider before this screen is destroyed."""
        for timer in self._slider_timers:
            if timer.isActive():
                timer.stop()
                self._save_value(timer._settings_key,
                                 timer._settings_slider.value())

    def closeEvent(self, event):
        self._invalidate_connection()
        self._flush_pending_sliders()
        if self._download.parent() is self and self._download.is_running:
            if not self.stop_background_work(500):
                event.ignore()
                return
        super().closeEvent(event)

    def stop_background_work(self, _timeout_ms: int = 0) -> bool:
        """Request cancellation and truthfully report whether HTTP work exited."""
        self._flush_pending_sliders()
        if self._download.is_running:
            self._cancel_pull()
        return self._download.wait(_timeout_ms)

    def _save_model(self):
        model_text = self._model_combo.currentText()
        model_name = model_text.split(" · ")[0] if " · " in model_text else model_text
        self._save_value("ai_model", model_name)

    def _on_language_changed(self):
        if not self._store:
            return
        self._lang_dirty = (self._lang_combo.currentData()
                            != self._store.get("ui_language", "English"))
        self._btn_apply_lang.setEnabled(self._lang_dirty)

    def _apply_language(self):
        if not self._store or not self._lang_dirty:
            return
        previous = self._store.get("ui_language", "English")
        if self._store.set_and_save("ui_language",
                                    self._lang_combo.currentData()) is False:
            # The choice reached memory but not the disk. Put the stored value
            # back so the live language never diverges from the persisted one,
            # and leave the button dirty: the user can retry once the file is
            # writable again. Same pattern as the theme chip above.
            self._store.set("ui_language", previous)
            self._show_persistence_error()
            return
        self._lang_dirty = False
        self._btn_apply_lang.setEnabled(False)
        self.settings_saved.emit()

    # ─── UI Build ───────────────────────────────────────────

    def _build_ui(self):
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        # Top header row
        top_row = QHBoxLayout()
        top_row.setContentsMargins(22, 14, 22, 10)
        top_row.setSpacing(12)

        title_col = QVBoxLayout()
        title_col.setSpacing(2)

        self._page_title = QLabel(tr("SETTINGS"))
        apply_tactical_label(self._page_title, font_size=16, letter_spacing=4)
        title_col.addWidget(self._page_title)

        self._section_title = QLabel(tr("GENERAL"))
        apply_tactical_label(self._section_title, font_size=9, letter_spacing=2)
        title_col.addWidget(self._section_title)

        top_row.addLayout(title_col)

        self._section_sub = QLabel(f"// {tr(_SECTION_SUBS['general'])}")
        self._section_sub.setObjectName("Muted")
        self._section_sub.setStyleSheet("font-family: 'JetBrains Mono'; font-size: 11px;")
        top_row.addWidget(self._section_sub)
        top_row.addStretch()
        outer.addLayout(top_row)

        # Compact section tabs
        nav_row = QHBoxLayout()
        nav_row.setContentsMargins(22, 0, 22, 10)
        nav_row.setSpacing(6)
        self._nav_btns: dict[str, QPushButton] = {}
        for sec_id, sec_label in _SECTIONS:
            btn = QPushButton(tr(sec_label))
            btn.setCheckable(True)
            btn.setCursor(Qt.PointingHandCursor)
            btn.setObjectName("Subtle")
            btn.setStyleSheet("padding: 4px 10px; font-size: 11px;")
            btn.clicked.connect(lambda checked=False, s=sec_id: self._switch_section(s))
            self._nav_btns[sec_id] = btn
            nav_row.addWidget(btn)
        nav_row.addStretch()
        outer.addLayout(nav_row)

        # A failed write used to be entirely silent: the setting worked for
        # this process, then disappeared on restart. Keep the warning close to
        # the controls without turning every individual change into a dialog.
        self._persistence_error_lbl = QLabel("")
        self._persistence_error_lbl.setObjectName("Dim")
        self._persistence_error_lbl.setStyleSheet("font-size: 11px; padding: 0 22px 8px;")
        self._persistence_error_lbl.setWordWrap(True)
        self._persistence_error_lbl.setVisible(False)
        outer.addWidget(self._persistence_error_lbl)

        # Stacked sections
        self._stack = QStackedWidget()
        self._stack.addWidget(self._build_general())
        self._stack.addWidget(self._build_ai())
        self._stack.addWidget(self._build_scan())
        self._stack.addWidget(self._build_about())
        outer.addWidget(self._stack, stretch=1)

        # Default to General
        self._switch_section("general")

        self._rows_built = True
        self._apply_description_layout()
        self._apply_model_facts_layout()

    def open_section(self, sec_id: str):
        """Show one settings section by id, for callers outside this screen.

        Ask AI's "no model configured" state offers a way here, and landing on
        General and leaving the user to find the AI tab is most of the problem
        it was meant to solve. An unknown id is ignored rather than raising:
        the caller is a UI action, and a wrong id should not take the window
        down.
        """
        if sec_id in dict(_SECTIONS):
            self._switch_section(sec_id)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._apply_description_layout()
        self._apply_model_facts_layout()

    def _apply_model_facts_layout(self):
        if not getattr(self, "_rows_built", False):
            return
        beside = self.width() >= _MODEL_FACTS_SIDE_MIN_WIDTH
        if beside == self._model_facts_beside:
            return
        self._model_facts_beside = beside
        facts = self._model_facts_lbl
        if beside:
            self._model_column.removeWidget(facts)
            self._model_row.insertWidget(self._model_row.count() - 1, facts, 1,
                                         Qt.AlignLeft | Qt.AlignVCenter)
        else:
            self._model_row.removeWidget(facts)
            self._model_column.insertWidget(1, facts)

    def _connection_line(self) -> QWidget:
        """The taller of what the connection row shows on its first line."""
        button = self._btn_start_ollama
        return self._conn_status_lbl if button.isHidden() else button

    def _sync_connection_hint(self):
        # Reserve the wrapped hint and visible controls inside the top-aligned
        # Settings holder. Before the page is shown, a newly visible button's
        # geometry can still contain Qt's default size. The layout's size hint
        # measures the controls independently of that geometry.
        hint_label = self._conn_hint_lbl
        hint_label.setMinimumHeight(0)
        hint_label.setMinimumHeight(hint_label.heightForWidth(hint_label.minimumWidth()))
        connection = hint_label.parentWidget()
        # Visibility changes on the hidden page can leave either action
        # row's cached hint in place until the page is shown.
        for actions in self._conn_action_layouts:
            actions.invalidate()
        height = connection.layout().sizeHint().height()
        connection.setMinimumHeight(height)
        connection.parentWidget().setMinimumHeight(height)

    def _description_labels(self) -> list:
        """Every row description on the screen, found once and kept.

        _setting_row is a module function and cannot reach the screen, so it
        marks what it builds and the screen collects the marks afterwards.
        """
        if self._desc_labels is None:
            self._desc_labels = [d for d in self.findChildren(QLabel)
                                 if d.property("pbDescription")]
        return self._desc_labels

    def _apply_description_layout(self):
        """Put descriptions beside the controls, or back under their labels.

        One decision for the whole screen rather than one per row: the point of
        the right-hand column is that every description starts at the same x,
        and a row that decided for itself would start wherever its own control
        ended.
        """
        if not getattr(self, "_rows_built", False):
            return
        beside = self.width() >= _DESC_SIDE_MIN_WIDTH
        if beside == self._desc_beside:
            return
        self._desc_beside = beside
        width = _DESC_COL_WIDTH if beside else _LABEL_COL_WIDTH
        for d in self._description_labels():
            if beside:
                d.pb_label_col.removeWidget(d)
                d.pb_holder.setMinimumWidth(_CONTROL_COL_WIDTH)
                # Before the row's trailing stretch, not after it.
                d.pb_row.insertWidget(d.pb_row.count() - 1, d, 0,
                                      Qt.AlignLeft | Qt.AlignTop)
            else:
                d.pb_row.removeWidget(d)
                d.pb_holder.setMinimumWidth(0)
                # The first call in a narrow window finds it already here.
                # Adding it again makes Qt delete its layout item, which PySide
                # has wrapped, leaving a dangling wrapper that a later object
                # at the same address is handed - a native crash.
                if d.pb_label_col.indexOf(d) < 0:
                    d.pb_label_col.addWidget(d)
            d.setFixedWidth(width)
            d.pb_line.align()
            d.setVisible(True)

    def _switch_section(self, sec_id: str):
        """Switch active section in nav rail and stacked widget."""
        for sid, btn in self._nav_btns.items():
            active = sid == sec_id
            btn.setChecked(active)
            if active:
                btn.setStyleSheet(
                    f"padding: 4px 10px; font-size: 11px; "
                    f"background: {get_palette().get('accent_soft', '#1b2e22')}; "
                    f"border: 1px solid {get_palette().get('accent', '#7cc596')}; "
                    f"color: {get_palette().get('accent', '#7cc596')};"
                )
            else:
                btn.setStyleSheet("padding: 4px 10px; font-size: 11px;")

        idx = [s[0] for s in _SECTIONS].index(sec_id)
        self._stack.setCurrentIndex(idx)
        label = dict(_SECTIONS).get(sec_id, sec_id)
        self._section_title.setText(tr(label).upper())
        self._section_sub.setText(f"// {tr(_SECTION_SUBS.get(sec_id, ''))}")

        # Measure on open rather than at build time: sizes go stale as scans run,
        # and walking a multi-gigabyte session store at startup would delay every
        # launch for a number only this tab shows.
        if sec_id == "about":
            self._refresh_storage_sizes()

    # ─── Section Builders ──────────────────────────────────

    def _build_general(self) -> QWidget:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        style_container(scroll, "border: none;")

        content = QWidget()
        lay = QVBoxLayout(content)
        lay.setContentsMargins(22, 12, 22, 22)
        lay.setSpacing(16)

        # Appearance panel
        app_panel = Panel(alt=True)
        app_lay = app_panel.with_layout(vertical=True, margins=(14, 12, 14, 12), spacing=10)
        app_lay.addLayout(_panel_title(tr("Appearance"), tr("theme")))
        self._register_styled_panel(app_panel)

        # Theme chips
        theme_w = QWidget()
        theme_h = QHBoxLayout(theme_w)
        theme_h.setContentsMargins(0, 0, 0, 0)
        theme_h.setSpacing(6)
        self._theme_btns = {}
        for i, name in enumerate(THEME_NAMES):
            btn = QPushButton(name)
            btn.setCheckable(True)
            btn.setCursor(Qt.PointingHandCursor)
            btn.setObjectName("Subtle")
            btn.setStyleSheet("padding: 4px 9px; font-size: 11px;")
            if i == 0:
                btn.setChecked(True)
            btn.clicked.connect(lambda checked=False, idx=i: self._on_theme_chip(idx))
            self._theme_btns[i] = btn
            theme_h.addWidget(btn)
        theme_h.addStretch()
        app_lay.addLayout(_setting_row(tr("Theme"), tr("Color palette for the entire workstation."), theme_w))

        lay.addWidget(app_panel)

        # Language panel
        lang_panel = Panel(alt=True)
        lang_lay = lang_panel.with_layout(vertical=True, margins=(14, 12, 14, 12), spacing=10)
        lang_lay.addLayout(_panel_title(tr("Language & Locale"), tr("strings")))
        self._register_styled_panel(lang_panel)

        lang_w = QWidget()
        lang_row = QHBoxLayout(lang_w)
        lang_row.setContentsMargins(0, 0, 0, 0)
        lang_row.setSpacing(8)
        self._lang_combo = TacticalComboBox()
        # Endonyms, not tr(): see app/i18n.ENDONYMS. Every other enum on this
        # screen is a Podbye concept and belongs in the user's language; a
        # language name belongs in its own.
        for value in available_languages():
            self._lang_combo.addItem(display_name(value), value)
        self._lang_combo.setFixedWidth(168)
        self._lang_combo.currentTextChanged.connect(lambda _: self._on_language_changed())
        self._apply_combo_style(self._lang_combo)
        lang_row.addWidget(self._lang_combo, alignment=Qt.AlignVCenter)
        self._btn_apply_lang = QPushButton(tr("Apply"))
        self._btn_apply_lang.setCursor(Qt.PointingHandCursor)
        self._btn_apply_lang.setEnabled(False)
        self._btn_apply_lang.setMinimumHeight(30)
        self._btn_apply_lang.setMinimumWidth(80)
        self._restyle_apply_button()
        self._btn_apply_lang.clicked.connect(self._apply_language)
        lang_row.addWidget(self._btn_apply_lang, alignment=Qt.AlignVCenter)
        lang_row.addStretch()
        lang_lay.addLayout(_setting_row(
            tr("Interface language"),
            tr("Affects UI labels and navigation strings only. AI explanation language is set separately in AI settings."),
            lang_w,
        ))

        lay.addWidget(lang_panel)

        # Window panel — how the app behaves, not how a scan behaves. This used
        # to sit under Scan, where "when closing while busy" read as a scan
        # safeguard rather than a window preference.
        win_panel = Panel(alt=True)
        win_lay = win_panel.with_layout(vertical=True, margins=(14, 12, 14, 12), spacing=10)
        win_lay.addLayout(_panel_title(tr("Window"), tr("closing")))
        self._register_styled_panel(win_panel)

        self._close_behavior_combo = TacticalComboBox()
        self._close_behavior_combo.addItem(tr("Ask me each time"), "ask")
        self._close_behavior_combo.addItem(tr("Keep running in background"), "background")
        self._close_behavior_combo.addItem(tr("Quit and stop the work"), "quit")
        self._close_behavior_combo.setFixedWidth(300)      # the longest choice, in Spanish
        self._apply_combo_style(self._close_behavior_combo)
        self._close_behavior_combo.currentIndexChanged.connect(
            lambda _: self._save_value(
                "close_behavior", self._close_behavior_combo.currentData()))
        win_lay.addLayout(_setting_row(
            tr("When closing while busy"),
            # The label above already states the condition, so the description
            # only has to list the choices. Restating it cost this row eight
            # wrapped lines in a 208px column beside a single 42px dropdown.
            tr("Podbye can ask, keep working in the system tray, or stop and quit."),
            self._close_behavior_combo,
        ))

        lay.addWidget(win_panel)
        lay.addStretch()

        scroll.setWidget(content)
        return scroll

    def _build_ai(self) -> QWidget:
        from app.version import LM_STUDIO_URL, OLLAMA_URL

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        style_container(scroll, "border: none;")

        content = QWidget()
        lay = QVBoxLayout(content)
        lay.setContentsMargins(22, 12, 22, 22)
        lay.setSpacing(16)

        # Local Model Server panel
        server_panel = Panel(alt=True)
        srv_lay = server_panel.with_layout(vertical=True, margins=(14, 12, 14, 12), spacing=10)
        srv_lay.addLayout(_panel_title(tr("Local Model Server"), tr("endpoint")))
        self._register_styled_panel(server_panel)

        # Connection mode — Local (built-in address) vs Server (custom LAN host)
        mode_w = QWidget()
        mode_h = QHBoxLayout(mode_w)
        mode_h.setContentsMargins(0, 0, 0, 0)
        mode_h.setSpacing(16)
        self._rb_ep_local = QRadioButton(tr("Local"))
        self._rb_ep_server = QRadioButton(tr("Server"))
        for rb in (self._rb_ep_local, self._rb_ep_server):
            rb.setCursor(Qt.PointingHandCursor)
            self._style_radio(rb)
            mode_h.addWidget(rb)
        mode_h.addStretch()
        self._rb_ep_local.setChecked(True)
        self._rb_ep_local.toggled.connect(self._on_endpoint_mode_changed)
        srv_lay.addLayout(_setting_row(
            tr("Connection mode"),
            tr("Local finds a model server already running on this machine — "
               "Ollama, LM Studio or llama.cpp — on its usual port. Server points "
               "Podbye at another machine on your network (LAN addresses only)."),
            mode_w,
        ))

        # Endpoint
        self._endpoint_input = QLineEdit(LOCAL_ENDPOINT)
        self._endpoint_input.setStyleSheet(self._input_qss())
        self._styled_inputs.append(self._endpoint_input)
        self._endpoint_input.setFixedWidth(280)
        self._endpoint_input.setPlaceholderText("http://192.168.1.50:11434")
        self._endpoint_input.editingFinished.connect(self._on_endpoint_edited)
        self._endpoint_input.textEdited.connect(self._invalidate_connection)
        ep_w = QWidget()
        ep_h = QHBoxLayout(ep_w)
        ep_h.setContentsMargins(0, 0, 0, 0)
        ep_h.setSpacing(8)
        ep_h.addWidget(self._endpoint_input)
        self._btn_test = QPushButton(tr("Test"))
        self._btn_test.setObjectName("Ghost")
        self._btn_test.setCursor(Qt.PointingHandCursor)
        # Height set as a widget property, not a stylesheet: an inline
        # stylesheet here would take precedence over #Ghost's fill and border
        # and leave the button invisible on a panel_alt panel. Test rendered
        # 12px tall beside a 32px Refresh — two Ghost buttons, one panel.
        self._btn_test.setFixedWidth(_ACTION_COL_WIDTH)
        self._btn_test.setMinimumHeight(_ACTION_HEIGHT)
        self._btn_test.clicked.connect(self._test_connection)
        ep_h.addWidget(self._btn_test)
        srv_lay.addLayout(_setting_row(tr("Endpoint"), tr("Ollama-compatible HTTP server. Podbye never reaches the public network."), ep_w))

        # Connection status: the state on one line, and what to do about it on
        # the next. A single line had to serve every outcome, so it ended up
        # saying nothing useful about any of them.
        conn_w = QWidget()
        conn_v = QVBoxLayout(conn_w)
        conn_v.setContentsMargins(0, 0, 0, 0)
        conn_v.setSpacing(4)

        conn_top = QHBoxLayout()
        conn_top.setContentsMargins(0, 0, 0, 0)
        conn_top.setSpacing(8)
        self._conn_status_lbl = QLabel("")
        # Minimum, never fixed. The status line runs to whatever the state has
        # to say. A fixed column would align the button by truncating the
        # sentence that explains why the button is there. Short states still
        # reserve the column, so the action lands on the same axis in every
        # case that fits.
        #
        # This is the one control on the page whose width comes from a message
        # chosen at runtime, and every other row's description now starts after
        # the widest control, so it is worth saying what keeps it in bounds:
        # nothing here, by construction - the widest message any state produces
        # in any shipped language is "połączono · lm studio · brak
        # zainstalowanych modeli" at 357px, and 357 plus the button is well
        # inside the control column. Capping the label would trade that for a
        # wrapped or cut sentence in the states that need reading most, so the
        # invariant is asserted in test_settings_description_column instead,
        # over every state in every language.
        self._conn_status_lbl.setMinimumWidth(_VALUE_COL_WIDTH)
        self._conn_status_lbl.setStyleSheet("font-family: 'JetBrains Mono'; font-size: 11px;")
        conn_top.addWidget(self._conn_status_lbl)

        self._btn_start_ollama = QPushButton(tr("Start Ollama"))
        self._btn_start_ollama.setObjectName("Ghost")
        self._btn_start_ollama.setCursor(Qt.PointingHandCursor)
        self._btn_start_ollama.setMinimumHeight(_ACTION_HEIGHT)
        self._btn_start_ollama.setVisible(False)
        self._btn_start_ollama.clicked.connect(self._start_ollama)
        conn_top.addWidget(self._btn_start_ollama)

        # The one state the app used to abandon the user in. "Install Ollama or
        # LM Studio" is correct and useless on its own: the reader who needs
        # that sentence is exactly the reader who does not know where either
        # lives, and Podbye offered nothing to click. These open the official
        # download pages in the system browser and do nothing else — no
        # download, no installer, no version check. Same guarantee as About's
        # links, and the tooltip shows the address before it is opened.
        self._runtime_links = []
        runtime_actions = QHBoxLayout()
        runtime_actions.setSpacing(8)
        for label, url in ((tr("Get Ollama"), OLLAMA_URL),
                           (tr("Get LM Studio"), LM_STUDIO_URL)):
            btn = QPushButton(label)
            btn.setObjectName("Ghost")
            btn.setCursor(Qt.PointingHandCursor)
            btn.setMinimumHeight(_ACTION_HEIGHT)
            btn.setStyleSheet(self._utility_btn_qss())
            btn.setToolTip(url)
            btn.setVisible(False)
            btn.clicked.connect(lambda _=False, u=url: self._open_external(u))
            runtime_actions.addWidget(btn)
            self._runtime_links.append(btn)

        conn_top.addStretch()
        conn_v.addLayout(conn_top)
        runtime_actions.addStretch()
        conn_v.addLayout(runtime_actions)
        self._conn_action_layouts = (conn_top, runtime_actions)

        self._conn_hint_lbl = QLabel("")
        self._conn_hint_lbl.setObjectName("Dim")
        self._conn_hint_lbl.setStyleSheet("font-size: 11px;")
        self._conn_hint_lbl.setWordWrap(True)
        self._conn_hint_lbl.setFixedWidth(360)
        self._conn_hint_lbl.setVisible(False)
        conn_v.addWidget(self._conn_hint_lbl)

        srv_lay.addLayout(_setting_row(tr("Connection"), tr("Last contacted server."), conn_w,
                                       first=self._connection_line))

        # Library / refresh
        lib_w = QWidget()
        lib_h = QHBoxLayout(lib_w)
        lib_h.setContentsMargins(0, 0, 0, 0)
        lib_h.setSpacing(8)
        self._library_count_lbl = QLabel(tr("0 models available"))
        self._library_count_lbl.setMinimumWidth(_VALUE_COL_WIDTH)
        self._library_count_lbl.setStyleSheet("font-family: 'JetBrains Mono'; font-size: 11px;")
        lib_h.addWidget(self._library_count_lbl)
        self._btn_refresh_models = QPushButton(tr("Refresh"))
        self._btn_refresh_models.setObjectName("Ghost")
        self._btn_refresh_models.setCursor(Qt.PointingHandCursor)
        self._btn_refresh_models.setMinimumWidth(_ACTION_COL_WIDTH)
        self._btn_refresh_models.setMinimumHeight(_ACTION_HEIGHT)
        self._btn_refresh_models.clicked.connect(self._test_connection)
        lib_h.addWidget(self._btn_refresh_models)
        lib_h.addStretch()
        srv_lay.addLayout(_setting_row(tr("Library"), tr("Local model catalog read from the server."), lib_w))

        # Download a model without leaving Podbye. Before this, the only
        # instruction for an empty library was to open a terminal and run
        # "ollama pull" - correct, and the exact moment a non-technical user
        # stopped. Nothing here starts on its own: the id is typed or picked,
        # and the button is pressed.
        dl_w = QWidget()
        self._pull_box = dl_w
        dl_v = QVBoxLayout(dl_w)
        dl_v.setContentsMargins(0, 0, 0, 0)
        dl_v.setSpacing(6)
        self._pull_controls = QWidget()
        dl_top = QHBoxLayout(self._pull_controls)
        dl_top.setContentsMargins(0, 0, 0, 0)
        dl_top.setSpacing(8)
        # A plain field, not an editable combo. An editable QComboBox carries
        # its own nested QLineEdit, which starts a few pixels inside the frame
        # and so lands off the value column that every other control on this
        # page shares - test_settings_ai_grid measures exactly that. Suggested
        # ids live in the row's description instead, which keeps arbitrary ids
        # first-class rather than hidden behind an "other" entry.
        self._pull_input = QLineEdit()
        self._pull_input.setFixedWidth(_VALUE_COL_WIDTH)
        self._pull_input.setPlaceholderText(tr("model id, e.g. gemma3:4b"))
        self._pull_input.setStyleSheet(self._endpoint_input.styleSheet())
        self._styled_inputs.append(self._pull_input)
        self._pull_input.returnPressed.connect(self._start_pull)
        dl_top.addWidget(self._pull_input)
        self._btn_download = QPushButton(tr("Download"))
        self._btn_download.setObjectName("Ghost")
        self._btn_download.setCursor(Qt.PointingHandCursor)
        # Minimum, not fixed: the action column is 100px, which "Download"
        # fits and "Завантажити" does not. A fixed width clips the longer
        # translations instead of letting the row breathe.
        self._btn_download.setMinimumWidth(_ACTION_COL_WIDTH)
        self._btn_download.setMinimumHeight(_ACTION_HEIGHT)
        self._btn_download.clicked.connect(self._start_pull)
        dl_top.addWidget(self._btn_download)
        self._btn_cancel_pull = QPushButton(tr("Stop"))
        self._btn_cancel_pull.setObjectName("Ghost")
        self._btn_cancel_pull.setCursor(Qt.PointingHandCursor)
        self._btn_cancel_pull.setMinimumHeight(_ACTION_HEIGHT)
        self._btn_cancel_pull.setVisible(False)
        self._btn_cancel_pull.clicked.connect(self._cancel_pull)
        dl_top.addWidget(self._btn_cancel_pull)
        dl_top.addStretch()
        dl_v.addWidget(self._pull_controls)

        self._pull_bar = QProgressBar()
        self._pull_bar.setTextVisible(False)
        self._pull_bar.setFixedHeight(6)
        self._pull_bar.setMaximumWidth(360)
        self._pull_bar.setVisible(False)
        dl_v.addWidget(self._pull_bar)

        self._pull_status_lbl = QLabel("")
        self._pull_status_lbl.setObjectName("Dim")
        self._pull_status_lbl.setStyleSheet(
            "font-family: 'JetBrains Mono'; font-size: 11px;")
        self._pull_status_lbl.setWordWrap(True)
        self._pull_status_lbl.setFixedWidth(360)
        self._pull_status_lbl.setTextFormat(Qt.PlainText)
        self._pull_status_lbl.setVisible(False)
        dl_v.addWidget(self._pull_status_lbl)

        get_model = _setting_row(tr("Get a model"), _ollama_model_help(), dl_w,
                                 first=self._pull_controls)
        self._pull_help_lbl = get_model.desc_label
        srv_lay.addLayout(get_model)
        # The aligned outer holder must propagate the download widget's
        # minimum size to the row and scroll content, not just its size hint.
        dl_w.parentWidget().layout().setVerticalSizeConstraint(QLayout.SetMinimumSize)

        # Local-only disclosure
        disc = QLabel(
            tr("Podbye refuses to connect to non-loopback or non-LAN endpoints. "
               "There is no cloud fallback, no API key field, no analytics.")
        )
        disc.setObjectName("Dim")
        disc.setStyleSheet("font-size: 11px; padding: 2px 0px;")
        disc.setWordWrap(True)
        disc.setMaximumWidth(_HELPER_MAX_WIDTH)
        # The panel asks how tall this is at its own, larger width: one line
        # for a text that takes two. The row above paid for the difference.
        disc.ensurePolished()
        disc.setMinimumHeight(disc.heightForWidth(_HELPER_MAX_WIDTH))
        srv_lay.addWidget(disc)

        lay.addWidget(server_panel)

        # Model Selection panel
        model_panel = Panel(alt=True)
        mod_lay = model_panel.with_layout(vertical=True, margins=(14, 12, 14, 12), spacing=10)
        mod_lay.addLayout(_panel_title(tr("Model Selection"), tr("active model")))
        self._register_styled_panel(model_panel)

        self._model_combo = TacticalComboBox()
        self._model_combo.setFixedWidth(_VALUE_COL_WIDTH)
        self._apply_combo_style(self._model_combo)
        self._model_combo.currentTextChanged.connect(lambda _: self._save_model())
        self._model_combo.currentIndexChanged.connect(lambda _: self._update_model_meta())
        model_w = QWidget()
        model_v = QVBoxLayout(model_w)
        model_v.setContentsMargins(0, 0, 0, 0)
        model_v.setSpacing(4)
        model_row = QHBoxLayout()
        model_row.setContentsMargins(0, 0, 0, 0)
        model_row.setSpacing(_MODEL_ROW_SPACING)
        model_row.addWidget(self._model_combo)
        # Podbye can add several gigabytes of model from the row above this
        # one. Being unable to take it off again is a strange gap in a tool
        # whose whole subject is disk space.
        self._btn_remove_model = QPushButton(tr("Remove"))
        self._btn_remove_model.setObjectName("Ghost")
        self._btn_remove_model.setCursor(Qt.PointingHandCursor)
        self._btn_remove_model.setMinimumWidth(_ACTION_COL_WIDTH)
        self._btn_remove_model.setMinimumHeight(_ACTION_HEIGHT)
        self._btn_remove_model.setVisible(False)
        self._btn_remove_model.clicked.connect(self._confirm_remove_model)
        # A fixed holder, not the bare button: "Remove" is 100px in English
        # and 122px in German, and anything placed after it would start
        # somewhere different in each language.
        remove_holder = QWidget()
        remove_holder.setFixedWidth(_ACTION_COL_FULL_WIDTH)
        remove_lay = QHBoxLayout(remove_holder)
        remove_lay.setContentsMargins(0, 0, 0, 0)
        remove_lay.setSpacing(0)
        remove_lay.addWidget(self._btn_remove_model)
        remove_lay.addStretch()
        model_row.addWidget(remove_holder)
        self._model_meta_lbl = QLabel("")
        self._model_meta_lbl.setObjectName("Muted")
        self._model_meta_lbl.setStyleSheet(self._helper_style())
        # Only what /api/show returns for this model. Empty when the server
        # has not been asked or does not say - there is nothing to fall back
        # to, and a made-up parameter count would be worse than a blank line.
        self._model_facts_lbl = QLabel("")
        self._model_facts_lbl.setObjectName("Muted")
        self._model_facts_lbl.setStyleSheet(self._helper_style())
        self._model_facts_lbl.setWordWrap(True)
        self._model_facts_lbl.setMinimumWidth(_FACTS_COL_MIN_WIDTH)
        self._model_facts_lbl.setMaximumWidth(_FACTS_COL_MAX_WIDTH)
        model_row.addWidget(self._model_facts_lbl, 1, Qt.AlignLeft | Qt.AlignVCenter)
        model_row.addStretch()
        model_v.addLayout(model_row)
        self._model_row = model_row
        self._model_column = model_v
        self._model_facts_beside = True
        model_v.addWidget(self._model_meta_lbl)
        # Freshness guidance — explanation quality is bounded by the model's
        # knowledge cutoff. A model trained before an app existed can't identify
        # it and falls back to restating the folder name.
        model_hint1 = QLabel(tr("Newer, larger models give better explanations and recognise more recent apps."))
        model_hint1.setObjectName("Dim")
        model_hint1.setStyleSheet(self._helper_style())
        model_hint1.setWordWrap(True)
        model_hint1.setMaximumWidth(_HELPER_MAX_WIDTH)
        model_hint1.setMinimumHeight(model_hint1.heightForWidth(_HELPER_MAX_WIDTH))
        model_v.addWidget(model_hint1)
        model_hint2 = QLabel(tr("A model trained before an app existed may not identify it correctly."))
        model_hint2.setObjectName("Dim")
        model_hint2.setStyleSheet(self._helper_style())
        model_hint2.setWordWrap(True)
        model_hint2.setMaximumWidth(_HELPER_MAX_WIDTH)
        model_hint2.setMinimumHeight(model_hint2.heightForWidth(_HELPER_MAX_WIDTH))
        model_v.addWidget(model_hint2)
        mod_lay.addLayout(_setting_row(tr("Active model"), tr("Choose the local model used for explanations."), model_w,
                                       first=self._model_combo))
        self._show_no_models()

        lay.addWidget(model_panel)

        # Explanation panel
        expl_panel = Panel(alt=True)
        expl_lay = expl_panel.with_layout(vertical=True, margins=(14, 12, 14, 12), spacing=10)
        expl_lay.addLayout(_panel_title(tr("Explanation"), tr("style & length")))
        self._register_styled_panel(expl_panel)

        self._tone_combo = TacticalComboBox()
        _add_localized_enum_items(self._tone_combo,
                                  ["Neutral", "Friendly", "Professional", "Technical"])
        self._tone_combo.setCurrentIndex(0)
        self._tone_combo.setFixedWidth(146)
        self._apply_combo_style(self._tone_combo)
        self._tone_combo.currentIndexChanged.connect(
            lambda _: self._save_value("ai_tone", self._tone_combo.currentData()))
        expl_lay.addLayout(_setting_row(tr("Explanation style"), tr("Affects terminology and tone, not personality."), self._tone_combo))

        self._length_combo = TacticalComboBox()
        _add_localized_enum_items(self._length_combo, ["Compact", "Standard", "Detailed"])
        self._length_combo.setCurrentIndex(1)
        self._length_combo.setFixedWidth(140)
        self._apply_combo_style(self._length_combo)
        self._length_combo.currentIndexChanged.connect(
            lambda _: self._save_value("ai_length", self._length_combo.currentData()))
        expl_lay.addLayout(_setting_row(tr("Explanation length"), tr("Controls how much the model writes per finding."), self._length_combo))

        # No separator here. Style, length and language are one group — all
        # three describe how the explanation is written — so a rule between
        # length and language split a subgroup rather than marking one, and
        # left the scope toggles below attached to language instead. The panel
        # already separates its rows with a consistent 10px rhythm.

        # AI explanation language
        ai_lang_w = QWidget()
        ai_lang_lay = QVBoxLayout(ai_lang_w)
        ai_lang_lay.setContentsMargins(0, 0, 0, 0)
        ai_lang_lay.setSpacing(4)
        self._ai_lang_combo = TacticalComboBox()
        _add_localized_enum_items(self._ai_lang_combo, explanation_languages())
        self._ai_lang_combo.setCurrentIndex(0)
        self._ai_lang_combo.setFixedWidth(168)
        self._apply_combo_style(self._ai_lang_combo)
        self._ai_lang_combo.currentIndexChanged.connect(
            lambda _: self._save_value("ai_explanation_language", self._ai_lang_combo.currentData()))
        ai_lang_lay.addWidget(self._ai_lang_combo)
        ai_lang_hint1 = QLabel(tr("Make sure your local AI model supports the selected language well."))
        ai_lang_hint1.setObjectName("Dim")
        ai_lang_hint1.setStyleSheet(self._helper_style())
        ai_lang_hint1.setWordWrap(True)
        ai_lang_hint1.setMaximumWidth(_HELPER_MAX_WIDTH)
        ai_lang_lay.addWidget(ai_lang_hint1)
        ai_lang_hint2 = QLabel(tr("Smaller local models may produce lower quality explanations in some languages."))
        ai_lang_hint2.setObjectName("Dim")
        ai_lang_hint2.setStyleSheet(self._helper_style())
        ai_lang_hint2.setWordWrap(True)
        ai_lang_hint2.setMaximumWidth(_HELPER_MAX_WIDTH)
        ai_lang_lay.addWidget(ai_lang_hint2)
        expl_lay.addLayout(_setting_row(
            tr("AI explanation language"),
            tr("Independent from interface language. The AI will answer in this language."),
            ai_lang_w, first=self._ai_lang_combo,
        ))

        ai_toggle_w = QWidget()
        ai_toggle_l = QVBoxLayout(ai_toggle_w)
        ai_toggle_l.setContentsMargins(0, 0, 0, 0)
        ai_toggle_l.setSpacing(6)
        self._cb_findings = TacticalCheckBox(tr("Explain all findings automatically"))
        self._style_checkbox(self._cb_findings)
        self._cb_findings.toggled.connect(lambda checked: self._save_value("ai_findings_enabled", checked))
        ai_toggle_l.addWidget(self._cb_findings)
        self._cb_startups = TacticalCheckBox(tr("Startups"))
        self._style_checkbox(self._cb_startups)
        self._cb_startups.toggled.connect(lambda checked: self._save_value("ai_startups_enabled", checked))
        ai_toggle_l.addWidget(self._cb_startups)
        expl_lay.addLayout(_setting_row(tr("AI explanations"), tr("Per-item \"Ask AI\" always works. Automatic explanation of every "
               "finding is off by default — it is slow on a local model; turn it "
               "on for long background runs."), ai_toggle_w, first=self._cb_findings))

        self._cb_risky_only = TacticalCheckBox(tr("Enable"))
        self._style_checkbox(self._cb_risky_only)
        self._cb_risky_only.toggled.connect(lambda checked: self._save_value("ai_explain_risky_only", checked))
        expl_lay.addLayout(_setting_row(tr("Explain only risky findings"), tr("Skip the model for findings flagged as safe."), self._cb_risky_only))

        lay.addWidget(expl_panel)

        # Performance panel
        perf_panel = Panel(alt=True)
        perf_lay = perf_panel.with_layout(vertical=True, margins=(14, 12, 14, 12), spacing=10)
        perf_lay.addLayout(_panel_title(tr("Performance"), tr("runtime")))
        self._register_styled_panel(perf_panel)

        # Emergency timeout
        timeout_w = QWidget()
        timeout_h = QHBoxLayout(timeout_w)
        timeout_h.setContentsMargins(0, 0, 0, 0)
        timeout_h.setSpacing(10)
        self._timeout_slider = QSlider(Qt.Horizontal)
        self._timeout_slider.setRange(60, 300)
        self._timeout_slider.setSingleStep(60)
        self._timeout_slider.setPageStep(60)
        self._timeout_slider.setValue(180)
        self._timeout_slider.setFixedWidth(200)
        self._timeout_slider.setFixedHeight(20)
        self._timeout_val = QLabel(tr("{value} s", value=180))
        self._timeout_val.setStyleSheet("font-family: 'JetBrains Mono'; font-size: 12px;")
        self._timeout_val.setFixedWidth(64)
        self._timeout_val.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self._timeout_slider.valueChanged.connect(lambda v: self._timeout_val.setText(f"{v} s"))
        self._persist_slider("ai_timeout", self._timeout_slider)
        timeout_h.addWidget(self._timeout_slider)
        timeout_h.addWidget(self._timeout_val)
        timeout_hint = QLabel(tr("Lower = quicker recovery if a model stalls"))
        timeout_hint.setObjectName("Muted")
        timeout_hint.setStyleSheet(self._helper_style())
        timeout_hint.setWordWrap(True)
        timeout_h.addWidget(timeout_hint)
        perf_lay.addLayout(_setting_row(
            tr("Emergency AI timeout"),
            tr("Only used if the local model stops responding. Normal explanations wait until the model finishes."),
            timeout_w,
        ))

        # Concurrency
        conc_w = QWidget()
        conc_h = QHBoxLayout(conc_w)
        conc_h.setContentsMargins(0, 0, 0, 0)
        conc_h.setSpacing(10)
        self._concurrent_slider = QSlider(Qt.Horizontal)
        self._concurrent_slider.setRange(1, 8)
        self._concurrent_slider.setValue(3)
        self._concurrent_slider.setFixedWidth(200)
        self._concurrent_slider.setFixedHeight(20)
        self._concurrent_val = QLabel("3")
        self._concurrent_val.setStyleSheet("font-family: 'JetBrains Mono'; font-size: 12px;")
        self._concurrent_val.setFixedWidth(64)
        self._concurrent_val.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self._concurrent_slider.valueChanged.connect(lambda v: self._concurrent_val.setText(str(v)))
        self._persist_slider("ai_max_concurrent", self._concurrent_slider)
        conc_h.addWidget(self._concurrent_slider)
        conc_h.addWidget(self._concurrent_val)
        conc_hint = QLabel(tr("1 = quieter · 3 = recommended · 5+ = aggressive"))
        conc_hint.setObjectName("Muted")
        conc_hint.setStyleSheet(self._helper_style())
        conc_hint.setWordWrap(True)
        conc_h.addWidget(conc_hint)
        perf_lay.addLayout(_setting_row(
            tr("Max simultaneous AI explanations"),
            tr("Higher values may use significantly more CPU/RAM/VRAM depending on your "
               "local model and hardware. Recommended: 3. Use 1 for weaker machines."),
            conc_w,
        ))

        lay.addWidget(perf_panel)
        lay.addStretch()

        scroll.setWidget(content)
        return scroll

    def _build_scan(self) -> QWidget:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        style_container(scroll, "border: none;")

        content = QWidget()
        lay = QVBoxLayout(content)
        lay.setContentsMargins(22, 12, 22, 22)
        lay.setSpacing(16)

        # Safeguards
        safe_panel = Panel(alt=True)
        s_lay = safe_panel.with_layout(vertical=True, margins=(14, 12, 14, 12), spacing=10)
        s_lay.addLayout(_panel_title(tr("Safeguards"), tr("safe cleanup behavior")))
        self._register_styled_panel(safe_panel)

        self._cb_confirm_risky = TacticalCheckBox(tr("Enable"))
        self._style_checkbox(self._cb_confirm_risky)
        self._cb_confirm_risky.setChecked(True)
        self._cb_confirm_risky.toggled.connect(lambda checked: self._save_value("confirm_risky_cleanup", checked))
        # Off skips the question only for Safe and Optional items. Anything
        # that needs review, or sits in a recognized cloud-sync folder, is asked
        # about - the dialog enforces that, and this sentence has to say so.
        s_lay.addLayout(_setting_row(
            tr("Confirm every cleanup"),
            tr("When off, a cleanup of only Safe and Optional items starts "
               "without asking. Items that need review, and items in a "
               "recognized cloud-sync folder, are always confirmed first."),
            self._cb_confirm_risky,
        ))

        self._cb_cross_volumes = TacticalCheckBox(tr("Enable"))
        self._style_checkbox(self._cb_cross_volumes)
        self._cb_cross_volumes.toggled.connect(
            lambda checked: self._save_value("scan_cross_volumes", checked))
        s_lay.addLayout(_setting_row(
            tr("Scan across drives"),
            tr("Allow other volumes in a scan. Links and junctions are always skipped."),
            self._cb_cross_volumes,
        ))

        self._duplicates_combo = TacticalComboBox()
        self._duplicates_combo.addItem(tr("Fast drives only"), "fast")
        self._duplicates_combo.addItem(tr("All drives"), "all")
        self._duplicates_combo.addItem(tr("Off"), "off")
        self._duplicates_combo.setFixedWidth(300)
        self._apply_combo_style(self._duplicates_combo)
        self._duplicates_combo.currentIndexChanged.connect(
            lambda _: self._save_value("duplicate_drives", self._duplicates_combo.currentData()))
        s_lay.addLayout(_setting_row(
            tr("Duplicate comparison"),
            tr("Finds identical files by reading their contents, which can take a long time "
               "on large or slow drives (USB, HDD). \"Fast drives only\" compares internal "
               "drives and leaves out USB, network and removable ones. You can still compare "
               "those later with \"Compare … too\"."),
            self._duplicates_combo,
        ))

        lay.addWidget(safe_panel)

        # ── Items you keep ───────────────────────────────────────
        # A Keep mark stops something being selected or deleted, in this and
        # every later scan. That is exactly the kind of setting a user needs
        # to be able to find again and take back, so it is listed rather than
        # living only on the row it was made from.
        self._keep_panel = Panel(alt=True)
        keep_lay = self._keep_panel.with_layout(
            vertical=True, margins=(14, 12, 14, 12), spacing=10)
        keep_lay.addLayout(_panel_title(tr("Items you keep"), tr("never deleted")))
        self._register_styled_panel(self._keep_panel)

        self._first_kept_row = None
        self._keep_list_box = QWidget()
        self._keep_list_box.setMinimumWidth(_SCAN_VALUE_WIDTH)
        self._keep_list_layout = QVBoxLayout(self._keep_list_box)
        self._keep_list_layout.setContentsMargins(0, 0, 0, 0)
        self._keep_list_layout.setSpacing(4)

        # The row and the empty state are alternatives, not a row that happens
        # to be empty. Held in a container so one can replace the other: the
        # "nothing yet" line used to sit in the value column, dim, beside an
        # equally dim description — two columns of muted text that read as a
        # form with a blank field rather than as a section with nothing in it.
        self._keep_row_host = QWidget()
        keep_row_lay = QVBoxLayout(self._keep_row_host)
        keep_row_lay.setContentsMargins(0, 0, 0, 0)
        keep_row_lay.setSpacing(0)
        keep_row_lay.addLayout(_setting_row(
            tr("Kept paths"),
            tr("Marked with Keep in Findings. Nothing inside these is ever "
               "selected by a bulk action, and cleanup refuses them outright."),
            self._keep_list_box, first=lambda: self._first_kept_row,
        ))
        keep_lay.addWidget(self._keep_row_host)

        # Spans the panel rather than sitting in a column, and carries the
        # safety rule itself: hiding the row would otherwise hide the sentence
        # explaining what a Keep mark actually does.
        self._keep_empty_lbl = QLabel(
            tr("Nothing kept yet. Use Keep on any finding — kept paths are never "
               "selected by a bulk action, and cleanup refuses them outright.")
        )
        self._keep_empty_lbl.setObjectName("Dim")
        self._keep_empty_lbl.setStyleSheet("font-size: 11px;")
        self._keep_empty_lbl.setWordWrap(True)
        keep_lay.addWidget(self._keep_empty_lbl)

        lay.addWidget(self._keep_panel)
        self._refresh_kept_paths()

        # File Handling
        fh_panel = Panel(alt=True)
        fh_lay = fh_panel.with_layout(vertical=True, margins=(14, 12, 14, 12), spacing=10)
        fh_lay.addLayout(_panel_title(tr("File Handling"), tr("cleanup method")))
        self._register_styled_panel(fh_panel)

        # Cleanup is Recycle Bin-first. The setting states the default rather
        # than advertising a deletion mode that the UI does not offer.
        method_w = QWidget()
        method_v = QVBoxLayout(method_w)
        method_v.setContentsMargins(0, 0, 0, 0)
        method_v.setSpacing(4)

        self._method_value_lbl = QLabel(tr("Recycle Bin"))
        self._method_value_lbl.setStyleSheet(
            "font-family: 'JetBrains Mono'; font-size: 11px;")
        method_v.addWidget(self._method_value_lbl)

        method_note = QLabel(tr("Cleanup uses the Recycle Bin by default. "
                                "Emptying it is irreversible."))
        method_note.setObjectName("Dim")
        method_note.setStyleSheet("font-size: 11px;")
        method_note.setWordWrap(True)
        method_note.setMaximumWidth(_HELPER_MAX_WIDTH)
        # Fixed, not a maximum. A word-wrapping QLabel reports a narrow size
        # hint, and the container sizes to it — the note wrapped at 165px and
        # stood eight lines tall instead of three. Wrapping never clips, so
        # pinning the width is safe here.
        method_note.setFixedWidth(_SCAN_VALUE_WIDTH)
        method_v.addWidget(method_note)

        fh_lay.addLayout(_setting_row(tr("Cleanup method"), "", method_w,
                                      first=self._method_value_lbl))

        lay.addWidget(fh_panel)
        lay.addStretch()

        scroll.setWidget(content)
        return scroll

    def _refresh_kept_paths(self):
        """Redraw the kept-path list from the store."""
        from app.services import keep_list

        layout = self._keep_list_layout
        while layout.count():
            item = layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()

        self._first_kept_row = None
        paths = keep_list.kept_paths()
        # Swap the whole row for the section-state line, rather than leaving a
        # labelled row with an empty value column.
        self._keep_row_host.setVisible(bool(paths))
        self._keep_empty_lbl.setVisible(not paths)
        if not paths:
            return

        for path in paths:
            row = QWidget()
            row_l = QHBoxLayout(row)
            row_l.setContentsMargins(0, 0, 0, 0)
            row_l.setSpacing(8)
            lbl = ElidedLabel(path, mode=Qt.ElideMiddle)
            lbl.setStyleSheet("font-family: 'JetBrains Mono'; font-size: 11px;")
            lbl.setToolTip(path)
            # An ElidedLabel carries the Ignored size policy so it never forces
            # a panel wider. Next to a button that does state a width, the
            # layout gave the button everything and collapsed the path to
            # nothing: the row showed "Stop keeping" and no path at all.
            lbl.setMinimumWidth(240)
            row_l.addWidget(lbl, stretch=1)
            btn = QPushButton(tr("Stop keeping"))
            btn.setObjectName("Subtle")
            btn.setStyleSheet("font-size: 10px; padding: 2px 8px;")
            btn.setCursor(Qt.PointingHandCursor)
            btn.clicked.connect(
                lambda _checked=False, target=path: self._stop_keeping(target))
            row_l.addWidget(btn)
            layout.addWidget(row)
            self._first_kept_row = self._first_kept_row or row

    def _stop_keeping(self, path: str):
        from app.services import keep_list
        if not keep_list.unkeep(path):
            self._show_persistence_error()
        self._refresh_kept_paths()

    def _build_about(self) -> QWidget:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        style_container(scroll, "border: none;")

        content = QWidget()
        lay = QVBoxLayout(content)
        lay.setContentsMargins(22, 12, 22, 22)
        lay.setSpacing(16)

        # Build panel
        build_panel = Panel(alt=True)
        b_lay = build_panel.with_layout(vertical=True, margins=(14, 12, 14, 12), spacing=10)
        b_lay.addLayout(_panel_title(tr("Build"), tr("product")) )
        self._register_styled_panel(build_panel)

        from app.version import __version__, BUILD, COPYRIGHT, REPO_URL, RELEASES_URL
        for k, v in [
            (tr("Version"), __version__),
            (tr("Build"), BUILD),
        ]:
            val_lbl = QLabel(v)
            val_lbl.setStyleSheet("font-family: 'JetBrains Mono'; font-size: 12px;")
            b_lay.addLayout(_setting_row(k, "", val_lbl))

        b_lay.addWidget(_divider())

        # Source and releases. Both are links handed to the system browser —
        # Podbye itself never requests either. That is the whole reason there is
        # no automatic update check: a program that promises it does not talk to
        # the internet cannot quietly announce its version, IP and launch time
        # on every start. The button says what it does so nobody assumes
        # otherwise.
        links = QWidget()
        links_row = QHBoxLayout(links)
        links_row.setContentsMargins(0, 0, 0, 0)
        links_row.setSpacing(8)
        for label, url in ((tr("Check for updates"), RELEASES_URL),
                           (tr("View source"), REPO_URL)):
            btn = QPushButton(label)
            btn.setObjectName("Ghost")
            btn.setCursor(Qt.PointingHandCursor)
            btn.setStyleSheet(self._utility_btn_qss())
            btn.setToolTip(url)
            btn.clicked.connect(lambda _=False, u=url: self._open_external(u))
            links_row.addWidget(btn)
        links_row.addStretch()
        b_lay.addLayout(_setting_row(
            tr("Repository"),
            tr("Opens in your browser. Podbye never contacts the internet "
               "itself, so there is nothing to check from in here."),
            links))

        lay.addWidget(build_panel)

        # Storage panel — every row is a directory that really exists, read from
        # the module that owns it. The previous version listed four hardcoded
        # strings, two of which ("reports", "cache\\hashes.db") no code has ever
        # created, and omitted the session store — the only one big enough to
        # matter. Each row opens in Explorer, because a path a user cannot find
        # is not much better than no path at all.
        store_panel = Panel(alt=True)
        p_lay = store_panel.with_layout(vertical=True, margins=(14, 12, 14, 12), spacing=10)
        p_lay.addLayout(_panel_title(tr("Storage"), tr("where Podbye keeps its data")))
        self._register_styled_panel(store_panel)

        from app.state.session_store import sessions_dir
        from app.services.ai_explainer import cache_dir

        config_path = self._store.config_path if self._store else ""
        self._storage_targets = {
            "config": str(config_path),
            "sessions": str(sessions_dir()),
            "ai_cache": str(cache_dir()),
        }
        self._storage_size_lbls: dict[str, QLabel] = {}

        p_lay.addLayout(self._storage_row(
            "config", tr("Settings"),
            tr("Your preferences. Deleting it resets Podbye to defaults."),
        ))
        p_lay.addWidget(_divider())
        p_lay.addLayout(self._storage_row(
            "sessions", tr("Scan sessions"),
            tr("Saved scan results, so a run can be reopened later."),
            show_size=True,
        ))
        p_lay.addWidget(_divider())
        p_lay.addLayout(self._storage_row(
            "ai_cache", tr("AI explanation cache"),
            tr("Answers already generated, reused instead of asking the model "
               "again. Safe to clear — it only costs a re-run."),
            show_size=True, clearable=True,
        ))

        lay.addWidget(store_panel)

        # Diagnostics
        diag_panel = Panel(alt=True)
        dg_lay = diag_panel.with_layout(vertical=True, margins=(14, 12, 14, 12), spacing=10)
        # The crash logs, one maintenance action and the product metadata.
        dg_lay.addLayout(_panel_title(tr("Maintenance"), tr("reset & product info")))
        self._register_styled_panel(diag_panel)

        # app/diagnostics.py makes this folder at every start, before the window.
        from app.diagnostics import diagnostics_dir
        self._btn_diagnostics = QPushButton(tr("Open diagnostics folder"))
        self._btn_diagnostics.setObjectName("Ghost")
        self._btn_diagnostics.setCursor(Qt.PointingHandCursor)
        self._btn_diagnostics.setStyleSheet(self._utility_btn_qss())
        self._btn_diagnostics.setToolTip(str(diagnostics_dir()))
        self._btn_diagnostics.clicked.connect(
            lambda: self._reveal_path(str(diagnostics_dir())))
        dg_lay.addLayout(_setting_row(
            tr("Crash logs"),
            tr("If Podbye crashed, the newest file here says where. It stays on this "
               "computer. Read it before you attach it to a report."),
            self._btn_diagnostics))
        dg_lay.addWidget(_divider())

        btn_row = QWidget()
        br_lay = QHBoxLayout(btn_row)
        br_lay.setContentsMargins(0, 0, 0, 0)
        br_lay.setSpacing(8)

        # Quiet at rest, dangerous on contact. #Danger paints a filled red
        # button, which made the loudest thing on this page an action nobody
        # comes here to perform — and Analyze's Stop button shares that name,
        # so the weight belongs there rather than being taken away from it.
        self._btn_reset = QPushButton(tr("Reset all settings"))
        self._btn_reset.setObjectName("DangerQuiet")
        self._btn_reset.setCursor(Qt.PointingHandCursor)
        self._restyle_reset_button()
        self._btn_reset.clicked.connect(self._reset_all_settings)
        br_lay.addWidget(self._btn_reset)
        # The quiet-danger style has its own vertical padding.  Reserve the
        # button's post-style minimum here rather than an English-sized row;
        # otherwise a longer localized caption can make the button paint below
        # this small maintenance row at the minimum window width.
        btn_row.setMinimumHeight(self._btn_reset.minimumSizeHint().height())

        br_lay.addStretch()
        dg_lay.addWidget(btn_row)

        disc = QLabel(
            tr("Local-first storage analysis and cleanup assistant.\n"
               "No cloud processing. No background telemetry. Decisions stay on your machine.")
        )
        disc.setObjectName("Dim")
        disc.setStyleSheet(f"{self._helper_style()} line-height: 1.4;")
        disc.setWordWrap(True)
        disc.setMaximumWidth(_HELPER_MAX_WIDTH)
        # QSS line-height is not included consistently in QLabel's size hint.
        # Reserve the measured wrapped height so localized two-line product copy
        # cannot lose its last pixels in the compact About panel.
        disc.setMinimumHeight(disc.heightForWidth(_HELPER_MAX_WIDTH))
        dg_lay.addWidget(disc)

        licence = QLabel(COPYRIGHT + "\n" + tr(
            "Podbye is free software: you may share and change it under the "
            "GNU GPL, version 3 or later. It comes with no warranty."))
        licence.setObjectName("Dim")
        licence.setStyleSheet(self._helper_style())
        licence.setWordWrap(True)
        dg_lay.addWidget(licence)

        credit = QLabel(tr("Built with Qt for Python (PySide6), used under the LGPL v3."))
        credit.setObjectName("Dim")
        credit.setStyleSheet(self._helper_style())
        credit.setWordWrap(True)
        dg_lay.addWidget(credit)

        lay.addWidget(diag_panel)
        lay.addStretch()

        scroll.setWidget(content)
        return scroll

    # ─── About: storage rows ───────────────────────────────

    def _storage_row(self, key: str, label: str, desc: str,
                     show_size: bool = False, clearable: bool = False) -> QVBoxLayout:
        """One storage location: real path, optional size, and a way to open it."""
        path = self._storage_targets.get(key, "")

        holder = QWidget()
        col = QVBoxLayout(holder)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(4)

        # A filesystem path is a single value, not paragraph prose. Middle
        # elision preserves its meaningful beginning and end at the app's
        # minimum width; the full value remains available on hover and can be
        # opened directly from the adjacent action.
        path_lbl = ElidedLabel(path or tr("unavailable"), mode=Qt.ElideMiddle)
        if key == "config":
            self._config_path_lbl = path_lbl
        path_lbl.setStyleSheet("font-family: 'JetBrains Mono'; font-size: 11px;")
        path_lbl.setToolTip(path or tr("unavailable"))
        # 380px broke "C:\Users\<name>\AppData\Roaming\Podbye\sessions"
        # across two lines, splitting one value at whatever character happened
        # to land on the boundary. A real path needs ~552px, so the cap is set
        # above that: one line wherever the window allows, wrapping only when
        # the window is genuinely too narrow to hold it.
        # A minimum, not a maximum. A word-wrapping QLabel reports a narrow
        # size hint and the container sizes to it, so a cap alone left the
        # label at 484px and the path still broke over two lines. The app's
        # window minimum is 1100px, which leaves ~609px for this column, so
        # 560 fits at every size the window can actually be.
        path_lbl.setTextInteractionFlags(Qt.TextSelectableByMouse)
        col.addWidget(path_lbl)

        if show_size:
            size_lbl = QLabel(tr("measuring…"))
            size_lbl.setObjectName("Muted")
            size_lbl.setStyleSheet(self._helper_style())
            col.addWidget(size_lbl)
            self._storage_size_lbls[key] = size_lbl

        btns = QHBoxLayout()
        btns.setContentsMargins(0, 0, 0, 0)
        btns.setSpacing(8)
        btn_open = QPushButton(tr("Open folder"))
        btn_open.setObjectName("Ghost")
        btn_open.setCursor(Qt.PointingHandCursor)
        btn_open.setStyleSheet(self._utility_btn_qss())
        btn_open.clicked.connect(lambda _=False, p=path: self._reveal_path(p))
        btn_open.setEnabled(bool(path))
        btns.addWidget(btn_open)

        if clearable:
            btn_clear = QPushButton(tr("Clear cache"))
            btn_clear.setObjectName("Ghost")
            btn_clear.setCursor(Qt.PointingHandCursor)
            btn_clear.setStyleSheet(self._utility_btn_qss())
            btn_clear.clicked.connect(self._clear_ai_cache)
            btns.addWidget(btn_clear)

        btns.addStretch()
        col.addLayout(btns)

        return _setting_row(label, desc, holder, first=path_lbl)

    def _open_external(self, url: str):
        """Hand *url* to the system browser.

        QDesktopServices, not urllib: this must not become a request Podbye
        makes. Nothing here opens a socket, which is also why
        test_offline_guarantee still passes with these buttons on screen.
        """
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices
        QDesktopServices.openUrl(QUrl(url))

    def _reveal_path(self, path: str):
        """Show *path* in the system file manager.

        A file is revealed with its parent open and the file selected; a folder
        is opened directly. A path that does not exist yet (no scan run, no AI
        answer cached) opens the nearest parent that does, rather than failing
        silently on a button the user just pressed.
        """
        import subprocess
        import sys
        from pathlib import Path

        if not path:
            return
        target = Path(path)
        try:
            if sys.platform == "win32" and target.is_file():
                subprocess.Popen(["explorer", "/select,", str(target)])
                return
            # Nearest ancestor that exists: the sessions folder is absent until
            # the first scan, and the AI cache until the first explanation.
            folder = target if target.is_dir() else target.parent
            while not folder.is_dir() and folder != folder.parent:
                folder = folder.parent
            opener = {"win32": "explorer", "darwin": "open"}.get(sys.platform, "xdg-open")
            subprocess.Popen([opener, str(folder)])
        except OSError:
            pass

    def _clear_ai_cache(self):
        from app.services.ai_explainer import clear_cache
        removed = clear_cache()
        lbl = self._storage_size_lbls.get("ai_cache")
        if lbl:
            lbl.setText(tr("cleared · {n} file(s) removed", n=removed))
        QTimer.singleShot(600, self, self._refresh_storage_sizes)

    def _refresh_storage_sizes(self):
        """Measure the session store and AI cache off the UI thread.

        The session store has reached multiple gigabytes in practice, so walking
        it must never be done on the UI thread.
        """
        targets = {k: self._storage_targets.get(k, "")
                   for k in self._storage_size_lbls}
        if not targets:
            return

        def _worker():
            sizes: dict[str, tuple[int, int]] = {}
            for key, path in targets.items():
                sizes[key] = _dir_size(path)
            try:
                self._storage_result.result.emit(sizes)
            except RuntimeError:
                pass  # screen torn down while measuring

        threading.Thread(target=_worker, daemon=True).start()

    def _on_storage_sizes(self, sizes: dict):
        for key, (total, count) in sizes.items():
            lbl = self._storage_size_lbls.get(key)
            if not lbl:
                continue
            if count == 0:
                lbl.setText(tr("empty"))
            else:
                lbl.setText(tr("{size} · {n} file(s)",
                               size=_human_size(total), n=count))

    # ─── Actions ────────────────────────────────────────────

    def _on_theme_chip(self, index: int):
        for i, btn in self._theme_btns.items():
            btn.setChecked(i == index)
        if self._theme_callback:
            self._theme_callback(THEME_KEYS[index])
        if self._store:
            if self._store.set_and_save(
                    "theme", THEME_KEYS[index] if index < len(THEME_KEYS) else "forest") is False:
                self._show_persistence_error()

    def _show_persistence_error(self):
        """Show that the active choice was not durably saved."""
        if not hasattr(self, "_persistence_error_lbl"):
            return
        path = getattr(self._store, "config_path", "") or tr("unavailable")
        self._persistence_error_lbl.setText(
            tr("Settings could not be saved. Check access to {path}.", path=path))
        self._persistence_error_lbl.setVisible(True)

    def _test_connection(self):
        """Test Ollama connection in background thread."""
        token = self._connection_request()
        self._btn_test.setEnabled(False)
        self._btn_refresh_models.setEnabled(False)
        self._conn_status_lbl.setText(tr("testing…"))
        self._conn_status_lbl.setStyleSheet(f"font-family: 'JetBrains Mono'; font-size: 11px; color: {get_palette().get('review', '#d8b46a')};")

        endpoint = self._endpoint_input.text().strip()
        # Local means "a server on this machine", not "Ollama's port". Only
        # Local scans the other well-known ports; a Server address the user
        # typed is used exactly as given.
        discover = self._rb_ep_local.isChecked()

        def _worker():
            from app.services.ollama_client import probe
            r = probe(endpoint, discover=discover)
            try:
                self._conn_result.result.emit(
                    token, r["status"], r["backend"], r["models"], r["runtime_path"],
                    r["endpoint"])
            except RuntimeError:
                # The screen was torn down while the probe was in flight — a
                # language switch rebuilds the shell, and a probe with
                # discover=True walks several ports with timeouts. Its sibling
                # _auto_test_connection already guarded this; the manual Test
                # button did not, and raised in a daemon thread instead.
                pass

        t = threading.Thread(target=_worker, daemon=True)
        t.start()

    def _connection_message(self, status: str, backend: str, count: int) -> tuple:
        """(text, colour-key, hint) for a probe status.

        Every branch says what is true and what to do next. The old code had one
        failure message for every cause — "offline · no Ollama, LM Studio or
        llama.cpp server found" — which on a machine that has Ollama installed
        and merely stopped reads as "you don't have one".
        """
        from app.services import ollama_client as oc

        # A probe of a silent loopback address answers about the Ollama
        # install on this machine. For an address the user typed in Server
        # mode that is advice about something else: say what is true of the
        # address instead.
        if (status in (oc.STATUS_NOT_RUNNING, oc.STATUS_NOT_INSTALLED)
                and self._is_custom_server_address()):
            return (tr("no answer from that address"), "risk",
                    tr("Nothing answered at the address entered above. Check "
                       "the address and port, and that the AI server there is "
                       "running, then press Test. To use a runtime on this "
                       "computer at its usual address, choose Local."))
        if status == oc.STATUS_ONLINE:
            label = oc.BACKEND_LABELS.get(backend, backend)
            return (tr("connected · {backend} · {n} model(s)", backend=label, n=count),
                    "safe", "")
        if status == oc.STATUS_NO_MODELS:
            label = oc.BACKEND_LABELS.get(backend, backend)
            # The next step differs per runtime: Ollama downloads models from a
            # terminal, LM Studio loads one that is already on disk from its own
            # window. Telling an LM Studio user to run "ollama pull" is noise.
            hint = (tr("LM Studio is running but no model is loaded. "
                       "Load one in its Developer tab, then press Test.")
                    if backend == oc.BACKEND_OPENAI else
                    # Spelled out as a command for a terminal, because it read
                    # as a value to paste into the Endpoint field above it.
                    tr("The server is running but has no models yet. Open "
                       "Terminal or PowerShell and run this command there — "
                       "it is not something to type into Podbye:  "
                       "ollama pull llama3.2:3b"))
            return (tr("connected · {backend} · no models installed", backend=label),
                    "review", hint)
        if status == oc.STATUS_NOT_RUNNING:
            return (tr("Ollama is installed but not running"), "review",
                    tr("Start it and Podbye will connect on its own — "
                       "nothing here needs to be filled in."))
        if status == oc.STATUS_NOT_INSTALLED:
            return (tr("no local AI runtime on this machine"), "risk",
                    tr("Podbye needs one of these installed to explain "
                       "anything. The buttons open their official sites in "
                       "your browser — install either one, then press Test. "
                       "Podbye only ever talks to your own machine or LAN."))
        if status == oc.STATUS_UNREACHABLE:
            return (tr("no answer from that address"), "risk",
                    tr("Check the machine is on, the runtime is running, and "
                       "that it listens on the network rather than only on "
                       "its own loopback."))
        if status == oc.STATUS_REFUSED:
            return (tr("refused · not a local address"), "risk",
                    tr("Podbye only connects to this machine or your LAN, "
                       "never to a cloud API."))
        if status == oc.STATUS_INVALID_RESPONSE:
            return (tr("Invalid response from model server"), "risk",
                    tr("Check the runtime's model list response, then press Test."))
        return (tr("unknown state"), "risk", "")

    def _is_custom_server_address(self) -> bool:
        """Server mode, with an address other than Ollama's own on this machine."""
        from urllib.parse import urlsplit
        from app.services import ollama_client as oc
        server = getattr(self, "_rb_ep_server", None)
        if server is None or not server.isChecked():
            return False
        endpoint = self._endpoint_input.text().strip()
        try:
            port = urlsplit(endpoint).port
        except ValueError:
            return True
        default_port = urlsplit(oc.LOCAL_ENDPOINT).port
        return not (oc.is_loopback_endpoint(endpoint) and port == default_port)

    def _invalidate_connection(self, *_args):
        self._connection_generation += 1
        self._management_backend = self._management_endpoint = ""
        self._ollama_exe = ""
        for name in ("_btn_test", "_btn_refresh_models"):
            button = getattr(self, name, None)
            if button is not None:
                button.setEnabled(True)
        self._sync_model_management()

    def _can_manage_models(self):
        from app.services import ollama_client as oc
        return (self._management_backend == oc.BACKEND_OLLAMA
                and self._management_endpoint == self._endpoint_input.text().strip())

    def _sync_model_management(self):
        from app.services import ollama_client as oc
        if not hasattr(self, "_btn_download"):
            return
        allowed = self._can_manage_models()
        hint = "" if allowed else tr("Model downloads and removal require an Ollama server.")
        self._btn_download.setEnabled(allowed and not self._pull_busy)
        self._btn_download.setToolTip(hint)
        # LM Studio and llama.cpp have no download Podbye could ask for, and
        # they do not know Ollama's model names. A field that can only fail is
        # worse than none.
        theirs = self._management_backend == oc.BACKEND_OPENAI
        self._pull_controls.setVisible(not theirs)
        help_text = (tr("This server downloads its own models. Get one there "
                        "(in LM Studio: the search page), load it, then press "
                        "Refresh.") if theirs else _ollama_model_help())
        if self._pull_help_lbl.text() != help_text:
            self._pull_help_lbl.setText(help_text)
            self._pull_help_lbl.pb_line.align()
        self._btn_remove_model.setEnabled(allowed and not self._pull_busy)
        installed = self._model_combo.currentIndex() >= 0 and self._model_combo.currentData() is not None
        self._btn_remove_model.setVisible(allowed and installed)
        self._btn_remove_model.setToolTip(hint)

    def _connection_request(self):
        self._invalidate_connection()
        return (self._connection_generation, self._rb_ep_local.isChecked(),
                self._endpoint_input.text().strip())

    def _on_probe_result(self, token, status, backend, models, runtime_path, endpoint):
        current = (self._connection_generation, self._rb_ep_local.isChecked(),
                   self._endpoint_input.text().strip())
        if token != current:
            return
        self._on_connection_result(status, backend, models, runtime_path, endpoint)

    def _on_connection_result(self, status: str, backend: str, models: list,
                              runtime_path: str, endpoint: str = ""):
        from app.services import ollama_client as oc
        try:
            models = oc.validated_models(models, strict=True)
        except ValueError:
            models, status = [], oc.STATUS_INVALID_RESPONSE
        if not isinstance(status, str) or not isinstance(backend, str):
            status, backend = oc.STATUS_INVALID_RESPONSE, ""
        if not isinstance(endpoint, str):
            endpoint, status = "", oc.STATUS_INVALID_RESPONSE
        runtime_path = runtime_path if isinstance(runtime_path, str) else ""

        # Discovery may have found the runtime on a different port than the one
        # configured. Adopt it, or AI calls would keep going to the dead address.
        if endpoint and endpoint != self._endpoint_input.text().strip():
            self._endpoint_input.setText(endpoint)
            self._save_value("ai_endpoint", endpoint)

        self._btn_test.setEnabled(True)
        self._btn_refresh_models.setEnabled(True)
        self._management_backend = backend if status in (oc.STATUS_ONLINE, oc.STATUS_NO_MODELS) else ""
        self._management_endpoint = self._endpoint_input.text().strip()
        self._server_model_count = (len(models) if status in (oc.STATUS_ONLINE, oc.STATUS_NO_MODELS)
                                    else None)

        text, colour_key, hint = self._connection_message(
            status, backend, len(models))
        palette = get_palette()
        self._conn_status_lbl.setText(text)
        self._conn_status_lbl.setStyleSheet(
            "font-family: 'JetBrains Mono'; font-size: 11px; "
            f"color: {palette.get(colour_key, '#d68a78')};"
        )
        self._conn_hint_lbl.setText(hint)
        self._conn_hint_lbl.setVisible(bool(hint))

        # Offer to start a runtime that is installed but stopped — the one case
        # where the user's next action is a single click rather than a decision.
        self._ollama_exe = runtime_path
        custom = self._is_custom_server_address()
        self._btn_start_ollama.setVisible(status == oc.STATUS_NOT_RUNNING
                                          and bool(runtime_path) and not custom)

        # Only where there is nothing to talk to. Offering "Get Ollama" beside
        # a connected server, or beside one that is merely stopped, would tell
        # the user to install what they already have.
        for btn in getattr(self, "_runtime_links", ()):
            btn.setVisible(status == oc.STATUS_NOT_INSTALLED and not custom)

        if models:
            # Block signals so repopulating does not fire _save_model and
            # overwrite the stored model with a transient selection.
            self._model_combo.blockSignals(True)
            incompatible = set()
            try:
                self._model_combo.clear()
                for m in models:
                    self._model_combo.addItem(m["name"], m.get("size", 0))
                    if m.get("generates") is False:
                        # Listed, because it is installed; not selectable,
                        # because every request to it would fail.
                        incompatible.add(m["name"])
                        item = self._model_combo.model().item(self._model_combo.count() - 1)
                        if item is not None:
                            item.setEnabled(False)
                            item.setToolTip(tr("This model cannot write text answers "
                                               "(it is an embedding model)."))
                saved_model = self._store.get("ai_model", "") if self._store else ""
                matched = False
                for i in range(self._model_combo.count()):
                    if saved_model == self._model_combo.itemText(i):
                        self._model_combo.setCurrentIndex(i)
                        matched = True
                        break
            finally:
                self._model_combo.blockSignals(False)
            self._model_combo.setEnabled(True)

            # A model that was just downloaded becomes the selection. Done here
            # rather than in the download handler because this is the point the
            # list is known to be the server's own - selecting before the
            # refresh would point ai_model at a name the combo does not hold.
            pending = getattr(self, "_pending_select_model", "")
            if pending:
                self._pending_select_model = ""
                if self._select_model(pending):
                    matched = True

            # The saved model is not on the server. Falling through here left
            # the dropdown showing the first installed model while ai_model kept
            # pointing at the missing one, so Settings looked healthy and every
            # explanation failed with "model not found". Adopt what is actually
            # there, persist it, and say which one changed.
            usable = [m["name"] for m in models if m["name"] not in incompatible]
            if not matched and self._store and usable:
                # Only a model that can answer. An embedding model listed
                # first used to be adopted, and every explanation then failed
                # with "HTTP 400".
                adopted = usable[0]
                self._model_combo.blockSignals(True)
                self._model_combo.setCurrentIndex(self._model_combo.findText(adopted))
                self._model_combo.blockSignals(False)
                self._save_value("ai_model", adopted)
                if saved_model:
                    hint = tr("\"{old}\" is no longer on this server — switched to "
                              "\"{new}\".", old=saved_model, new=adopted)
                    self._conn_hint_lbl.setText(hint)
                    self._conn_hint_lbl.setVisible(True)
            elif not matched and self._store:
                self._model_combo.blockSignals(True)
                self._model_combo.setCurrentIndex(-1)
                self._model_combo.blockSignals(False)
                self._conn_hint_lbl.setText(tr(
                    "None of the models on this server can write text answers; they look "
                    "like embedding models. Download a chat model to use AI explanations."))
                self._conn_hint_lbl.setVisible(True)
            elif matched and saved_model in incompatible:
                self._conn_hint_lbl.setText(tr(
                    "\"{model}\" cannot write text answers (it is an embedding model). "
                    "Choose another model.", model=saved_model))
                self._conn_hint_lbl.setVisible(True)
        else:
            self._show_no_models()

        self._update_library_summary()
        self._update_model_meta()
        self._sync_model_management()
        self._sync_connection_hint()

    # ── Model download ───────────────────────────────────────────

    def _pull_endpoint(self) -> str:
        """The address the download goes to - the same one everything else uses."""
        return self._endpoint_input.text().strip()

    def _start_pull(self):
        """Download the entered model. One press, one download, never automatic."""
        from app.services import ollama_client as oc

        if not self._can_manage_models():
            return
        if self._pull_busy:
            return  # includes the interval before queued completion arrives
        model = self._pull_input.text().strip()
        if not oc.is_valid_model_id(model):
            self._show_pull_state(
                tr("That is not a model id. Try something like gemma3:4b."),
                busy=False)
            return
        endpoint = self._pull_endpoint()
        installed = {self._model_combo.itemText(i)
                     for i in range(self._model_combo.count())}
        if model in installed:
            # Ollama would re-verify the layers and finish immediately, which
            # looks like a no-op download. Say so and select it instead.
            self._select_model(model)
            self._show_pull_state(
                tr("Model already installed"), busy=False)
            return

        free = oc.free_space_bytes() if oc.uses_local_model_storage(endpoint) else 0
        space_note = (tr(" · {free} free", free=_format_bytes(free))
                      if free else "")
        self._pull_cancel = False
        self._pull_saw_total = False
        self._show_pull_state(tr("starting…") + space_note, busy=True)
        self._pull_bar.setRange(0, 0)          # indeterminate until a size arrives

        self._download.start(endpoint, model)

    def _emit_pull_progress(self, status: str, completed: int, total: int):
        try:
            self._pull_result.progress.emit(status, completed, total)
        except RuntimeError:
            pass

    def _cancel_pull(self):
        """Stop reading the download. Says "stopping", not "deleted"."""
        self._pull_cancel = True
        self._pull_status_lbl.setText(tr("stopping…"))
        self._btn_cancel_pull.setEnabled(False)
        self._sync_pull_layout()

    def _show_pull_state(self, text: str, busy: bool):
        self._pull_busy = busy
        self._pull_status_lbl.setText(text)
        self._pull_status_lbl.setVisible(bool(text))
        self._pull_bar.setVisible(busy)
        self._btn_cancel_pull.setVisible(busy)
        self._btn_download.setEnabled(not busy)
        self._pull_input.setEnabled(not busy)
        self._btn_cancel_pull.setEnabled(busy)
        self._btn_remove_model.setEnabled(not busy)
        self._sync_model_management()
        self._sync_pull_layout()

    def _sync_pull_layout(self):
        # A word-wrapped QLabel's one-line size hint is insufficient inside
        # the top-aligned Settings holder. Reserve its actual wrapped height
        # and a separate full-height control row before the thin progress bar.
        height = max(_ACTION_HEIGHT, self._btn_download.minimumSizeHint().height(),
                     self._btn_cancel_pull.minimumSizeHint().height())
        self._pull_controls.setMinimumHeight(height)
        if not self._pull_bar.isHidden():
            height += self._pull_bar.height() + 6
        if not self._pull_status_lbl.isHidden():
            # heightForWidth includes the previous minimum; clear it before
            # measuring so a short status can shrink after a long one.
            self._pull_status_lbl.setMinimumHeight(0)
            lines = max(0, self._pull_status_lbl.heightForWidth(360))
            self._pull_status_lbl.setMinimumHeight(lines)
            height += lines + 6
        self._pull_box.setMinimumHeight(height)
        self._pull_box.updateGeometry()

    def _on_pull_progress(self, status: str, completed: int, total: int):
        """Only ever shows figures the server sent. Nothing is estimated."""
        if self._pull_cancel:
            return
        # Backend phases can contain blob digests or lengthy diagnostics.
        # Keep real byte counts, but translate size-free phases into UI text.
        phase = status.lower()
        message = (tr("Preparing download…") if phase == "pulling manifest"
                   else tr("Verifying download…") if phase.startswith("verifying")
                   else tr("Finishing download…") if phase == "success" or phase.startswith("writing")
                   else tr("Downloading model…"))
        if total > 0:
            completed = max(0, min(completed, total))
            self._pull_saw_total = True
            self._pull_bar.setRange(0, 100)
            self._pull_bar.setValue(int(completed * 100 / total))
            self._pull_status_lbl.setText(tr(
                "Downloading layer · {percent}% · {done} of {total}",
                percent=int(completed * 100 / total),
                done=_format_bytes(completed), total=_format_bytes(total)))
        elif not self._pull_saw_total:
            # No size yet, so nothing to be a percentage of.
            self._pull_bar.setRange(0, 0)
            self._pull_status_lbl.setText(message)
        else:
            # A size was known and the trailing lines ("verifying", "success")
            # carry none. Dropping back to a sweeping bar there reads as the
            # download restarting, so the last known fill stays put.
            self._pull_status_lbl.setText(message)
        self._pull_status_lbl.setVisible(True)
        self._sync_pull_layout()

    def _on_pull_done(self, code: str, detail: str):
        from app.services import ollama_client as oc

        if code == oc.PULL_OK:
            self._show_pull_state(
                tr("Model downloaded successfully"), busy=False)
            # Refresh the library from the server rather than adding a row by
            # hand: the list on screen must be what Ollama actually has.
            same_endpoint = (not self._download.endpoint or
                             self._download.endpoint == self._pull_endpoint())
            if same_endpoint:
                self._pending_select_model = detail
            if same_endpoint and not getattr(self.window(), "_shutting_down", False):
                self._test_connection()
            return
        if code == oc.PULL_CANCELLED:
            self._show_pull_state(
                # Cancelling closes our end of the stream. It does not
                # reach into Ollama's store, so claiming nothing was installed
                # would be a promise Podbye cannot make.
                tr("Stopped monitoring the download. Ollama may keep partial "
                   "data and resume it later."), busy=False)
            return
        if code == oc.PULL_UNSUPPORTED:
            self._show_pull_error(tr("Model downloads and removal require an Ollama server."), detail)
            return
        if code == oc.PULL_NO_SPACE:
            need, free = (detail.split("/") + ["0", "0"])[:2]
            self._show_pull_error(tr(
                "Not enough disk space. This layer needs {need}, but only {free} "
                "is free. Free space on the Ollama server and try again. Partial data may remain.",
                need=_format_bytes(int(need or 0)),
                free=_format_bytes(int(free or 0))), detail)
            return
        if code == oc.PULL_OFFLINE:
            self._show_pull_error(tr("Lost contact with the server. Check that Ollama is running and retry. Partial data may remain."), detail)
            return
        if code == oc.PULL_BAD_ID:
            self._show_pull_state(
                tr("That is not a model id. Try something like gemma3:4b."),
                busy=False)
            return
        if code == oc.PULL_REFUSED:
            self._show_pull_error(tr("Podbye only downloads through a local or LAN server. Check the endpoint in Settings."), detail)
            return
        reason = detail.lower()
        upgrade = "ollama" in reason and any(s in reason for s in ("newer version", "newer ollama", "update ollama"))
        if upgrade:
            message = tr("Your Ollama version is too old to download this model. Update Ollama and try again.")
        elif "does not exist" in reason or "not found" in reason or "http 404" in reason:
            message = tr("This model was not found. Check the model name and tag in Ollama's library, then try again.")
        elif "space" in reason and ("no " in reason or "enough" in reason):
            message = tr("Ollama ran out of disk space. Free space on the model server and retry. Partial data may remain.")
        else:
            message = tr("Ollama could not finish the download. Check the model name, the server's connection and available disk space, then retry. Partial data may remain.")
        self._show_pull_error(message, detail, upgrade=upgrade)

    def _show_pull_error(self, message: str, detail: str, *, upgrade=False,
                         title=None, preserve_progress=False):
        from PySide6.QtWidgets import QMessageBox
        from app.version import OLLAMA_URL
        if detail:
            logging.getLogger(__name__).warning("Model operation failed: %s", detail[:8000].replace("\n", "\\n"))
        if not (preserve_progress and self._pull_busy):
            self._show_pull_state("", busy=False)
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Warning)
        box.setWindowTitle(tr("Ollama update required") if upgrade else title or tr("Model download failed"))
        box.setTextFormat(Qt.PlainText)
        box.setText(message)
        box.setStandardButtons(QMessageBox.Ok)
        box.setDefaultButton(QMessageBox.Ok)
        action = None
        if upgrade:
            action = box.addButton(tr("Update Ollama"), QMessageBox.ActionRole)
            action.setToolTip(OLLAMA_URL)
        box.exec()
        if action is not None and box.clickedButton() == action:
            self._open_external(OLLAMA_URL)

    def _select_model(self, name: str):
        """Select *name* in the library list and persist it, if it is there."""
        for i in range(self._model_combo.count()):
            if self._model_combo.itemText(i) == name:
                self._model_combo.setCurrentIndex(i)
                if self._store:
                    self._store.set_and_save("ai_model", name)
                return True
        return False

    def _start_ollama(self):
        """Launch the installed runtime, then re-test once it has come up."""
        import subprocess
        exe = getattr(self, "_ollama_exe", "")
        if not exe:
            return
        self._btn_start_ollama.setEnabled(False)
        self._conn_status_lbl.setText(tr("starting Ollama…"))
        try:
            # "ollama serve" is the daemon; detached so closing Podbye does not
            # take the model server down with it.
            subprocess.Popen(
                [exe, "serve"],
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
        except Exception:
            self._btn_start_ollama.setEnabled(True)
            self._conn_status_lbl.setText(tr("could not start Ollama"))
            return
        # It needs a moment to bind the port; re-test without blocking the UI.
        QTimer.singleShot(1500, self, self._retest_after_start)

    def _retest_after_start(self):
        self._btn_start_ollama.setEnabled(True)
        self._test_connection()

    def _auto_test_connection(self):
        """Silently test the saved endpoint in background on startup."""
        token = self._connection_request()
        endpoint = self._endpoint_input.text().strip()
        discover = self._rb_ep_local.isChecked()
        if not endpoint and not discover:
            return
        endpoint = endpoint or LOCAL_ENDPOINT

        def _worker():
            from app.services.ollama_client import probe
            r = probe(endpoint, discover=discover)
            try:
                self._conn_result.result.emit(
                    token, r["status"], r["backend"], r["models"], r["runtime_path"],
                    r["endpoint"])
            except RuntimeError:
                pass  # Qt object already destroyed during shutdown

        t = threading.Thread(target=_worker, daemon=True)
        t.start()

    def _reset_all_settings(self):
        """Every preference at once, with no undo — so it asks first.

        It did not. One click cleared the endpoint, the model, the theme, the
        language and the safeguard toggles, with nothing between the pointer
        and the loss. Same shape as the other irreversible prompt in the app
        (main.py's close-while-busy question): Yes/No, defaulting to No.
        """
        from PySide6.QtWidgets import QMessageBox

        if self._is_busy_callback and self._is_busy_callback():
            QMessageBox.information(
                self,
                tr("Reset unavailable"),
                tr("Wait for current background work to finish before resetting settings."),
            )
            return

        answer = QMessageBox.question(
            self,
            tr("Reset all settings?"),
            tr("Every preference goes back to its default — endpoint, model, "
               "theme, language and the cleanup safeguards.\n\n"
               "Your scan history and kept paths are not touched."),
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if answer != QMessageBox.Yes:
            return

        if self._store:
            if self._store.reset() is False:
                # Nothing was saved, so nothing changes. Applying the defaults
                # live anyway switched the UI to English while the saved
                # preference stayed German, and the rebuild that followed
                # erased this error.
                self._show_persistence_error()
                return
            self._load_from_store()
            self._refresh_kept_paths()
            # Re-apply default theme
            default_theme = self._store.get("theme", "forest")
            if self._theme_callback:
                self._theme_callback(default_theme)
            # Resetting a preference must have the same live behavior as
            # changing it normally; in particular, a reset language applies
            # immediately once no work is running.
            self.settings_saved.emit()

    def _settings_panel_qss(self) -> str:
        p = get_palette()
        return (
            f"QFrame#PanelAlt {{ background: {p.get('panel_alt', '#19231c')}; "
            f"border: 1px solid {p.get('border_alt', '#32443a')}; border-radius: 2px; }}"
        )

    def _register_styled_panel(self, panel: QFrame):
        panel.setStyleSheet(self._settings_panel_qss())
        self._styled_panels.append(panel)

    def _restyle_reset_button(self):
        """Reset reads as an ordinary secondary button at rest, and turns red
        on hover and on keyboard focus.

        The danger is real, so it is shown at the moment the user is about to
        act rather than for the whole time the page is open. Focus is included
        deliberately: someone tabbing to this button gets the same warning a
        pointer does.
        """
        if not hasattr(self, "_btn_reset"):
            return
        p = get_palette()
        risk = p.get("risk", "#c67a69")
        risk_soft = p.get("risk_soft", "#2a1d1a")
        rest_border = p.get("border_alt", "#2b3d33")
        rest_text = p.get("text_dim", "#8a9b8f")
        danger = f"border-color: {risk}; color: {risk};"
        self._btn_reset.setStyleSheet(
            f"QPushButton#DangerQuiet {{ background: transparent; "
            f"border: 1px solid {rest_border}; color: {rest_text}; "
            f"padding: 7px 14px; border-radius: 2px; font-size: 11px; }}"
            f"QPushButton#DangerQuiet:hover {{ background: {risk_soft}; {danger} }}"
            f"QPushButton#DangerQuiet:focus {{ {danger} }}"
        )

    def _restyle_apply_button(self):
        """Re-apply the language Apply button style with the current palette.

        Extracted so theme switches can refresh the inline accent colours.
        """
        if not hasattr(self, "_btn_apply_lang"):
            return
        p = get_palette()
        self._btn_apply_lang.setStyleSheet(
            "QPushButton { "
            f"background: transparent; "
            f"border: 1px solid {p.get('accent', '#7cc596')}; "
            f"color: {p.get('accent', '#7cc596')}; "
            "padding: 4px 14px; border-radius: 2px; font-size: 11px; font-weight: 500; "
            "}"
            f"QPushButton:hover {{ background: {p.get('accent_soft', '#1b2e22')}; }}"
            "QPushButton:disabled { "
            f"border-color: {p.get('border', '#213028')}; "
            f"color: {p.get('text_faint', '#57685e')}; "
            "}"
        )

    def _refresh_local_styles(self, _theme_key: str = ""):
        for panel in self._styled_panels:
            panel.setStyleSheet(self._settings_panel_qss())
        for line_edit in self._styled_inputs:
            line_edit.setStyleSheet(self._input_qss())
        for combo in self._styled_combos:
            self._apply_combo_style(combo)
        # Checkboxes and radios bake the accent/border into their stylesheet at
        # build time, so they must be re-styled or they keep the old palette.
        for checkbox in self._styled_checkboxes:
            checkbox.setStyleSheet(self._toggle_indicator_qss(radio=False))
        for radio in self._styled_radios:
            radio.setStyleSheet(self._toggle_indicator_qss(radio=True))
        # The section tabs (General / AI / Scan / About) cache their inline
        # palette colours when made active in _switch_section, so without a
        # refresh the previously-active tab keeps the old theme's accent.
        active = next(
            (sid for sid, btn in getattr(self, "_nav_btns", {}).items() if btn.isChecked()),
            None,
        )
        if active:
            self._switch_section(active)
        self._restyle_reset_button()
        # Re-apply the Apply button style with the current palette too.
        if hasattr(self, "_btn_apply_lang"):
            self._restyle_apply_button()

    def _show_no_models(self):
        """Empty the model list, keeping only a model the user really chose.

        Podbye used to fill this with a placeholder catalogue — "llama3.2:3b",
        "qwen2.5:7b", "mistral", "gemma2:2b" — whenever the server was offline.
        They looked exactly like real entries, so picking one was the obvious
        move, and every explanation then failed because that model had never
        been pulled. A list is now either the models you actually have, or
        empty with the reason spelled out beside it.
        """
        saved_model = self._store.get("ai_model", "") if self._store else ""
        # Block signals: repopulating must not fire _save_model and overwrite
        # the stored model.
        self._model_combo.blockSignals(True)
        try:
            self._model_combo.clear()
            if saved_model:
                # Keep it visible so the setting is not silently lost while the
                # server is down; it is a real past choice, not a suggestion.
                # None: unreachable server means unknown size, not "no size".
                self._model_combo.addItem(saved_model, None)
                self._model_combo.setCurrentIndex(0)
        finally:
            self._model_combo.blockSignals(False)
        self._model_combo.setEnabled(self._model_combo.count() > 0)
        self._update_library_summary()
        self._update_model_meta()
