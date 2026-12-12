"""A recycle success now means a per-item receipt, not aggregate bin growth.

Another process can change the bin during cleanup. Its total size must not
override the native receipt and falsely accuse Podbye of permanent deletion.
Historical not_recycled records remain displayable.
"""
import os

import pytest

from app.services import cleanup_engine as ce
from tests.cleanup_plan import isolated_disk, run_cleanup, synthetic_temp, worker_for


BIG = 256 * 1024**2 + 1  # Just above the former global-verification threshold.
SMALL = 1024


@pytest.fixture(autouse=True)
def known_policy(monkeypatch):
    isolated_disk(monkeypatch)


@pytest.fixture
def bin_queries(monkeypatch):
    """Count how often the Recycle Bin is measured, and answer with a size."""
    state = {"bin": 5_000_000_000, "queries": 0}

    def _bin_size_for(path):
        state["queries"] += 1
        return state["bin"]

    monkeypatch.setattr(ce, "_bin_size_for", _bin_size_for)
    return state


def _make(tmp_path, name, size):
    p = tmp_path / name
    p.write_bytes(b"0" * min(size, 4096))
    return str(p), size


def _simulate_size(monkeypatch, path, size):
    # S1 records the logical size of each file. Simulate a large observation
    # on the specific fixture without allocating hundreds of MiB on the host.
    getsize = os.path.getsize
    monkeypatch.setattr(os.path, "getsize", lambda p: size if p == path else getsize(p))


def test_a_large_item_the_bin_absorbed_is_reported_as_recycled(tmp_path, bin_queries, monkeypatch):
    path, size = _make(tmp_path, "big.bin", BIG)
    _simulate_size(monkeypatch, path, size)

    def _recycle_one(p):
        os.remove(p)
        bin_queries["bin"] += size          # the bin absorbed it
        return None
    monkeypatch.setattr(ce, "_recycle_one", _recycle_one)

    result = run_cleanup(worker_for([path]))
    assert result.succeeded == [path]
    assert result.bytes_by_path == {path: size}
    assert result.not_recycled == []


def test_a_confirmed_receipt_is_not_overruled_by_another_bins_activity(tmp_path, bin_queries, monkeypatch):
    path, size = _make(tmp_path, "huge.bin", BIG)
    _simulate_size(monkeypatch, path, size)

    def _recycle_one(p):
        os.remove(p)
        return None  # The modern API only returns None with a recycle receipt.
    monkeypatch.setattr(ce, "_recycle_one", _recycle_one)

    result = run_cleanup(worker_for([path]))
    assert result.succeeded == [path]
    assert result.bytes_by_path == {path: size}
    assert result.not_recycled == []
    assert bin_queries["queries"] >= 1  # Preflight only. No growth is required.


def test_small_items_also_recheck_the_remaining_budget(tmp_path, bin_queries, monkeypatch):
    """Every file counts toward the quota, even if individually small."""
    paths = []
    for i in range(5):
        p, _ = _make(tmp_path, f"small{i}.dat", SMALL)
        paths.append(p)
    monkeypatch.setattr(ce, "_recycle_one", lambda p: (os.remove(p), None)[1])

    result = run_cleanup(worker_for(paths))
    assert len(result.succeeded) == 5
    assert result.not_recycled == []
    assert bin_queries["queries"] >= len(paths)


def test_an_unavailable_bin_api_is_not_read_as_permanent_deletion(tmp_path, monkeypatch):
    path, size = _make(tmp_path, "big.bin", BIG)
    _simulate_size(monkeypatch, path, size)
    monkeypatch.setattr(ce, "_recycle_one", lambda p: pytest.fail("missing quota measurement"))
    monkeypatch.setattr(ce, "_bin_size_for", lambda p: None)

    result = run_cleanup(worker_for([path]))
    assert result.skipped_not_recyclable == {path: "policy_unknown"}
    assert not result.succeeded and not result.permanent_candidates
    assert result.not_recycled == [] and os.path.exists(path)


