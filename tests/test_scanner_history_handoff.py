"""History may replace state only after real scanner work and queued results settle."""
import threading
import time
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QObject, QThread
from PySide6.QtWidgets import QMessageBox

from app.main import PodbyeWindow
from app.screens.analyze import AnalyzeScreen
from app.services.scanner import ScanWorker
from app.services.workers import stop_all, stop_worker
from app.services import workers as worker_service
from app.state.scan_state import ScanState


@pytest.fixture(autouse=True)
def prune_finished_fixture_workers():
    yield
    worker_service._prune()


def _window(state, screen):
    return SimpleNamespace(
        _scan_state=state, _screens={"Analyze": screen},
        _is_busy=lambda: state.is_analysis_active,
        _activity_label=lambda: "A scan",
        findChildren=lambda kind: [screen._worker] if screen._worker else [],
    )


@pytest.fixture
def history_screen(qapp, tmp_path, monkeypatch):
    root = tmp_path / "scan"
    root.mkdir()
    for i in range(64):
        (root / f"{i}.txt").write_text("fixture", encoding="utf-8")
    state = ScanState()
    screen = AnalyzeScreen(scan_state=state)
    screen._mode_combo.setCurrentIndex(1)  # All files; no unrelated AI/grouping.
    notices = []
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.Yes)
    monkeypatch.setattr(QMessageBox, "information", lambda *a, **k: notices.append(a))
    yield root, state, screen, notices
    if screen._worker:
        screen._worker.halt()
        screen._worker.wait(3000)
    qapp.processEvents()
    screen.stop_background_work(100)
    state.wait_for_saves()
    screen.close()
    screen.deleteLater()


def test_shared_stop_stops_a_real_scanner(tmp_path, monkeypatch):
    for i in range(64):
        (tmp_path / f"{i}.txt").write_bytes(b"fixture")
    entered = threading.Event()
    original = ScanWorker._finding_from_entry

    def slow_entry(self, *args, **kwargs):
        entered.set()
        time.sleep(.01)
        return original(self, *args, **kwargs)

    monkeypatch.setattr(ScanWorker, "_finding_from_entry", slow_entry)
    worker = ScanWorker(str(tmp_path))
    worker.start()
    try:
        assert entered.wait(2)
        assert stop_worker(worker, 200), "stop helper left the scanner running"
        assert not worker.isRunning()
        assert worker._halt
    finally:
        worker.halt()
        worker.wait(3000)


class _BlockedWorker(QThread):
    def __init__(self, parent=None, broken_cancel=False):
        super().__init__(parent)
        self.entered = threading.Event()
        self.release = threading.Event()
        self.broken_cancel = broken_cancel

    def run(self):
        self.entered.set()
        self.release.wait(5)

    def cancel(self):
        if self.broken_cancel:
            raise RuntimeError("fixture cancellation failed; thread is still alive")


def test_cancellation_exception_is_not_evidence_of_a_stopped_thread():
    worker = _BlockedWorker(broken_cancel=True)
    worker.start()
    try:
        assert worker.entered.wait(2)
        assert stop_worker(worker, 5) is False
        assert worker.isRunning()
    finally:
        worker.release.set()
        worker.wait(3000)


def test_stop_all_handles_every_worker_even_after_a_timeout():
    parent = QObject()
    workers = [_BlockedWorker(parent), _BlockedWorker(parent)]
    for worker in workers:
        worker.start()
    try:
        assert all(worker.entered.wait(2) for worker in workers)
        assert stop_all(*workers, timeout_ms=5) is False
        assert all(worker.parent() is None for worker in workers)
    finally:
        for worker in workers:
            worker.release.set()
            worker.wait(3000)


@pytest.mark.parametrize("claims_stopped", [False, True])
def test_history_timeout_keeps_the_current_session(history_screen, monkeypatch, qapp,
                                                  claims_stopped):
    root, state, screen, notices = history_screen
    entered, release = threading.Event(), threading.Event()
    original_entry = ScanWorker._finding_from_entry

    def blocked_entry(self, *args, **kwargs):
        entered.set()
        release.wait(5)
        return original_entry(self, *args, **kwargs)

    monkeypatch.setattr(ScanWorker, "_finding_from_entry", blocked_entry)
    screen.set_target(str(root), start=True)
    worker = screen._worker
    assert entered.wait(2)
    old_session = state.session_id
    window = _window(state, screen)
    window._confirm_interrupting_running_work = lambda: PodbyeWindow._confirm_interrupting_running_work(window)
    navigated = []
    window._navigate = navigated.append
    original_stop = screen.stop_background_work
    monkeypatch.setattr(screen, "stop_background_work",
                        lambda timeout: True if claims_stopped else original_stop(5))
    try:
        PodbyeWindow._on_open_findings_requested(window, {"session_id": "history"})
        assert state.session_id == old_session
        assert worker.isRunning()
        assert navigated == []
        assert notices, "timeout should explain why History did not open"
    finally:
        release.set()
        worker.halt()
        worker.wait(3000)
    qapp.processEvents()
    # A timed-out stop remains recoverable: once the syscall exits, retrying
    # History succeeds and no old scanner callbacks enter the restored state.
    PodbyeWindow._on_open_findings_requested(window, {"session_id": "history"})
    qapp.processEvents()
    assert state.session_id == "history"
    assert state.findings == []
    assert navigated == ["Findings"]


