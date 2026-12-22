"""Cleanup safeguards added for the open beta.

Scope verification runs off the UI thread with no time budget, per target;
each refusal says what Podbye found; an extra duplicate copy is removed only
while the copy that stays still holds the same bytes; rows in Windows,
ProgramData and install folders are never offered as Safe.

Nothing here reaches the shell: _refuses_to_recycle is stubbed so a path that
passes every check becomes a permanent-deletion candidate instead of being
recycled, which is itself evidence that the checks passed.
"""
import os
import time
from types import SimpleNamespace

from app.services import cleanup_engine as engine
from app.services.entity_detector import _enforce_install_location_risk, install_location_risk


def run(worker):
    results = []
    worker.finished.connect(results.append)
    worker.run()
    return results[0]


def tree(root, files=3):
    root.mkdir()
    for i in range(files):
        (root / f"f{i}.bin").write_bytes(b"x" * (i + 1))
    return str(root)


# ── scope capture ───────────────────────────────────────────────

def test_capture_has_no_deadline_and_records_each_target(tmp_path):
    ok = tree(tmp_path / "ok")
    gone = str(tmp_path / "gone")
    capture = engine.capture_cleanup_scope([ok, gone])
    assert not capture.cancelled
    assert capture[engine._scope_key(ok)] is not None
    # The missing target is refused on its own; the other one still verifies.
    assert capture[engine._scope_key(gone)] is None
    assert capture.reasons == {engine._scope_key(gone): "missing"}


def test_cancelled_capture_authorizes_nothing(tmp_path):
    ok = tree(tmp_path / "ok")
    capture = engine.capture_cleanup_scope([ok], should_stop=lambda: True)
    assert capture.cancelled


def test_inline_capture_is_all_or_nothing(tmp_path):
    ok = tree(tmp_path / "ok")
    assert engine.capture_cleanup_scope_inline([ok], budget_s=5) is not None
    assert engine.capture_cleanup_scope_inline([ok], budget_s=0) is None


def test_worker_captures_off_the_calling_thread_and_can_be_cancelled(tmp_path):
    ok = tree(tmp_path / "ok", files=50)
    got = []
    worker = engine.ScopeCaptureWorker([ok])
    worker.captured.connect(got.append)
    worker.run()
    assert got and not got[0].cancelled and got[0][engine._scope_key(ok)]

    cancelled = []
    worker = engine.ScopeCaptureWorker([ok])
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
    monkeypatch.setattr(engine, "_refuses_to_recycle", lambda *_: "too_large")
    a, b = tree(tmp_path / "a"), tree(tmp_path / "b")
    approved = engine.capture_cleanup_scope([a, b])
    (tmp_path / "b" / "new.bin").write_bytes(b"late")
    result = run(engine.CleanupWorker([a, b], approved_scope=approved))
    assert set(result.permanent_candidates) == {a}
    assert result.errors_by_path[b] == engine.SCOPE_REASONS["changed"]
    assert os.path.exists(a) and os.path.exists(b)


def test_target_never_captured_says_so(tmp_path, monkeypatch):
    monkeypatch.setattr(engine, "_refuses_to_recycle", lambda *_: "too_large")
    a = tree(tmp_path / "a")
    result = run(engine.CleanupWorker([a], approved_scope=engine.ScopeCapture()))
    assert result.errors_by_path[a] == engine.SCOPE_REASONS["not_checked"]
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
    # Every copy accounted for, on one drive. A group that is not is shown for
    # inspection only, and nothing of it may go: test_a_refused_file_stays.py.
    drive = os.path.splitdrive(keeper)[0] + "\\"
    scopes = [{"entity_type": "duplicate_group", "path": keeper, "risk": "Optional",
               "removable_duplicate_paths": [extra], "duplicate_count": 2,
               "duplicate_locations": [
                   {"path": path, "volume": drive, "size_bytes": 10}
                   for path in (keeper, extra)]}]
    return engine.CleanupWorker([extra], selection_scopes=scopes,
                                approved_scope=engine.capture_cleanup_scope([extra]))


def test_duplicate_is_left_when_kept_copy_disappeared(tmp_path, monkeypatch):
    monkeypatch.setattr(engine, "_refuses_to_recycle", lambda *_: "too_large")
    monkeypatch.setattr(engine.CleanupWorker, "_selection_allows", lambda *_: True)
    keeper, extra = dup_pair(tmp_path)
    worker = dup_worker(keeper, extra)
    os.remove(keeper)
    result = run(worker)
    assert result.errors_by_path[extra] == engine.DUPLICATE_REASONS["missing"]
    assert not result.permanent_candidates and os.path.exists(extra)


def test_duplicate_is_left_when_kept_copy_changed(tmp_path, monkeypatch):
    monkeypatch.setattr(engine, "_refuses_to_recycle", lambda *_: "too_large")
    monkeypatch.setattr(engine.CleanupWorker, "_selection_allows", lambda *_: True)
    keeper, extra = dup_pair(tmp_path)
    worker = dup_worker(keeper, extra)
    with open(keeper, "wb") as fh:
        fh.write(b"edited!!!!")
    result = run(worker)
    assert result.errors_by_path[extra] == engine.DUPLICATE_REASONS["mismatch"]
    assert os.path.exists(extra)


def test_intact_duplicate_passes_and_carries_its_keeper(tmp_path, monkeypatch):
    monkeypatch.setattr(engine, "_refuses_to_recycle", lambda *_: "too_large")
    monkeypatch.setattr(engine.CleanupWorker, "_selection_allows", lambda *_: True)
    keeper, extra = dup_pair(tmp_path)
    result = run(dup_worker(keeper, extra))
    assert result.permanent_candidates[extra].keeper == keeper
    # The permanent follow-up re-checks the same keeper.
    os.remove(keeper)
    retry = run(engine.CleanupWorker.for_permanent_retry(result.permanent_candidates))
    assert retry.errors_by_path[extra] == engine.DUPLICATE_REASONS["missing"]
    assert os.path.exists(extra) and not retry.succeeded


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
    assert CLASSIFIER_VERSION >= 4
