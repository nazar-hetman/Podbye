import os
import time

import pytest

from app.screens.cleanup_dialog import CleanupConfirmDialog
from app.screens.quick_cleanup import QuickCleanupScreen
from app.services import cleanup_engine as cleanup
from app.services.quick_cleanup_detector import QuickCleanupCategory, _scan_user_temp
from app.state import session_store
from tests.cleanup_plan import (
    isolated_disk, run_cleanup as run_worker, scan_scope_for, synthetic_temp, worker_for,
)
from tests.scan_fixture import completed_scan


@pytest.fixture
def recycler(monkeypatch):
    isolated_disk(monkeypatch)
    calls = []
    monkeypatch.setattr(cleanup, "_recycle_one", calls.append)
    monkeypatch.setattr(cleanup, "_refuses_to_recycle", lambda *_: "")
    return calls


@pytest.mark.parametrize("relative", ["profile/Podbye", "nested/.ssh", "nested/Windows"])
def test_whole_folder_cannot_take_a_protected_descendant(tmp_path, monkeypatch, recycler, relative):
    target = tmp_path / "candidate"
    protected = target / relative
    protected.mkdir(parents=True)
    (protected / "fixture").write_text("keep")
    monkeypatch.setenv("APPDATA", str(target / "profile"))
    result = run_worker(worker_for([target], selection_scopes=[
        {"path": str(target), "is_dir": True, "risk": "Review"},
    ]))
    assert result.skipped_protected == [str(target)]
    assert recycler == []


def test_cancel_during_size_preflight_cannot_start_recycling(tmp_path, monkeypatch, recycler):
    target = tmp_path / "fixture"
    target.write_bytes(b"old")
    worker = worker_for([target])

    def measure(_, total):
        assert total == 3
        worker.cancel()
        return ""

    monkeypatch.setattr(cleanup, "_refuses_to_recycle", measure)
    result = run_worker(worker)
    assert result.cancelled and not result.succeeded
    assert recycler == []


def wait_for_ui(qapp, done):
    deadline = time.monotonic() + 5
    while not done() and time.monotonic() < deadline:
        qapp.processEvents()
        time.sleep(0.002)
    assert done()


def test_temp_folder_with_fresh_descendant_is_left_in_place(qapp, tmp_path, recycler):
    target = tmp_path / "aged"
    target.mkdir()
    old = time.time() - 8 * 86400
    os.utime(target, (old, old))
    screen = QuickCleanupScreen()
    screen.set_settings_store({"confirm_risky_cleanup": False})
    screen._on_category_found(QuickCleanupCategory("user_temp", "Temp", "", [str(target)], 1, 1))
    screen._on_scan_done()
    fresh = target / "fresh"
    fresh.write_bytes(b"new")
    os.utime(target, (old, old))
    screen._on_clean_clicked()
    from app.screens.quick_cleanup import _VERIFYING
    wait_for_ui(qapp, lambda: screen._state != _VERIFYING)
    assert recycler == [] and screen._worker is None
    assert fresh.read_bytes() == b"new"


def test_scope_cannot_grow_below_a_nested_folder_during_confirmation(qapp, tmp_path, recycler):
    target = tmp_path / "candidate"
    nested = target / "nested"
    nested.mkdir(parents=True)
    (nested / "approved").write_bytes(b"old")
    item = {"path": str(target), "name": "candidate", "risk": "Review", "is_dir": True}
    state = completed_scan(target)
    old = nested.stat().st_mtime_ns
    (nested / "added").write_bytes(b"new")
    os.utime(nested, ns=(old, old))
    dialog = CleanupConfirmDialog([item], scan_state=state)
    wait_for_ui(qapp, lambda: dialog._approved_scope is not None)
    assert not dialog._btn_confirm.isEnabled()
    dialog._on_confirm()
    assert recycler == [] and dialog._worker is None
    assert dialog._approved_scope.reasons[str(target)] == "changed"
    dialog.deleteLater()


