"""Real dispatcher and queued Qt callbacks with controlled generation."""
import time
import threading

import pytest

from app.config.settings_store import SettingsStore
from app.models.finding import Finding
from app.services import ai_explainer as ax
from app.state.scan_state import ScanState
from app.models.smart_entity import SmartEntity


def settle(qapp, predicate):
    end = time.monotonic() + 3
    while time.monotonic() < end:
        qapp.processEvents()
        if predicate():
            return
        time.sleep(.005)
    assert predicate()


def test_successful_bulk_queue_completes_shared_phase(monkeypatch, qapp, tmp_path):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setattr(ax, "generate", lambda **kwargs: (True, "fixture answer"))
    store = SettingsStore()
    store.set("ai_findings_enabled", True)
    store.set("ai_model", "fixture")
    state, ai = ScanState(), ax.AIExplainer(store)
    state.set_settings_store(store)
    state.set_ai_explainer(ai)
    state._scan_mode = "all"
    state.add_findings([Finding(path="T:/fixture/a.bin", name="a.bin", is_dir=False,
                               size_bytes=1, extension=".bin", modified=0, accessed=0,
                               parent="T:/fixture", risk="Review")])
    state._set_phase("ai_classification")
    state.start_ai_queue()
    settle(qapp, lambda: not ai.is_running)
    qapp.processEvents()
    assert state.current_phase == "complete"


@pytest.fixture
def pipeline(monkeypatch, tmp_path):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setattr(ax, "_load_cached", lambda *args: None)
    monkeypatch.setattr(ax, "_load_entity_cached", lambda *args: None)
    store = SettingsStore()
    store.set("ai_findings_enabled", True)
    store.set("ai_model", "fixture")
    state, ai = ScanState(), ax.AIExplainer(store)
    state.set_settings_store(store)
    state.set_ai_explainer(ai)
    item = SmartEntity("T:/fixture", "fixture", "cache_folder", risk="Review",
                       size_bytes=2048, file_count=2)
    state._entities = [item]
    state._set_phase("ai_classification")
    yield state, ai, item
    ai.stop()
    assert ai.wait(3000)
    state.wait_for_saves()


@pytest.mark.parametrize("outcome", ["success", "failure", "exception", "cancel"])
def test_phase_waits_for_owned_requests_and_reports_outcome(pipeline, monkeypatch, qapp, outcome):
    state, ai, item = pipeline
    entered, release = threading.Event(), threading.Event()
    messages = []
    state.scan_phase_changed.connect(lambda phase, message: messages.append((phase, message)))
    def generate(**kwargs):
        entered.set()
        assert release.wait(3)
        if outcome == "exception":
            raise OSError("fixture failure")
        return (False, "fixture timeout") if outcome == "failure" else (True, "fixture answer")
    monkeypatch.setattr(ax, "generate", generate)
    state.start_ai_queue()
    try:
        assert entered.wait(2)
        assert state.current_phase == "ai_classification"
        if outcome == "cancel":
            ai.stop()
            assert not ai.wait(5)
            qapp.processEvents()
            assert state.current_phase == "ai_classification"
    finally:
        release.set()
    settle(qapp, lambda: state.current_phase == "complete")
    assert not ai.is_running and not ax._AI_GLOBAL_LOCK.locked()
    expected = "cancelled" if outcome == "cancel" else "failed" if outcome in ("failure", "exception") else "complete"
    assert expected in messages[-1][1]
    assert item.ai_status == ("cancelled" if outcome == "cancel" else "failed" if outcome in ("failure", "exception") else "ready")


def test_queued_completion_cannot_change_restored_or_new_scan(pipeline, monkeypatch, qapp):
    state, ai, _ = pipeline
    monkeypatch.setattr(ax, "generate", lambda **kwargs: (True, "answer"))
    state.start_ai_queue()
    assert ai.wait(2000)  # completion signal remains queued
    state.restore_from_session(dict(session_id="restored", findings=[], entities=[]))
    state._set_phase("filesystem")
    qapp.processEvents()
    assert state.current_phase == "filesystem" and state.session_id == "restored"


def test_previous_run_callback_cannot_complete_a_new_bulk_run(pipeline, monkeypatch, qapp):
    state, ai, item = pipeline
    monkeypatch.setattr(ax, "generate", lambda **kwargs: (True, "first answer"))
    state.start_ai_queue()
    assert ai.wait(2000)
    entered, release = threading.Event(), threading.Event()
    def second(**kwargs):
        entered.set()
        assert release.wait(3)
        return True, "second answer"
    monkeypatch.setattr(ax, "generate", second)
    item.ai_status = "none"
    state.start_ai_queue()
    try:
        assert entered.wait(2)
        qapp.processEvents()
        assert state.current_phase == "ai_classification"
    finally:
        release.set()
    settle(qapp, lambda: state.current_phase == "complete")


