"""Choosing the Recycle Bin is not consent to permanent deletion.

The quota is per volume. Unverified policies must never lead to
permanent retry candidates.
"""
import os

import pytest

from app.services import cleanup_engine
from app.services.cleanup_engine import CleanupResult, CleanupWorker
from app.services.recycle_bin import RecyclePolicy
from tests.cleanup_plan import isolated_disk, run_cleanup as _run, synthetic_temp, worker_for

GB = 1024 ** 3


@pytest.fixture
def victim(tmp_path):
    target = tmp_path / "big.tmp"
    target.write_bytes(b"\0" * 2048)
    return str(target)


def _policy(monkeypatch, **kw):
    isolated_disk(monkeypatch)
    monkeypatch.setattr("app.services.recycle_bin.recycle_bin_policy",
                        lambda path: RecyclePolicy(**kw))


def _never_deletes(monkeypatch):
    """Fail loudly if anything actually removes a file."""
    def _boom(path, *_):
        pytest.fail(f"the item was destroyed: {path}")

    monkeypatch.setattr(cleanup_engine, "_recycle_one", _boom)
    monkeypatch.setattr(cleanup_engine, "_delete_one", _boom)


# ── the policy reader ─────────────────────────────────────────────

def test_an_item_over_the_quota_is_refused():
    policy = RecyclePolicy(nuke_on_delete=False, max_bytes=10 * GB)

    assert policy.refuses(11 * GB) == "too_large"
    assert policy.refuses(9 * GB) == ""


def test_a_volume_with_the_bin_switched_off_refuses_everything():
    policy = RecyclePolicy(nuke_on_delete=True, max_bytes=10 * GB)

    assert policy.refuses(1) == "bin_disabled"


def test_an_unreadable_policy_refuses_cleanup():
    """An unknown capacity cannot authorize a recycle or a deletion."""
    policy = RecyclePolicy()

    assert policy.refuses(500 * GB) == "policy_unknown"
    assert not policy.known


def test_the_managed_capacity_sentinel_is_not_read_as_a_size():
    """MaxCapacity of -1 means "let Windows decide", not "minus one byte"."""
    import winreg

    from app.services import recycle_bin

    class _Key:
        def __enter__(self): return self
        def __exit__(self, *a): return False

    def _query(key, name):
        return (-1 if name == "MaxCapacity" else 0), winreg.REG_DWORD

    original_open, original_q = winreg.OpenKey, winreg.QueryValueEx
    winreg.OpenKey = lambda *a, **k: _Key()
    winreg.QueryValueEx = _query
    recycle_bin._volume_guid_original = recycle_bin._volume_guid
    recycle_bin._volume_guid = lambda path: "{guid}"
    try:
        policy = recycle_bin.recycle_bin_policy("C:/x")
        assert policy.max_bytes is None
        assert policy.refuses(500 * GB) == "policy_unknown"
    finally:
        winreg.OpenKey, winreg.QueryValueEx = original_open, original_q
        recycle_bin._volume_guid = recycle_bin._volume_guid_original


# ── nothing is destroyed to satisfy a recycle request ─────────────

def test_an_oversized_item_is_left_on_disk(victim, monkeypatch):
    _policy(monkeypatch, nuke_on_delete=False, max_bytes=1024)   # 2 KB file
    _never_deletes(monkeypatch)

    result = _run(worker_for([victim]))

    assert os.path.exists(victim), "the file was removed anyway"
    assert result.skipped_not_recyclable == {victim: "too_large"}
    assert result.succeeded == []
    assert result.not_recycled == []


def test_a_disabled_bin_leaves_everything_on_disk(victim, monkeypatch):
    _policy(monkeypatch, nuke_on_delete=True, max_bytes=100 * GB)
    _never_deletes(monkeypatch)

    result = _run(worker_for([victim]))

    assert os.path.exists(victim)
    assert result.skipped_not_recyclable == {victim: "bin_disabled"}


def test_a_refusal_is_not_counted_as_removed(victim, monkeypatch):
    """It must not reach the freed total, or the summary would claim space
    that is still occupied."""
    _policy(monkeypatch, nuke_on_delete=False, max_bytes=1024)
    _never_deletes(monkeypatch)

    result = _run(worker_for([victim]))

    assert result.total_bytes_freed == 0
    assert victim not in result.failed
    assert victim not in result.in_use


def test_an_item_that_fits_is_recycled_normally(victim, monkeypatch):
    """The guard must not stop ordinary cleanup."""
    _policy(monkeypatch, nuke_on_delete=False, max_bytes=100 * GB)
    monkeypatch.setattr(cleanup_engine, "_recycle_one", lambda path: None)

    result = _run(worker_for([victim]))

    assert result.succeeded == [victim]
    assert result.skipped_not_recyclable == {}


def test_path_only_call_never_reaches_shell(victim, monkeypatch):
    _policy(monkeypatch, nuke_on_delete=False, max_bytes=1024)
    _never_deletes(monkeypatch)

    result = cleanup_engine.move_to_recycle_bin([victim])
    assert os.path.exists(victim)
    assert result.policy_codes_by_path[victim] == "invalid_plan"
    assert result.failed == [victim]


