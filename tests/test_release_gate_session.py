import time

from app.main import PodbyeWindow
from app.models.item_key import item_key
from app.screens.cleanup_dialog import CleanupConfirmDialog
from app.screens.settings import SettingsScreen
from app.services.cleanup_engine import CleanupWorker
from app.services.entity_detector import CLASSIFIER_VERSION
from app.state.scan_state import ScanState


def _session(root, size, mode, identity):
    return {"session_id": identity, "target": str(root), "scan_mode": mode,
            "classifier_version": CLASSIFIER_VERSION, "start_time": time.time(),
            "findings": [{"path": str(root / "shared.txt"), "name": "shared.txt",
                          "category": "Documents", "risk": "Review", "size_bytes": size}]}


def test_restore_rebinds_existing_analyze_and_findings(qapp, tmp_path, monkeypatch):
    monkeypatch.setattr(SettingsScreen, "_auto_test_connection", lambda self: None)
    monkeypatch.setattr(SettingsScreen, "_refresh_model_facts", lambda self: None)
    window = PodbyeWindow()
    try:
        findings = window._screens["Findings"]
        analyze = window._screens["Analyze"]
        first = _session(tmp_path / "first", 64, "smart", "first")
        second = _session(tmp_path / "second", 36, "all", "second")
        window._on_open_findings_requested(first)
        assert findings.open_category("Documents")
        category = findings._category_view
        old_row = category._model.get_entity(0)
        category._apply_check(0, True)
        category._inspect_trail.append(item_key(old_row))
        window._on_open_findings_requested(first)
        assert findings._current_view == "category"
        assert category._model.checked_entities()
        assert category._inspect_trail == [item_key(old_row)]
        window._navigate("History")
        window._on_open_findings_requested(second)
        assert findings._current_view == "dashboard"
        assert category._model.rowCount() == 0
        assert category._inspect_trail == []
        assert analyze._selected_folder == second["target"]
        assert analyze._current_scan_mode() == "all"
        assert analyze._scan_bar.value() == 100
        assert "36 B" in analyze._sub.text()
        assert findings.open_category("Documents")
        assert category._model.checked_entities() == []
        assert category._run_cleanup([old_row]) is False
    finally:
        window.close()


def test_restored_summary_renders_saved_raw_count_without_rows(qapp):
    from app.screens.analyze import AnalyzeScreen

    state = ScanState()
    screen = AnalyzeScreen()
    try:
        screen.set_scan_state(state)
        state.restore_saved_results({"session_id": "summary", "target": "All drives",
                                     "findings_omitted": True, "scanned_count": 4_907_988,
                                     "total_size": 2_500_000_000_000})
        assert state.total_count == 0
        assert screen._count_lbl.text() == "4,907,988"
        assert "4,907,988" in screen._chips[0]._metric.text()
        assert "4,907,988" in screen._pf_count.text()
    finally:
        # Deleted by Qt rather than left for Python's cycle collector: the
        # screen and its scan state hold each other, and collecting that
        # cycle later, inside another test, was a native crash.
        screen.deleteLater()


def test_confirmation_rejects_an_old_plan_even_after_returning_to_its_session(qapp, tmp_path):
    state = ScanState()
    first = _session(tmp_path / "first", 64, "all", "first")
    second = _session(tmp_path / "second", 36, "all", "second")
    state.restore_saved_results(first)
    dialog = CleanupConfirmDialog(state.findings_as_dicts(), scan_state=state)
    state.restore_saved_results(second)
    state.restore_saved_results(first)
    dialog._on_confirm()
    assert dialog._worker is None


def test_cleanup_checks_identity_again_after_preflight(qapp, tmp_path, monkeypatch):
    target = tmp_path / "remove.tmp"
    target.write_bytes(b"1234")
    state = ScanState()
    state.restore_saved_results(_session(tmp_path, 4, "all", "first"))
    context = state.session_context

    def replace_session(*_):
        state.restore_saved_results(_session(tmp_path, 4, "all", "second"))
        return ""

    native_calls = []
    monkeypatch.setattr("app.services.cleanup_engine._refuses_to_recycle", replace_session)
    monkeypatch.setattr("app.services.cleanup_engine._recycle_one", native_calls.append)
    worker = CleanupWorker([str(target)], session_is_current=lambda: state.session_context == context)
    results = []
    worker.finished.connect(results.append)
    worker.run()
    assert results[0].session_changed
    assert native_calls == []
    assert target.read_bytes() == b"1234"
