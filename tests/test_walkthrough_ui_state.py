"""Reproduce completed-result UI regressions with isolated synthetic state."""
import time

import pytest
from PySide6.QtGui import QFontMetrics

from app.screens import quick_cleanup as qc
from app.screens.analyze import AnalyzeScreen
from app.screens.findings_dashboard import CategoryDetailView
from app.services.cleanup_engine import CleanupResult
from app.services.quick_cleanup_detector import QuickCleanupCategory


def entity(path="T:/fixture", **extra):
    return dict(path=path, name="fixture", risk="Review", category="Documents",
                size_bytes=100, size="100 B", entity_type="document_folder",
                file_count=1, ai_status="none", **extra)


def test_completed_quick_cleanup_survives_bin_notification(qapp, monkeypatch):
    monkeypatch.setattr("app.services.recycle_bin.recycle_bin_status", lambda: (0, 0))
    screen = qc.QuickCleanupScreen()
    try:
        screen._on_category_found(QuickCleanupCategory(
            key="user_temp", label="Temp Files", subtitle="fixture",
            paths=["T:/a", "T:/b"], file_count=7656, size_bytes=1100))
        screen._state = qc._READY
        screen._cleaning_plan = [(row, row.category) for row in screen._rows]
        screen._cleanup_start_time = time.monotonic()
        screen._on_cleanup_done(CleanupResult(
            succeeded=["T:/a"], failed=["T:/b"], total_bytes_freed=634,
            bytes_by_path={"T:/a": 634}))
        screen._on_bin_emptied(True, "fixture notification only")
        assert screen._total_num.text() == "634"
        assert screen._info_rows["items"].text() == "1"
        assert screen._sel_badge.isHidden()
        assert "ready" not in screen._cat_summary_lbl.text()
        assert "0 files still in use" not in screen._subtitle_lbl.text()
    finally:
        screen.deleteLater()


def test_quick_cleanup_attributes_expanded_child_results_to_category():
    cat = QuickCleanupCategory(key="user_temp", label="Temp Files", subtitle="fixture",
                               paths=["T:/Temp/folder"], file_count=2, size_bytes=100)
    result = CleanupResult(succeeded=["T:/Temp/folder/a"], skipped_kept=["T:/Temp/folder/b"],
                           bytes_by_path={"T:/Temp/folder/a": 64}, total_bytes_freed=64)
    [(_, moved, assessment)] = qc.category_outcomes([cat], result)
    assert moved == 64 and assessment.succeeded_count == 1
    assert {i["path"]: i["size"] for i in qc.history_items([cat], result)} == {
        "T:/Temp/folder/a": 64, "T:/Temp/folder/b": 0}


def test_empty_search_updates_select_all_without_clearing_hidden_selection(qapp):
    view = CategoryDetailView()
    try:
        view.set_category("Documents", [entity()])
        view._apply_check(0, True)  # explicit selection of the Review row
        view._search.setText("no-such-item")
        view._apply_search_now()
        assert view._proxy.rowCount() == 0
        assert view._btn_select_all.text() != "Select all 1"
        assert not view._btn_select_all.isEnabled()
        assert len(view._model.checked_entities()) == 1
    finally:
        view.deleteLater()


def test_completed_stages_survive_mode_round_trip(qapp):
    screen = AnalyzeScreen()
    try:
        screen._pipeline_state = "complete"
        screen._filesystem_complete = screen._grouping_complete = screen._ai_complete = True
        for index, chip in enumerate(screen._chips):
            chip.set_state("done", str(index + 10))
        before = [(c._state, c._metric.text()) for c in screen._chips]
        screen._mode_combo.setCurrentIndex(screen._mode_combo.findData("all"))
        screen._mode_combo.setCurrentIndex(screen._mode_combo.findData("smart"))
        assert [(c._state, c._metric.text()) for c in screen._chips] == before
    finally:
        screen.deleteLater()


