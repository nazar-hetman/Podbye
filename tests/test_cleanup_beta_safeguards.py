"""Cleanup safeguards added for the open beta.

Scope verification runs off the UI thread with no time budget, per target;
each refusal says what Podbye found; an extra duplicate copy is removed only
while the copy that stays still holds the same bytes; rows in Windows,
ProgramData and install folders are never offered as Safe.

No operation here reaches Shell. Verified Temp files alone can receive
permanent retry offers, never duplicate groups or whole trees.
"""
import os
import time
from types import SimpleNamespace

import pytest

from app.services import cleanup_engine as engine
from app.services.entity_detector import _enforce_install_location_risk, install_location_risk
from tests.cleanup_plan import (
    isolated_disk, run_cleanup as run, scan_scope_for, simulate_parent_issue, worker_for,
)


def tree(root, files=3):
    root.mkdir()
    for i in range(files):
        (root / f"f{i}.bin").write_bytes(b"x" * (i + 1))
    return str(root)


# ── scope capture ───────────────────────────────────────────────

def test_capture_has_no_deadline_and_records_each_target(tmp_path, monkeypatch):
    isolated_disk(monkeypatch)
    ok = tree(tmp_path / "ok")
    gone = str(tmp_path / "gone")
    (tmp_path / "gone").write_bytes(b"gone")
    observed = scan_scope_for([ok, gone])
    os.remove(gone)
    capture = engine.capture_cleanup_scope([ok, gone], scan_scope=observed,
        selection_scopes=[{"path": path, "risk": "Review"} for path in (ok, gone)])
    assert not capture.cancelled
    assert capture[engine._scope_key(ok)] is not None
    # The missing target is refused on its own; the other one still verifies.
    assert capture[engine._scope_key(gone)] is None
    assert capture.reasons == {engine._scope_key(gone): "changed"}


def test_cancelled_capture_authorizes_nothing(tmp_path, monkeypatch):
    isolated_disk(monkeypatch)
    ok = tree(tmp_path / "ok")
    capture = engine.capture_cleanup_scope(
        [ok], scan_scope=scan_scope_for([ok]),
        selection_scopes=[{"path": ok, "risk": "Review"}],
        should_stop=lambda: True,
    )
    assert capture.cancelled and not capture.plans


def test_legacy_inline_capture_cannot_authorize_without_scan(tmp_path):
    ok = tree(tmp_path / "ok")
    capture = engine.capture_cleanup_scope_inline([ok], budget_s=5)
    assert capture.reasons == {ok: "invalid_plan"} and not capture.plans
    assert engine.capture_cleanup_scope_inline([ok], budget_s=0) is None


def test_worker_captures_off_the_calling_thread_and_can_be_cancelled(tmp_path, monkeypatch):
    isolated_disk(monkeypatch)
    ok = tree(tmp_path / "ok", files=50)
    got = []
    worker = engine.ScopeCaptureWorker([ok], scan_scope=scan_scope_for([ok]),
                                       selection_scopes=[{"path": ok, "risk": "Review"}])
    worker.captured.connect(got.append)
    worker.run()
    assert got and not got[0].cancelled and got[0][engine._scope_key(ok)]

    cancelled = []
    worker = engine.ScopeCaptureWorker([ok], scan_scope=scan_scope_for([ok]),
                                       selection_scopes=[{"path": ok, "risk": "Review"}])
    worker.captured.connect(cancelled.append)
    worker.cancel()
    worker.start()
    assert worker.wait(5000)
    deadline = time.monotonic() + 2
    while not cancelled and time.monotonic() < deadline:
        from PySide6.QtCore import QCoreApplication
        QCoreApplication.processEvents()
    assert cancelled and cancelled[0].cancelled


def test_one_unverified_target_does_not_refuse_the_rest(tmp_path, monkeypatch):
    isolated_disk(monkeypatch)
    monkeypatch.setattr(engine, "_refuses_to_recycle", lambda *_: "too_large")
    a, b = tree(tmp_path / "a"), tree(tmp_path / "b")
    scan = scan_scope_for([a, b])
    (tmp_path / "b" / "new.bin").write_bytes(b"late")
    result = run(worker_for([a, b], scan_scope=scan))
    assert set(result.skipped_not_recyclable) == {str(p) for p in (tmp_path / "a").iterdir()}
    assert not result.permanent_candidates
    assert result.errors_by_path[b] == engine.SCOPE_REASONS["changed"]
    assert os.path.exists(a) and os.path.exists(b)


def test_target_never_captured_says_so(tmp_path, monkeypatch):
    monkeypatch.setattr(engine, "_refuses_to_recycle", lambda *_: "too_large")
    a = tree(tmp_path / "a")
    result = run(engine.CleanupWorker([a], approved_scope=engine.ScopeCapture()))
    assert result.policy_codes_by_path[a] == "invalid_plan"
    assert engine.count_verification_failures(result.failed, result.errors_by_path) == 1


