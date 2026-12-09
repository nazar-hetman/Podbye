"""Window and Settings lifecycle tests use controlled downloads, never real pulls."""
import threading
import time

import pytest
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import QMessageBox

from app.main import PodbyeWindow
from app.models.startup_entry import StartupEntry
from app.screens.settings import SettingsScreen
from app.services import ollama_client as oc


def settle(qapp, predicate, seconds=4):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        qapp.processEvents()
        if predicate(): return
        time.sleep(.005)
    assert predicate()


@pytest.fixture
def window(monkeypatch, qapp):
    monkeypatch.setattr(SettingsScreen, "_auto_test_connection", lambda self: None)
    monkeypatch.setattr(SettingsScreen, "_refresh_model_facts", lambda self: None)
    monkeypatch.setattr(SettingsScreen, "_test_connection", lambda self: None)
    monkeypatch.setattr(QMessageBox, "exec", lambda self: QMessageBox.Ok)
    w = PodbyeWindow()
    s = w._screens["Settings"]
    s._on_connection_result(oc.STATUS_NO_MODELS, oc.BACKEND_OLLAMA, [], "", s._pull_endpoint())
    yield w
    w._force_quit = True
    w.close()
    qapp.processEvents()
    w.deleteLater()


@pytest.fixture
def pull(monkeypatch):
    entered, release = threading.Event(), threading.Event()
    seen = {}

    def controlled(endpoint, model, on_progress, should_cancel, **kwargs):
        seen["cancel"] = should_cancel
        on_progress("pulling layer", 3 * 1024**3, 6 * 1024**3)
        entered.set()
        # Only a guard against a test that never releases it: every test and
        # this fixture's teardown do. While it holds, a test may rebuild the
        # whole window, and on a loaded machine that alone has taken over 4 s.
        assert release.wait(30)
        return (oc.PULL_CANCELLED, "") if should_cancel() else (oc.PULL_OK, model)

    monkeypatch.setattr(oc, "pull_model", controlled)
    yield entered, release, seen
    release.set()


def start_pull(window, pull):
    screen = window._screens["Settings"]
    screen._pull_input.setText("fixture:1b")
    screen._start_pull()
    assert pull[0].wait(2)
    return screen


def test_startup_ai_is_busy_at_window_level(window, monkeypatch, qapp):
    entered, release = threading.Event(), threading.Event()
    def generate(*args, **kwargs):
        entered.set(); assert release.wait(4); return True, "answer"
    monkeypatch.setattr(oc, "generate", generate)
    # A server is answering: the Startups pre-flight sends nothing when none is.
    monkeypatch.setattr(oc, "detect_backend", lambda *a, **k: oc.BACKEND_OLLAMA)
    window._settings_store.set("ai_model", "fixture")
    entry = StartupEntry("fixture", "fixture.exe", "T:/fixture.exe", "Fixture",
                         "run_hkcu", "Registry (User)", True, "Review", "fixture", "Startup item")
    startups = window._screens["Startups"]
    startups._on_ask_ai_startup(entry)
    try:
        assert entered.wait(2)
        assert window._is_busy()
    finally:
        release.set()
    settle(qapp, lambda: not startups.busy_reason())
    assert not window._is_busy()


def test_download_remains_busy_after_navigation(window, pull, qapp):
    start_pull(window, pull)
    try:
        window._navigate("Home")
        qapp.processEvents()
        assert window._is_busy()
        assert not pull[2]["cancel"]()
    finally:
        pull[1].set()
    settle(qapp, lambda: not window._is_busy())


def test_settings_stop_cancels_but_does_not_claim_a_blocked_pull_finished(window, pull):
    screen = start_pull(window, pull)
    try:
        assert screen.stop_background_work(5) is False
        assert pull[2]["cancel"]()
        assert window._is_busy()
    finally:
        pull[1].set()


def test_rebuilt_settings_adopts_the_active_download(window, pull, qapp):
    original = start_pull(window, pull)
    qapp.processEvents()
    try:
        window._build_ui()
        qapp.processEvents()
        current = window._screens["Settings"]
        assert current is not original
        assert window._is_busy()
        assert current._pull_busy
        assert current._pull_input.text() == "fixture:1b"
        assert current._pull_bar.value() == 50
        assert not current._btn_download.isEnabled()
        current._cancel_pull()
        assert pull[2]["cancel"]()
    finally:
        pull[1].set()
    settle(qapp, lambda: not window._is_busy())


def test_background_preference_preserves_an_active_download(window, pull, monkeypatch):
    start_pull(window, pull)
    window._settings_store.set("close_behavior", "background")
    hidden = []
    monkeypatch.setattr(window, "_enter_background", lambda: hidden.append(True))
    event = QCloseEvent()
    try:
        window.closeEvent(event)
        assert hidden == [True]
        assert not event.isAccepted()
        assert not pull[2]["cancel"]()
    finally:
        pull[1].set()