def test_recreated_analyze_restores_completed_session_stages(qapp):
    from app.state.scan_state import ScanState
    from app.models.finding import Finding
    state = ScanState()
    state._findings = [Finding(path="T:/fixture.txt", name="fixture.txt", extension=".txt",
                               is_dir=False, size_bytes=100, modified=0, accessed=0, parent="T:/")]
    state._current_phase = "complete"
    state._scan_mode = "all"
    screen = AnalyzeScreen(scan_state=state)
    screen.set_scan_state(state)
    try:
        assert screen._pipeline_state == "complete"
        assert screen._chip_keys == ["paths", "scan", "risk", "ai"]
        assert all(c._state == "done" for c in screen._chips[:3])
        assert screen._chips[3]._metric.text().strip() == "Not run"
        assert not screen._count_lbl.isHidden()
        assert screen._count_lbl.text() == "1"
        assert screen._scan_bar.value() == 100
    finally:
        screen.deleteLater()


@pytest.mark.parametrize("width", [1100, 1442])
def test_large_counter_fits_after_styles_are_polished(qapp, width):
    from app.fonts import load_fonts
    from app.themes.theme_manager import build_qss
    load_fonts()
    previous = qapp.styleSheet()
    qapp.setStyleSheet(build_qss("forest"))
    screen = AnalyzeScreen()
    try:
        screen.resize(width, 800)
        screen._pipeline_state = "complete"
        screen._refresh_idle_telemetry()
        screen._count_lbl.setText("4,907,988")
        for chip in screen._chips:
            chip.set_state("done", "4,907,988 grouped results")
        screen.show()
        qapp.processEvents()
        label = screen._count_lbl
        assert label.contentsRect().width() >= QFontMetrics(label.font()).horizontalAdvance(label.text())
    finally:
        screen.deleteLater()
        qapp.setStyleSheet(previous)


@pytest.mark.parametrize("status", ["failed", "cancelled", "ready"])
def test_grouped_inspector_receives_terminal_ai_status_with_windows_paths(qapp, status):
    view = CategoryDetailView()
    view._app_index_cache = {}
    paths = [r"C:\Users\fixture\AppData\Local\Example",
             r"C:\Users\fixture\AppData\Roaming\Example"]
    rows = [dict(path=p, name="Example", risk="Protected", category="System",
                 entity_type="protected_system", size_bytes=100, file_count=1,
                 ai_status="none") for p in paths]
    try:
        view.set_category("System", rows)
        panel = view._detail_widget
        assert panel._current_entity.get("is_group"), "fixture must exercise a grouped header"
        path = panel._current_path
        original = next(e for e in rows if e["path"].replace("\\", "/").lower() == path.replace("\\", "/").lower())
        panel._ask_ai_cb = lambda *_: None
        panel._on_ask_ai_clicked()
        view.update_entity({**original, "ai_status": status, "ai_error": "fixture offline",
                            "ai_explanation": "fixture answer" if status == "ready" else ""})
        assert panel._ai_state_badge.text() != "Analyzing"
        assert panel._ai_ask_btn.isEnabled() and not panel._ai_ask_btn.isHidden()
        if status == "failed":
            assert "fixture offline" in panel._ai_content_lbl.text()
    finally:
        view.deleteLater()


@pytest.mark.parametrize("width", [900, 1240])
def test_analyze_controls_and_stages_fit_the_main_window_content_width(qapp, width):
    screen = AnalyzeScreen()
    try:
        screen._pipeline_state = "complete"
        screen._refresh_idle_telemetry()
        screen._count_lbl.setText("4,907,988")
        screen._sub.setText("Scan complete · 4,907,988 items · 2.5 TB")
        for chip in screen._chips:
            chip.set_state("done", "4,907,988 grouped results")
        screen.resize(width, 700)
        screen.show()
        qapp.processEvents()
        for widget in (screen._btn_scan, screen._mode_combo, screen._chips[-1]):
            assert widget.mapTo(screen, widget.rect().topRight()).x() < screen.width()
    finally:
        screen.deleteLater()
