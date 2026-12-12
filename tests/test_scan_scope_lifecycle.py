"""Session evidence is immutable, bounded and never a grant to delete."""
import json
import time

import pytest

from app.state import session_store
from app.state.result_freshness import (
    OUTDATED, STALE, STALE_AFTER_SECONDS, USABLE, cleanup_gate, saved_results_need_rescan,
)
from app.state.scan_state import ScanState
from tests.scan_fixture import completed_scan


def _snapshot(tmp_path):
    path = tmp_path / "a.txt"
    path.write_bytes(b"original")
    state = completed_scan(path)
    state.add_skipped_entries([{"path": str(tmp_path / "hidden")}])
    return json.loads(json.dumps(state._build_snapshot("completed")))


def test_scope_survives_large_json_without_rebuilding_from_disk(tmp_path, monkeypatch):
    data = _snapshot(tmp_path)
    path = tmp_path / "a.txt"
    original = bytes.fromhex(data["findings"][0]["scan_token"])
    assert session_store.save_session(data)
    path.write_bytes(b"replacement")
    monkeypatch.setattr(session_store, "_SKIP_FINDINGS_ABOVE_BYTES", 1)
    assert session_store.compact_oversized_sessions(time.time() + 7200)[0] == 0
    state = ScanState()
    state.restore_saved_results(session_store.load_session())
    assert state.cleanup_scan_scope() == {str(path): original, str(tmp_path / "hidden"): None}
    assert cleanup_gate(state) == USABLE
    assert cleanup_gate(state, now=state.start_time + STALE_AFTER_SECONDS + 1) == STALE
    summary = session_store.load_session_summary()
    assert not saved_results_need_rescan(session_store.saved_classifier_version(summary))
    assert session_store.saved_classifier_version(dict(summary, scope_version=True)) is None
    assert not session_store.has_scan_scope(dict(data, scanned_count=True))


@pytest.mark.parametrize("bad", [
    {"classifier_version": None}, {"classifier_version": 3}, {"classifier_version": 4},
    {"classifier_version": "5"}, {"source_classifier_version": 4},
    {"source_classifier_version": None}, {"scope_version": 2}, {"scope_version": True},
    {"scope_digest": None}, {"scan_error": "read failed"}, {"scan_frontier": ["T:/"]},
    {"findings_omitted": True}, {"summary_only": True}, {"status": "stopped"},
    {"scanned_count": 2}, {"skipped_paths": []}, {"skipped_paths": 4}, {"start_time": 0},
])
def test_unknown_or_incomplete_snapshot_remains_view_only(tmp_path, bad):
    data = dict(_snapshot(tmp_path), **bad)
    state = ScanState()
    state.restore_saved_results(data)
    assert state.total_count == 1
    assert not state.cleanup_guard()()
    assert state.cleanup_scan_scope() == {}
    assert cleanup_gate(state) == OUTDATED
    record = session_store._build_history_record(data)
    assert saved_results_need_rescan(session_store.saved_classifier_version(record))
    assert cleanup_gate(object()) == OUTDATED


@pytest.mark.parametrize("stamp", [None, "", "a", "zz" * 32, "ff" * 32])
def test_damaged_stamp_cannot_be_repaired_by_resaving(tmp_path, stamp):
    data = _snapshot(tmp_path)
    data["findings"][0]["scan_token"] = stamp
    state = ScanState()
    state.restore_saved_results(data)
    assert cleanup_gate(state) == OUTDATED
    assert not session_store.has_scan_scope(state._build_snapshot("completed"))


def test_resuming_cannot_promote_old_observations(tmp_path):
    state = ScanState()
    state.restore_saved_results(_snapshot(tmp_path))
    prior = state.cleanup_guard()
    assert prior()
    state._run_mode = "resume"
    state.set_running(True, str(tmp_path))
    assert state.cleanup_busy and not prior()
    state.set_running(False)
    assert cleanup_gate(state) == OUTDATED
    assert not session_store.has_scan_scope(state._build_snapshot("completed"))


def test_mutations_and_duplicate_checks_invalidate_pending_guards(tmp_path):
    files = [tmp_path / name for name in ("a", "b")]
    for path in files:
        path.write_bytes(b"abc")
    state = completed_scan(*files)
    owner = state.session_context
    guard = state.cleanup_guard()
    assert guard()
    state.mark_duplicate_detection(True)
    assert not guard() and not state.cleanup_guard()()
    state.mark_duplicate_detection(False)
    assert not guard()
    ready = state.cleanup_guard()
    assert ready()
    events = []
    state.cleanup_applied.connect(lambda: events.append(state.total_size))
    state.remove_entities_by_path({str(files[0])}, {str(files[0]): 3})
    assert events == [3]
    assert not ready() and state.session_context == owner
    assert list(state.cleanup_scan_scope()) == [str(files[1])]
    followup = state.cleanup_guard()
    assert followup()
    state.invalidate_cleanup_scope()
    assert not followup() and state.cleanup_scan_scope() == {}
    assert events == [3, 3]


def test_restore_replaces_prior_observations_and_cancel_invalidates_scope(tmp_path):
    other = tmp_path / "other"
    other.write_bytes(b"test")
    state = completed_scan(other)
    guard = state.cleanup_guard()
    state.restore_from_session(_snapshot(tmp_path))
    assert not guard()
    assert str(other) not in state.cleanup_scan_scope()
    assert cleanup_gate(state) == USABLE
    state.mark_duplicate_detection(True)
    state.mark_duplicate_detection(False, cancelled=True)
    assert cleanup_gate(state) == OUTDATED
    assert not session_store.has_scan_scope(state._build_snapshot("completed"))


def test_excluded_subtree_does_not_disable_unrelated_verified_file(tmp_path):
    other = tmp_path / "other"
    other.write_bytes(b"test")
    excluded = tmp_path / ".git"
    excluded.mkdir()
    state = completed_scan(other, excluded)
    restored = ScanState()
    restored.restore_saved_results(state._build_snapshot("completed"))
    assert cleanup_gate(restored) == USABLE
    assert restored.cleanup_scan_scope()[str(other)]
    assert restored.cleanup_scan_scope()[str(excluded)] is None


def test_compact_save_preserves_live_scope_only(tmp_path, monkeypatch):
    import app.state.scan_state as module
    monkeypatch.setattr(module, "_LARGE_SCAN_THRESHOLD", 1)
    (tmp_path / "file").write_bytes(b"one")
    state = completed_scan(tmp_path)
    data = state._build_snapshot("completed")
    assert data["findings_omitted"] and not data["findings"]
    assert len(state.cleanup_scan_scope()) == 2
    restored = ScanState()
    restored.restore_saved_results(data)
    assert restored.cleanup_scan_scope() == {}
    assert cleanup_gate(restored) == OUTDATED


def test_policy_and_windows_codes_preserved_separately():
    from app.services.cleanup_engine import CleanupResult
    result = CleanupResult()
    result.policy_codes_by_path = {"T:/locked": "busy"}
    result.error_codes_by_path = {"T:/locked": 32}
    assert session_store.save_cleanup_record("quick_cleanup", [], result, "recycle_bin", run_id="run1")
    record = session_store.load_cleanup_records()[0]
    assert record["run_id"] == "run1"
    assert record["outcomes"]["policy_codes_by_path"] == result.policy_codes_by_path
    assert record["outcomes"]["error_codes_by_path"] == result.error_codes_by_path
