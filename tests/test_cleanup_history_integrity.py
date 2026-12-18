"""History round trips use isolated APPDATA and synthetic cleanup results."""
import json
from concurrent.futures import ThreadPoolExecutor

import pytest

from app.services.cleanup_engine import CleanupResult
from app.state import session_store as ss
from app.screens.history import _cleanup_status, _cleanup_assessment_for_history


def test_same_second_operations_have_distinct_records(monkeypatch):
    monkeypatch.setattr(ss.time, "time", lambda: 1700000000)
    for path in ("T:/first", "T:/second"):
        assert ss.save_cleanup_record("fixture", [], CleanupResult(succeeded=[path]), "recycle_bin")
    records = ss.load_cleanup_records()
    assert len(records) == 2
    assert ss.load_summary()["cleanup_sessions"] == 2


def test_partial_refusals_and_all_outcomes_round_trip():
    result = CleanupResult(succeeded=["T:/ok"], skipped_kept=["T:/keep"],
                           skipped_cloud=["T:/cloud"],
                           skipped_not_recyclable={"T:/large": "too_large"})
    assert ss.save_cleanup_record("fixture", [], result, "recycle_bin")
    record = ss.load_cleanup_detail(ss.load_cleanup_records()[0])
    assert record["result_state"] == "partial"
    assert record["skipped_kept_count"] == record["skipped_cloud_count"] == 1
    assert record["skipped_not_recyclable_count"] == 1
    assert record["outcomes"]["skipped_not_recyclable"] == {"T:/large": "too_large"}
    assert record["outcomes"]["succeeded"] == ["T:/ok"]
    assert _cleanup_status(record)[0] == "Partial"
    assert _cleanup_assessment_for_history(record).skipped_count == 3


def test_saving_does_not_modify_or_prune_existing_records(monkeypatch):
    root = ss.sessions_dir()
    root.mkdir(parents=True, exist_ok=True)
    original = {}
    for timestamp in range(11):
        path = root / f"cleanup_{timestamp}.json"
        path.write_text(json.dumps({"type": "cleanup", "timestamp": timestamp,
                                   "succeeded_count": 1}), encoding="utf-8")
        original[path] = path.read_bytes()
    assert ss.save_cleanup_record("fixture", [], CleanupResult(), "recycle_bin")
    assert all(path.exists() and path.read_bytes() == data for path, data in original.items())


@pytest.mark.parametrize("result,state", [
    (CleanupResult(succeeded=["ok"]), "success"),
    (CleanupResult(succeeded=["ok"], failed=["bad"]), "partial"),
    (CleanupResult(failed=["bad"]), "failed"),
    (CleanupResult(skipped_kept=["keep"]), "skipped"),
    (CleanupResult(skipped_cloud=["cloud"]), "skipped"),
    (CleanupResult(skipped_not_recyclable={"large": "too_large"}), "skipped"),
    (CleanupResult(succeeded=["ok"], skipped_protected=["protected"]), "partial"),
])
def test_outcome_states_and_path_details_survive_round_trip(result, state):
    result.errors_by_path = {"bad": "fixture error"}
    result.error_codes_by_path = {"bad": 5}
    result.bytes_by_path = {"ok": 1024} if result.succeeded else {}
    result.not_recycled = list(result.succeeded)
    assert ss.save_cleanup_record("fixture", [], result, "permanent")
    record = ss.load_cleanup_detail(ss.load_cleanup_records()[0])
    assert record["result_state"] == state
    for field in ("succeeded", "failed", "in_use", "skipped_protected", "skipped_kept",
                  "skipped_cloud", "skipped_not_recyclable", "not_recycled",
                  "bytes_by_path", "errors_by_path", "error_codes_by_path"):
        assert record["outcomes"][field] == getattr(result, field)


