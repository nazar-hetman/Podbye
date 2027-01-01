"""Podbye — Main application entry point."""

import sys
import os
import threading
import time
import logging

# Ensure the project root is on sys.path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# ─── Logging ───
# Quiet by default; set the PODBYE_DEBUG environment variable to 1 to surface
# internal lifecycle/thread breadcrumbs on the console.
logging.basicConfig(
    level=logging.DEBUG if os.environ.get("PODBYE_DEBUG") else logging.WARNING,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)

# ─── High-DPI scaling (must be set before QApplication) ───
os.environ["QT_ENABLE_HIGHDPI_SCALING"]   = "1"
os.environ["QT_SCALE_FACTOR_ROUNDING_POLICY"] = "PassThrough"

from PySide6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QHBoxLayout, QVBoxLayout,
    QStackedWidget,
)
from PySide6.QtCore import QCoreApplication, QEvent, Qt, QTimer
from PySide6.QtGui import QFont

from app.fonts import load_fonts, FONT_UI
from app.widgets.sidebar import Sidebar
from app.widgets.topbar import Topbar
from app.widgets.logo import logo_icon
from app.widgets.tray import PodbyeTray
from app.widgets.close_dialog import (
    CloseRunningDialog, OUTCOME_QUIT, OUTCOME_BACKGROUND,
)
from app.themes.theme_manager import build_qss

from app.screens.home import HomeScreen
from app.screens.quick_cleanup import QuickCleanupScreen
from app.screens.analyze import AnalyzeScreen
from app.screens.findings_dashboard import (
    FindingsDashboard, begin_contents_shutdown, drain_contents_walks,
)
from app.screens.startups import StartupsScreen
from app.screens.history import HistoryScreen
from app.screens.settings import SettingsScreen
from app.state.scan_state import ScanState
from app.config.settings_store import SettingsStore
from app.services import keep_list
from app.services.ai_explainer import AIExplainer
from app.services.model_download import ModelDownload
from app.i18n import init_language, tr


def _screen_subtitles() -> dict:
    return {
        "Home":          tr("Session overview"),
        "Quick Cleanup": tr("Fast confidence-based safe cleanup"),
        "Analyze":       tr("Folder / drive / custom path analysis"),
        "Findings":      tr("Review findings and decide actions"),
        "Startups":      tr("Review and control user startup entries"),
        "History":       tr("Analysis session history"),
        "Settings":      tr("Configuration"),
    }


def _duplicate_activity_of(analyze) -> str:
    """The Analyze screen's duplicate-comparison status, or ""."""
    if analyze is None:
        return ""
    activity = getattr(analyze, "duplicate_activity", None)
    if callable(activity):
        return activity()
    busy = getattr(analyze, "busy_reason", None)
    if callable(busy) and busy() == tr("duplicates are being compared"):
        return tr("Duplicate comparison")
    return ""


def _save_failure_text(kind: str) -> str:
    if kind == "progress":
        return tr("Podbye could not save the progress of this scan. If Podbye "
                  "closes before a save succeeds, the scan cannot be resumed. "
                  "The disk may be full, or Podbye's data folder may be blocked.")
    return tr("Podbye could not save this scan completely. It may be missing from "
              "History, or may not open again after a restart. The disk may be "
              "full, or Podbye's data folder may be blocked.")


