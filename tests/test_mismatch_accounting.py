"""T5: result accounting and History persistence for identity mismatches.

A mismatch - the receipt's identity differed from the scan-approved
expectation, so a *different* file reached the Recycle Bin - is a subset of
both ``failed`` and ``unverified`` at every site that can produce one. It is
never success, never credited bytes, and the run stops. The new
``CleanupResult.mismatched`` bucket must survive the follow-up merge, be
persisted in the History record, and be treated as uncertain by Quick
Cleanup's per-category assessment. Older History records that lack the key
must keep loading unchanged.

Everything is mocked like the neighbouring accounting tests: the fake COM
layer queues the real sinks and the module-level injectable
``recycle_api._recycled_identity`` probe reports a different file ID for the
chosen paths. Nothing is ever actually deleted.
"""
import json

import pytest

# Import the real COM server modules while sys.modules is still clean; the
# same reason test_outcome_accounting.py does.
import win32com.server.policy  # noqa: F401
import win32com.server.exception  # noqa: F401

from app.services import cleanup_engine as engine
from app.services.cleanup_engine import CleanupResult
from tests.outcome_helpers import assert_outcome_accounting
# The mismatch-driving fixture and the worker-runner helper are reused from
# the modules that already define the pattern.
from tests.test_outcome_accounting import run
from tests.test_recycle_identity_rule import mismatch_on


@pytest.fixture
def files(tmp_path):
    paths = []
    for name in ("a", "b", "c"):
        file = tmp_path / name
        file.write_bytes(b"data")
        paths.append(str(file))
    return paths


def assert_mismatch_accounted(result, mismatched_paths):
    """The T5 invariant assert_outcome_accounting does not check itself."""
    mismatched = set(result.mismatched)
    assert mismatched == set(mismatched_paths)
    assert mismatched <= set(result.failed), "mismatched outside failed"
    assert mismatched <= set(result.unverified), "mismatched outside unverified"
    for path in mismatched:
        assert path not in result.succeeded
        assert result.bytes_by_path.get(path, 0) == 0


# ── Site 3: CleanupWorker.run()'s single-file recycle ──


def test_single_file_mismatch_is_never_success_and_stops_the_run(files, mismatch_on):
    mismatch_on.add(files[0])
    result = run(engine.CleanupWorker(files,
                                       approved_scope=engine.capture_cleanup_scope(files)))
    assert_mismatch_accounted(result, [files[0]])
    assert result.total_bytes_freed == 0
    assert result.unattempted == [files[1], files[2]]
    assert_outcome_accounting(result, files)


# ── Site 1: legacy move_to_recycle_bin ──


def test_legacy_recycle_mismatch_is_never_success_and_stops_the_run(files, mismatch_on):
    mismatch_on.add(files[0])
    result = engine.move_to_recycle_bin(files)
    assert_mismatch_accounted(result, [files[0]])
    assert result.total_bytes_freed == 0
    assert result.unattempted == [files[1], files[2]]
    assert_outcome_accounting(result, files)


# ── Site 2: _recycle_members, a folder chunk ──


def test_folder_member_mismatch_is_accounted_and_stops_the_folder(tmp_path, mismatch_on):
    root = tmp_path / "fixture"
    root.mkdir()
    members = []
    for name in ("a", "b", "c"):
        (root / name).write_bytes(name.encode())
        members.append(str(root / name))
    mismatch_on.add(members[1])
    result = run(engine.CleanupWorker([str(root)],
                                       approved_scope=engine.capture_cleanup_scope([str(root)])))
    assert_mismatch_accounted(result, [members[1]])
    # The member before the mismatch still succeeded and is the only credit;
    # the member after never started.
    assert result.succeeded == [members[0]]
    assert result.total_bytes_freed == 1  # members[0] is one byte ("a")
    assert result.unattempted == [members[2]]
    assert_outcome_accounting(result, members)


# ── The follow-up merge carries the bucket ──


def test_merge_permanent_followup_carries_mismatched():
    result = CleanupResult(mismatched=["a"], failed=["a"], unverified=["a"])
    followup = CleanupResult(mismatched=["b"], failed=["b"], unverified=["b"])
    merged = engine.merge_permanent_followup(result, followup)
    assert merged.mismatched == ["a", "b"]
    assert set(merged.mismatched) <= set(merged.failed)
    assert set(merged.mismatched) <= set(merged.unverified)


def test_merge_does_not_double_count_a_shared_mismatch():
    result = CleanupResult(mismatched=["a"], failed=["a"], unverified=["a"])
    followup = CleanupResult(mismatched=["a"], failed=["a"], unverified=["a"])
    merged = engine.merge_permanent_followup(result, followup)
    assert merged.mismatched == ["a"]


# ── History persistence ──


def _cleanup_result_with_mismatch():
    return CleanupResult(
        failed=["T:/fixture/a"], unverified=["T:/fixture/a"],
        mismatched=["T:/fixture/a"], errors_by_path={"T:/fixture/a": "identity mismatch"},
        unattempted=["T:/fixture/b"], total_bytes_freed=0, bytes_by_path={},
    )


def test_history_record_stores_mismatched():
    from app.state import session_store

    assert session_store.save_cleanup_record(
        "sess-1", [], _cleanup_result_with_mismatch(), "recycle_bin")
    records = session_store.load_cleanup_records()
    assert len(records) == 1
    outcomes = session_store.load_cleanup_detail(records[0])["outcomes"]
    assert outcomes["mismatched"] == ["T:/fixture/a"]
    # The existing buckets stayed consistent alongside it.
    assert outcomes["failed"] == ["T:/fixture/a"]
    assert outcomes["unverified"] == ["T:/fixture/a"]


