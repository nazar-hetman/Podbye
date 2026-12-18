"""The confirmation dialog verifies scope in the background.

Confirm stays unavailable until the check has finished, a confirm that
arrives early waits for it instead of skipping it, closing the dialog stops
the check, and a target that could not be verified is named before confirming.
The recycler is stubbed: nothing reaches the real Recycle Bin.
"""
import os
import time

import pytest

from app.screens import cleanup_dialog as cd
from app.services import cleanup_engine as cleanup


@pytest.fixture
def recycler(monkeypatch, recording_batch):
    calls = []
    monkeypatch.setattr(cleanup, "_recycle_one", lambda path: calls.append(path))
    monkeypatch.setattr(cleanup, "_refuses_to_recycle", lambda *_: "")
    monkeypatch.setattr(cleanup, "_cloud_roots", lambda: {})
    return calls


@pytest.fixture
def background(monkeypatch):
    """Force the background path, as a folder too large to check inline would."""
    monkeypatch.setattr(cd, "capture_cleanup_scope_inline", lambda *a, **k: None)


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
    return {"path": str(target), "name": name, "risk": "Safe", "is_dir": True,
            "size_bytes": 7}


def test_real_scan_folder_approval_is_bounded_by_the_scan(qapp, tmp_path, recycler):
    from types import SimpleNamespace
    from app.services.scanner import ScanWorker

    item = folder(tmp_path)
    state = SimpleNamespace(session_context=("test", 1), findings=[], is_running=False)
    scan = ScanWorker(str(tmp_path))
    scan.batch_ready.connect(state.findings.extend)
    scan.run()
    late = tmp_path / "candidate" / "late"
    late.write_bytes(b"unapproved")
    dialog = cd.CleanupConfirmDialog([item], scan_state=state, auto_confirm=True)
    try:
        assert until(qapp, lambda: dialog._approved_scope is not None)
        assert dialog._scope_worker and not recycler and dialog._worker is None
        assert str(late) in dialog._approved_scope.reasons
        assert "Folders" in dialog._scope_lbl.text()
        dialog._on_confirm()
        assert until(qapp, lambda: dialog.cleanup_result() is not None)
        assert recycler == [os.path.join(item["path"], "a.bin")]
        assert dialog.cleanup_result().retained_folders == [item["path"]]
    finally:
        dialog._stop_scope_capture()
        dialog.deleteLater()


def test_confirm_waits_for_the_background_check(qapp, tmp_path, recycler, background):
    dialog = cd.CleanupConfirmDialog([folder(tmp_path)])
    try:
        assert dialog._scope_worker is not None
        assert until(qapp, lambda: dialog._approved_scope is not None)
        assert dialog._btn_confirm.isEnabled()
    finally:
        dialog._stop_scope_capture()
        dialog.deleteLater()


def test_an_early_confirm_runs_after_the_check_not_instead_of_it(
        qapp, tmp_path, recycler, background, monkeypatch):
    gate = []
    real = cleanup.capture_cleanup_scope

    def slow(*args, **kwargs):
        while not gate:
            time.sleep(.01)
        return real(*args, **kwargs)

    monkeypatch.setattr(cleanup, "capture_cleanup_scope", slow)
    item = folder(tmp_path)
    dialog = cd.CleanupConfirmDialog([item])
    try:
        assert not dialog._btn_confirm.isEnabled()
        dialog._on_confirm()
        assert dialog._confirm_pending
        assert dialog.cleanup_result() is None and recycler == []
        gate.append(True)
        assert until(qapp, lambda: dialog.cleanup_result() is not None)
        assert recycler == [os.path.join(item["path"], "a.bin")]
    finally:
        dialog._stop_scope_capture()
        dialog.deleteLater()


def test_closing_the_dialog_stops_the_check(qapp, tmp_path, recycler, background, monkeypatch):
    seen_stop = []
    real = cleanup.capture_cleanup_scope

    def watching(*args, should_stop=lambda: False, **kwargs):
        while not should_stop():
            time.sleep(.01)
        seen_stop.append(True)
        return real(*args, should_stop=should_stop, **kwargs)

    monkeypatch.setattr(cleanup, "capture_cleanup_scope", watching)
    dialog = cd.CleanupConfirmDialog([folder(tmp_path)])
    worker = dialog._scope_worker
    dialog.reject()
    assert worker.wait(3000)
    assert seen_stop == [True]
    assert recycler == []
    dialog.deleteLater()


def test_an_unverifiable_target_is_named_before_confirming(qapp, tmp_path, recycler):
    ok = folder(tmp_path, "ok")
    gone = {"path": str(tmp_path / "gone"), "name": "gone", "risk": "Safe",
            "is_dir": True, "size_bytes": 1}
    dialog = cd.CleanupConfirmDialog([ok, gone])
    try:
        assert until(qapp, lambda: dialog._approved_scope is not None)
        assert "could not be verified" in dialog._scope_lbl.text()
        assert dialog._btn_confirm.isEnabled()
    finally:
        dialog._stop_scope_capture()
        dialog.deleteLater()
