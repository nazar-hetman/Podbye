"""Exercise local fixtures only. Never submit a real Shell operation."""
from contextlib import nullcontext

import pytest

from app.services import cleanup_engine as engine, recycle_bin
from app.state import session_store


def run(worker):
    results = []
    worker.finished.connect(results.append)
    worker.run()
    return results[0]


@pytest.fixture
def batch(tmp_path, monkeypatch):
    paths = []
    for name in ("oversize", "first", "uncertain", "last"):
        file = tmp_path / name
        file.write_bytes(b"data")
        paths.append(str(file))
    monkeypatch.setattr(engine, "_cloud_roots", lambda: {})
    monkeypatch.setattr(engine, "_refuses_to_recycle",
                        lambda p, _: "too_large" if p == paths[0] else "")
    monkeypatch.setattr(engine, "_recycle_one", lambda _: pytest.fail("unexpected submission"))
    return paths


@pytest.mark.parametrize("capacity,kind", [(0xffffffff, 4), (-1, 4), ("20", 1)])
def test_unverifiable_quota_cannot_authorize_recycling(monkeypatch, capacity, kind):
    import winreg

    monkeypatch.setattr(recycle_bin, "_volume_guid", lambda _: "{fixture}")
    monkeypatch.setattr(winreg, "OpenKey", lambda *_: nullcontext())
    monkeypatch.setattr(winreg, "QueryValueEx", lambda _, name:
                        (capacity, kind) if name == "MaxCapacity" else (0, winreg.REG_DWORD))
    assert recycle_bin.recycle_bin_policy("X:/fixture").refuses(1) == "policy_unknown"


@pytest.mark.parametrize("failure", ["missing", "exception", "abort"])
def test_unverified_shell_result_stops_batch_and_voids_retry(batch, monkeypatch, failure):
    import pythoncom
    from win32com.shell import shell
    from app.services import recycle_api

    submitted = []

    class Operation:
        def SetOperationFlags(self, flags):
            pass

        def DeleteItem(self, path, sink):
            self.path, self.sink = path, sink

        def PerformOperations(self):
            submitted.append(self.path)
            item = type("Item", (), {"GetDisplayName": lambda _, kind: self.path})()
            self.sink.PreDeleteItem(0x80, item)
            if self.path == batch[2] and failure == "exception":
                raise OSError("lost contact after submission")
            # A clean receipt carries an item whose path the identity check can
            # read; the fake moves nothing, so it still matches the approval.
            receipt = None if self.path == batch[2] else item
            self.sink.PostDeleteItem(0x80, None, 0, receipt)

        def GetAnyOperationsAborted(self):
            return self.path == batch[2] and failure == "abort"

    monkeypatch.setattr(pythoncom, "CoCreateInstance", lambda *_: Operation())
    monkeypatch.setattr(pythoncom, "WrapObject", lambda sink, *_: sink)
    monkeypatch.setattr(shell, "SHCreateItemFromParsingName", lambda path, *_: path)
    monkeypatch.setattr(engine, "_recycle_one", recycle_api.recycle_one)
    result = run(engine.CleanupWorker(batch, approved_scope=engine.capture_cleanup_scope(batch)))
    assert submitted == batch[1:3]
    assert result.succeeded == [batch[1]] and result.total_bytes_freed == 4
    assert result.failed == result.unverified == [batch[2]]
    assert result.unattempted == [batch[3]]
    assert not result.permanent_candidates and not result.not_recycled
    assert session_store.save_cleanup_record("test", [], result, "recycle_bin")
    record = session_store.load_cleanup_detail(session_store.load_cleanup_records()[0])
    assert record["outcomes"]["unverified"] == [batch[2]]
    assert record["result_state"] == "partial"


def test_unknown_cloud_state_fails_closed(batch, monkeypatch):
    monkeypatch.setattr(engine, "_cloud_roots", lambda: None)
    result = run(engine.CleanupWorker(batch, approved_scope=engine.capture_cleanup_scope(batch)))
    assert result.failed == batch
    assert not result.skipped_not_recyclable and not result.permanent_candidates


