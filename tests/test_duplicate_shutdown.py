"""Close and History handoff use the duplicate worker's actual lifetime."""
from threading import Event
import os
from pathlib import Path
import subprocess
import sys
import time

import pytest
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import QMessageBox

from app.main import PodbyeWindow
from app.screens.settings import SettingsScreen
from app.services import duplicate_detector as dedup
from app.services.scanner import ScanWorker
from app.widgets.close_dialog import CloseRunningDialog


@pytest.fixture
def window(monkeypatch, qapp):
    monkeypatch.setattr(SettingsScreen, "_auto_test_connection", lambda self: None)
    monkeypatch.setattr(SettingsScreen, "_refresh_model_facts", lambda self: None)
    view = PodbyeWindow()
    yield view
    view._force_quit = True
    view.close()
    view.deleteLater()
    qapp.processEvents()


def wait_ui(qapp, check):
    end = time.monotonic() + 3
    while time.monotonic() < end:
        qapp.processEvents()
        if check():
            return
        time.sleep(.005)
    assert check()


def snapshot(root, identity="fixture"):
    # Real files: the comparison looks at each one before it reads any.
    for name in ("a.bin", "b.bin"):
        with (root / name).open("wb") as handle:
            handle.truncate(10 * 1024**2)
    return {"session_id": identity, "target": str(root), "status": "completed",
            "findings": [{"path": str(root / name), "name": name, "size_bytes": 10 * 1024**2}
                         for name in ("a.bin", "b.bin")]}


def test_close_during_late_scan_worker_does_not_claim_duplicate_comparison(window, monkeypatch):
    release, entered = Event(), Event()

    def run(self):
        entered.set()
        release.wait(4)

    monkeypatch.setattr(ScanWorker, "run", run)
    analyze = window._screens["Analyze"]
    analyze._worker = worker = ScanWorker("unused", parent=analyze)
    labels = []
    monkeypatch.setattr(CloseRunningDialog, "exec",
                        lambda self: labels.append(self._activity_label))
    worker.start()
    try:
        assert entered.wait(2)
        assert not window._scan_state.is_running and analyze._dup_worker is None
        event = QCloseEvent()
        window.closeEvent(event)
        assert labels == ["A scan"]
        assert not event.isAccepted()
    finally:
        release.set()
        assert worker.wait(3000)


def test_history_restore_with_an_old_grouping_connection_does_not_start_comparison(
        window, tmp_path, monkeypatch):
    analyze = window._screens["Analyze"]
    # The scan wires this slot before grouping. Simulate an interrupted run
    # whose connection is still present when History emits entities_ready.
    state = window._scan_state
    analyze._grouping_context = state.session_context
    state.entities_ready.connect(analyze._on_entities_ready)
    state.entity_progress.connect(analyze._on_entity_progress)
    launched = []
    monkeypatch.setattr(dedup.DuplicateDetector, "start", lambda self: launched.append(self))
    window._on_open_findings_requested(snapshot(tmp_path))
    assert launched == []
    assert not window._is_busy()


def test_active_hash_is_visible_and_timeout_does_not_disown_worker(
        window, tmp_path, monkeypatch, qapp):
    entered, release = Event(), Event()
    reached = []

    def slow_hash(path, should_stop, on_read=None):
        reached.append(path)
        entered.set()
        release.wait(4)
        return None if should_stop() else "fixture-identical"

    monkeypatch.setattr(dedup, "_hash_file", slow_hash)
    window._scan_state.restore_saved_results(snapshot(tmp_path))
    analyze = window._screens["Analyze"]
    analyze._start_duplicate_detection()
    worker = analyze._dup_worker
    try:
        assert entered.wait(2)
        window._navigate("History")
        qapp.processEvents()
        assert window._is_busy()
        assert window._sidebar._status_lbl.text().startswith("Duplicate comparison · ")
        assert (window._screens["Findings"]._category_view._comparison.isHidden()
                and not analyze._btn_pause.isHidden())
        assert not analyze.stop_background_work(5)
        assert worker.parent() is analyze and worker.isRunning()
        assert "Stopping duplicate comparison" in window._shell_status_text()
    finally:
        release.set()
        assert worker.wait(3000)
    wait_ui(qapp, lambda: analyze._dup_worker is None)
    assert len(reached) == 1
    assert not window._is_busy()


def test_foreign_session_does_not_receive_a_queued_duplicate_group(
        window, tmp_path, monkeypatch, qapp):
    entered, release = Event(), Event()

    def slow_hash(path, should_stop, on_read=None):
        entered.set()
        release.wait(4)
        return "same hash"

    monkeypatch.setattr(dedup, "_hash_file", slow_hash)
    state = window._scan_state
    state.restore_saved_results(snapshot(tmp_path, "first"))
    analyze = window._screens["Analyze"]
    analyze._start_duplicate_detection()
    worker = analyze._dup_worker
    try:
        assert entered.wait(2)
        state.restore_saved_results(snapshot(tmp_path, "second"))
    finally:
        release.set()
        assert worker.wait(3000)
    wait_ui(qapp, lambda: analyze._dup_worker is None)
    assert state.session_id == "second" and not state.entities
    assert not window._is_busy()


