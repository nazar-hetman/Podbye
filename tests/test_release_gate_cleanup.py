import os
import time

import pytest
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QLabel, QMessageBox

from app.models.finding import Finding
from app.screens.cleanup_dialog import CleanupConfirmDialog
from app.screens.quick_cleanup import QuickCleanupScreen
from app.services.quick_cleanup_detector import QuickCleanupCategory
from app.state.session_store import load_cleanup_records
from tests.cleanup_plan import isolated_disk, scan_scope_for, synthetic_temp


def wait_for(qapp, condition):
    deadline = time.monotonic() + 5
    while not condition() and time.monotonic() < deadline:
        qapp.processEvents()
        time.sleep(0.002)
    assert condition()


def respond_when_shown(monkeypatch, action):
    execute = QMessageBox.exec

    def respond(dialog):
        QTimer.singleShot(0, dialog, action)
        QTimer.singleShot(2000, dialog, dialog.reject)
        return execute(dialog)

    monkeypatch.setattr(QMessageBox, "exec", respond)


def test_cancel_quick_cleanup_keeps_files_and_history(qapp, tmp_path, monkeypatch):
    target = tmp_path / "old.tmp"
    target.write_bytes(b"1234")
    isolated_disk(monkeypatch)
    synthetic_temp(monkeypatch, [target])
    native_calls = []
    monkeypatch.setattr("app.services.cleanup_engine._recycle_one", native_calls.append)
    screen = QuickCleanupScreen()
    screen.set_settings_store({"confirm_risky_cleanup": True})
    screen._on_category_found(QuickCleanupCategory(
        "user_temp", "Temp", "", [str(target)], 4, 1, scan_scope=scan_scope_for([target])))
    screen._on_scan_done()

    seen = []

    def cancel():
        dialog = QApplication.activeModalWidget()
        if isinstance(dialog, QMessageBox):
            seen.append(dialog.text())
            dialog.reject()

    respond_when_shown(monkeypatch, cancel)
    screen._btn_clean.click()
    try:
        wait_for(qapp, lambda: bool(seen))
        assert seen and "4 B" in seen[0]
        assert screen._worker is None
        assert native_calls == []
        assert target.read_bytes() == b"1234"
        assert load_cleanup_records() == []
    finally:
        if screen._worker:
            screen._worker.wait()
        # A failing implementation can have posted a queued completion.
        # Deliver it before pytest restores this test's isolated APPDATA.
        qapp.processEvents()


@pytest.mark.parametrize("confirm", [True, False])
def test_quick_cleanup_executes_the_frozen_plan(qapp, tmp_path, monkeypatch, confirm):
    selected = tmp_path / "old.tmp"
    unchecked = tmp_path / "cache.tmp"
    selected.write_bytes(b"1234")
    isolated_disk(monkeypatch)
    synthetic_temp(monkeypatch, [selected])
    old = time.time() - 8 * 86400
    os.utime(selected, (old, old))
    unchecked.write_bytes(b"12")
    native_calls = []
    monkeypatch.setattr("app.services.cleanup_engine._recycle_one", native_calls.append)
    monkeypatch.setattr("app.services.cleanup_engine._refuses_to_recycle", lambda *_: "")
    screen = QuickCleanupScreen()
    screen.set_settings_store({"confirm_risky_cleanup": confirm})
    screen._on_category_found(QuickCleanupCategory(
        "user_temp", "Temp", "", [str(selected)], 4, 1, scan_scope=scan_scope_for([selected])))
    screen._on_category_found(QuickCleanupCategory("browser_cache", "Cache", "", [str(unchecked)], 2, 1))
    screen._rows[1]._check.setChecked(False)
    screen._on_scan_done()

    def approve():
        dialog = QApplication.activeModalWidget()
        assert isinstance(dialog, QMessageBox)
        assert dialog.detailedText() == str(selected)
        # A queued change to the source rows cannot broaden the approved plan.
        screen._rows[0].category.paths.append(str(unchecked))
        screen._rows[1]._check.setChecked(True)
        next(button for button in dialog.buttons()
             if dialog.buttonRole(button) == QMessageBox.AcceptRole).click()

    if confirm:
        respond_when_shown(monkeypatch, approve)
    screen._btn_clean.click()
    wait_for(qapp, lambda: bool(load_cleanup_records()))
    assert screen._worker is not None and screen._worker.wait(3000)
    assert native_calls == [str(selected)]
    assert unchecked.read_bytes() == b"12"
    records = load_cleanup_records()
    assert len(records) == 1
    assert records[0]["total_bytes_freed"] == 4


def test_raw_folder_confirmation_does_not_claim_zero_bytes(qapp, tmp_path):
    folder = tmp_path / "Archives"
    folder.mkdir()
    (folder / "part.zip").write_bytes(b"x" * 100)
    finding = Finding(path=str(folder), name=folder.name, is_dir=True, size_bytes=0,
                      extension="", modified=0, accessed=0, parent=str(tmp_path),
                      category="Cache & Temp", risk="Safe")
    dialog = CleanupConfirmDialog([finding.to_dict()])
    assert "Size unknown" in dialog._sub_lbl.text()
    assert all("0 B" not in label.text() for label in dialog.findChildren(QLabel))
    assert finding.size_bytes == 0
