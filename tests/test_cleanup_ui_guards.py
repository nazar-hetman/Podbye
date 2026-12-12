"""Safety boundaries between Quick, Findings, and the shared scan state."""
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QObject, Qt, Signal

from app.main import PodbyeWindow
from app.screens import quick_cleanup as quick
from app.screens.cleanup_dialog import CleanupConfirmDialog
from app.services import cleanup_engine as engine
from app.services.quick_cleanup_detector import QuickCleanupCategory
from tests.cleanup_plan import isolated_disk, synthetic_temp, scan_scope_for
from tests.scan_fixture import completed_scan


@pytest.fixture
def screen(qapp, monkeypatch):
    isolated_disk(monkeypatch)
    monkeypatch.setattr(engine, "_recycle_one", lambda p: pytest.fail("unexpected Shell call"))
    view = quick.QuickCleanupScreen()
    view.set_settings_store({"confirm_risky_cleanup": False})
    yield view
    view.stop_background_work()
    view.deleteLater()


def _temp_file(tmp_path, monkeypatch):
    target = tmp_path / "cache.tmp"
    target.write_bytes(b"plain data" * 4)
    synthetic_temp(monkeypatch, [target])
    return QuickCleanupCategory("user_temp", "Temp Files", str(tmp_path), [str(target)], 40, 1,
                                scan_scope=scan_scope_for([target]), rule_id="temp_file",
                                policy_code="verified_temp")


def test_browser_is_visible_but_not_a_cleanup_target(screen):
    # Even a pre-upgrade category claiming Safe cannot be armed.
    screen._on_category_found(QuickCleanupCategory(
        "browser_cache", "Browser Cache", "Browser", ["T:/Cache/file"], 1234, 1))
    screen._on_scan_done()
    row = screen._rows[0]
    assert not row._check.isEnabled()
    row._check.setChecked(True)
    screen._on_clean_clicked()
    assert not row.is_checked and not screen._btn_clean.isEnabled()
    assert screen._scope_worker is None and screen._worker is None


def test_changed_temp_cancels_even_an_automatic_cleanup(screen, qapp, tmp_path, monkeypatch):
    category = _temp_file(tmp_path, monkeypatch)
    screen._on_category_found(category)
    screen._on_scan_done()
    (tmp_path / "cache.tmp").write_bytes(b"changed")
    screen._btn_clean.click()
    assert screen._scope_worker.wait(3000)
    qapp.processEvents()
    assert screen._worker is None and not screen._rows[0].is_checked
    assert not screen._btn_clean.isEnabled()
    assert category.paths[0] in screen._subtitle_lbl.toolTip()


def test_late_detector_and_approval_signals_cannot_arm_a_new_scan(screen, tmp_path, monkeypatch):
    class Producer(QObject):
        category = Signal(object)
        approved = Signal(object)
        completed = Signal()
        failed = Signal(str)

    old = Producer()
    old.quick_revision = screen._revision
    old.category.connect(screen._on_category_found)
    old.approved.connect(screen._on_scope_captured)
    old.failed.connect(screen._on_scan_failed)
    old.completed.connect(screen._on_scan_done)
    screen._advance_revision()
    screen._scan_errors = []
    screen._state = quick._SCANNING
    old.category.emit(_temp_file(tmp_path, monkeypatch))
    old.failed.emit("obsolete")
    old.completed.emit()
    assert screen._state == quick._SCANNING
    assert not screen._rows and not screen._scan_errors
    screen._state = quick._VERIFYING
    old.approved.emit(engine.ScopeCapture())
    assert screen._state == quick._VERIFYING
    assert screen._worker is None


def test_elevated_session_can_only_inspect(screen, tmp_path, monkeypatch):
    category = _temp_file(tmp_path, monkeypatch)
    monkeypatch.setattr(engine.file_stamp, "elevation_issue", lambda: "elevated")
    monkeypatch.setattr("app.services.recycle_bin.recycle_bin_status", lambda: (4096, 2))
    screen._on_category_found(category)
    screen._on_scan_done()
    screen.refresh_recycle_bin()
    assert not screen._btn_clean.isEnabled()
    assert not screen._btn_empty_bin.isEnabled()
    assert not screen._rows[0]._check.isEnabled()
    assert screen._subtitle_lbl.text()