def test_shutdown_cancels_and_waits_for_the_download(window, pull):
    start_pull(window, pull)
    observed = []
    def release_after_cancel():
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline and not pull[2]["cancel"]():
            time.sleep(.005)
        observed.append(pull[2]["cancel"]())
        pull[1].set()
    helper = threading.Thread(target=release_after_cancel)
    helper.start()
    try:
        window._shutdown()
    finally:
        pull[1].set()
        helper.join(3)
    assert observed == [True]
    assert not window._is_busy()


def test_language_change_waits_for_download_then_applies(window, pull, monkeypatch, qapp):
    from app.i18n import get_language
    start_pull(window, pull)
    original = window._screens["Settings"]
    applied = []
    monkeypatch.setattr(window, "_apply_language_change", applied.append)
    window._pending_lang = "Ukrainian" if get_language() != "Ukrainian" else "English"
    desired = window._pending_lang
    window._maybe_apply_pending_language()
    try:
        qapp.processEvents()
        assert not applied
        assert window._screens["Settings"] is original
    finally:
        pull[1].set()
    settle(qapp, lambda: applied == [desired])


def test_shutdown_drains_overlapping_ai_download_and_waiting_startup(window, pull, monkeypatch):
    from PySide6.QtCore import QThread
    from app.models.finding import Finding
    from app.services import ai_explainer as ax
    entered, release = threading.Event(), threading.Event()
    flags = []
    def generate(**kwargs):
        flags.append(kwargs["cancel_flag"])
        entered.set()
        assert release.wait(4)
        return True, "cancelled answer"
    monkeypatch.setattr(ax, "generate", generate)
    window._settings_store.set("ai_model", "fixture")
    finding = Finding(path="T:/phase2.txt", name="phase2.txt", is_dir=False,
                      size_bytes=1, extension=".txt", modified=0, accessed=0, parent="T:/")
    window._ai_explainer.explain_item(finding)
    assert entered.wait(2)
    start_pull(window, pull)
    entry = StartupEntry("fixture", "fixture.exe", "T:/fixture.exe", "Fixture",
                         "run_hkcu", "Registry (User)", True, "Review", "fixture", "Startup item")
    startup = window._screens["Startups"]
    startup._on_ask_ai_startup(entry)
    worker = startup._ask_workers[-1]
    class OtherWorker(QThread):
        def __init__(self, parent):
            super().__init__(parent)
            self.cancelled = threading.Event()
        def run(self):
            self.cancelled.wait(4)
        def cancel(self):
            self.cancelled.set()
    native = OtherWorker(window)
    native.start()
    observed = []
    def release_after_cancel():
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            if (flags[0].is_set() and pull[2]["cancel"]()
                    and worker._cancel.is_set() and native.cancelled.is_set()):
                observed.append(True)
                break
            time.sleep(.005)
        release.set()
        pull[1].set()
    helper = threading.Thread(target=release_after_cancel)
    helper.start()
    try:
        window._shutdown()
    finally:
        release.set()
        pull[1].set()
        helper.join(4)
    assert observed == [True]
    assert not window._ai_explainer.is_running
    assert window._ai_explainer.wait(100)
    assert not window._model_download.thread.is_alive()
    assert finding.ai_status == entry.ai_status == "cancelled"
    assert not window._is_busy()
    assert not ax._AI_GLOBAL_LOCK.locked()


def test_cancelled_grouping_remains_busy_until_worker_really_exits(window, monkeypatch, qapp):
    entered, release = threading.Event(), threading.Event()
    def grouping(*args):
        entered.set()
        assert release.wait(4)
    state = window._scan_state
    monkeypatch.setattr(state, "_entity_detection_worker", grouping)
    state._run_entity_detection()
    try:
        assert entered.wait(2)
        state.stop_all()
        assert state.is_analysis_active
        assert window._is_busy()
        assert window._busy_reason()
        assert not state.wait_for_analysis(5)
    finally:
        release.set()
    assert state.wait_for_analysis(2000)
    assert not window._is_busy()


def test_duplicate_detection_is_busy_until_cancelled_worker_exits(window, monkeypatch, qapp):
    from app.services.duplicate_detector import DuplicateDetector
    entered, release = threading.Event(), threading.Event()
    def controlled(self):
        entered.set()
        assert release.wait(4)
    monkeypatch.setattr(DuplicateDetector, "run", controlled)
    worker = DuplicateDetector([], parent=window)
    worker.start()
    try:
        assert entered.wait(2)
        assert window._is_busy()
        worker.halt()
        assert window._is_busy()
    finally:
        release.set()
        assert worker.wait(2000)
    qapp.processEvents()
    assert not window._is_busy()