def test_cancel_during_duplicate_comparison_cannot_start_recycling(batch, monkeypatch):
    paths = batch[1:2]
    worker = engine.CleanupWorker(paths, approved_scope=engine.capture_cleanup_scope(paths),
                                  selection_scopes=[dict(entity_type="duplicate_group",
                                  path=batch[2], removable_duplicate_paths=paths, risk="Review")])
    monkeypatch.setattr(engine, "_duplicate_keeper_problem", lambda *_: worker.cancel() or "")
    result = run(worker)
    assert result.cancelled and result.unattempted == paths
    assert not result.failed


def test_retry_replaces_refusal_and_preserves_interruption():
    first = engine.CleanupResult(skipped_not_recyclable={"a": "too_large", "b": "too_large"})
    second = engine.CleanupResult(failed=["a"], session_changed=True, unattempted=["b"])
    merged = engine.merge_permanent_followup(first, second)
    assert merged.session_changed and merged.unattempted == ["b"]
    assert merged.failed == ["a"] and not merged.skipped_not_recyclable
    assert len(first.skipped_not_recyclable) == 2


def test_uncertain_and_unattempted_items_are_never_shown_as_clean(batch):
    from app.screens.quick_cleanup import category_outcomes
    from app.screens.history import _cleanup_assessment_for_history
    from app.services.quick_cleanup_detector import QuickCleanupCategory

    categories = [QuickCleanupCategory("browser_cache", "Browser", "", batch[1:3], 8, 2),
                  QuickCleanupCategory("user_temp", "Temp", "", batch[3:], 4, 1)]
    result = engine.CleanupResult(succeeded=batch[1:2], failed=batch[2:3], unverified=batch[2:3],
                                  unattempted=batch[3:], bytes_by_path={batch[1]: 4},
                                  total_bytes_freed=4)
    first, last = category_outcomes(categories, result)
    assert first[1] == 4 and first[2].state == "partial"
    assert "could not confirm recovery" in first[2].explanation_text
    assert last[2].state == "skipped" and last[2].breakdown_label == "Not attempted"
    assert session_store.save_cleanup_record("test", [], result, "recycle_bin")
    saved = _cleanup_assessment_for_history(session_store.load_cleanup_records()[0])
    assert "could not confirm recovery" in saved.explanation_text


def test_legacy_helper_respects_cloud_and_nested_keep(batch, monkeypatch):
    from pathlib import Path
    from app.services.keep_list import keep

    parent = str(Path(batch[1]).parent)
    assert keep(batch[1])
    monkeypatch.setattr(engine, "_cloud_roots", lambda: {Path(batch[3]).as_posix().lower(): "Box"})
    result = engine.move_to_recycle_bin([parent, batch[3]])
    assert result.skipped_kept == [parent] and result.skipped_cloud == batch[3:]


def test_cancelled_capture_never_authorizes_even_completed_entries(batch):
    scope = engine.capture_cleanup_scope(batch[1:])
    scope.cancelled = True
    result = run(engine.CleanupWorker(batch[1:], approved_scope=scope))
    assert result.cancelled and result.unattempted == batch[1:]
    assert not result.succeeded and not result.permanent_candidates


@pytest.mark.parametrize("folder", [True, False])
def test_other_selection_cannot_remove_a_duplicate_keeper(tmp_path, batch, monkeypatch, folder):
    saved = tmp_path / "saved"
    saved.mkdir()
    keeper = saved / "copy"
    keeper.write_bytes(b"data")
    other = str(saved if folder else keeper)
    extra = batch[1]
    chosen = [extra, other]
    scopes = [dict(entity_type="duplicate_group", path=str(keeper), risk="Review",
                   removable_duplicate_paths=[extra]),
              dict(path=other, risk="Review", is_dir=folder)]
    sent = []
    monkeypatch.setattr(engine, "_recycle_one", lambda p, *_: sent.append(p))
    result = run(engine.CleanupWorker(chosen, selection_scopes=scopes,
                                      approved_scope=engine.capture_cleanup_scope(chosen)))
    assert sent == [extra]
    assert result.failed == [other] and other not in result.permanent_candidates


def test_policy_refusal_and_recent_temp_do_not_count_one_path_twice(batch):
    scope = engine.capture_cleanup_scope(batch[:1])
    result = run(engine.CleanupWorker(batch[:1], approved_scope=scope, temp_paths=batch[:1]))
    assert result.failed == batch[:1] and not result.skipped_not_recyclable
    assert not result.permanent_candidates