def test_queued_scanner_callbacks_cannot_change_restored_history(history_screen, qapp):
    root, state, screen, _ = history_screen
    screen.set_target(str(root), start=True)
    worker = screen._worker
    # Deliberately leave every queued batch/frontier/finish callback pending.
    assert worker.wait(3000)
    window = _window(state, screen)
    window._confirm_interrupting_running_work = lambda: PodbyeWindow._confirm_interrupting_running_work(window)
    window._navigate = lambda name: None
    history = {"session_id": "history", "target": "T:/history", "scan_mode": "all",
               "findings": [{"path": "T:/history/kept.txt", "name": "kept.txt",
                             "size_bytes": 13}], "entities": []}
    PodbyeWindow._on_open_findings_requested(window, history)
    qapp.processEvents()
    assert state.session_id == "history"
    assert [f.path for f in state.findings] == ["T:/history/kept.txt"]
    assert state.total_size == 13
    assert not state.is_running
    assert state.current_phase == "complete", "History inherited the cancelled scan's phase"
    PodbyeWindow._on_open_findings_requested(window, {**history, "status": "stopped"})
    qapp.processEvents()
    assert state.current_phase == "stopped"
    assert [f.path for f in state.findings] == ["T:/history/kept.txt"]


@pytest.mark.parametrize("outcome", [False, RuntimeError("fixture stop failure")])
def test_history_does_not_proceed_after_failed_stop(monkeypatch, outcome):
    def stop(timeout):
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    state = ScanState()
    state.set_running(True, "T:/fixture")
    window = _window(state, SimpleNamespace(_worker=None, stop_background_work=stop))
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.Yes)
    monkeypatch.setattr(QMessageBox, "information", lambda *a, **k: None)
    try:
        assert PodbyeWindow._confirm_interrupting_running_work(window) is False
    finally:
        state.stop_all()
        state.set_running(False)


def test_shared_stop_supports_a_halt_only_worker():
    class HaltWorker(QThread):
        def __init__(self):
            super().__init__()
            self.entered, self.release = threading.Event(), threading.Event()

        def halt(self):
            self.release.set()

        def run(self):
            self.entered.set()
            self.release.wait(5)

    worker = HaltWorker()
    worker.start()
    try:
        assert worker.entered.wait(2)
        assert stop_worker(worker, 1000)
        assert not worker.isRunning()
    finally:
        worker.release.set()
        worker.wait(3000)


def test_history_rerun_is_blocked_when_stop_fails(monkeypatch):
    state = ScanState()
    state.set_running(True, "T:/fixture")
    navigated, targets = [], []
    screen = SimpleNamespace(_worker=None, stop_background_work=lambda timeout: False,
                             set_target=targets.append)
    window = _window(state, screen)
    window._confirm_interrupting_running_work = lambda: PodbyeWindow._confirm_interrupting_running_work(window)
    window._navigate = navigated.append
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.Yes)
    monkeypatch.setattr(QMessageBox, "information", lambda *a, **k: None)
    try:
        PodbyeWindow._on_rerun_from_history(window, "T:/history")
        assert navigated == targets == []
    finally:
        state.stop_all()
        state.set_running(False)


@pytest.mark.parametrize("fails", [False, True])
def test_late_grouping_callback_cannot_modify_restored_history(monkeypatch, qapp, fails):
    from app.models.smart_entity import SmartEntity
    from app.services import entity_detector

    entered, release, delivered = (threading.Event() for _ in range(3))

    def detect(*args, **kwargs):
        entered.set()
        assert release.wait(5)
        if fails:
            raise RuntimeError("old scan grouping failed")
        return [SmartEntity(path="T:/old", name="old", entity_type="dev_project")]

    monkeypatch.setattr(entity_detector, "detect_entities", detect)
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.Yes)
    state = ScanState()
    state._session_id = "old"
    state._target = "T:/old"
    failures = []
    state.analysis_failed.connect(failures.append)
    signal = state._entity_failed_internal if fails else state._entity_results_internal
    signal.connect(lambda *args: delivered.set())
    state._run_entity_detection()
    window = _window(state, SimpleNamespace(_worker=None, stop_background_work=lambda timeout: True))
    window._confirm_interrupting_running_work = lambda: PodbyeWindow._confirm_interrupting_running_work(window)
    window._navigate = lambda name: None
    try:
        assert entered.wait(2)
        PodbyeWindow._on_open_findings_requested(window, {"session_id": "history"})
        # Starting another scan clears the old cancellation flag. That must
        # never make the previous detector's result current again.
        if not fails:
            state.set_running(True, "T:/new")
        release.set()
        deadline = time.monotonic() + 3
        while not delivered.is_set() and time.monotonic() < deadline:
            qapp.processEvents()
            time.sleep(.005)
        assert delivered.is_set()
        assert state.session_id == "history"
        assert state.entities == []
        assert state._scan_error == ""
        assert failures == []
    finally:
        release.set()
        state.stop_all()
        state.set_running(False)

