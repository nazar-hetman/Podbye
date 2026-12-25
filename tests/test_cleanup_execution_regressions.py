import os
import time

import pytest

from PySide6.QtWidgets import QMessageBox
from app.screens.cleanup_dialog import CleanupConfirmDialog
from app.screens.quick_cleanup import QuickCleanupScreen
from app.services import cleanup_engine as cleanup
from app.services.quick_cleanup_detector import QuickCleanupCategory, _scan_user_temp
from app.state import session_store


@pytest.fixture
def recycler(monkeypatch, recording_batch):
    calls = []
    monkeypatch.setattr(cleanup, "_recycle_one", lambda path, *_: calls.append(path))
    monkeypatch.setattr(cleanup, "_refuses_to_recycle", lambda *_: "")
    monkeypatch.setattr(cleanup, "_cloud_roots", lambda: {})
    return calls


def run_worker(worker):
    results = []
    worker.finished.connect(results.append)
    worker.run()
    return results[0]


@pytest.mark.parametrize("relative", ["profile/Podbye", "nested/.ssh", "nested/Windows"])
def test_whole_folder_cannot_take_a_protected_descendant(tmp_path, monkeypatch, recycler, relative):
    target = tmp_path / "candidate"
    protected = target / relative
    protected.mkdir(parents=True)
    (protected / "fixture").write_text("keep")
    monkeypatch.setenv("APPDATA", str(target / "profile"))
    result = run_worker(cleanup.CleanupWorker([str(target)], selection_scopes=[
        {"path": str(target), "is_dir": True, "risk": "Review"},
    ]))
    assert result.skipped_protected == [str(target)]
    assert recycler == []


def test_cancel_during_size_preflight_cannot_start_recycling(tmp_path, monkeypatch, recycler):
    target = tmp_path / "fixture"
    target.write_bytes(b"old")
    worker = cleanup.CleanupWorker([str(target)])

    def measure(_):
        worker.cancel()
        return 3

    monkeypatch.setattr(cleanup, "_get_size", measure)
    result = run_worker(worker)
    assert result.cancelled and not result.succeeded
    assert recycler == []


def wait_for_ui(qapp, worker, done):
    assert worker.wait(3000)
    deadline = time.monotonic() + 2
    while not done() and time.monotonic() < deadline:
        qapp.processEvents()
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
    wait_for_ui(qapp, screen._worker, lambda: bool(session_store.load_cleanup_records()))
    assert recycler == []
    assert fresh.read_bytes() == b"new"


def test_scope_cannot_grow_below_a_nested_folder_during_confirmation(qapp, tmp_path, recycler):
    target = tmp_path / "candidate"
    nested = target / "nested"
    nested.mkdir(parents=True)
    (nested / "approved").write_bytes(b"old")
    item = {"path": str(target), "name": "candidate", "risk": "Safe", "is_dir": True}
    dialog = CleanupConfirmDialog([item])
    old = nested.stat().st_mtime_ns
    (nested / "added").write_bytes(b"new")
    os.utime(nested, ns=(old, old))
    dialog._on_confirm()
    wait_for_ui(qapp, dialog._worker, lambda: dialog.cleanup_result() is not None)
    assert recycler == []
    assert not dialog.cleanup_result().succeeded


def test_backdated_addition_after_temp_detection_is_left_in_place(qapp, tmp_path, monkeypatch, recycler):
    temp = tmp_path / "Temp"
    target = temp / "aged"
    target.mkdir(parents=True)
    monkeypatch.setenv("TEMP", str(temp))
    monkeypatch.setenv("TMP", str(temp))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    old = time.time() - 8 * 86400
    (target / "leftover").write_bytes(b"old")
    os.utime(target / "leftover", (old, old))
    os.utime(target, (old, old))
    category = _scan_user_temp()
    assert category.paths == [str(target)]
    added = target / "backdated"
    added.write_bytes(b"new")
    os.utime(added, (old, old))
    os.utime(target, (old, old))
    screen = QuickCleanupScreen()
    screen.set_settings_store({"confirm_risky_cleanup": False})
    asked = []

    def move(box):
        asked.append(box.informativeText())
        next(b for b in box.buttons() if b.text() == "Move to Recycle Bin").click()
    monkeypatch.setattr(QMessageBox, "exec", move)
    screen._on_category_found(category)
    screen._on_scan_done()
    screen._on_clean_clicked()
    wait_for_ui(qapp, screen._scope_worker, lambda: screen._worker is not None)
    wait_for_ui(qapp, screen._worker, session_store.load_cleanup_records)
    assert "could not be verified" in asked[0], "asked although confirmations are off"
    assert recycler == [], "the folder changed since the scan, so nothing in it goes"
    assert (target / "leftover").read_bytes() == b"old"
    assert added.read_bytes() == b"new"


def test_carveout_keeps_approved_sibling_and_rejects_new_sibling(tmp_path, recycler):
    target = tmp_path / "candidate"
    target.mkdir()
    kept = target / "separate"
    approved = target / "approved"
    for path in (kept, approved):
        path.write_bytes(b"old")
    excludes = {str(target): [str(kept)]}
    scope = cleanup.capture_cleanup_scope([str(target)], excludes)
    added = target / "added"
    added.write_bytes(b"new")
    result = run_worker(cleanup.CleanupWorker(
        [str(target)], exclude_by_path=excludes, approved_scope=scope))
    assert [os.path.normpath(p) for p in recycler] == [str(approved)]
    assert [os.path.normpath(p) for p in result.failed] == [str(added)]
    assert kept.read_bytes() == b"old"


@pytest.mark.parametrize("screen_type", ["findings", "quick"])
def test_successful_recycling_warns_if_history_write_fails(
        qapp, tmp_path, monkeypatch, recycler, screen_type):
    target = tmp_path / "fixture"
    target.write_bytes(b"old")

    def deny_write(*_args, **_kwargs):
        raise PermissionError("fixture storage is unavailable")
    monkeypatch.setattr(session_store, "_write_json_atomic", deny_write)
    if screen_type == "findings":
        screen = CleanupConfirmDialog([
            {"path": str(target), "name": "fixture", "risk": "Safe", "size_bytes": 3},
        ])
        screen._on_confirm()
        wait_for_ui(qapp, screen._worker, lambda: screen.cleanup_result() is not None)
        assert "moved to the Recycle Bin" in screen._sub_lbl.text()
        receipt_status = screen._result_lbl.text()
    else:
        screen = QuickCleanupScreen()
        screen.set_settings_store({"confirm_risky_cleanup": False})
        screen._on_category_found(QuickCleanupCategory("browser_cache", "Cache", "", [str(target)], 3, 1))
        screen._on_scan_done()
        screen._on_clean_clicked()
        wait_for_ui(qapp, screen._worker, lambda: screen._btn_clean.text() == "Cleanup complete")
        assert "moved to the Recycle Bin" in screen._subtitle_lbl.text()
        receipt_status = screen._progress_lbl.text()
    assert recycler == [str(target)]
    assert "could not save" in receipt_status.lower()
    assert not session_store.load_cleanup_records()