def test_verification_refusals_are_not_blamed_on_windows():
    from app.services.cleanup_result_classifier import assess_cleanup_counts
    ours = assess_cleanup_counts(succeeded_count=2, in_use_count=0, failed_count=3,
                                 verification_failed_count=3).explanation_text
    assert "Podbye left 3 item(s) in place" in ours
    assert "Windows reported" not in ours
    mixed = assess_cleanup_counts(succeeded_count=0, in_use_count=0, failed_count=3,
                                  verification_failed_count=1).explanation_text
    assert "Podbye left 1 item(s)" in mixed
    assert "Windows reported an unexpected error for 2 item(s)" in mixed


# ── protection reasons ──────────────────────────────────────────

def test_protection_reason_names_what_was_found(tmp_path):
    assert engine._protection_reason("C:\\") == "drive_root"
    # A name that does not exist: the real System32 holds links, which win first.
    assert engine._protection_reason("C:\\Windows\\podbye-test-absent") == "system"
    folder = tmp_path / "holder"
    folder.mkdir()
    (folder / "system32").mkdir()
    assert engine._protection_reason(str(folder)) == "contains_system_name"
    plain = tree(tmp_path / "plain")
    assert engine._protection_reason(plain) == ""
    every = set(engine.PROTECTED_REASONS) | set(engine.MANUAL_REVIEW_REASONS)
    assert {"drive_root", "system", "self", "link", "contains_system_name",
            "contains_protected", "unreadable"} == every


# ── duplicate keeper ────────────────────────────────────────────

def dup_pair(tmp_path, keeper_bytes=b"same bytes", extra_bytes=b"same bytes"):
    keeper = tmp_path / "keep.txt"
    extra = tmp_path / "extra.txt"
    keeper.write_bytes(keeper_bytes)
    extra.write_bytes(extra_bytes)
    return str(keeper), str(extra)


def test_keeper_problem_codes(tmp_path):
    keeper, extra = dup_pair(tmp_path)
    assert engine._duplicate_keeper_problem(extra, keeper, set()) == ""
    assert engine._duplicate_keeper_problem(extra, extra, set()) == "same"
    assert engine._duplicate_keeper_problem(extra, keeper, {keeper}) == "removed"
    with open(keeper, "wb") as fh:
        fh.write(b"SAME bytes")          # same size, different content
    assert engine._duplicate_keeper_problem(extra, keeper, set()) == "mismatch"
    with open(keeper, "wb") as fh:
        fh.write(b"short")
    assert engine._duplicate_keeper_problem(extra, keeper, set()) == "mismatch"
    os.remove(keeper)
    assert engine._duplicate_keeper_problem(extra, keeper, set()) == "missing"
    os.mkdir(keeper)
    assert engine._duplicate_keeper_problem(extra, keeper, set()) == "not_plain"


def dup_worker(keeper, extra):
    scopes = [{"entity_type": "duplicate_group", "path": keeper, "risk": "Optional",
               "removable_duplicate_paths": [extra]}]
    return worker_for([extra], selection_scopes=scopes)


def test_duplicate_is_left_when_kept_copy_disappeared(tmp_path, monkeypatch):
    isolated_disk(monkeypatch)
    monkeypatch.setattr(engine, "_refuses_to_recycle", lambda *_: "too_large")
    keeper, extra = dup_pair(tmp_path)
    worker = dup_worker(keeper, extra)
    os.remove(keeper)
    result = run(worker)
    assert result.policy_codes_by_path[extra] == "keeper_mismatch"
    assert not result.permanent_candidates and os.path.exists(extra)


def test_duplicate_is_left_when_kept_copy_changed(tmp_path, monkeypatch):
    isolated_disk(monkeypatch)
    monkeypatch.setattr(engine, "_refuses_to_recycle", lambda *_: "too_large")
    keeper, extra = dup_pair(tmp_path)
    worker = dup_worker(keeper, extra)
    with open(keeper, "wb") as fh:
        fh.write(b"edited!!!!")
    result = run(worker)
    assert result.errors_by_path[extra] == engine.DUPLICATE_REASONS["mismatch"]
    assert os.path.exists(extra)


@pytest.mark.parametrize("accepted", [True, False])
def test_duplicate_never_becomes_a_permanent_candidate(tmp_path, monkeypatch, accepted):
    isolated_disk(monkeypatch)
    monkeypatch.setattr(engine, "_refuses_to_recycle", lambda *_: "" if accepted else "too_large")
    calls = []
    monkeypatch.setattr(engine, "_recycle_one", calls.append)
    keeper, extra = dup_pair(tmp_path)
    result = run(dup_worker(keeper, extra))
    assert calls == result.succeeded == ([extra] if accepted else [])
    assert result.skipped_not_recyclable == ({} if accepted else {extra: "too_large"})
    assert not result.permanent_candidates and os.path.exists(keeper)