def test_concurrent_same_second_writes_retain_every_operation_and_summary(monkeypatch):
    monkeypatch.setattr(ss.time, "time", lambda: 1700000000)
    def save(index):
        return ss.save_cleanup_record("fixture", [], CleanupResult(
            succeeded=[f"T:/{index}"], total_bytes_freed=10), "recycle_bin")
    with ThreadPoolExecutor(max_workers=6) as pool:
        assert all(pool.map(save, range(20)))
    records = ss._load_all_cleanup_records()
    assert len(records) == len({record["record_id"] for record in records}) == 20
    assert len(ss.load_cleanup_records()) == 20      # every record stays reachable
    summary = ss.load_summary()
    assert summary["cleanup_sessions"] == summary["total_cleanup_items"] == 20
    assert summary["total_recovered_bytes"] == 200


def test_legacy_saved_verdict_and_unknown_outcomes_remain_compatible():
    record = dict(type="cleanup", timestamp=100, succeeded_count=2,
                  skipped_protected_count=1, result_state="success")
    path = ss._cleanup_record_path(100)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(record), encoding="utf-8")
    before = path.read_bytes()
    assert ss.load_cleanup_records() == [record]
    assert _cleanup_status(record)[0] == "Complete"
    assert _cleanup_assessment_for_history(record).state == "success"
    legacy_without_state = {key: value for key, value in record.items() if key != "result_state"}
    assert _cleanup_status(legacy_without_state)[0] == "Complete"
    assert path.read_bytes() == before


def test_skip_only_quick_cleanup_is_recorded():
    from types import SimpleNamespace
    from app.screens.quick_cleanup import QuickCleanupScreen
    result = CleanupResult(skipped_kept=["T:/kept"])
    QuickCleanupScreen._write_history(SimpleNamespace(_cleaning_plan=[]), result)
    assert ss.load_cleanup_detail(ss.load_cleanup_records()[0])["outcomes"]["skipped_kept"] == ["T:/kept"]


def test_skip_only_dialog_cleanup_is_recorded(qapp):
    from app.screens.cleanup_dialog import CleanupConfirmDialog
    dialog = CleanupConfirmDialog([dict(path="T:/kept", name="kept", size_bytes=1,
                                 risk="Review", category="Unknown", is_dir=False)])
    try:
        dialog._on_finished(CleanupResult(skipped_kept=["T:/kept"]))
        assert ss.load_cleanup_detail(ss.load_cleanup_records()[0])["outcomes"]["skipped_kept"] == ["T:/kept"]
    finally:
        dialog.close()
        dialog.deleteLater()


def test_failed_write_preserves_existing_history_and_reports_failure(monkeypatch):
    assert ss.save_cleanup_record("fixture", [], CleanupResult(succeeded=["ok"]), "recycle_bin")
    existing = {path: path.read_bytes() for path in ss.sessions_dir().glob("cleanup_*.json")}
    def fail_write(*_args, **_kwargs):
        raise OSError("fixture disk failure")
    monkeypatch.setattr(ss, "_write_json_atomic", fail_write)
    assert ss.save_cleanup_record("fixture", [], CleanupResult(failed=["bad"]), "recycle_bin") is False
    assert all(path.read_bytes() == data for path, data in existing.items())


def test_history_cleaned_preview_excludes_failed_and_skipped_items(qapp):
    from PySide6.QtWidgets import QLabel
    from app.screens.history import CleanupRecordDetail
    items = [dict(path=path, name=label, category=label, size=1)
             for path, label in (("ok", "Success category"), ("bad", "Failure category"),
                                 ("keep", "Kept category"))]
    assert ss.save_cleanup_record("fixture", items, CleanupResult(
        succeeded=["ok"], failed=["bad"], skipped_kept=["keep"]), "recycle_bin")
    panel = CleanupRecordDetail(ss.load_cleanup_records()[0])
    try:
        texts = " ".join(label.text() for label in panel.findChildren(QLabel))
        assert "▪ ok" in texts
        assert "▪ bad" not in texts and "▪ keep" not in texts
        assert "Keep" in texts
    finally:
        panel.deleteLater()