@pytest.mark.parametrize("cancel", [False, True])
def test_startup_failure_or_late_cancelled_answer_releases_resources(window, monkeypatch, qapp, cancel):
    from app.services import ai_explainer as ax
    entered, release = threading.Event(), threading.Event()
    def generate(*args, **kwargs):
        entered.set()
        assert release.wait(4)
        if not cancel:
            raise OSError("fixture startup failure")
        return True, "obsolete answer"
    monkeypatch.setattr(oc, "generate", generate)
    # A server is answering: the Startups pre-flight sends nothing when none is.
    monkeypatch.setattr(oc, "detect_backend", lambda *a, **k: oc.BACKEND_OLLAMA)
    window._settings_store.set("ai_model", "fixture")
    entry = StartupEntry("fixture", "fixture.exe", "T:/fixture.exe", "Fixture",
                         "run_hkcu", "Registry (User)", True, "Review", "fixture", "Startup item")
    startup = window._screens["Startups"]
    startup._on_ask_ai_startup(entry)
    try:
        assert entered.wait(2)
        if cancel:
            assert not startup.stop_background_work(5)
            assert window._is_busy()
    finally:
        release.set()
    settle(qapp, lambda: not window._is_busy())
    settle(qapp, lambda: not startup._ask_workers)
    assert entry.ai_status == ("cancelled" if cancel else "failed")
    assert not entry.ai_explanation
    assert not ax._AI_GLOBAL_LOCK.locked()


def test_shutdown_waits_for_an_orphan_instead_of_abandoning_it(window, qapp):
    from PySide6.QtCore import QThread
    from app.services import workers
    class ControlledWorker(QThread):
        def __init__(self):
            super().__init__()
            self.entered = threading.Event()
            self.cancelled = threading.Event()
        def run(self):
            self.entered.set()
            assert self.cancelled.wait(3)
            time.sleep(.05)  # cancellation does not mean the worker has exited
        def halt(self):
            self.cancelled.set()
    worker = ControlledWorker()
    worker.start()
    workers._ORPHANED.append(worker)
    try:
        assert worker.entered.wait(2)
        assert window._is_busy()
        window._shutdown()
        assert worker.cancelled.is_set()
        assert not worker.isRunning()
        assert worker.wait(100)
    finally:
        worker.halt()
        worker.wait(3000)
        workers._prune()


def test_cancelled_ask_dialog_offers_retry_while_request_drains(window, monkeypatch, qapp):
    from app.models.finding import Finding
    from app.services import ai_explainer as ax
    from app.widgets.ask_ai_dialog import AskAIDialog
    entered, release = threading.Event(), threading.Event()
    def generate(**kwargs):
        entered.set()
        assert release.wait(4)
        return True, "late answer"
    monkeypatch.setattr(ax, "generate", generate)
    window._settings_store.set("ai_model", "fixture")
    finding = Finding(path="T:/dialog.txt", name="dialog.txt", is_dir=False,
                      size_bytes=1, extension=".txt", modified=0, accessed=0, parent="T:/")
    dialog = AskAIDialog(finding, window._ai_explainer, parent=window)
    try:
        assert entered.wait(2)
        window._ai_explainer.stop()
        qapp.processEvents()
        assert not dialog._btn_again.isHidden()
        assert dialog._btn_again.isEnabled()
        assert not dialog._connected
        assert window._is_busy()
    finally:
        release.set()
        dialog.close()
        dialog.deleteLater()
    settle(qapp, lambda: not window._is_busy())


def test_deferred_language_callback_rechecks_download_activity(window, pull, qapp):
    from app.i18n import get_language, set_language
    original_language = get_language()
    desired = "Ukrainian" if original_language != "Ukrainian" else "English"
    start_pull(window, pull)
    original = window._screens["Settings"]
    try:
        # The callback may have been scheduled when idle, before this pull began.
        window._apply_language_change(desired)
        assert get_language() == original_language
        assert window._pending_lang == desired
        assert window._screens["Settings"] is original
    finally:
        window._pending_lang = None
        pull[1].set()
        set_language(original_language)
    settle(qapp, lambda: not window._is_busy())


def test_queued_language_callback_does_not_rebuild_during_shutdown(window, qapp):
    from PySide6.QtCore import QTimer
    from app.i18n import get_language, set_language
    original = get_language()
    desired = "Ukrainian" if original != "Ukrainian" else "English"
    QTimer.singleShot(0, window, lambda: window._apply_language_change(desired))
    try:
        window._shutdown()
        qapp.processEvents()
        assert get_language() == original
    finally:
        set_language(original)
