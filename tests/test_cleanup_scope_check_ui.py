"""The confirmation dialog verifies scope in the background.

Confirm stays unavailable until the check has finished, an early click cannot
queue consent, closing the dialog stops the check, and changed targets block
confirmation until the user has reviewed a new scan.
The recycler is stubbed: nothing reaches the real Recycle Bin.
"""
import time
from pathlib import Path
from threading import Event

import pytest

from app.screens import cleanup_dialog as cd
from app.services import cleanup_engine as cleanup
from tests.cleanup_plan import isolated_disk
from tests.scan_fixture import completed_scan


@pytest.fixture
def recycler(monkeypatch):
    isolated_disk(monkeypatch)
    calls = []
    monkeypatch.setattr(cleanup, "_recycle_one", lambda path: calls.append(path))
    return calls


def until(qapp, predicate, seconds=5):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        qapp.processEvents()
        if predicate():
            return True
        time.sleep(.01)
    return predicate()


def folder(tmp_path, name="candidate"):
    target = tmp_path / name
    target.mkdir()
    (target / "a.bin").write_bytes(b"fixture")
    return {"path": str(target), "name": name, "risk": "Review", "is_dir": True,
            "size_bytes": 7}


def test_confirm_waits_for_the_background_check(qapp, tmp_path, recycler):
    item = folder(tmp_path)
    dialog = cd.CleanupConfirmDialog([item], scan_state=completed_scan(item["path"]))
    try:
        assert dialog._scope_worker is not None
        assert until(qapp, lambda: dialog._approved_scope is not None)
        assert dialog._btn_confirm.isEnabled()
    finally:
        dialog._stop_scope_capture()
        dialog.deleteLater()


def test_an_early_confirm_requires_a_fresh_click_after_verification(
        qapp, tmp_path, recycler, monkeypatch):
    gate = Event()
    real = cleanup.capture_cleanup_scope

    def slow(*args, **kwargs):
        assert gate.wait(5)
        return real(*args, **kwargs)

    monkeypatch.setattr(cleanup, "capture_cleanup_scope", slow)
    item = folder(tmp_path)
    dialog = cd.CleanupConfirmDialog([item], scan_state=completed_scan(item["path"]))
    try:
        assert not dialog._btn_confirm.isEnabled()
        dialog._on_confirm()
        assert dialog._worker is None
        assert dialog.cleanup_result() is None and recycler == []
        gate.set()
        assert until(qapp, dialog._btn_confirm.isEnabled)
        assert dialog._worker is None and not recycler
        dialog._btn_confirm.click()
        assert until(qapp, lambda: dialog.cleanup_result() is not None)
        assert recycler == [str(Path(item["path"]) / "a.bin")]
    finally:
        gate.set()
        dialog._stop_scope_capture()
        dialog.deleteLater()


def test_closing_the_dialog_stops_the_check(qapp, tmp_path, recycler, monkeypatch):
    seen_stop = []
    real = cleanup.capture_cleanup_scope

    def watching(*args, should_stop=lambda: False, **kwargs):
        while not should_stop():
            time.sleep(.01)
        seen_stop.append(True)
        return real(*args, should_stop=should_stop, **kwargs)

    monkeypatch.setattr(cleanup, "capture_cleanup_scope", watching)
    item = folder(tmp_path)
    dialog = cd.CleanupConfirmDialog([item], scan_state=completed_scan(item["path"]))
    worker = dialog._scope_worker
    dialog.reject()
    assert worker.wait(3000)
    assert seen_stop == [True]
    assert recycler == []
    dialog.deleteLater()


def test_an_unverifiable_target_is_named_before_confirming(qapp, tmp_path, recycler):
    ok = folder(tmp_path, "ok")
    gone = folder(tmp_path, "gone")
    state = completed_scan(ok["path"], gone["path"])
    (Path(gone["path"]) / "a.bin").unlink()
    Path(gone["path"]).rmdir()
    dialog = cd.CleanupConfirmDialog([ok, gone], scan_state=state)
    try:
        assert until(qapp, lambda: dialog._approved_scope is not None)
        assert any(gone["path"] in line for line in dialog._plan_list.model().stringList())
        assert not dialog._btn_confirm.isEnabled()
        dialog._on_confirm()
        assert not recycler and dialog._worker is None
    finally:
        dialog._stop_scope_capture()
        dialog.deleteLater()


@pytest.mark.parametrize("automatic", [False, True])
def test_pdf_added_after_scan_invalidates_the_folder_selection(qapp, tmp_path, recycler, automatic):
    item = folder(tmp_path)
    state = completed_scan(item["path"])
    new = Path(item["path"]) / "download.pdf"
    new.write_bytes(b"%PDF-1.4")
    dialog = cd.CleanupConfirmDialog([item], scan_state=state, auto_confirm=automatic)
    try:
        assert until(qapp, lambda: dialog._approved_scope is not None)
        assert dialog._approved_scope.reasons[item["path"]] == "changed"
        assert not dialog._btn_confirm.isEnabled() and dialog._worker is None
        assert not recycler and new.read_bytes() == b"%PDF-1.4"
    finally:
        dialog._stop_scope_capture()
        dialog.deleteLater()
