import os
from pathlib import Path
import subprocess
from threading import Event
import time

import pytest
from PySide6.QtCore import QTimer, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from app.screens.permanent_cleanup import PermanentCleanupDialog
from app.screens.quick_cleanup import QuickCleanupScreen
from app.services import cleanup_engine as engine
from app.services.keep_list import keep
from app.services.quick_cleanup_detector import QuickCleanupCategory
from app.state.session_store import load_cleanup_detail, load_cleanup_records


def run(worker):
    results = []
    worker.finished.connect(results.append)
    worker.run()
    return results[0]


def refuse(paths, monkeypatch):
    paths = [str(p) for p in paths]
    monkeypatch.setattr(engine, "_refuses_to_recycle", lambda *_: "too_large")
    return run(engine.CleanupWorker(paths, approved_scope=engine.capture_cleanup_scope(paths)))


def test_refused_scope_requires_separate_delete_approval(tmp_path, monkeypatch):
    target = tmp_path / "disposable"
    target.mkdir()
    file = target / "payload"
    file.write_bytes(b"fixture")
    original = str(target)
    receipt = refuse([target], monkeypatch)
    assert file.read_bytes() == b"fixture"
    assert receipt.skipped_not_recyclable == {original: "too_large"}
    assert set(receipt.permanent_candidates) == {original}
    result = run(engine.CleanupWorker([original], mode=engine.CleanupWorker.MODE_PERMANENT,
                                     perm_delete_enabled=True))
    assert not result.succeeded and file.exists()
    unverified = run(engine.CleanupWorker([original], approved_scope={}))
    assert not unverified.permanent_candidates and file.exists()


def test_freshly_confirmed_retry_refuses_changed_scope(tmp_path, monkeypatch):
    target = tmp_path / "disposable"
    target.mkdir()
    (target / "original").write_bytes(b"fixture")
    receipt = refuse([target], monkeypatch)
    added = target / "new"
    added.write_bytes(b"not approved")
    result = run(engine.CleanupWorker.for_permanent_retry(receipt.permanent_candidates))
    assert not result.succeeded and added.read_bytes() == b"not approved"