def test_the_worker_says_why_it_kept_the_file(victim, monkeypatch, qapp):
    _policy(monkeypatch, nuke_on_delete=False, max_bytes=1024)
    _never_deletes(monkeypatch)
    worker = worker_for([victim])
    lines = []
    worker.log_line.connect(lines.append)

    _run(worker)

    said = "\n".join(lines)
    assert "kept on disk" in said.lower()
    assert "permanent" in said.lower()


# ── permanent mode requires a verified refusal and a new approval ──

def test_permanent_mode_requires_a_confirmed_refusal(victim, monkeypatch, qapp):
    """A separately confirmed retry does not inherit Recycle Bin limits."""
    _policy(monkeypatch, nuke_on_delete=True, max_bytes=1)
    removed = []
    monkeypatch.setattr(cleanup_engine, "_delete_one",
                        lambda item, result, *_: removed.append(item.path))

    synthetic_temp(monkeypatch, [victim])
    refusal = _run(worker_for([victim], temp=True))
    assert removed == []
    result = _run(CleanupWorker.for_permanent_retry(refusal.permanent_candidates,
                                                    session_is_current=lambda: True))

    assert [os.path.normpath(p) for p in removed] == [os.path.normpath(victim)]
    assert result.succeeded == [victim]
    assert result.not_recycled == [victim]
    assert result.skipped_not_recyclable == {}


def test_permanent_mode_without_the_setting_still_refuses(victim, monkeypatch, qapp):
    _never_deletes(monkeypatch)

    result = _run(CleanupWorker(paths=[victim], mode=CleanupWorker.MODE_PERMANENT,
                                perm_delete_enabled=False))

    assert os.path.exists(victim)
    assert result.failed == [victim]


# ── and the result says what happened ─────────────────────────────

def test_the_result_panel_reports_a_refusal(qapp, victim):
    from PySide6.QtWidgets import QFrame, QVBoxLayout

    from app.screens.cleanup_dialog import CleanupConfirmDialog
    from app.themes.theme_manager import build_qss

    qapp.setStyleSheet(build_qss("forest"))
    result = CleanupResult()
    result.skipped_not_recyclable = {victim: "too_large"}

    dlg = CleanupConfirmDialog.__new__(CleanupConfirmDialog)
    dlg._issues = []
    dlg._issue_colors = {}
    host = QFrame()
    dlg._issues_body_layout = QVBoxLayout(host)
    dlg._issues_frame = QFrame()
    dlg._issues_toggle = None
    # The button belongs to the assembled dialog; what is under test is which
    # issues get collected, not how many the toggle claims.
    dlg._update_issues_button = lambda: None
    try:
        dlg._populate_issues(result)
    finally:
        host.deleteLater()
        qapp.processEvents()

    reasons = [reason for reason, _path, _detail in dlg._issues]
    details = " ".join(detail for _r, _p, detail in dlg._issues)
    assert "Kept on disk" in reasons, reasons
    assert "would have been permanent" in details
    assert victim in [path for _r, path, _d in dlg._issues]


@pytest.mark.parametrize("used,allowed", [(16, True), (17, False)])
def test_quota_covers_the_sum_and_existing_bin_contents(tmp_path, monkeypatch, used, allowed):
    paths = [tmp_path / name for name in ("a.bin", "b.bin")]
    for path in paths:
        path.write_bytes(b"x" * 32)
    _policy(monkeypatch, nuke_on_delete=False, max_bytes=80)
    monkeypatch.setattr(cleanup_engine, "_bin_size_for", lambda _: used)
    calls = []
    monkeypatch.setattr(cleanup_engine, "_recycle_one", calls.append)
    result = _run(worker_for(paths))
    expected = list(map(str, paths))
    assert calls == result.succeeded == (expected if allowed else [])
    if not allowed:
        assert result.skipped_not_recyclable == dict.fromkeys(expected, "too_large")
        assert result.policy_codes_by_path == dict.fromkeys(expected, "quota")
    assert not result.permanent_candidates


def test_external_bin_growth_stops_the_remaining_operations(tmp_path, monkeypatch):
    paths = [tmp_path / name for name in ("a.bin", "b.bin", "c.bin")]
    for path in paths:
        path.write_bytes(b"x" * 32)
    _policy(monkeypatch, nuke_on_delete=False, max_bytes=96)
    calls = []
    monkeypatch.setattr(cleanup_engine, "_bin_size_for", lambda _: 80 if calls else 0)
    monkeypatch.setattr(cleanup_engine, "_recycle_one", calls.append)
    result = _run(worker_for(paths))
    assert calls == result.succeeded == [str(paths[0])]
    assert result.skipped_not_recyclable == dict.fromkeys(map(str, paths[1:]), "too_large")


def test_unknown_policy_does_not_offer_permanent_retry(victim, monkeypatch):
    _policy(monkeypatch)
    synthetic_temp(monkeypatch, [victim])
    _never_deletes(monkeypatch)
    result = _run(worker_for([victim], temp=True))
    assert result.skipped_not_recyclable == {victim: "policy_unknown"}
    assert not result.permanent_candidates