@pytest.mark.parametrize("status,expected", [(None, None), ((0, 0), 0), ((42, 1), 42)])
def test_bin_size_distinguishes_empty_from_failed_query(monkeypatch, status, expected):
    from app.services import recycle_bin

    monkeypatch.setattr(recycle_bin, "measured_bin_status", lambda drive=None: status)
    assert ce._bin_size_for("C:/some/path") == expected


def test_the_worker_uses_receipts_instead_of_global_bin_growth(tmp_path, monkeypatch):
    path, size = _make(tmp_path, "huge.bin", BIG)
    _simulate_size(monkeypatch, path, size)
    monkeypatch.setattr(ce, "_recycle_one", lambda p: (os.remove(p), None)[1])
    monkeypatch.setattr(ce, "_bin_size_for", lambda p: 1_000_000)

    worker = worker_for([path])
    captured = []
    worker.finished.connect(captured.append)
    worker.run()                      # run() directly — no thread needed

    assert captured, "worker did not emit a result"
    assert captured[0].succeeded == [path]
    assert captured[0].not_recycled == []


def test_permanent_delete_mode_is_untouched_by_verification(tmp_path, monkeypatch):
    """Nothing to verify when the user asked for a permanent delete."""
    path, _ = _make(tmp_path, "big.tmp", BIG)
    synthetic_temp(monkeypatch, [path])

    called = []
    monkeypatch.setattr(ce, "_bin_size_for", lambda p: called.append(p) or 0)

    monkeypatch.setattr(ce, "_refuses_to_recycle", lambda *_: "bin_disabled")
    captured = []
    recycle = worker_for([path], temp=True)
    recycle.finished.connect(captured.append)
    recycle.run()
    worker = ce.CleanupWorker.for_permanent_retry(captured[0].permanent_candidates,
                                                  session_is_current=lambda: True)
    captured = []
    worker.finished.connect(captured.append)
    worker.run()

    assert captured[0].succeeded == [path]
    assert captured[0].not_recycled == [path]
    assert called == [], "the bin was queried for a permanent delete"


def test_the_summary_stops_promising_recoverability_when_something_was_not(qapp):
    """The warning and the summary must not contradict each other.

    The result panel prints a per-batch warning *and* a closing assessment.
    The assessment is built from counts alone, so it happily appended "anything
    that was cleaned remains recoverable in the Recycle Bin" directly under a
    line saying an item had been permanently deleted.
    """
    from app.services.cleanup_result_classifier import assess_cleanup_counts

    counts = dict(succeeded_count=2, in_use_count=0, failed_count=0,
                  skipped_count=0, category_label="Selected items")

    everything_recoverable = assess_cleanup_counts(**counts).explanation_text
    assert "remains recoverable" in everything_recoverable

    partly_permanent = assess_cleanup_counts(
        **counts, all_recoverable=False).explanation_text
    assert "remains recoverable" not in partly_permanent
    assert "permanently" in partly_permanent


def test_the_dialog_passes_the_flag_through(tmp_path, qapp, monkeypatch):
    """End-to-end: a not_recycled result must reach the assessment."""
    from app.screens.cleanup_dialog import CleanupConfirmDialog

    items = [dict(path="C:/x/models", name="models", entity_type="ai_models",
                  category="AI / ML", risk="Review", size_bytes=41_000_000_000,
                  size="38.2 GB", is_dir=True, reason="AI/ML model storage")]
    result = ce.CleanupResult()
    result.succeeded = ["C:/x/models", "C:/x/cache"]
    result.not_recycled = ["C:/x/models"]
    result.total_bytes_freed = 41_000_000_000

    dlg = CleanupConfirmDialog(items)
    dlg._present_as_progress()
    dlg._on_finished(result)
    text = dlg._result_lbl.text()

    assert "cannot be restored" in text, "the permanent-deletion warning is missing"
    assert "remains recoverable" not in text, (
        "the summary still promises full recoverability under the warning"
    )
    dlg.deleteLater()