def test_applying_quick_receipt_invalidates_other_approvals_and_only_subtracts_once(
        screen, tmp_path, monkeypatch):
    category = _temp_file(tmp_path, monkeypatch)
    other = tmp_path / "other.bin"
    other.write_bytes(b"y" * 220)
    state = completed_scan(category.paths[0], other)
    guard = state.cleanup_guard()
    assert guard()
    state.cleanup_applied.connect(screen.invalidate_after_cleanup)
    screen.cleanup_finished.connect(lambda receipt: PodbyeWindow._apply_quick_result(
        SimpleNamespace(_scan_state=state), receipt))
    screen._on_category_found(category)
    screen._on_scan_done()
    own_revision = screen._revision
    screen._publish(engine.CleanupResult(
        succeeded=category.paths, bytes_by_path={category.paths[0]: 40}))
    assert not guard()
    assert state.total_size == 220
    assert screen._revision == own_revision
    state.remove_entities_by_path({str(other)}, bytes_by_path={str(other): 220})
    assert screen._revision > own_revision
    assert not screen._btn_clean.isEnabled()


def test_retry_hidden_if_first_receipt_cannot_be_saved(qapp, tmp_path, monkeypatch):
    isolated_disk(monkeypatch)
    category = _temp_file(tmp_path, monkeypatch)
    path = category.paths[0]
    monkeypatch.setattr("app.state.session_store.save_cleanup_record", lambda **kw: False)
    dialog = CleanupConfirmDialog(
        [{"path": path, "risk": "Safe", "size_bytes": 40}],
        scan_state=completed_scan(path))
    try:
        assert dialog._scope_worker.wait(3000)
        qapp.processEvents()
        assert dialog._verified
        dialog._on_finished(engine.CleanupResult(
            skipped_not_recyclable={path: "too_large"}, permanent_candidates={path: object()}))
        assert not dialog._record_id and dialog._btn_permanent.isHidden()
        dialog._review_permanent()
        assert dialog._worker is None
    finally:
        dialog.close()
        dialog.deleteLater()


@pytest.mark.parametrize("new_scan", [False, True])
def test_cancel_quick_keeps_the_receipt_without_writing_to_a_new_scan(
        screen, qapp, tmp_path, monkeypatch, new_scan):
    category = _temp_file(tmp_path, monkeypatch)
    path = category.paths[0]
    records, updates = [], []
    screen.cleanup_finished.connect(updates.append)
    monkeypatch.setattr("app.state.session_store.save_cleanup_record",
                        lambda **kw: records.append(kw) or True)
    monkeypatch.setattr(quick.CleanupWorker, "start", lambda self: None)
    cancellations = []
    monkeypatch.setattr(quick.CleanupWorker, "cancel", lambda self: cancellations.append(self))
    screen._on_category_found(category)
    screen._on_scan_done()
    screen._btn_clean.click()
    assert screen._scope_worker.wait(3000)
    qapp.processEvents()
    assert screen._state == quick._CLEANING
    revision = screen._revision
    if new_scan:
        screen.invalidate_after_cleanup()
    else:
        screen._btn_clean.click()
    assert cancellations == [screen._worker] and not screen._btn_clean.isEnabled()
    receipt = engine.CleanupResult(succeeded=[path], bytes_by_path={path: 40})
    screen._worker.finished.emit(receipt)
    assert screen._revision > revision
    screen._worker.finished.emit(receipt)
    assert len(records) == 1 and records[0]["result"] is receipt
    assert updates == ([] if new_scan else [receipt])
    assert screen._btn_permanent.isHidden()


def test_confirm_lists_entire_verified_folder_including_paths_beyond_preview(
        qapp, tmp_path, monkeypatch):
    isolated_disk(monkeypatch)
    paths = {str(tmp_path / f"file-{i}.txt") for i in range(205)}
    for path in paths:
        with open(path, "wb") as stream:
            stream.write(b"ab")
    dialog = CleanupConfirmDialog(
        [{"path": str(tmp_path), "risk": "Review", "size_bytes": 410, "is_dir": True}],
        scan_state=completed_scan(tmp_path))
    try:
        assert dialog._scope_worker.wait(10000)
        qapp.processEvents()
        assert dialog._verified
        model = dialog._plan_list.model()
        assert model.rowCount() == 205
        names = {model.index(i, 0).data(Qt.ToolTipRole).split("   ")[1]
                 for i in range(model.rowCount())}
        assert names == paths
    finally:
        dialog.close()
        dialog.deleteLater()
