"""Findings: what the Recycle Bin refuses is left alone, with no other offer.

The dialog used to follow a refusal with "Review permanent deletion". Quick
Cleanup still does; tests/test_permanent_retry.py covers that one.
"""
import time

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QPushButton

from app.screens.cleanup_dialog import CleanupConfirmDialog
from app.services import cleanup_engine as engine
from app.services.workers import stop_worker
from app.state.session_store import load_cleanup_detail, load_cleanup_records


def _until(qapp, done, seconds=20):
    deadline = time.monotonic() + seconds
    while not done():
        assert time.monotonic() < deadline, "the cleanup did not finish"
        qapp.processEvents()
        QTest.qWait(10)


@pytest.mark.qt
def test_real_gui_refusal_leaves_the_file_and_offers_nothing_permanent(
        qapp, tmp_path, monkeypatch):
    folder = tmp_path / "synthetic-large-folder"
    folder.mkdir()
    refused = folder / "payload"
    refused.write_bytes(b"fixture" * 128)
    monkeypatch.setattr(engine, "_refuses_to_recycle", lambda *_: "too_large")
    monkeypatch.setattr(engine, "_recycle_one", lambda *_: pytest.fail("unexpected recycle"))
    monkeypatch.setattr(engine, "_delete_one", lambda *_: pytest.fail("a permanent deletion"))
    dialog = CleanupConfirmDialog([{
        "path": str(folder), "name": folder.name, "risk": "Review",
        "is_dir": True, "size_bytes": 896}])
    dialog.show()
    try:
        _until(qapp, dialog._btn_confirm.isEnabled)
        QTest.mouseClick(dialog._btn_confirm, Qt.LeftButton)
        _until(qapp, lambda: dialog.cleanup_result() is not None)

        result = dialog.cleanup_result()
        assert refused.read_bytes() == b"fixture" * 128
        assert not result.succeeded and not result.not_recycled
        assert result.skipped_not_recyclable == {str(folder): "too_large"}

        assert not hasattr(dialog, "_btn_permanent")
        offered = [b.text() for b in dialog.findChildren(QPushButton)
                   if b.isVisibleTo(dialog)]
        assert "Close" in offered
        assert not any("permanent" in text.lower() or "delete" in text.lower()
                       for text in offered)
    finally:
        # A completion delivered after this test would write its record into
        # the next one's profile.
        assert stop_worker(dialog._scope_worker, 20000)
        assert stop_worker(dialog._worker, 20000)
        qapp.processEvents()
        dialog.close()
        dialog.deleteLater()
        qapp.processEvents()

    [record] = load_cleanup_records()
    assert record["mode"] == "recycle_bin"
    assert load_cleanup_detail(record)["outcomes"]["not_recycled"] == []
    assert refused.exists()