def test_backdated_addition_after_temp_detection_is_left_in_place(qapp, tmp_path, monkeypatch, recycler):
    temp = tmp_path / "Temp"
    target = temp / "aged"
    target.mkdir(parents=True)
    monkeypatch.setenv("TEMP", str(temp))
    monkeypatch.setenv("TMP", str(temp))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    old = time.time() - 8 * 86400
    os.utime(target, (old, old))
    original = target / "old.tmp"
    original.write_bytes(b"x" * 32)
    monkeypatch.setattr(cleanup.cleanup_policy, "_known_local_appdata", lambda: str(tmp_path))
    monkeypatch.setattr(cleanup.cleanup_policy, "now_seconds", lambda: time.time() + 8 * 86400)
    category = _scan_user_temp()
    assert category.paths == [str(original)]
    added = target / "backdated"
    added.write_bytes(b"new")
    os.utime(added, (old, old))
    os.utime(target, (old, old))
    screen = QuickCleanupScreen()
    screen.set_settings_store({"confirm_risky_cleanup": False})
    screen._on_category_found(category)
    screen._on_scan_done()
    screen._on_clean_clicked()
    wait_for_ui(qapp, lambda: bool(session_store.load_cleanup_records()))
    assert recycler == [str(original)]
    assert added.read_bytes() == b"new"


def test_carveout_keeps_approved_sibling_and_rejects_new_sibling(tmp_path, recycler):
    target = tmp_path / "candidate"
    target.mkdir()
    kept = target / "separate"
    approved = target / "approved"
    for path in (kept, approved):
        path.write_bytes(b"old")
    excludes = {str(target): [str(kept)]}
    worker = worker_for([target], exclude_by_path=excludes)
    added = target / "added"
    added.write_bytes(b"new")
    result = run_worker(worker)
    assert [os.path.normpath(p) for p in recycler] == [str(approved)]
    assert not result.failed and added.read_bytes() == b"new"
    assert kept.read_bytes() == b"old"


@pytest.mark.parametrize("screen_type", ["findings", "quick"])
def test_successful_recycling_warns_if_history_write_fails(
        qapp, tmp_path, monkeypatch, recycler, screen_type):
    target = tmp_path / "fixture.tmp"
    target.write_bytes(b"old")
    synthetic_temp(monkeypatch, [target])

    def deny_write(*_):
        raise PermissionError("fixture storage is unavailable")
    monkeypatch.setattr(session_store, "_write_json_atomic", deny_write)
    if screen_type == "findings":
        screen = CleanupConfirmDialog([
            {"path": str(target), "name": "fixture", "risk": "Safe", "size_bytes": 3},
        ], scan_state=completed_scan(target))
        wait_for_ui(qapp, screen._btn_confirm.isEnabled)
        screen._on_confirm()
        wait_for_ui(qapp, lambda: screen.cleanup_result() is not None)
        assert "moved to the Recycle Bin" in screen._sub_lbl.text()
        receipt_status = screen._result_lbl.text()
    else:
        screen = QuickCleanupScreen()
        screen.set_settings_store({"confirm_risky_cleanup": False})
        screen._on_category_found(QuickCleanupCategory(
            "user_temp", "Temp", "", [str(target)], 3, 1, scan_scope=scan_scope_for([target])))
        screen._on_scan_done()
        screen._on_clean_clicked()
        wait_for_ui(qapp, lambda: screen._btn_clean.text() == "Cleanup complete")
        assert "moved to the Recycle Bin" in screen._subtitle_lbl.text()
        receipt_status = screen._progress_lbl.text()
    assert recycler == [str(target)]
    assert "could not save" in receipt_status.lower()
    assert not session_store.load_cleanup_records()


@pytest.mark.parametrize("target_kind", ["parent", "root", "subtree"])
def test_review_folder_cannot_sweep_a_temp_tree(tmp_path, monkeypatch, recycler, target_kind):
    local = tmp_path / "local"
    temp = local / "Temp"
    folder = temp / "archive"
    folder.mkdir(parents=True)
    document = folder / "new.docx"
    document.write_bytes(b"private")
    monkeypatch.setenv("LOCALAPPDATA", str(local))
    monkeypatch.setattr(cleanup.cleanup_policy, "_known_local_appdata", lambda: str(local))
    # Keep self-protection independent of the Temp rule tested here.
    monkeypatch.setattr("app.services.self_paths.self_roots", lambda: (str(tmp_path / "app"),))
    root = {"parent": local, "root": temp, "subtree": folder}[target_kind]
    result = run_worker(worker_for([root]))
    assert not result.succeeded and recycler == []
    assert result.policy_codes_by_path[str(root)] == "temp_root"
    assert document.read_bytes() == b"private"