def test_record_without_the_key_loads_as_before(tmp_path):
    """A History record written by an older version has no mismatched key."""
    from app.state import session_store

    sess_dir = session_store._sessions_dir()
    sess_dir.mkdir(parents=True, exist_ok=True)
    legacy = {
        "type": "cleanup", "record_id": "old-1", "created_at_ns": 1,
        "timestamp": 1, "session_id": "sess-0", "mode": "recycle_bin",
        "follow_up_of": "", "cancelled": False, "session_changed": False,
        "total_bytes_freed": 0, "succeeded_count": 0, "in_use_count": 0,
        "failed_count": 1, "skipped_protected_count": 0, "skipped_kept_count": 0,
        "skipped_cloud_count": 0, "skipped_not_recyclable_count": 0,
        "skipped_count": 0, "result_state": "failed", "items": [],
        "outcomes": {"failed": ["T:/fixture/a"], "unverified": ["T:/fixture/a"],
                     "unattempted": []},
        "errors_by_path": {},
    }
    (sess_dir / "cleanup_1_old-1.json").write_text(
        json.dumps(legacy), encoding="utf-8")

    records = session_store.load_cleanup_records()
    assert len(records) == 1
    outcomes = records[0]["outcomes"]
    # Readers use .get(), so the missing key simply is not there - and the
    # record's own contents load untouched.
    assert "mismatched" not in outcomes
    assert outcomes.get("mismatched", []) == []
    assert outcomes["failed"] == ["T:/fixture/a"]


# ── Quick Cleanup's per-category uncertain set ──


def _category_assessment(result):
    from app.screens import quick_cleanup as qc
    from app.services.quick_cleanup_detector import QuickCleanupCategory

    cat = QuickCleanupCategory(key="user_temp", label="Temp Files", subtitle="fixture",
                               paths=["T:/Temp/folder"], file_count=1, size_bytes=0)
    [(_, moved, assessment)] = qc.category_outcomes([cat], result)
    return moved, assessment


def test_category_outcomes_treats_a_mismatch_as_uncertain():
    from app.i18n import tr

    # Since T6 a mismatch has its own complete message rather than the
    # generic "could not confirm" sentence, which would contradict it.
    stop_wording = tr("Cleanup stopped. Windows moved a different file than the one "
                      "checked. Check the Recycle Bin before emptying it, restore "
                      "anything you need, then scan again.")
    # The engine never produces this shape (mismatched ⊆ unverified by
    # construction); it proves Quick Cleanup reads the mismatched bucket as
    # uncertain on its own, without relying on the subset.
    result = CleanupResult(failed=["T:/Temp/folder/a"], unverified=[],
                           mismatched=["T:/Temp/folder/a"], total_bytes_freed=0)
    moved, assessment = _category_assessment(result)
    assert moved == 0
    assert stop_wording in assessment.explanation_text


def test_category_outcomes_control_failed_without_mismatch_reads_differently():
    from app.i18n import tr

    result = CleanupResult(failed=["T:/Temp/folder/a"], unverified=[],
                           mismatched=[], total_bytes_freed=0)
    _, assessment = _category_assessment(result)
    # Same counts, different reading: the uncertain wording is reserved for
    # outcomes Podbye could not verify, and a plain failure is not one.
    assert assessment.failed_count == 1
    mismatch_wording = tr(
        "Cleanup stopped. Windows could not confirm recovery. "
        "Check the original location and the Recycle Bin, then scan again.")
    assert mismatch_wording not in assessment.explanation_text

# ── Mixed outcomes in one batch ──


def test_mismatch_beside_a_contradiction_keeps_both_outcomes_apart(tmp_path, mismatch_on,
                                                                  monkeypatch):
    # The first member confirms and is then contradicted (the batch's stop,
    # uncertain only); the second was already in flight and its clean receipt
    # reports a different file (a mismatch that is not the stop item). Each
    # keeps its own outcome and code; the third never started.
    from tests.test_outcome_accounting import _call, _ok, patch_com

    root = tmp_path / "fixture"
    root.mkdir()
    for name in ("a", "b", "c"):
        (root / name).write_bytes(name.encode())
    order = []

    def perform(items):
        order.extend(item.path for item, _ in items)
        (item_a, sink_a), (item_b, sink_b) = items[0], items[1]
        _ok(item_a, sink_a)
        _call(sink_b.PreDeleteItem, 0x80, item_b)
        _call(sink_a.PostDeleteItem, 0x80, item_a, -2147024864, None)
        _call(sink_b.PostDeleteItem, 0x80, item_b, 0x270008, item_b)

    patch_com(monkeypatch, perform)
    result_paths = [str(root)]
    mismatch_on.add(str(root / "b"))
    result = run(engine.CleanupWorker(result_paths,
                                       approved_scope=engine.capture_cleanup_scope(result_paths)))
    contradicted, wrong_file, untouched = order
    assert wrong_file == str(root / "b")
    assert set(result.unverified) == {contradicted, wrong_file}
    assert_mismatch_accounted(result, [wrong_file])
    assert result.error_codes_by_path == {contradicted: 0x80070020}
    assert not result.succeeded and result.total_bytes_freed == 0
    assert result.unattempted == [untouched]
    assert not result.permanent_candidates
    assert_outcome_accounting(result, order)
