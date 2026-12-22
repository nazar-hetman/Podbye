"""Duplicate comparison is a stage of the run, before the AI explanations.

It used to start next to the AI queue after the run had said it was complete,
and was visible only as a strip above the screens. Now the AI waits for it, it
has its own figure, Pause and Stop in the pipeline, and stopping it moves the
run on instead of ending it.
"""
import time
from types import SimpleNamespace

import pytest

from app.models.finding import Finding
from app.screens.analyze import AnalyzeScreen
from app.services import duplicate_detector as dd
from app.services.entity_detector import SmartEntity
from app.state.scan_state import ScanState


class Store(dict):
    def get(self, key, default=None):
        return super().get(key, default)


class Explainer:
    """The queue, without a model: it only says whether it was started."""

    def __init__(self):
        self.is_running, self.queued, self._cancel = False, [], SimpleNamespace(is_set=lambda: False)
        signal = SimpleNamespace(connect=lambda *_: None, disconnect=lambda *_: None)
        self.queue_finished = self.queue_progress = signal
        self._total_done = self._total_queued = self._active_count = self._total_failed = 0

    def enqueue_entities(self, entities):
        self.queued += entities

    def start(self, run_mode="new"):
        self.is_running = True

    def stop(self):
        self.is_running = False


def _entity(path, risk="Review"):
    return SmartEntity(path=path, name=path, entity_type="mixed_folder",
                       risk=risk, size_bytes=1)


@pytest.fixture
def run(qapp, monkeypatch):
    """An Analyze screen at the moment grouping has ended, with a comparison
    that waits for the test to say how it went."""
    monkeypatch.setattr(dd.DuplicateDetector, "run", lambda self: self._wait_for_test())
    monkeypatch.setattr(dd.DuplicateDetector, "_wait_for_test", _wait_for_test, raising=False)
    state, saved = ScanState(), []
    monkeypatch.setattr(state, "save_session_final", lambda status, **_: saved.append(status))
    monkeypatch.setattr(state, "save_results_so_far", lambda: saved.append("so far"))
    state._settings_store, state._ai_explainer = Store(ai_findings_enabled=True), Explainer()
    state._findings = [Finding(path="T:/a", name="a", extension="", is_dir=False, size_bytes=1,
                               modified=0, accessed=0, parent="T:/")]
    screen = AnalyzeScreen()
    screen.set_scan_state(state)
    screen._scan_active, screen._pipeline_state = True, "grouping_entities"
    screen._selected_folder = "T:/"
    screen._grouping_context = state.session_context
    state.entities_ready.connect(screen._on_entities_ready)

    def group():
        state.duplicates_first = True
        state._pending_entities = [_entity("T:/one"), _entity("T:/two", "Safe")]
        state._apply_entity_results()

    def settle(check):
        end = time.monotonic() + 20
        while not check():
            assert time.monotonic() < end
            qapp.processEvents()
            time.sleep(.002)

    yield SimpleNamespace(screen=screen, state=state, ai=state._ai_explainer, saved=saved,
                          group=group, settle=settle,
                          chip=lambda key: screen._chips[screen._chip_keys.index(key)])
    if screen._dup_worker is not None:
        screen._dup_worker.halt()
        settle(lambda: screen._dup_worker is None)
    screen._ai_poll.stop()
    screen.deleteLater()
    qapp.processEvents()


def _wait_for_test(self):
    while not self.cancel_requested and not getattr(self, "let_go", False):
        time.sleep(.002)
    self.finished_with.emit(dd.Result(
        outcome=dd.DONE if not self.cancel_requested else "stopped"))