class PodbyeWindow(QMainWindow):

    def __init__(self):
        super().__init__()
        self.setWindowTitle("PODBYE")
        self.setMinimumSize(1100, 700)
        self.resize(1440, 900)
        self._current_theme = "forest"
        self._current_screen_name = "Home"
        # Background / tray state.
        self._tray: PodbyeTray | None = None
        self._force_quit = False        # set by the tray "Quit" action
        self._shutting_down = False
        self._in_background = False     # window hidden, work continuing in tray
        self.instance_guard = None      # set by main(): app/single_instance.py
        self._tray_intro_shown = False  # one-time "still running" balloon
        self._bg_done_notified = False  # completion notice fired for this stint
        self._pending_lang = None       # deferred UI language (set mid-analysis)
        self._settings_store = SettingsStore()
        init_language(self._settings_store)
        # Every layer reads the user's Keep list through this one store, so a
        # mark made on Findings is in force for a cleanup started anywhere.
        keep_list.set_store(self._settings_store)
        self._sweep_session_leftovers()
        self._scan_state = ScanState(self)
        self._scan_state.set_settings_store(self._settings_store)
        self._ai_explainer = AIExplainer(self._settings_store, parent=self)
        self._model_download = ModelDownload(self)
        self._model_download.changed.connect(self._refresh_shell_chrome)
        self._model_download.changed.connect(self._maybe_apply_pending_language)
        self._scan_state.set_ai_explainer(self._ai_explainer)
        self._connect_shell_status_signals()
        self._build_ui()
        self._navigate("Home")
        saved_theme = self._settings_store.get("theme", "forest")
        self._apply_theme(saved_theme)

    def _sweep_session_leftovers(self):
        """Reclaim crash leftovers in the sessions folder, once per launch.

        Podbye protects its own data folder from cleanup, so nothing else will
        ever reclaim these. Unlinking is O(1) whatever the file size, and only
        files older than an hour are touched, so this is safe on the UI thread.
        """
        try:
            from app.state.session_store import sweep_orphaned_files
            removed, reclaimed = sweep_orphaned_files()
            if removed:
                logging.info("[session] swept %d leftover file(s), %.1f MB reclaimed",
                             removed, reclaimed / (1024 * 1024))
        except Exception:
            logging.exception("[session] leftover sweep failed")
        self._compact_oversized_sessions()

    def _compact_oversized_sessions(self):
        """Shrink retained sessions whose findings the loader already discards.

        Off the UI thread, unlike the sweep above: compaction byte-scans each
        oversized file end to end, and the profile that prompted this held
        3.42 GB across three of them — seconds of scanning before the window
        would have appeared. A daemon thread killed mid-write only orphans a
        temp file, which the next launch's sweep reclaims.
        """
        def _run():
            try:
                from app.state.session_store import compact_oversized_sessions
                count, reclaimed = compact_oversized_sessions()
                if count:
                    logging.info("[session] compacted %d oversized session(s), "
                                 "%.1f MB reclaimed", count, reclaimed / (1024 * 1024))
            except Exception:
                logging.exception("[session] compaction failed")

        threading.Thread(target=_run, name="session-compact", daemon=True).start()

    def _carried_state(self) -> dict:
        """What a rebuilt shell should be handed back.

        A language change reconstructs every screen, and the screens are where
        results that were expensive to produce happen to live. The shared
        ScanState survives because the window owns it, but these did not:

        * **What the duplicate comparison read.** Hours, on a USB drive.
        * **Startup entries.** The new screen came up empty, so its showEvent
          re-read the registry and the Startup folders — 285ms of synchronous
          filesystem work inside the switch — and every AI explanation was
          gone with the old entries. Those cost a local model minutes each,
          and the UI language has nothing to do with them: they are written in
          ai_explanation_language, which did not change.
        Findings' place in the category list is *not* carried, though it is
        also lost. Rebuilding those rows measured ~1.5s on top of the switch —
        paid on the very stall this audit started from — to save a click that
        reopens the category. The trade is only worth making for state that is
        expensive to recreate, and a category view is not.

        Only plain data crosses. StartupEntry is not a QObject, and the view
        names are strings; nothing here can keep a widget from the outgoing
        tree alive.
        """
        carried: dict = {}
        screens = getattr(self, "_screens", None) or {}

        startups = screens.get("Startups")
        entries = list(getattr(startups, "_entries", None) or [])
        if entries:
            carried["startups"] = (entries, getattr(startups, "_selected_key", None))

        analyze = screens.get("Analyze")
        if getattr(analyze, "_dup_memory", None):
            carried["duplicates"] = analyze._dup_memory

        return carried

    def _restore_carried_state(self, carried: dict) -> None:
        """Hand *carried* to the freshly built screens.

        Guarded: this is a convenience, and a language switch that fails
        half-way through leaves the user with no usable window. Better to
        arrive on the default view than not to arrive.
        """
        if not carried:
            return
        try:
            self._screens["Analyze"]._dup_memory = carried.get("duplicates")
            entries, selected = carried.get("startups", (None, None))
            startups = self._screens.get("Startups")
            if entries and startups is not None:
                startups.adopt_entries(
                    entries, selected,
                    render_now=getattr(self, "_current_screen_name", "") == "Startups")

        except Exception as exc:      # noqa: BLE001 - see docstring
            logging.getLogger("podbye.shell").debug(
                "could not carry screen state across rebuild: %s", exc)

    def _build_ui(self):
        """Build (or rebuild) the entire UI. Safe to call again for language changes."""
        if getattr(self, "_shutting_down", False):
            return
        old_central = self.centralWidget()
        old_screens = list(getattr(self, "_screens", {}).values())
        carried = self._carried_state()
        if old_central:
            from app.services.workers import _ORPHANED, _is_running
            from PySide6.QtCore import QThread
            if (self._scan_state.is_analysis_active or self._ai_explainer.is_running
                    or any(_is_running(t) for t in self.findChildren(QThread) + list(_ORPHANED))):
                return
            # Stop old screen-owned readers before replacing their tree. The
            # download is window-owned and is adopted by the new Settings.
            for screen in self._screens.values():
                if isinstance(screen, SettingsScreen):
                    screen._flush_pending_sliders()
                else:
                    stop = getattr(screen, "stop_background_work", None)
                    if callable(stop) and not stop(3000):
                        return

        central = QWidget()
        root = QHBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # Sidebar — rebuilt each time so section/nav labels pick up new language
        self._sidebar = Sidebar()
        self._sidebar.screen_changed.connect(self._navigate)
        root.addWidget(self._sidebar)

        right = QVBoxLayout()
        right.setContentsMargins(0, 0, 0, 0)
        right.setSpacing(0)

        self._topbar = Topbar()
        right.addWidget(self._topbar)

        self._stack = QStackedWidget()
        self._screens = {}

        home = HomeScreen()
        home.set_scan_state(self._scan_state)
        self._add_screen("Home", home)

        quick_cleanup = QuickCleanupScreen()
        quick_cleanup.set_settings_store(self._settings_store)
        quick_cleanup.set_scan_state(self._scan_state)
        self._add_screen("Quick Cleanup", quick_cleanup)

        analyze = AnalyzeScreen()
        analyze.set_scan_state(self._scan_state)
        self._add_screen("Analyze", analyze)

        findings = FindingsDashboard()
        findings.set_scan_state(self._scan_state)
        self._add_screen("Findings", findings)

        startups = StartupsScreen()
        startups.set_settings_store(self._settings_store)
        startups.background_work_changed.connect(self._refresh_shell_chrome)
        startups.background_work_changed.connect(self._maybe_apply_pending_language)
        self._add_screen("Startups", startups)

        history = HistoryScreen()
        history.set_scan_state(self._scan_state)
        self._add_screen("History", history)

        settings = SettingsScreen(
            theme_callback=self._apply_theme,
            settings_store=self._settings_store,
            # A reset changes model, endpoint and language preferences.  It
            # must wait for every screen-owned worker too, including a Startup
            # AI explanation or cleanup dialog, not only the shared pipeline.
            is_busy_callback=lambda: bool(self._busy_reason()),
            download=self._model_download,
        )
        self._add_screen("Settings", settings)

        right.addWidget(self._stack, stretch=1)
        root.addLayout(right)

        # Wire inter-screen signals
        home.navigate_to.connect(self._navigate)
        home.resume_requested.connect(self._on_resume_requested)
        home.start_new_requested.connect(self._on_start_new_requested)
        home.stop_requested.connect(self._on_stop_from_home)
        home.open_findings_requested.connect(self._on_open_findings_requested)

        quick_cleanup.navigate_to.connect(self._navigate)
        findings.navigate_to_analyze.connect(lambda: self._navigate("Analyze"))
        # Same handler as the Home screen's Resume Scan: one resume flow,
        # reached from wherever a stopped run is visible.
        findings.resume_requested.connect(self._on_resume_requested)
        findings.ai_settings_requested.connect(self._navigate_to_ai_settings)

        analyze_screen = self._screens["Analyze"]
        findings.set_comparison(analyze_screen)
        analyze_screen.duplicate_activity_changed.connect(self._refresh_shell_chrome)
        analyze_screen.duplicate_activity_changed.connect(self._maybe_apply_pending_language)
        analyze_screen.category_clicked.connect(
            lambda cat: self._navigate_to_findings_category(cat)
        )

        history_screen = self._screens["History"]
        history_screen.open_session_requested.connect(self._on_open_findings_requested)
        history_screen.open_folder_requested.connect(self._on_open_folder_requested)
        history_screen.rerun_requested.connect(self._on_rerun_from_history)

        settings.settings_saved.connect(self._on_settings_saved)

        # Replace central widget; hide the old one before scheduling its
        # deletion. setCentralWidget only drops it from the layout — left
        # visible, the previous language's entire UI paints over the new one
        # until the deferred delete runs. Hide rather than setParent(None):
        # unparenting would make the whole outgoing UI a top-level window.
        self.setCentralWidget(central)
        if old_central:
            for screen in old_screens:
                if isinstance(screen, SettingsScreen):
                    screen.detach_download_view()
            # Safety net, not the primary guard. Deleting this tree destroys
            # every QThread parented to a screen inside it, and destroying a
            # RUNNING QThread aborts the process (0xC0000409) with no
            # traceback. Callers are expected to have stopped work first; this
            # makes it impossible to crash even when one forgets.
            old_central.hide()
            old_central.deleteLater()
            # Deferred on purpose, and it must stay that way. _build_ui() is
            # reached from the Settings screen's own settings_saved signal, so
            # the outgoing tree contains the widget whose handler is still on
            # the stack. Flushing the delete here — tried, to spare the next
            # step from re-polishing a tree on its way out — kills the process
            # outright.

        self._restore_carried_state(carried)
        self._refresh_shell_chrome()

    def _add_screen(self, name: str, widget: QWidget):
        self._screens[name] = widget
        self._stack.addWidget(widget)

    # ── Background work across screens ────────────────────────────

    def _busy_reason(self) -> str:
        """What is running that a shell rebuild would destroy, or "".

        Screens own their own threads, so each one answers for itself. The
        Recycle Bin emptier is asked first and separately: it is owned by the
        service rather than by a screen, precisely so that closing the screen
        that started it does not end it.
        """
        from app.services import bin_emptier
        reason = bin_emptier.busy_reason()
        if reason:
            return reason
        ai = getattr(self, "_ai_explainer", None)
        if ai and ai.is_running:
            return tr("AI analysis")
        download = getattr(self, "_model_download", None)
        if download and download.is_running:
            return tr("Downloading model…")
        state = getattr(self, "_scan_state", None)
        if state and state.is_analysis_active:
            return tr("an analysis is running")
        for screen in self._screens.values():
            reason = getattr(screen, "busy_reason", None)
            if callable(reason):
                try:
                    text = reason()
                except RuntimeError:
                    continue
                if text:
                    return text
        from app.services.workers import _ORPHANED, _is_running
        if any(_is_running(t) for t in _ORPHANED):
            return tr("A task is still running.")
        return ""

    def _stop_all_background_work(self, timeout_ms: int = 3000) -> bool:
        # Waited for first, and without a deadline. Every other worker here is
        # cancellable, so timeout_ms is a "stop, or be orphaned" budget; the
        # bin emptier can be neither cancelled nor safely abandoned, so the
        # only correct move is to let the shell call finish.
        from app.services import bin_emptier
        bin_emptier.wait()

        stopped = True
        ai = getattr(self, "_ai_explainer", None)
        if ai:
            ai.stop()
            stopped = ai.wait(timeout_ms)
        for screen in list(self._screens.values()):
            stop = getattr(screen, "stop_background_work", None)
            if callable(stop):
                try:
                    stopped = bool(stop(timeout_ms)) and stopped
                except RuntimeError:
                    pass
        return stopped

    def _navigate(self, name: str):
        if name in self._screens:
            self._current_screen_name = name
            self._stack.setCurrentWidget(self._screens[name])
            self._sidebar.set_screen(name)
            subtitle = _screen_subtitles().get(name, "")
            self._topbar.set_screen(name, subtitle)
            if name == "Home":
                self._screens["Home"].refresh()
            elif name == "History":
                self._screens["History"].refresh()
            elif name == "Settings":
                self._screens["Settings"].reload_close_behavior()

    def _apply_theme(self, theme_key: str):
        self._current_theme = theme_key
        # setStyleSheet re-polishes every live widget and blocks the UI thread.
        # A wait cursor was tried here to show it was working; it did the
        # opposite, reading as a freeze about to crash. The honest fix is to
        # make it fast (build screens lazily), not to decorate the stall.
        #
        # Measured 2026-08-20 against a restored 1,258-entity session, so the
        # "~1s" this used to claim is optimistic: it is 1.3 s on a freshly
        # built Findings screen and 3.2-3.6 s once every category has been
        # opened. The cost tracks the widget count (325 at startup, 3,535 after
        # browsing all 17 categories — the entity row pool keeps its
        # high-water mark), and it is almost entirely Qt's own re-polish:
        # profiling puts our Python at a few tens of milliseconds of it, so
        # there is nothing to shave in changeEvent handlers. Fewer live widgets
        # is the only lever.
        app = QApplication.instance()
        qss = build_qss(theme_key)
        # Only when it actually differs. A language change rebuilds the shell
        # and then calls this with the *same* theme, so the string handed to
        # Qt was identical to the one already set — and Qt re-polishes every
        # live widget regardless, for no visual change. Widgets built after an
        # application stylesheet is set inherit it when they are polished, so
        # the new shell is already wearing it.
        if app.styleSheet() != qss:
            app.setStyleSheet(qss)
        icon = logo_icon()
        self.setWindowIcon(icon)
        QApplication.instance().setWindowIcon(icon)
        if self._tray is not None:
            self._tray.update_icon(icon)
        self._refresh_shell_chrome()

    def _on_settings_saved(self):
        """Handle settings save: refresh sidebar and apply language change live."""
        if getattr(self, "_shutting_down", False):
            return
        self._refresh_shell_chrome()
        from app.i18n import get_language
        stored_lang = self._settings_store.get("ui_language", "English")
        if stored_lang != get_language():
            # Rebuilding the whole UI tears down every screen and the threads
            # they own. Deferring covers the live scan/findings view, and —
            # the case that used to kill the process outright — a Quick
            # Cleanup deletion in flight.
            busy = (tr("an analysis is running")
                    if self._scan_state.is_analysis_active else self._busy_reason())
            if busy:
                # _maybe_apply_pending_language() picks it up on completion/stop.
                self._pending_lang = stored_lang
                self._start_pending_language_poll()
                self._warn_language_deferred(busy)
                return
            self._apply_language_change(stored_lang)

    def _apply_language_change(self, lang: str):
        """Activate *lang* and rebuild the shell so every screen re-translates."""
        if getattr(self, "_shutting_down", False):
            return
        # A queued idle callback can run after another operation has started.
        if self._scan_state.is_analysis_active or self._busy_reason():
            self._pending_lang = lang
            self._start_pending_language_poll()
            return
        from app.i18n import set_language
        self._pending_lang = None
        set_language(lang)
        self._build_ui()
        self._navigate(self._current_screen_name)
        self._apply_theme(self._current_theme)

    def _save_failed_box(self, kind: str, detail: str):
        from PySide6.QtWidgets import QMessageBox
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle(tr("Scan not saved"))
        box.setText(_save_failure_text(kind))
        if detail:
            box.setInformativeText(tr("Details: {detail}", detail=detail))
        box.setStandardButtons(QMessageBox.StandardButton.Ok)
        box.setAttribute(Qt.WA_DeleteOnClose)
        return box

    def _on_save_failed(self, kind: str, detail: str):
        """A scan could not be written to disk: say so, without blocking it."""
        if not getattr(self, "_shutting_down", False):      # _shutdown says it itself
            self._save_failed_box(kind, detail).open()

    def _warn_language_deferred(self, reason: str = ""):
        """Tell the user the language switch waits for the work in progress."""
        from PySide6.QtWidgets import QMessageBox
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Information)
        box.setWindowTitle(tr("Language change pending"))
        box.setText(
            tr("Podbye is busy: {reason}. The language will change "
               "automatically once that finishes or you stop it.",
               reason=reason or tr("an analysis is running"))
        )
        box.setStandardButtons(QMessageBox.StandardButton.Ok)
        box.exec()

    def _maybe_apply_pending_language(self, *args):
        """Apply a deferred language switch once the pipeline is fully idle.

        Connected to phase/AI completion signals. Guards on is_analysis_active
        and AI-running so the UI is never rebuilt mid-scan/entity/AI work, and
        defers the rebuild to the next event-loop tick to avoid tearing down
        screens from inside the signal that is still being dispatched.
        """
        if getattr(self, "_shutting_down", False):
            return
        from app.i18n import get_language
        if not self._pending_lang or self._pending_lang == get_language():
            self._pending_lang = None
            return
        if self._scan_state.is_analysis_active:
            return
        if self._ai_explainer and self._ai_explainer.is_running:
            return
        # A screen's own thread — a Quick Cleanup deletion, say — is not
        # visible in scan state, and rebuilding while one runs is fatal.
        # Nothing signals us when those finish, so poll until they do.
        if self._busy_reason():
            self._start_pending_language_poll()
            return
        self._stop_pending_language_poll()
        lang = self._pending_lang
        self._pending_lang = None
        QTimer.singleShot(0, self, lambda: self._apply_language_change(lang))

    def _start_pending_language_poll(self):
        timer = getattr(self, "_lang_poll_timer", None)
        if timer is None:
            timer = QTimer(self)
            timer.setInterval(1000)
            timer.timeout.connect(self._maybe_apply_pending_language)
            self._lang_poll_timer = timer
        if not timer.isActive():
            timer.start()

    def _stop_pending_language_poll(self):
        timer = getattr(self, "_lang_poll_timer", None)
        if timer is not None and timer.isActive():
            timer.stop()

    def _connect_shell_status_signals(self):
        """Keep the shared shell chrome in sync with scan and AI activity."""
        self._scan_state.scan_started.connect(lambda *_: self._refresh_shell_chrome())
        self._scan_state.scan_finished.connect(self._refresh_shell_chrome)
        self._scan_state.scan_halted.connect(self._refresh_shell_chrome)
        self._scan_state.scan_phase_changed.connect(lambda *_: self._refresh_shell_chrome())
        self._scan_state.ui_refresh.connect(self._refresh_shell_chrome)
        self._ai_explainer.queue_started.connect(self._refresh_shell_chrome)
        self._ai_explainer.queue_finished.connect(self._refresh_shell_chrome)
        # Apply a deferred UI-language switch once analysis fully settles.
        self._scan_state.scan_phase_changed.connect(self._maybe_apply_pending_language)
        self._scan_state.scan_halted.connect(self._maybe_apply_pending_language)
        self._ai_explainer.queue_finished.connect(self._maybe_apply_pending_language)
        self._ai_explainer.queue_progress.connect(lambda *_: self._refresh_shell_chrome())
        self._ai_explainer.activity_changed.connect(self._refresh_shell_chrome)
        self._ai_explainer.activity_changed.connect(self._maybe_apply_pending_language)
        self._scan_state.save_failed.connect(self._on_save_failed)

    def _shell_status_text(self) -> str:
        """Return the calm, user-facing footer status."""
        analyze = getattr(self, "_screens", {}).get("Analyze")
        duplicate_status = _duplicate_activity_of(analyze)
        if duplicate_status:
            return duplicate_status
        if self._ai_explainer and self._ai_explainer.is_running:
            return tr("AI active")
        startups = getattr(self, "_screens", {}).get("Startups")
        if startups and startups.busy_reason():
            return tr("AI active")
        download = getattr(self, "_model_download", None)
        if download and download.is_running:
            return tr("Downloading model…")
        if (self._scan_state.is_analysis_active or (analyze and analyze.busy_reason())
                or self._scan_state.current_phase in ("filesystem", "entity_detection")):
            return tr("Scanning")
        # This footer reports what the app is doing, and "Complete" is its
        # idle-with-data label — but idle and complete are not the same claim.
        # A run the user stopped left data behind and nothing running, so it
        # fell through to "Complete" while Home said Paused two lines above,
        # and the word that describes the app was read as a verdict on the
        # analysis. Same word Home's badge uses, so the screen agrees with
        # itself.
        if self._scan_state.current_phase == "stopped":
            return tr("Paused")
        if self._scan_state.total_count > 0 or self._scan_state.entity_count > 0:
            return tr("Complete")
        return tr("Ready")

    def _refresh_shell_chrome(self):
        """Push current model and app state into the shared shell chrome."""
        model = self._settings_store.get("ai_model", "")
        model_short = model.split(":")[0] if model else "—"
        right = f"MODEL · {model_short or '—'}"
        self._sidebar.update_status(status=self._shell_status_text())
        self._topbar.set_right_text(right)
        self._screens["Findings"].refresh_comparison()
        analyze = self._screens.get("Analyze")
        if analyze is not None:
            analyze._duplicate_stage.refresh()
        self._sync_tray()

    def _sync_tray(self):
        """Keep the tray tooltip current and announce completion once, quietly."""
        if not self._in_background or self._tray is None:
            return
        self._tray.set_status(self._shell_status_text())
        # Background work just wound down — give one calm heads-up.
        if not self._is_busy() and not self._bg_done_notified:
            self._bg_done_notified = True
            self._tray.notify(
                tr("Podbye finished"),
                tr("The task is done. Open Podbye to review, or quit from here."),
            )

    def _on_resume_requested(self, session_data: dict):
        """Resume an unfinished scan from the Home screen."""
        analyze = self._screens.get("Analyze")
        if analyze:
            self._navigate("Analyze")
            analyze.resume_scan(session_data)

    def _on_start_new_requested(self):
        """Navigate to Analyze for a fresh scan."""
        self._navigate("Analyze")
        analyze = self._screens.get("Analyze")
        if analyze and hasattr(analyze, "prepare_new_scan"):
            context = self._scan_state.session_context

            def prepare():
                if self._scan_state.session_context == context:
                    analyze.prepare_new_scan()

            QTimer.singleShot(0, analyze, prepare)

    def _on_stop_from_home(self):
        """Stop active scan from the Home screen."""
        analyze = self._screens.get("Analyze")
        if analyze and self._scan_state.is_running:
            analyze._stop_scan()

    def _confirm_interrupting_running_work(self) -> bool:
        """Ask before an action that would displace work already in progress.

        Both History actions reach past the running scan and take its state
        away from it. Opening a session calls restore_from_session() on the very
        ScanState the scan is writing into — the running results are gone, and
        the restored ones are then overwritten by whatever the worker emits
        next. Neither outcome is one the user asked for, and nothing said a word
        about it.

        Returns True when the caller may proceed; the running work has been
        stopped by then, so it is not still writing underneath.
        """
        from app.services.cleanup_engine import CleanupWorker
        from app.services.scanner import ScanWorker
        from app.services.workers import _ORPHANED, _is_running
        from PySide6.QtCore import QThread
        if any(isinstance(t, CleanupWorker) and t.isRunning() for t in self.findChildren(QThread)):
            from PySide6.QtWidgets import QMessageBox
            QMessageBox.information(self, tr("Cleanup is still running"), tr("Wait for cleanup to finish before opening another scan."))
            return False
        def scanner_running():
            return any(isinstance(t, ScanWorker) and _is_running(t)
                       for t in self.findChildren(QThread) + list(_ORPHANED))

        if not self._is_busy() and not scanner_running():
            return True
        from PySide6.QtWidgets import QMessageBox
        answer = QMessageBox.question(
            self,
            tr("Something is still running"),
            tr("{activity} is still running. Continuing will stop it and "
               "discard the results it has collected so far.\n\n"
               "Continue?", activity=self._activity_label()),
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if answer != QMessageBox.Yes:
            return False
        # Stop before displacing anything, so no worker is still writing into
        # the state that is about to be replaced.
        stopped = True
        try:
            self._scan_state.stop_all()
        except Exception:
            logging.exception("Could not cancel the active scan before opening History")
            stopped = False
        for screen in self._screens.values():
            stop = getattr(screen, "stop_background_work", None)
            if callable(stop):
                try:
                    stopped = bool(stop(3000)) and stopped
                except Exception:
                    logging.exception("Could not stop background work before opening History")
                    stopped = False
        ai = getattr(self, "_ai_explainer", None)
        if ai:
            stopped = ai.wait(3000) and stopped
        if not stopped or scanner_running():
            QMessageBox.information(
                self, tr("Something is still running"),
                tr("{activity} is still running.", activity=self._activity_label()))
            return False
        # QThread.wait() joins the producer, but its batches, frontier and
        # finished signal can still be queued on the UI thread. Deliver those
        # against the stopped session before clear()/restore replaces it.
        # MetaCall-only delivery avoids processing another user action here.
        QCoreApplication.sendPostedEvents(None, QEvent.MetaCall)
        return True

    def _on_rerun_from_history(self, target: str):
        """Navigate to Analyze and prefill the target from a history entry."""
        if not self._confirm_interrupting_running_work():
            return
        self._navigate("Analyze")
        analyze = self._screens.get("Analyze")
        if analyze and target and hasattr(analyze, "set_target"):
            analyze.set_target(target)

    def _on_open_folder_requested(self, session_data: dict, path: str):
        """The same, with the folder at *path* opened."""
        if self._on_open_findings_requested(session_data):
            self._screens["Findings"].open_path(path)

    def _on_open_findings_requested(self, session_data: dict) -> bool:
        """Open Findings with restored session data — no re-analysis."""
        if not self._confirm_interrupting_running_work():
            return False
        if session_data.get("findings_omitted") and not session_data.get("entities"):
            from PySide6.QtWidgets import QMessageBox
            QMessageBox.information(self, tr("Rescan required"), tr(
                "This large scan saved totals only. Individual files cannot be reviewed or cleaned from this snapshot. Start a new scan in Analyze."))
            self._navigate("Analyze")
            analyze = self._screens.get("Analyze")
            if analyze:
                analyze.set_target(session_data.get("target", ""),
                                   roots=session_data.get("scan_roots", []), start=False)
            return False
        if self._scan_state:
            self._scan_state.restore_saved_results(session_data)

        # Navigate to Findings
        self._navigate("Findings")
        return True

    def _navigate_to_findings_category(self, category: str):
        """Navigate to Findings screen with category filter (if available)."""
        self._navigate("Findings")
        # Call open_category on FindingsDashboard to directly show the category
        findings = self._screens.get("Findings")
        if findings and hasattr(findings, 'open_category'):
            findings.open_category(category)

    def _navigate_to_ai_settings(self):
        """Open Settings on the AI section.

        Ask AI's no-model state offers this. Settings has six sections, so
        landing on General would leave the user hunting for the one setting
        they were just told to change.
        """
        self._navigate("Settings")
        settings = self._screens.get("Settings")
        if settings and hasattr(settings, "open_section"):
            settings.open_section("ai")

    # ── Background / tray ─────────────────────────────────────────

    def _is_busy(self) -> bool:
        """True while a scan, entity detection or AI job is still running.

        Deliberately excludes the Recycle Bin emptier, even though that is
        certainly work in flight. This flag drives prompts that offer to
        *stop* what is running - "Continuing will stop it and discard the
        results it has collected so far" - and there is no honest way to say
        that about a shell call with no cancel handle. It is also unrelated to
        what those prompts guard: opening a History session does not touch the
        bin. Closing still waits for it, in _stop_all_background_work, and a
        shell rebuild is still blocked by _busy_reason.
        """
        from app.services.cleanup_engine import CleanupWorker
        from PySide6.QtCore import QThread
        if any(isinstance(t, CleanupWorker) and t.isRunning()
                                           for t in self.findChildren(QThread)):
            return True
        if self._scan_state.is_analysis_active:
            return True
        if self._ai_explainer and self._ai_explainer.is_running:
            return True
        download = getattr(self, "_model_download", None)
        if download and download.is_running:
            return True
        from app.services.workers import _ORPHANED, _is_running
        return any(_is_running(t) for t in self.findChildren(QThread) + list(_ORPHANED))

    def _activity_label(self) -> str:
        """Noun phrase describing the running work, for the close dialog."""
        from app.services.cleanup_engine import CleanupWorker
        from app.services.duplicate_detector import DuplicateDetector
        from app.services.scanner import ScanWorker
        from app.services.workers import _ORPHANED, _is_running
        from PySide6.QtCore import QThread
        active = [t for t in self.findChildren(QThread) + list(_ORPHANED) if _is_running(t)]
        if any(isinstance(t, CleanupWorker) for t in active):
            return tr("A cleanup (the current file operation must finish before quitting)")
        if self._ai_explainer and self._ai_explainer.is_running:
            return tr("AI analysis")
        if self._scan_state.is_analysis_active or any(isinstance(t, ScanWorker) for t in active):
            return tr("A scan")
        if (any(isinstance(t, DuplicateDetector) for t in active)
                or _duplicate_activity_of(getattr(self, "_screens", {}).get("Analyze"))):
            return tr("Duplicate comparison")
        return tr("A task")

    def _ensure_tray(self) -> "PodbyeTray | None":
        """Create the tray icon on first use; return None if unavailable."""
        if self._tray is not None:
            return self._tray
        if not PodbyeTray.is_available():
            return None
        icon = logo_icon()
        self._tray = PodbyeTray(icon, parent=self)
        self._tray.show_requested.connect(self._restore_from_tray)
        self._tray.quit_requested.connect(self._quit_from_tray)
        return self._tray

    def _enter_background(self):
        """Hide the window to the tray, leaving background work running."""
        tray = self._ensure_tray()
        if tray is None:
            # No system tray available — keep work alive but stay minimized
            # rather than vanishing with no way back.
            self.showMinimized()
            return
        tray.set_status(self._shell_status_text())
        tray.show()
        self._in_background = True
        self._bg_done_notified = False
        self.hide()
        if not self._tray_intro_shown:
            self._tray_intro_shown = True
            tray.notify(
                tr("Podbye is still running"),
                tr("Your task continues in the background. "
                   "Right-click the tray icon to quit."),
            )

    def _restore_from_tray(self):
        """Bring the window back from the tray."""
        self._in_background = False
        if self._tray is not None:
            self._tray.hide()
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def bring_to_front(self):
        """Another copy of Podbye was started: show this one instead."""
        if getattr(self, "_shutting_down", False):
            return
        if self._in_background or not self.isVisible():
            self._restore_from_tray()
            return
        if self.isMinimized():
            self.setWindowState(self.windowState() & ~Qt.WindowMinimized)
        self.raise_()
        self.activateWindow()

    def _quit_from_tray(self):
        """Tray 'Quit' — force a real shutdown via closeEvent."""
        self._force_quit = True
        self.close()

    def _shutdown(self):
        """Save session state and halt background work before the app exits.

        Qt will warn ("QThread: Destroyed while thread is still running") and
        can crash on Windows if a parented QThread is alive when its parent
        widget is destroyed. Cancel cooperatively and retain every worker
        until its in-flight operation exits.
        """
        if getattr(self, "_shutting_down", False):
            return
        self._shutting_down = True
        if self.instance_guard is not None:
            self.instance_guard.stop_listening()
        self._stop_pending_language_poll()
        begin_contents_shutdown(self)
        unsaved = None
        if self._scan_state.is_running:
            if self._scan_state.save_session_final("running") is False:
                unsaved = self._scan_state.last_save_failure

        # Cancel scan, entity detection and AI queue managed by ScanState.
        try:
            self._scan_state.stop_all()
        except Exception:
            pass
        self._model_download.cancel()

        # Afterwards there is no window left to say it. While Windows signs out
        # nothing may wait for an answer; the diagnostics log has it.
        if (unsaved is not None and (self.isVisible() or self._in_background)
                and not QApplication.instance().isSavingSession()):
            self._save_failed_box("progress", unsaved).exec()

        # Hide immediately so the close feels instant while workers wind down
        # in the background, rather than looking frozen.
        if self.isVisible():
            self.hide()
            QApplication.processEvents()
        drain_contents_walks()

        from PySide6.QtCore import QThread
        from app.services import bin_emptier
        from app.services.cleanup_engine import CleanupWorker
        from app.services.duplicate_detector import DuplicateDetector
        from app.services.workers import _ORPHANED, _is_running, _request_stop
        from app.screens.startups import StartupAIWorker

        # Request cancellation together: a slow HTTP return must not leave
        # the scanner, duplicate hasher or cleanup queue doing new work.
        threads = self.findChildren(QThread) + list(_ORPHANED)
        duplicate_threads = [thread for thread in threads if isinstance(thread, DuplicateDetector)]
        for thread in threads:
            if _is_running(thread):
                _request_stop(thread)

        # AI and downloads cannot be force-terminated: cancellation stops new
        # work, but the in-flight HTTP call retains ownership until it returns.
        startup_threads = [t for t in self.findChildren(QThread) + list(_ORPHANED)
                           if isinstance(t, StartupAIWorker) and _is_running(t)]
        for thread in startup_threads:
            thread.cancel()
        while True:
            ai_done = self._ai_explainer.wait(50)
            download_done = self._model_download.wait(50)
            grouping_done = self._scan_state.wait_for_analysis(50)
            QApplication.processEvents()
            if ai_done and download_done and grouping_done:
                break
        for thread in startup_threads:
            while _is_running(thread):
                thread.wait(50)
                QApplication.processEvents()
        QApplication.processEvents()

        # A shell delete cannot be interrupted safely. Wait for an in-flight
        # call, then let cancellation stop the remaining items. Keep completion
        # signals alive so cleanup history records what actually happened.
        cleanup_threads = [t for t in self.findChildren(QThread) + list(_ORPHANED)
                           if isinstance(t, CleanupWorker) and _is_running(t)]
        for thread in cleanup_threads:
            thread.cancel()
        while bin_emptier.is_emptying():
            bin_emptier.wait(50)
            QApplication.processEvents()
        bin_emptier.wait()      # through the thread's exit path, not just run()
        for thread in cleanup_threads:
            while _is_running(thread):
                thread.wait(50)
                QApplication.processEvents()
        QApplication.processEvents()

        # Phase 1 — ask every worker to stop and mute its late signals.
        # Workers (ScanWorker, DuplicateDetector, StartupAIWorker,
        # QuickCleanupDetector, CleanupWorker, ...) only check their cancel
        # flag at loop boundaries, so they may not stop instantly.
        # Search from the window rather than per-screen: that also covers
        # workers owned by dialogs (e.g. CleanupWorker in the cleanup dialog),
        # which are parented to the dialog and so never appeared in a
        # screen-only sweep.
        running = []
        for thread in self.findChildren(QThread) + list(_ORPHANED):
            if thread in running or not _is_running(thread):
                continue
            # Block signals first so no callback fires into a screen that
            # is about to be torn down.
            thread.blockSignals(True)
            _request_stop(thread)
            running.append(thread)

        # Keep ownership until cooperative cancellation finishes. A deadline
        # cannot make a blocked scan/hash/native call safe to destroy.
        for thread in running:
            while _is_running(thread):
                thread.wait(50)
                QApplication.processEvents()
        for thread in duplicate_threads:
            try:
                while not thread.wait(50):
                    QApplication.processEvents()
            except RuntimeError:
                # Analyze may already have joined and deleted this wrapper.
                pass

        # Session saves run on daemon threads, which the interpreter kills at
        # exit — without this join, the session the user just stopped can be
        # dropped on the floor. Bounded so a stuck write can't hang the close.
        try:
            self._scan_state.wait_for_saves()
        except Exception:
            pass

        if self._tray is not None:
            self._tray.hide()

    def closeEvent(self, event):
        """Route a window close through the user's close-behavior preference.

        When nothing is running (or a real quit was requested), shut down and
        exit. Otherwise honour `close_behavior`: prompt, always background, or
        always quit.
        """
        if getattr(self, "_shutting_down", False):
            event.ignore()
            return
        if self._force_quit or not self._is_busy():
            self._shutdown()
            event.accept()
            QApplication.instance().quit()
            return

        behavior = self._settings_store.get("close_behavior", "ask")

        if behavior == "quit":
            self._shutdown()
            event.accept()
            QApplication.instance().quit()
            return

        if behavior == "background":
            self._enter_background()
            event.ignore()
            return

        # "ask" — prompt the user.
        dlg = CloseRunningDialog(activity_label=self._activity_label(), parent=self)
        work_finished = False

        def refresh_prompt():
            nonlocal work_finished
            if self._is_busy():
                dlg.set_activity_label(self._activity_label())
            else:
                work_finished = True
                dlg.accept()

        poll = QTimer(dlg)
        poll.timeout.connect(refresh_prompt)
        poll.start(100)
        dlg.exec()
        poll.stop()
        outcome = dlg.outcome
        remembered = None if work_finished else dlg.persisted_setting()
        dlg.deleteLater()
        if remembered:
            self._settings_store.set_and_save("close_behavior", remembered)

        if work_finished or outcome == OUTCOME_QUIT:
            self._shutdown()
            event.accept()
            QApplication.instance().quit()
        elif outcome == OUTCOME_BACKGROUND:
            self._enter_background()
            event.ignore()
        else:  # OUTCOME_CANCEL — stay open and visible
            event.ignore()


def main():
    # Crashes and unhandled errors go to a local log; the windowed build has
    # no console to show them. Never a reason not to start.
    try:
        from app import diagnostics
        diagnostics.install()
    except Exception:
        pass

    # High-DPI attribute (Qt 5 compat, harmless on Qt 6)
    try:
        QApplication.setHighDpiScaleFactorRoundingPolicy(
            Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
        )
    except AttributeError:
        pass

    # Windows: bind an explicit AppUserModelID so the taskbar shows our window
    # icon instead of the generic Python launcher icon.
    if sys.platform == "win32":
        try:
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
                "Podbye.App"
            )
        except Exception:
            pass

    app = QApplication(sys.argv)
    # The window can hide to the system tray while background work continues,
    # so closing the last window must not auto-quit the app.
    app.setQuitOnLastWindowClosed(False)

    # Only with PODBYE_STALL_LOG set: notes where the window stood still.
    from app.services.stall_log import start_if_asked
    app.stall_log = start_if_asked()

    # Yes/No/Cancel on message boxes follow the chosen language.
    from app.i18n import install_qt_button_translator
    install_qt_button_translator(app)

    # Message boxes wrap long paths and scroll when the screen is too short for
    # them, and long tooltips wrap.
    from app.widgets import text_fit
    text_fit.install(app)

    # Load bundled fonts
    load_fonts()

    # Set Inter as default UI font
    font = QFont(FONT_UI, 10)
    font.setHintingPreference(QFont.PreferFullHinting)
    app.setFont(font)

    # One Podbye per Windows profile: a second copy would write the same
    # History and session files. It brings the first one forward instead.
    from app.single_instance import NO_ANSWER, START, InstanceGuard
    guard = InstanceGuard()
    turn = guard.begin()
    if turn == NO_ANSWER:
        from PySide6.QtWidgets import QMessageBox
        try:
            init_language(SettingsStore())
        except Exception:
            pass
        QMessageBox.information(
            None, tr("Podbye is already running"),
            tr("Podbye is already open for this Windows account. Use that "
               "window, or its icon in the notification area."))
    if turn != START:
        sys.exit(0)

    window = PodbyeWindow()
    window.instance_guard = guard
    try:
        guard.listen(window.bring_to_front)
    except Exception:
        pass        # a later copy then says Podbye is running instead
    window.show()

    code = app.exec()
    guard.release()
    sys.exit(code)


if __name__ == "__main__":
    main()