@pytest.mark.parametrize("stream", ["Zone.Identifier", "notes"])
@pytest.mark.parametrize("which", ["keeper", "extra"])
def test_duplicate_with_extra_streams_is_read_only(tmp_path, monkeypatch, stream, which):
    isolated_disk(monkeypatch)
    keeper, extra = dup_pair(tmp_path)
    with open((keeper if which == "keeper" else extra) + ":" + stream, "wb") as fp:
        fp.write(b"metadata")
    monkeypatch.setattr(engine, "_recycle_one", lambda p: pytest.fail(p))
    result = run(dup_worker(keeper, extra))
    assert not result.succeeded and not result.permanent_candidates
    assert result.policy_codes_by_path[extra] == "streams"


# ── classification by location ──────────────────────────────────

def test_install_locations_are_never_safe():
    assert install_location_risk("c:/windows/temp/x")[0] == "Protected"
    assert install_location_risk("c:/programdata/vendor/cache")[0] == "Protected"
    assert install_location_risk("c:/program files/app/cache")[0] == "Review"
    assert install_location_risk("c:/program files (x86)/app/logs")[0] == "Review"
    assert install_location_risk("c:/users/u/appdata/roaming/npm/node_modules")[0] == "Review"
    assert install_location_risk("c:/users/u/appdata/local/temp") is None
    assert install_location_risk("d:/projects/windows/build") is None

    rows = [SimpleNamespace(path="c:/program files/app/cache", risk="Safe", risk_reason=None),
            SimpleNamespace(path="c:/windows/temp", risk="Optional", risk_reason=None),
            SimpleNamespace(path="c:/users/u/appdata/local/temp", risk="Safe", risk_reason=None)]
    assert _enforce_install_location_risk(rows) == 2
    assert [r.risk for r in rows] == ["Review", "Protected", "Safe"]
    assert rows[0].risk_reason is not None


def test_classifier_version_was_bumped_so_old_results_refuse_cleanup():
    from app.services.entity_detector import CLASSIFIER_VERSION
    assert CLASSIFIER_VERSION >= 5


@pytest.mark.parametrize("missing", ["approved_scope", "selection_scopes", "session_is_current"])
def test_no_shell_call_without_every_authorization_input(tmp_path, monkeypatch, missing):
    isolated_disk(monkeypatch)
    path = str(tmp_path / "selected.bin")
    (tmp_path / "selected.bin").write_bytes(b"owned")
    rows = [{"path": path, "risk": "Review", "is_dir": False}]
    cap = engine.capture_cleanup_scope([path], selection_scopes=rows, scan_scope=scan_scope_for([path]))
    assert cap.plans[path]
    args = dict(approved_scope=cap, selection_scopes=rows, session_is_current=lambda: True)
    del args[missing]
    calls = []
    monkeypatch.setattr(engine, "_recycle_one", calls.append)
    result = run(engine.CleanupWorker([path], **args))
    assert result.policy_codes_by_path[path] == "invalid_plan"
    assert not calls and not result.succeeded and os.path.exists(path)


@pytest.mark.parametrize("through_parent", [True, False])
def test_duplicate_keeper_cannot_also_be_selected(tmp_path, monkeypatch, through_parent):
    isolated_disk(monkeypatch)
    keeper_dir = tmp_path / "originals"
    keeper_dir.mkdir()
    keeper = keeper_dir / "keep.txt"
    extra = tmp_path / "extra.txt"
    keeper.write_bytes(b"same")
    extra.write_bytes(b"same")
    owner = keeper_dir if through_parent else keeper
    scopes = [{"entity_type": "duplicate_group", "path": str(keeper), "risk": "Review",
               "removable_duplicate_paths": [str(extra)]},
              {"path": str(owner), "is_dir": through_parent, "risk": "Review"}]
    calls = []
    monkeypatch.setattr(engine, "_recycle_one", calls.append)
    result = run(worker_for([extra, owner], selection_scopes=scopes))
    assert result.policy_codes_by_path == dict.fromkeys([str(extra), str(owner)], "keeper_conflict")
    assert not calls and not result.succeeded and keeper.exists() and extra.exists()


@pytest.mark.parametrize("issue", ["link", "case_sensitive", "placeholder"])
def test_late_parent_change_revokes_file_approval(tmp_path, monkeypatch, issue):
    isolated_disk(monkeypatch)
    path = tmp_path / "ordinary.bin"
    path.write_bytes(b"owned")
    calls = []
    monkeypatch.setattr(engine, "_recycle_one", calls.append)
    worker = worker_for([path])
    simulate_parent_issue(monkeypatch, tmp_path, issue)
    result = run(worker)
    assert result.policy_codes_by_path[str(path)] == issue
    assert not calls and path.exists()