def test_the_ai_waits_for_the_comparison(run):
    run.group()
    assert run.screen._chip_keys == ["paths", "scan", "entity", "duplicates", "ai"]
    assert run.state.current_phase == "duplicates" and not run.ai.queued
    assert run.chip("duplicates")._state == "active" and run.chip("ai")._state != "active"
    assert run.saved == ["so far"], "a long stage must not be all that holds the scan"
    run.screen._dup_worker.let_go = True
    run.settle(lambda: run.screen._dup_worker is None)
    assert [e.path for e in run.ai.queued] == ["T:/one"]
    assert run.state.current_phase == "ai_classification"
    assert run.chip("ai")._state == "active" and run.chip("duplicates")._state == "done"


def test_stopping_the_comparison_moves_on_to_the_ai(run):
    run.group()
    stage = run.screen._duplicate_stage
    assert not stage.isHidden()
    stage.btn_pause.click()
    assert run.chip("duplicates")._metric.text().strip() == "Paused"
    assert not run.ai.is_running, "paused is not finished"
    stage.btn_stop.click()
    run.settle(lambda: run.screen._dup_worker is None)
    assert run.chip("duplicates")._metric.text().strip() == "Stopped"
    assert run.ai.is_running and run.screen._pipeline_state == "ai_classifying"


def test_without_the_ai_the_run_is_complete_only_after_the_comparison(run):
    run.state._settings_store["ai_findings_enabled"] = False
    run.group()
    assert run.screen._pipeline_state == "comparing_duplicates"
    assert "completed" not in run.saved
    run.screen._dup_worker.let_go = True
    run.settle(lambda: run.screen._dup_worker is None)
    assert run.screen._pipeline_state == run.state.current_phase == "complete"
    assert run.saved == ["so far", "completed"], "one run, one History entry"
    assert run.screen._btn_scan.isEnabled()


def test_stopping_the_scan_here_keeps_a_whole_result(run):
    run.group()
    run.screen._stop_scan()
    run.settle(lambda: run.screen._dup_worker is None)
    assert run.state.current_phase == "complete" and run.state.entity_count == 2
    assert run.saved == ["so far", "completed"] and not run.ai.queued
    assert run.chip("ai")._metric.text().strip() == "Not run"


def test_what_was_cleaned_up_meanwhile_is_not_explained(run):
    run.group()
    run.state._entities = [e for e in run.state._entities if e.path != "T:/one"]
    run.screen._dup_worker.let_go = True
    run.settle(lambda: run.screen._dup_worker is None)
    assert not run.ai.queued and run.state.current_phase == "complete"


def test_other_results_opened_meanwhile_are_not_touched(run):
    run.group()
    run.state.clear()
    run.state._current_phase = "idle"
    run.state.finish_duplicates()
    assert run.state.current_phase == "idle" and not run.ai.queued


def test_the_stage_shows_what_is_read_and_the_top_strip_leaves_analyze_alone(run):
    from app.widgets.duplicate_strip import DuplicateStrip
    run.group()
    worker = run.screen._dup_worker
    worker.progress.emit(dd.Progress(dd.READING, "F:\\", "F:\\a.jpg", 1, 9, 34, 100, None))
    run.settle(lambda: run.screen._dup_progress is not None)
    assert run.chip("duplicates")._metric.text().strip() == "F: 34%"
    assert run.screen._duplicate_stage.where.full_text() == "Reading F:\\a.jpg"
    on_top = DuplicateStrip(run.screen)
    on_top.show_on("Analyze")
    assert on_top.isHidden()
    on_top.show_on("Findings")
    assert not on_top.isHidden()
    on_top.deleteLater()


@pytest.mark.parametrize("width", [1000, 1280, 1920])
def test_the_stages_fit_their_row(qapp, width):
    screen = AnalyzeScreen()
    try:
        screen.resize(width, 800)
        for chip in screen._chips:
            chip.set_state("done", "123,456 grouped results")
        screen.show()
        qapp.processEvents()
        for chip in screen._chips:
            right = chip.mapTo(screen, chip.rect().topRight()).x()
            assert chip.width() >= chip.sizeHint().width() and right < width
    finally:
        screen.deleteLater()
        qapp.processEvents()