def test_manual_ask_does_not_change_filesystem_phase(pipeline, monkeypatch, qapp):
    state, ai, item = pipeline
    state._set_phase("filesystem")
    monkeypatch.setattr(ax, "generate", lambda **kwargs: (True, "answer"))
    ai.explain_item(item)
    assert ai.wait(2000)
    qapp.processEvents()
    assert state.current_phase == "filesystem"


def test_adaptive_commit_tracks_its_bulk_run_without_analyze_screen(pipeline, monkeypatch, qapp):
    state, ai, item = pipeline
    monkeypatch.setattr(ax, "generate", lambda **kwargs: (True, "answer"))
    state._pending_entities = [item]
    state._apply_entity_results()
    settle(qapp, lambda: state.current_phase == "complete")
    assert item.ai_status == "ready"


def test_analyze_and_sidebar_settle_after_bulk_cancellation(pipeline, monkeypatch, qapp, tmp_path):
    from app.screens.analyze import AnalyzeScreen
    from app.main import PodbyeWindow
    from app.state.session_store import has_scan_scope
    from tests.scan_fixture import completed_scan
    from types import SimpleNamespace
    state, ai, item = pipeline
    path = tmp_path / "exam.bin"
    path.write_bytes(b"test")
    state.clear()
    state.add_findings(completed_scan(path).findings)
    state._entities = [item]
    state._set_phase("ai_classification")
    guard = state.cleanup_guard()
    assert guard()
    snapshots = []
    monkeypatch.setattr(state, "save_session_final",
                        lambda status, **kw: snapshots.append(state._build_snapshot(status)))
    screen = AnalyzeScreen(scan_state=state)
    screen.set_scan_state(state)
    screen._wire_ai_signals()
    screen._scan_active = True
    screen._filesystem_complete = True
    screen._grouping_complete = True
    screen._pipeline_state = "ai_classifying"
    entered, release = threading.Event(), threading.Event()
    def generate(**kwargs):
        entered.set()
        assert release.wait(3)
        return True, "late answer"
    monkeypatch.setattr(ax, "generate", generate)
    state.start_ai_queue()
    try:
        assert entered.wait(2)
        screen._stop_scan()
        assert not guard()
        release.set()
        settle(qapp, lambda: state.current_phase == "complete")
        assert state.cleanup_guard()()
        assert len(snapshots) == 1 and has_scan_scope(snapshots[0])
        assert screen._pipeline_state == "complete"
        assert screen._ai_prog_lbl.text() == "Stopped"
        assert screen._ai_bar.value() == 0
        window = SimpleNamespace(_ai_explainer=ai, _scan_state=state, _screens={})
        assert PodbyeWindow._shell_status_text(window) != "AI active"
    finally:
        release.set()
        ai.wait(2000)
        screen.close()
        screen.deleteLater()


def test_unconfigured_model_does_not_leave_bulk_phase_active(pipeline, qapp):
    state, ai, _ = pipeline
    ai._store.set("ai_model", "")
    state.start_ai_queue()
    assert not ai.is_running
    assert state.current_phase == "complete"


def test_cancelled_previous_scan_cannot_complete_the_deferred_new_bulk_run(pipeline, monkeypatch, qapp):
    state, ai, _ = pipeline
    entered = [threading.Event(), threading.Event()]
    release = [threading.Event(), threading.Event()]
    calls = []
    def generate(**kwargs):
        index = len(calls)
        calls.append(kwargs)
        entered[index].set()
        assert release[index].wait(4)
        return True, "fixture answer"
    monkeypatch.setattr(ax, "generate", generate)
    state.start_ai_queue()
    assert entered[0].wait(2)
    try:
        state.clear()
        state._entities = [SmartEntity("T:/new", "new", "cache_folder", risk="Review")]
        state._set_phase("ai_classification")
        state.start_ai_queue()
        assert ai.is_running and calls[0]["cancel_flag"].is_set()
        release[0].set()
        assert entered[1].wait(2)
        qapp.processEvents()
        assert state.current_phase == "ai_classification"
    finally:
        for event in release:
            event.set()
    settle(qapp, lambda: state.current_phase == "complete" and not ai.is_running)


def test_cancelling_bulk_work_before_its_deferred_start_does_not_leave_phase_active(pipeline, monkeypatch, qapp):
    state, ai, _ = pipeline
    entered, release = threading.Event(), threading.Event()
    def generate(**kwargs):
        entered.set()
        assert release.wait(3)
        return True, "old answer"
    monkeypatch.setattr(ax, "generate", generate)
    state.start_ai_queue()
    assert entered.wait(2)
    try:
        state.clear()
        state._entities = [SmartEntity("T:/new", "new", "cache_folder", risk="Review")]
        state._set_phase("ai_classification")
        state.start_ai_queue()
        state.stop_ai_queue()
        assert ai.is_running  # previous scan's cooperative request is still owned
        assert state.current_phase == "complete"
    finally:
        release.set()
    assert ai.wait(2000)
    qapp.processEvents()
    assert state.current_phase == "complete"