def test_history_timeout_preserves_active_session_and_worker(window, tmp_path, monkeypatch, qapp):
    entered, release = Event(), Event()

    def slow_hash(path, should_stop, on_read=None):
        entered.set()
        release.wait(4)
        return None

    monkeypatch.setattr(dedup, "_hash_file", slow_hash)
    state = window._scan_state
    state.restore_saved_results(snapshot(tmp_path, "first"))
    analyze = window._screens["Analyze"]
    analyze._start_duplicate_detection()
    worker = analyze._dup_worker
    try:
        assert entered.wait(2)
        stop = analyze.stop_background_work
        monkeypatch.setattr(analyze, "stop_background_work", lambda timeout: stop(5))
        monkeypatch.setattr(QMessageBox, "question", lambda *_: QMessageBox.Yes)
        messages = []
        monkeypatch.setattr(QMessageBox, "information", lambda *args: messages.append(args[2]))
        window._on_open_findings_requested(snapshot(tmp_path, "second"))
        assert state.session_id == "first"
        assert worker.isRunning() and worker.parent() is analyze and worker.cancel_requested
        assert messages == ["Duplicate comparison is still running."]
    finally:
        release.set()
        assert worker.wait(3000)
    wait_ui(qapp, lambda: analyze._dup_worker is None)
    window._on_open_findings_requested(snapshot(tmp_path, "second"))
    assert state.session_id == "second" and not window._is_busy()


_NATIVE_CLOSE = r"""
import os
from pathlib import Path
import sys
from threading import Event
import time

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication

from app.main import PodbyeWindow
from app.screens.settings import SettingsScreen
from app.services import duplicate_detector as dedup
from app.widgets.close_dialog import CloseRunningDialog

mode = sys.argv[1]
SettingsScreen._auto_test_connection = lambda self: None
SettingsScreen._refresh_model_facts = lambda self: None
app = QApplication([])
app.setQuitOnLastWindowClosed(False)
window = PodbyeWindow()
window.show()
analyze = window._screens["Analyze"]
root = Path(os.environ["APPDATA"]) / "fixture"
root.mkdir()
paths = [root / name for name in ("a.bin", "b.bin")]
for path in paths:
    with path.open("xb") as f:
        f.truncate(10 * 1024**2)

entered, released, drained = Event(), Event(), Event()
original_hash = dedup._hash_file

def hash_fixture(path, should_stop, on_read=None):
    assert Path(path) in paths
    entered.set()
    if mode in ("active", "cancelled", "finishes-in-dialog"):
        until = time.monotonic() + 5
        while not (should_stop() or released.is_set()) and time.monotonic() < until:
            time.sleep(.005)
        if should_stop():
            # Simulate the tail of a blocking filesystem read.
            time.sleep(.15)
            drained.set()
            return None
    return original_hash(path, should_stop, on_read)

dedup._hash_file = hash_fixture
shown = []
original_exec = CloseRunningDialog.exec

def observe(dialog):
    shown.append(dialog._activity_label)
    print("dialog:" + dialog._activity_label, flush=True)
    if mode == "active":
        QTimer.singleShot(10, dialog._btn_quit.click)
    elif mode == "finishes-in-dialog":
        QTimer.singleShot(10, released.set)
    else:
        QTimer.singleShot(10, dialog.reject)
    return original_exec(dialog)

CloseRunningDialog.exec = observe

def finish():
    window.close()
    assert window._shutting_down and not window._is_busy()
    if mode in ("active", "cancelled"):
        assert drained.is_set()
    if mode in ("active", "finishes-in-dialog"):
        assert shown == ["Duplicate comparison"]
    else:
        assert not shown
    if mode in ("complete", "finishes-in-dialog"):
        if mode == "complete":
            assert any(e.entity_type == "duplicate_group" for e in window._scan_state.entities)
    print("close verified:" + mode, flush=True)

def wait_worker():
    if mode == "complete":
        # Observe a real Adaptive scan and its resulting duplicate group.
        if not entered.is_set() or analyze._dup_worker is not None:
            QTimer.singleShot(10, wait_worker)
            return
        assert any(e.entity_type == "duplicate_group" for e in window._scan_state.entities)
        return finish()
    if not entered.is_set():
        QTimer.singleShot(10, wait_worker)
        return
    window._navigate("History")
    assert "Duplicate comparison" in window._shell_status_text()
    if mode == "cancelled":
        worker = analyze._dup_worker
        assert not analyze.stop_background_work(5)
        assert worker.isRunning() and worker.parent() is analyze
        def wait_cancelled():
            if analyze._dup_worker is not None:
                QTimer.singleShot(10, wait_cancelled)
            else:
                finish()
        return wait_cancelled()
    return finish()

def start():
    if mode == "idle":
        return finish()
    if mode == "complete":
        window._navigate("Analyze")
        analyze.set_target(str(root), start=True)
    else:
        window._scan_state.restore_saved_results({
            "session_id": "fixture", "target": str(root), "status": "completed",
            "findings": [{"path": str(p), "name": p.name, "size_bytes": p.stat().st_size}
                         for p in paths],
        })
        analyze._start_duplicate_detection()
    QTimer.singleShot(0, wait_worker)

QTimer.singleShot(0, start)
QTimer.singleShot(10000, lambda: app.exit(3))
raise SystemExit(app.exec())
"""


@pytest.mark.skipif(sys.platform != "win32", reason="native Windows shutdown")
@pytest.mark.parametrize("mode", ["idle", "active", "complete", "cancelled", "finishes-in-dialog"])
def test_native_duplicate_close_exits_zero(tmp_path, mode):
    result = subprocess.run(
        [sys.executable, "-X", "faulthandler", "-c", _NATIVE_CLOSE, mode],
        cwd=Path(__file__).resolve().parents[1],
        env={**os.environ, "QT_QPA_PLATFORM": "windows", "APPDATA": str(tmp_path),
             "LOCALAPPDATA": str(tmp_path), "TEMP": str(tmp_path), "TMP": str(tmp_path)},
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=20,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "close verified:" + mode in result.stdout, result.stdout + result.stderr