def test_partial_folder_removal_records_only_removed_members(tmp_path, monkeypatch):
    target = tmp_path / "disposable"
    target.mkdir()
    removed = target / "a"
    locked = target / "b"
    removed.write_bytes(b"removed")
    locked.write_bytes(b"locked")
    receipt = refuse([target], monkeypatch)
    remove = engine.remove_verified

    def fail_second(path, *args, **kwargs):
        if Path(path) == locked:
            raise PermissionError("fixture denial")
        return remove(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(engine, "remove_verified", fail_second)
        result = run(engine.CleanupWorker.for_permanent_retry(receipt.permanent_candidates))
    assert result.succeeded == [str(removed)]
    assert result.not_recycled == result.succeeded
    assert result.bytes_by_path == {str(removed): 7}
    assert result.failed == [str(target)] and locked.read_bytes() == b"locked"


@pytest.mark.parametrize("reason", ["keep", "cloud", "session", "cancel"])
def test_retry_revalidates_authority(tmp_path, monkeypatch, reason):
    target = tmp_path / "disposable"
    target.mkdir()
    member = target / "file"
    member.write_bytes(b"fixture")
    receipt = refuse([target], monkeypatch)
    active = True
    if reason == "keep":
        assert keep(str(target))
    elif reason == "cloud":
        monkeypatch.setattr(engine, "_cloud_roots", lambda: {target.as_posix().lower(): "fixture"})
    elif reason == "session":
        active = False
    worker = engine.CleanupWorker.for_permanent_retry(
        receipt.permanent_candidates, session_is_current=lambda: active)
    if reason == "cancel":
        worker.cancel()
    monkeypatch.setattr(engine, "_delete_one", lambda *_: pytest.fail("unsafe delete attempted"))
    assert not run(worker).succeeded
    assert member.read_bytes() == b"fixture"


def test_protected_descendant_is_not_offered_and_is_rechecked(tmp_path, monkeypatch):
    target = tmp_path / "disposable"
    target.mkdir()
    secret = target / ".ssh"
    secret.mkdir()
    member = secret / "fixture"
    member.write_bytes(b"protected")
    assert not refuse([target], monkeypatch).permanent_candidates
    # Even an internal caller supplying the correct scope token cannot
    # authorize a protected descendant.
    token = engine.cleanup_scope_token(str(target))
    plan = {str(target): engine.PermanentCandidate(token, 9, False)}
    monkeypatch.setattr(engine, "_delete_one", lambda *_: pytest.fail("protected deletion attempted"))
    result = run(engine.CleanupWorker.for_permanent_retry(plan))
    assert result.skipped_protected == [str(target)]
    assert member.read_bytes() == b"protected"


def test_new_member_during_delete_is_never_removed(tmp_path, monkeypatch):
    target = tmp_path / "disposable"
    target.mkdir()
    first = target / "original"
    first.write_bytes(b"fixture")
    receipt = refuse([target], monkeypatch)
    added = target / "arrived-after-preflight"
    remove = engine.remove_verified

    def add_before_remove(path, *args, **kwargs):
        if Path(path) == target:  # the same handle API now removes empty directories
            return remove(path, *args, **kwargs)
        assert Path(path) == first
        added.write_bytes(b"new")
        return remove(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(engine, "remove_verified", add_before_remove)
        result = run(engine.CleanupWorker.for_permanent_retry(receipt.permanent_candidates))
    assert result.succeeded == [str(first)] and result.failed == [str(target)]
    assert added.read_bytes() == b"new"


def test_retry_rejects_junction_added_to_verified_folder(tmp_path, monkeypatch):
    target = tmp_path / "disposable"
    target.mkdir()
    (target / "approved").write_bytes(b"file")
    outside = tmp_path / "unchecked-folder"
    outside.mkdir()
    untouched = outside / "untouched"
    untouched.write_bytes(b"fixture")
    receipt = refuse([target], monkeypatch)
    assert str(target) in receipt.permanent_candidates
    alias = target / "junction"
    subprocess.run(
        ["powershell", "-NoProfile", "-Command",
         "New-Item -ItemType Junction -Path $env:PODBYE_TEST_ALIAS "
         "-Target $env:PODBYE_TEST_OUTSIDE | Out-Null"],
        env={**os.environ, "PODBYE_TEST_ALIAS": str(alias),
             "PODBYE_TEST_OUTSIDE": str(outside)},
        check=True, capture_output=True,
    )
    assert alias.is_junction()
    monkeypatch.setattr(engine, "_delete_one", lambda *_: pytest.fail("junction deletion attempted"))
    result = run(engine.CleanupWorker.for_permanent_retry(receipt.permanent_candidates))
    assert result.skipped_protected == [str(target)]
    assert untouched.read_bytes() == b"fixture"


def wait_ui(qapp, predicate, seconds=20):
    # A deadline, not a count of polls: before its first deletion the worker
    # reads the machine's cloud folders and walks the item, and on a loaded
    # machine that alone has taken over three seconds.
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        qapp.processEvents()
        if predicate():
            return
        QTest.qWait(10)
    pytest.fail("cleanup UI did not finish")


def _drain(qapp, screen):
    """Join the screen's threads and deliver what they posted. A completion
    that arrives later writes its History record into the next test's profile."""
    assert screen.stop_background_work(20000)
    qapp.processEvents()


# Quick Cleanup's way there. Findings has its own:
# tests/test_a_refused_file_stays.py.
def test_real_gui_refusal_cancel_then_separate_permanent_delete(
        qapp, tmp_path, monkeypatch):
    # Disposable, small on disk. Simulate a Recycle Bin quota below its size.
    folder = tmp_path / "synthetic-large-folder"
    folder.mkdir()
    selected = folder / "payload"
    selected.write_bytes(b"fixture" * 128)
    sibling = tmp_path / "unchecked"
    sibling.write_bytes(b"keep")
    monkeypatch.setattr(engine, "_refuses_to_recycle", lambda *_: "too_large")
    monkeypatch.setattr(engine, "_recycle_one", lambda *_: pytest.fail("unexpected recycle"))
    screen = QuickCleanupScreen()
    screen.set_settings_store({"confirm_risky_cleanup": False})
    screen._on_category_found(QuickCleanupCategory(
        "browser_cache", "Fixture cache", "", [str(folder)], 896, 1))
    screen._on_scan_done()
    screen.show()
    try:
        _refuse_cancel_then_delete(qapp, screen, folder, selected, sibling)
    finally:
        _drain(qapp, screen)
        screen.close()
        # Deleted by Qt rather than left for Python's cycle collector, which
        # frees a parentless screen at an arbitrary later point.
        screen.deleteLater()


def _refuse_cancel_then_delete(qapp, screen, folder, selected, sibling):
    QTest.mouseClick(screen._btn_clean, Qt.LeftButton)
    wait_ui(qapp, screen._btn_permanent.isVisible)
    assert selected.read_bytes() == b"fixture" * 128

    def interact(confirm):
        observed = []

        def with_modal():
            dialog = QApplication.activeModalWidget()
            if not isinstance(dialog, PermanentCleanupDialog):
                QTimer.singleShot(10, screen, with_modal)
                return
            observed.extend((dialog._paths.toPlainText(), dialog._warning.text(),
                             dialog._cancel.isDefault()))
            if not confirm:
                QTest.mouseClick(dialog._cancel, Qt.LeftButton)
                return
            QTest.mouseClick(dialog._delete, Qt.LeftButton)
            def close_after_result():
                if dialog.result is None:
                    QTimer.singleShot(10, dialog, close_after_result)
                else:
                    observed.append(dialog._warning.text())
                    QTest.mouseClick(dialog._cancel, Qt.LeftButton)
            close_after_result()

        QTimer.singleShot(0, screen, with_modal)
        QTest.mouseClick(screen._btn_permanent, Qt.LeftButton)
        assert observed[0] == str(folder)
        assert "can't be undone" in observed[1]
        assert observed[2] is True
        return observed

    interact(False)
    assert selected.exists() and len(load_cleanup_records()) == 1
    observed = interact(True)
    assert "1 permanently deleted" in observed[-1]
    assert not folder.exists() and sibling.read_bytes() == b"keep"
    records = load_cleanup_records()
    assert [r["mode"] for r in records] == ["permanent", "recycle_bin"]
    assert load_cleanup_detail(records[0])["outcomes"]["not_recycled"] == [str(folder)]
    assert records[0]["total_bytes_freed"] == 896


def test_confirmation_rejects_changes_made_while_open(qapp, tmp_path, monkeypatch):
    root = tmp_path / "disposable"
    root.mkdir()
    original = root / "original"
    original.write_bytes(b"fixture")
    offered = refuse([root], monkeypatch).permanent_candidates
    dialog = PermanentCleanupDialog(offered, session_id="fixture")
    dialog.show()
    QTest.qWait(20)
    (root / "late").write_bytes(b"outside confirmation")
    QTest.mouseClick(dialog._delete, Qt.LeftButton)
    wait_ui(qapp, lambda: dialog.result is not None)
    assert dialog.result.failed == [str(root)] and original.read_bytes() == b"fixture"
    assert "0 permanently deleted" in dialog._warning.text()
    dialog.close()


def test_gui_cancellation_during_first_item_keeps_next_item(qapp, tmp_path, monkeypatch):
    first, second = tmp_path / "first", tmp_path / "second"
    first.write_bytes(b"first")
    second.write_bytes(b"second")
    offered = refuse([first, second], monkeypatch).permanent_candidates
    delete = engine._delete_one
    entered, release = Event(), Event()

    def pause_after_first(entries, result, *rest):
        outcome = delete(entries, result, *rest)
        if str(first) in entries:
            entered.set()
            release.wait(4)
        return outcome

    monkeypatch.setattr(engine, "_delete_one", pause_after_first)
    dialog = PermanentCleanupDialog(offered, session_id="fixture")
    dialog.show()
    try:
        QTest.mouseClick(dialog._delete, Qt.LeftButton)
        wait_ui(qapp, entered.is_set)
        QTest.mouseClick(dialog._cancel, Qt.LeftButton)
    except BaseException:
        # Never leave a deleting worker running into the next test.
        if dialog._worker is not None:
            dialog._worker.cancel()
        release.set()
        if dialog._worker is not None:
            dialog._worker.wait(20000)
        raise
    finally:
        release.set()
    wait_ui(qapp, lambda: dialog.result is not None)
    assert not first.exists() and second.read_bytes() == b"second"
    assert dialog.result.succeeded == [str(first)]
    assert dialog.result.unattempted == [str(second)]
    record = load_cleanup_detail(load_cleanup_records()[0])
    assert record["cancelled"] and record["result_state"] == "partial"
    assert record["outcomes"]["unattempted"] == [str(second)]
    assert "1 not attempted" in dialog._warning.text()
    dialog.close()


def test_a_file_with_another_name_frees_nothing(tmp_path, monkeypatch):
    """Its space comes back only when the last name is gone."""
    file, other = tmp_path / "one.bin", tmp_path / "other.bin"
    file.write_bytes(b"fixture")
    os.link(file, other)
    receipt = refuse([file], monkeypatch)
    candidate = receipt.permanent_candidates[str(file)]
    assert (candidate.estimated_bytes, candidate.linked) == (0, 1)
    result = run(engine.CleanupWorker.for_permanent_retry(receipt.permanent_candidates))
    assert result.succeeded == [str(file)] and not file.exists()
    assert other.read_bytes() == b"fixture"
    assert result.total_bytes_freed == 0
