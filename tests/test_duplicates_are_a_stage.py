"""Duplicate comparison is a stage of the run, before the AI explanations.

It used to start next to the AI queue after the run had said it was complete,
and was visible only as a strip above the screens. Now the AI waits for it and it
has its own figure in the pipeline, with Pause beside Stop scan.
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
    screen._update_scan_button_state()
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
        screen._dup_worker.hold = False
        screen._dup_worker.halt()
        settle(lambda: screen._dup_worker is None)
    screen._ai_poll.stop()
    screen.deleteLater()
    qapp.processEvents()


def _wait_for_test(self):
    while (not self.cancel_requested and not getattr(self, "let_go", False)
           or getattr(self, "hold", False)):
        time.sleep(.002)
    self.finished_with.emit(getattr(self, "says", None) or dd.Result(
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


def test_a_comparison_that_loses_its_drive_moves_on_to_the_ai(run):
    run.group()
    run.screen._btn_pause.click()
    assert run.chip("duplicates")._metric.text().strip() == "Paused"
    assert not run.ai.is_running, "paused is not finished"
    run.screen._dup_worker.says = dd.Result(outcome=dd.DRIVE_LOST, lost="F:\\")
    run.screen._dup_worker.let_go = True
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
    worker = run.screen._dup_worker
    worker.hold = True                          # still reading when Stop comes
    run.screen._btn_scan.click()
    assert _buttons(run) == ("Pause", False, "Stopping…", False)
    worker.hold = False
    run.settle(lambda: run.screen._dup_worker is None)
    assert _buttons(run) == (None, None, "Start scan", True)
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


def _buttons(run):
    pause, stop = run.screen._btn_pause, run.screen._btn_scan
    shown = (None, None) if pause.isHidden() else (pause.text(), pause.isEnabled())
    return *shown, stop.text(), stop.isEnabled()


def test_pause_stands_beside_stop_only_while_duplicates_are_compared(run):
    assert _buttons(run) == (None, None, "Stop scan", True)
    run.group()
    assert _buttons(run) == ("Pause", True, "Stop scan", True)
    header = run.screen._header_layout
    assert header.indexOf(run.screen._btn_pause) == header.indexOf(run.screen._btn_scan) - 1
    run.screen._btn_pause.click()
    assert _buttons(run) == ("Resume", True, "Stop scan", True)
    run.screen._btn_pause.click()
    assert _buttons(run) == ("Pause", True, "Stop scan", True)
    run.screen._dup_worker.let_go = True
    run.settle(lambda: run.screen._dup_worker is None)
    assert _buttons(run) == (None, None, "Stop scan", True), "the AI is still at work"


@pytest.mark.parametrize("language", ["English", "Ukrainian", "German", "Spanish",
                                      "French", "Polish"])
def test_pause_does_not_push_stop_out_of_a_small_window(qapp, language):
    from app.i18n import get_language, set_language
    from app.screens.analyze import AnalyzeScreen
    before = get_language()
    set_language(language)
    screen = AnalyzeScreen()
    try:
        screen.resize(884, 620)         # what the smallest window leaves a screen
        screen._drive_lbl.setText("E: · Fixed · 432.6 GB free of 953.9 GB")
        screen._drive_lbl.setVisible(True)
        screen.show()
        screen._btn_pause.setVisible(True)
        screen._fit_header()
        qapp.processEvents()
        stop = screen._btn_scan
        assert stop.mapTo(screen, stop.rect().topRight()).x() < screen.width()
        screen._btn_pause.setVisible(False)
        screen._fit_header()
        assert not screen._mode_combo.isHidden()
    finally:
        set_language(before)
        screen.close()
        screen.deleteLater()


def test_a_comparison_asked_for_later_can_be_paused_and_stopped(run):
    """No scan is running then: the button said Start scan and was dead."""
    run.state._settings_store["ai_findings_enabled"] = False
    run.group()
    run.screen._dup_worker.says = dd.Result(held={"F:\\": dd.Held("usb", 2, 9)}, compared=4)
    run.screen._dup_worker.let_go = True
    run.settle(lambda: run.screen._dup_worker is None)
    assert _buttons(run) == (None, None, "Start scan", True)
    saved = list(run.saved)
    run.screen.compare_drive("F:\\")
    assert _buttons(run) == ("Pause", True, "Stop", True)
    run.screen._btn_pause.click()
    assert _buttons(run) == ("Resume", True, "Stop", True)
    worker = run.screen._dup_worker
    worker.hold = True                          # still reading when Stop comes
    run.screen._btn_scan.click()
    assert _buttons(run) == ("Pause", False, "Stopping…", False)
    worker.hold = False
    run.settle(lambda: run.screen._dup_worker is None)
    assert _buttons(run) == (None, None, "Start scan", True)
    assert run.screen.duplicate_result()[0].outcome == dd.STOPPED
    assert run.screen._pipeline_state == "complete" and run.saved == saved


# ── Skip: the comparison ends, the scan goes on ──────────────────

def _skip(run):
    return run.chip("duplicates").action


def _feed(run):
    run.screen._feed._flush()
    return run.screen._feed._text.toPlainText().splitlines()


def test_skip_ends_the_comparison_and_the_ai_starts(run):
    assert _skip(run).isHidden()
    run.group()
    _report(run, dd.Progress(dd.MATCHING, "C:\\", "C:\\a", 6, 10))
    worker = run.screen._dup_worker
    assert not _skip(run).isHidden() and _skip(run).text() == "Skip"
    worker.hold = True
    _skip(run).click()
    assert _skip(run).isHidden(), "once is enough"
    assert _buttons(run) == ("Pause", False, "Stop scan", True), "the scan can still be stopped"
    assert not run.ai.is_running
    worker.says = dd.Result(outcome=dd.SKIPPED)
    worker.hold = False
    run.settle(lambda: run.screen._dup_worker is None)
    assert [e.path for e in run.ai.queued] == ["T:/one"] and run.ai.is_running
    assert run.screen._pipeline_state == "ai_classifying"
    assert run.chip("duplicates")._metric.text().strip() == "Skipped"
    assert _bar(run) == (30, "Skipped")
    assert _buttons(run) == (None, None, "Stop scan", True) and _skip(run).isHidden()
    assert _feed(run).count("[dedup] Skipping the rest of the comparison · the scan goes on") == 1
    stage = run.screen._duplicate_stage
    assert stage.line.text().startswith("Duplicate comparison skipped.")
    assert stage.btn_again.text() == "Continue" and not stage.btn_again.isHidden()


def test_a_paused_comparison_can_be_skipped(run):
    run.group()
    run.screen._btn_pause.click()
    assert not _skip(run).isHidden()
    _skip(run).click()
    run.settle(lambda: run.screen._dup_worker is None)
    assert run.ai.is_running


def test_stop_after_skip_ends_everything(run):
    run.group()
    worker = run.screen._dup_worker
    worker.hold = True
    _skip(run).click()
    run.screen._btn_scan.click()
    assert not worker.skip_requested and _buttons(run)[2:] == ("Stopping…", False)
    worker.hold = False
    run.settle(lambda: run.screen._dup_worker is None)
    assert not run.ai.queued and run.state.current_phase == "complete"
    assert run.chip("duplicates")._metric.text().strip() == "Stopped"


def test_a_comparison_asked_for_later_has_stop_and_no_skip(run):
    run.state._settings_store["ai_findings_enabled"] = False
    run.group()
    run.screen._dup_worker.let_go = True
    run.settle(lambda: run.screen._dup_worker is None)
    run.screen.compare_drive("F:\\")
    assert _skip(run).isHidden() and _buttons(run) == ("Pause", True, "Stop", True)


def test_the_stage_has_its_figure_and_no_banner_until_it_ends(run):
    run.group()
    worker = run.screen._dup_worker
    worker.progress.emit(dd.Progress(dd.READING, "F:\\", "F:\\a.jpg", 1, 9, 34, 100, None))
    run.settle(lambda: run.screen._dup_progress is not None)
    assert run.chip("duplicates")._metric.text().strip() == "F: 34%"
    assert run.screen._duplicate_stage.isHidden()
    worker.says = dd.Result(held={"F:\\": dd.Held("usb", 2, 9)}, compared=4)
    worker.let_go = True
    run.settle(lambda: run.screen._dup_worker is None)
    assert not run.screen._duplicate_stage.isHidden(), "it offers the drive left out"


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


# ── the bar between SCAN and AI ──────────────────────────────────

def _bar(run):
    return run.screen._dup_bar.value(), run.screen._dup_prog_lbl.text()


def _report(run, progress):
    run.screen._dup_progress = None
    run.screen._dup_worker.progress.emit(progress)
    run.settle(lambda: run.screen._dup_progress is not None)


def test_the_bar_follows_the_files_hashed(run):
    run.screen._show_duplicate_bar()
    assert _bar(run) == (0, "0%"), "the stage has not begun"
    run.group()
    assert _bar(run) == (0, "0%")
    _report(run, dd.Progress(dd.MATCHING, "C:\\", "C:\\a", 5, 10))
    assert _bar(run) == (25, "25%"), "each of the ten may still have to be read whole"
    _report(run, dd.Progress(dd.READING, "C:\\", "C:\\a", 1, 2, 9, 10, None, sampled=10))
    assert _bar(run) == (91, "91%"), "files, not the bytes the stage counts"
    run.screen._dup_worker.let_go = True
    run.settle(lambda: run.screen._dup_worker is None)
    assert _bar(run) == (100, "100%")


def test_the_bar_says_paused_and_stopped_where_it_was(run):
    run.group()
    _report(run, dd.Progress(dd.MATCHING, "C:\\", "C:\\a", 6, 10))
    pause = run.screen._btn_pause
    pause.click()
    assert _bar(run) == (30, "Paused")
    pause.click()
    assert _bar(run) == (30, "30%")
    pause.click()
    run.screen._btn_scan.click()
    run.settle(lambda: run.screen._dup_worker is None)
    assert _bar(run) == (30, "Stopped")


def test_the_bar_waits_for_the_result_of_a_run_that_has_ended(run):
    """A paused one ends at once, before its result can be handed over."""
    run.group()
    _report(run, dd.Progress(dd.MATCHING, "C:\\", "C:\\a", 6, 10))
    run.screen.duplicate_activity = lambda: ""
    run.screen._show_duplicate_bar()
    assert _bar(run) == (30, "30%")
    del run.screen.duplicate_activity


@pytest.mark.parametrize("compared, expected", [(0, (0, "Skipped")), (4, (100, "100%"))])
def test_only_a_stage_with_nothing_but_slow_drives_is_skipped(run, compared, expected):
    run.group()
    run.screen._dup_worker.says = dd.Result(
        held={"F:\\": dd.Held("usb", 2, 9)}, compared=compared)
    run.screen._dup_worker.let_go = True
    run.settle(lambda: run.screen._dup_worker is None)
    assert _bar(run) == expected
    chip = run.chip("duplicates")._metric.text().strip()
    assert chip == ("0 duplicate groups" if compared else "Skipped")
    assert not run.screen._duplicate_stage.isHidden(), "the banner still offers the drive"


def test_a_scan_of_all_files_has_no_such_stage(run):
    run.state.set_scan_mode("all")
    run.screen._rebuild_chips()
    assert "duplicates" not in run.screen._chip_keys
    run.screen._pipeline_state = "scanning_filesystem"
    run.screen._show_duplicate_bar()
    assert _bar(run) == (0, "Skipped")


def test_a_stopped_scan_and_an_idle_screen_claim_no_progress(run):
    run.screen._dup_bar.setValue(40)
    run.screen._pipeline_state = "stopped"
    run.screen._show_duplicate_bar()
    assert _bar(run) == (0, "\u2014")
    run.screen._dup_bar.setValue(40)
    run.screen._pipeline_state = "idle"
    run.screen._refresh_idle_telemetry()
    assert _bar(run) == (0, "")


def test_reopened_results_show_the_stage_only_if_it_found_something(run):
    run.state._current_phase = "complete"
    run.state._entities = [_entity("T:/one")]
    run.screen._restore_view_from_state()
    assert _bar(run) == (0, "Not run")
    group = _entity("T:/copies")
    group.entity_type = "duplicate_group"
    run.state._entities.append(group)
    run.screen._restore_view_from_state()
    assert _bar(run) == (100, "100%")


def test_the_figure_never_goes_back(qapp, tmp_path, monkeypatch):
    """Two steps, one bar: a real comparison, with every report looked at."""
    from app.widgets.duplicate_strip import hashed_share
    monkeypatch.setattr(dd, "_REPORT_EVERY", 0)
    monkeypatch.setattr(dd, "slow_kind", lambda drive: "")
    ends = b"e" * dd._SAMPLE
    bodies = [b"1", b"1", b"2", b"3"]                       # alike at both ends
    names = [(f"same{i}", ends + body * 9 + ends) for i, body in enumerate(bodies)]
    names += [(f"other{i}", bytes([65 + i]) * len(names[0][1])) for i in range(5)]
    findings = []
    for name, data in names:
        (tmp_path / name).write_bytes(data)
        findings.append(Finding(
            path=str(tmp_path / name), name=name, extension="", is_dir=False,
            size_bytes=len(data), modified=0, accessed=0, parent=str(tmp_path)))
    detector, seen, results = dd.DuplicateDetector(findings, threshold_mb=0), [], []
    detector.progress.connect(lambda p: seen.append(hashed_share(p)))
    detector.finished_with.connect(results.append)
    detector.run()
    assert len(results[0].groups) == 1 and results[0].compared == 9
    assert seen == sorted(seen) and seen[0] == 0 and .9 < seen[-1] <= 1
    assert any(0 < figure < .5 for figure in seen)


@pytest.mark.parametrize("language", ["English", "Ukrainian", "German", "Spanish", "French", "Polish"])
def test_three_bars_in_line_and_no_caption_cut(qapp, language):
    from app import i18n
    before = i18n.get_language()
    i18n.set_language(language)
    screen = AnalyzeScreen()
    try:
        screen.resize(1000, 800)
        screen._pipeline_state = "scanning_filesystem"
        screen._refresh_idle_telemetry()
        screen.show()
        qapp.processEvents()
        rows = [(screen._scan_label, screen._scan_bar), (screen._dup_label, screen._dup_bar),
                (screen._ai_label, screen._ai_bar)]
        at = [bar.mapTo(screen, bar.rect().topLeft()) for _, bar in rows]
        assert at[0].y() < at[1].y() < at[2].y()
        assert len({point.x() for point in at}) == len({bar.width() for _, bar in rows}) == 1
        assert all(label.width() >= label.sizeHint().width() for label, _ in rows)
        value = screen._dup_prog_lbl
        for text in ("Paused", "Skipped", "Stopped", "Not run", "100%"):
            value.setText(i18n.tr(text))
            assert value.sizeHint().width() <= value.width(), (language, text)
    finally:
        i18n.set_language(before)
        screen.deleteLater()
        qapp.processEvents()
