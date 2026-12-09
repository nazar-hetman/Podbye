"""Lifetime cleanup figures: recycled and permanently deleted bytes are
reported apart, an operation that removed nothing is not a cleanup, a
permanent follow-up is not a second cleanup, and nothing is counted twice."""
from app.services.cleanup_engine import CleanupResult, merge_permanent_followup
from app.state.session_store import (
    cleanup_totals, load_cleanup_records, new_cleanup_record_id, save_cleanup_record,
)


def result(succeeded=(), sizes=None, not_recycled=(), refused=None):
    r = CleanupResult()
    r.succeeded = list(succeeded)
    r.bytes_by_path = dict(sizes or {})
    r.total_bytes_freed = sum(r.bytes_by_path.get(p, 0) for p in r.succeeded)
    r.not_recycled = list(not_recycled)
    r.skipped_not_recyclable = dict(refused or {})
    return r


def items(*paths):
    return [{"path": p, "name": p, "size": 1} for p in paths]


def test_recycled_and_permanent_are_split_and_followup_is_not_another_cleanup():
    parent = new_cleanup_record_id()
    save_cleanup_record("s1", items("a", "big"),
                        result(["a"], {"a": 100}, refused={"big": "too_large"}),
                        "recycle_bin", record_id=parent)
    save_cleanup_record("s1", items("big"), result(["big"], {"big": 5000}),
                        "permanent", follow_up_of=parent)
    totals = cleanup_totals()
    assert totals["recycled_bytes"] == 100 and totals["recycled_items"] == 1
    assert totals["permanent_bytes"] == 5000 and totals["permanent_items"] == 1
    assert totals["cleaned_bytes"] == 5100 and totals["cleaned_items"] == 2
    assert totals["cleanups"] == 1
    assert totals["records"] == 2


def test_followup_of_a_run_that_removed_nothing_counts_once():
    parent = new_cleanup_record_id()
    save_cleanup_record("s1", items("big"), result(refused={"big": "too_large"}),
                        "recycle_bin", record_id=parent)
    save_cleanup_record("s1", items("big"), result(["big"], {"big": 7}),
                        "permanent", follow_up_of=parent)
    assert cleanup_totals()["cleanups"] == 1


def test_operations_that_removed_nothing_are_not_cleanups():
    save_cleanup_record("s1", items("x"), result(), "recycle_bin")
    totals = cleanup_totals()
    assert totals["cleanups"] == 0 and totals["cleaned_bytes"] == 0
    assert totals["records"] == 1          # still in History


def test_removed_without_recycling_is_not_reported_as_recycled():
    save_cleanup_record("s1", items("a", "b"),
                        result(["a", "b"], {"a": 10, "b": 30}, not_recycled=["b"]),
                        "recycle_bin")
    totals = cleanup_totals()
    assert (totals["recycled_bytes"], totals["permanent_bytes"]) == (10, 30)
    assert totals["cleaned_items"] == 2


def test_legacy_record_is_attributed_to_its_mode_without_estimates():
    legacy = [{"mode": "recycle_bin", "total_bytes_freed": 42, "succeeded_count": 3},
              {"mode": "permanent", "total_bytes_freed": 8, "succeeded_count": 1}]
    totals = cleanup_totals(legacy)
    assert (totals["recycled_bytes"], totals["permanent_bytes"]) == (42, 8)
    assert totals["cleanups"] == 2


def test_every_record_stays_readable():
    for i in range(30):
        save_cleanup_record("s1", items(str(i)), result([str(i)], {str(i): 1}), "recycle_bin")
    assert len(load_cleanup_records()) == 30


def test_merged_followup_does_not_double_count():
    first = result(["a"], {"a": 100}, refused={"big": "too_large"})
    follow = result(["big"], {"big": 5000})
    merged = merge_permanent_followup(first, follow)
    assert merged.succeeded.count("big") == 1 and merged.succeeded.count("a") == 1
    assert "big" not in merged.skipped_not_recyclable
    assert first.succeeded == ["a"]        # the original receipt is unchanged
