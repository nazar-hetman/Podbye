import os
from pathlib import Path
import subprocess
from threading import Event
import time

import pytest
from PySide6.QtCore import QTimer, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from app.screens.cleanup_dialog import CleanupConfirmDialog
from app.screens.permanent_cleanup import PermanentCleanupDialog
from app.screens.quick_cleanup import QuickCleanupScreen
from app.services import cleanup_engine as engine
from app.services.keep_list import keep
from app.services.quick_cleanup_detector import QuickCleanupCategory
from app.state.session_store import load_cleanup_records
from tests.cleanup_plan import (
    isolated_disk, run_cleanup as run, scan_scope_for, simulate_parent_issue, synthetic_temp, worker_for,
)
from tests.scan_fixture import completed_scan


def refuse(paths, monkeypatch):
    paths = [str(p) for p in paths]
    monkeypatch.setattr(engine, "_refuses_to_recycle", lambda *_: "too_large")
    isolated_disk(monkeypatch)
    synthetic_temp(monkeypatch, paths)
    result = run(worker_for(paths, temp=True))
    assert set(result.permanent_candidates) == set(paths)
    return result


def retry(receipt):
    return engine.CleanupWorker.for_permanent_retry(receipt.permanent_candidates,
                                                     session_is_current=lambda: True)


def test_refused_scope_requires_separate_delete_approval(tmp_path, monkeypatch):
    target = tmp_path / "disposable"
    target.mkdir()
    file = target / "payload.tmp"
    file.write_bytes(b"fixture")
    original = str(file)
    receipt = refuse([file], monkeypatch)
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
    file = target / "original.tmp"
    file.write_bytes(b"fixture")
    receipt = refuse([file], monkeypatch)
    file.write_bytes(b"changed")
    added = target / "new"
    added.write_bytes(b"not approved")
    result = run(retry(receipt))
    assert not result.succeeded and added.read_bytes() == b"not approved"
    assert file.read_bytes() == b"changed" and result.failed == [str(file)]


def test_partial_folder_removal_records_only_removed_members(tmp_path, monkeypatch):
    target = tmp_path / "disposable"
    target.mkdir()
    removed = target / "a.tmp"
    locked = target / "b.tmp"
    removed.write_bytes(b"removed")
    locked.write_bytes(b"locked")
    receipt = refuse([removed, locked], monkeypatch)
    mark = engine.file_stamp._mark_for_deletion

    def fail_second(handle):
        path = engine.file_stamp.win32file.GetFinalPathNameByHandle(handle, 0).removeprefix("\\\\?\\")
        if Path(path) == locked:
            raise PermissionError("fixture denial")
        assert Path(path) == removed
        mark(handle)

    with monkeypatch.context() as patch:
        patch.setattr(engine.file_stamp, "_mark_for_deletion", fail_second)
        result = run(retry(receipt))
    assert result.succeeded == [str(removed)]
    assert result.not_recycled == result.succeeded
    assert result.bytes_by_path == {str(removed): 7}
    assert result.failed == [str(locked)] and locked.read_bytes() == b"locked"
    assert result.policy_codes_by_path[str(locked)] == "failed"
    assert result.errors_by_path[str(locked)] == "fixture denial"


@pytest.mark.parametrize("reason", ["keep", "cloud", "session", "cancel"])
def test_retry_revalidates_authority(tmp_path, monkeypatch, reason):
    target = tmp_path / "disposable"
    target.mkdir()
    member = target / "file.tmp"
    member.write_bytes(b"fixture")
    receipt = refuse([member], monkeypatch)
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
    isolated_disk(monkeypatch)
    monkeypatch.setattr(engine, "_refuses_to_recycle", lambda *_: "too_large")
    refused = run(worker_for([target]))
    assert not refused.permanent_candidates and refused.skipped_protected == [str(target)]
    # A matching directory token on its own is not a reusable approval.
    token = engine.file_stamp.file_token(str(target))
    assert token
    plan = {str(target): engine.PermanentCandidate(token, 9, False)}
    monkeypatch.setattr(engine, "_delete_one", lambda *_: pytest.fail("protected deletion attempted"))
    result = run(engine.CleanupWorker.for_permanent_retry(plan, session_is_current=lambda: True))
    assert not result.succeeded and result.policy_codes_by_path[str(target)] == "invalid_plan"
    assert member.read_bytes() == b"protected"


def test_new_member_during_delete_is_never_removed(tmp_path, monkeypatch):
    target = tmp_path / "disposable"
    target.mkdir()
    first = target / "original.tmp"
    first.write_bytes(b"fixture")
    receipt = refuse([first], monkeypatch)
    added = target / "arrived-after-preflight"
    mark = engine.file_stamp._mark_for_deletion

    def add_before_delete(handle):
        path = engine.file_stamp.win32file.GetFinalPathNameByHandle(handle, 0).removeprefix("\\\\?\\")
        assert Path(path) == first
        added.write_bytes(b"new")
        mark(handle)

    with monkeypatch.context() as patch:
        patch.setattr(engine.file_stamp, "_mark_for_deletion", add_before_delete)
        result = run(retry(receipt))
    assert result.succeeded == [str(first)] and result.failed == []
    assert added.read_bytes() == b"new"


def test_retry_rejects_verified_parent_replaced_by_junction(tmp_path, monkeypatch):
    target = tmp_path / "disposable"
    target.mkdir()
    outside = tmp_path / "unchecked-folder"
    outside.mkdir()
    untouched = outside / "untouched.tmp"
    untouched.write_bytes(b"fixture")
    file = target / "untouched.tmp"
    file.write_bytes(b"fixture")
    receipt = refuse([file], monkeypatch)
    file.unlink()
    target.rmdir()
    alias = target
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
    result = run(retry(receipt))
    assert not result.succeeded and result.policy_codes_by_path[str(file)] == "link"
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


@pytest.mark.parametrize("surface", ["findings", "quick"])
def test_real_gui_refusal_cancel_then_separate_permanent_delete(
        qapp, tmp_path, monkeypatch, surface):
    # Disposable, small on disk. Simulate a Recycle Bin quota below its size.
    folder = tmp_path / "synthetic-large-folder"
    folder.mkdir()
    selected = folder / "payload.tmp"
    isolated_disk(monkeypatch)
    synthetic_temp(monkeypatch, [selected])
    selected.write_bytes(b"fixture" * 128)
    sibling = tmp_path / "unchecked"
    sibling.write_bytes(b"keep")
    monkeypatch.setattr(engine, "_refuses_to_recycle", lambda *_: "too_large")
    monkeypatch.setattr(engine, "_recycle_one", lambda *_: pytest.fail("unexpected recycle"))
    if surface == "findings":
        screen = CleanupConfirmDialog([{
            "path": str(selected), "name": selected.name, "risk": "Safe",
            "is_dir": False, "size_bytes": 896,
        }], scan_state=completed_scan(selected))
    else:
        screen = QuickCleanupScreen()
        screen.set_settings_store({"confirm_risky_cleanup": False})
        screen._on_category_found(QuickCleanupCategory(
            "user_temp", "Temp", "", [str(selected)], 896, 1,
            scan_scope=scan_scope_for([selected])))
        screen._on_scan_done()
    screen.show()
    button = screen._btn_confirm if surface == "findings" else screen._btn_clean
    wait_ui(qapp, button.isEnabled)
    QTest.mouseClick(button, Qt.LeftButton)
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
        assert observed[0] == str(selected)
        assert "cannot be undone" in observed[1]
        assert observed[2] is True
        return observed

    interact(False)
    assert selected.exists() and len(load_cleanup_records()) == 1
    observed = interact(True)
    assert "1 permanently deleted" in observed[-1]
    assert folder.is_dir() and not selected.exists() and sibling.read_bytes() == b"keep"
    records = load_cleanup_records()
    assert [r["mode"] for r in records] == ["permanent", "recycle_bin"]
    assert records[0]["outcomes"]["not_recycled"] == [str(selected)]
    assert records[0]["total_bytes_freed"] == 896
    screen.close()
    # Deleted by Qt rather than left for Python's cycle collector, which frees
    # a parentless dialog or screen at an arbitrary later point.
    screen.deleteLater()


def test_confirmation_rejects_changes_made_while_open(qapp, tmp_path, monkeypatch):
    root = tmp_path / "disposable"
    root.mkdir()
    original = root / "original.tmp"
    original.write_bytes(b"fixture")
    offered = refuse([original], monkeypatch).permanent_candidates
    dialog = PermanentCleanupDialog(offered, session_id="fixture",
                                    follow_up_of="first", session_is_current=lambda: True)
    dialog.show()
    QTest.qWait(20)
    original.write_bytes(b"outside confirmation")
    QTest.mouseClick(dialog._delete, Qt.LeftButton)
    wait_ui(qapp, lambda: dialog.result is not None)
    assert dialog.result.failed == [str(original)] and original.read_bytes() == b"outside confirmation"
    assert "0 permanently deleted" in dialog._warning.text()
    dialog.close()


def test_gui_cancellation_during_first_item_keeps_next_item(qapp, tmp_path, monkeypatch):
    first, second = tmp_path / "first.tmp", tmp_path / "second.tmp"
    first.write_bytes(b"first")
    second.write_bytes(b"second")
    offered = refuse([first, second], monkeypatch).permanent_candidates
    delete = engine._delete_one
    entered, release = Event(), Event()

    def pause_after_first(item, result, *rest):
        outcome = delete(item, result, *rest)
        if str(first) == item.path:
            entered.set()
            release.wait(4)
        return outcome

    monkeypatch.setattr(engine, "_delete_one", pause_after_first)
    dialog = PermanentCleanupDialog(offered, session_id="fixture",
                                    follow_up_of="first", session_is_current=lambda: True)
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
    record = load_cleanup_records()[0]
    assert record["cancelled"] and record["result_state"] == "partial"
    assert record["outcomes"]["unattempted"] == [str(second)]
    assert "1 not attempted" in dialog._warning.text()
    dialog.close()


@pytest.mark.parametrize("issue", ["link", "case_sensitive", "placeholder"])
def test_retry_refuses_new_ancestor_restriction(tmp_path, monkeypatch, issue):
    target = tmp_path / "item.tmp"
    target.write_bytes(b"fixture")
    receipt = refuse([target], monkeypatch)
    simulate_parent_issue(monkeypatch, tmp_path, issue)
    monkeypatch.setattr(engine, "_delete_one", lambda *_: pytest.fail("invalid retry"))
    result = run(retry(receipt))
    assert not result.succeeded and result.policy_codes_by_path[str(target)] == issue
    assert target.read_bytes() == b"fixture"


def test_retry_needs_a_live_session_even_with_a_verified_refusal(tmp_path, monkeypatch):
    target = tmp_path / "item.tmp"
    target.write_bytes(b"fixture")
    receipt = refuse([target], monkeypatch)
    monkeypatch.setattr(engine, "_delete_one", lambda *_: pytest.fail("missing session"))
    result = run(engine.CleanupWorker.for_permanent_retry(receipt.permanent_candidates))
    assert result.policy_codes_by_path[str(target)] == "invalid_plan"
    assert not result.succeeded and target.read_bytes() == b"fixture"


@pytest.mark.parametrize("reason", ["changed", "cancelled", "session_changed", "kept", "busy"])
def test_retry_stops_if_authority_changes_on_final_open(tmp_path, monkeypatch, reason):
    target = tmp_path / "item.tmp"
    target.write_bytes(b"approved")
    other = tmp_path / "other.tmp"
    other.write_bytes(b"untouched")
    receipt = refuse([target], monkeypatch)
    current = True
    worker = engine.CleanupWorker.for_permanent_retry(
        receipt.permanent_candidates, session_is_current=lambda: current)
    stamp = engine.file_stamp
    original = stamp._open

    def final_open(path, access, share):
        nonlocal current
        if path == str(target) and access == stamp._READ_ATTRIBUTES | stamp.win32con.DELETE:
            if reason == "changed":
                return original(str(other), access, share)
            if reason == "cancelled":
                worker.cancel()
            if reason == "session_changed":
                current = False
            if reason == "kept":
                assert keep(str(tmp_path))
            if reason == "busy":
                with target.open("rb"):
                    return original(path, access, share)
        return original(path, access, share)

    monkeypatch.setattr(stamp, "_open", final_open)
    monkeypatch.setattr(stamp, "_set_info", lambda *_: pytest.fail("unverified deletion"))
    result = run(worker)
    assert not result.succeeded and result.policy_codes_by_path[str(target)] == reason
    assert target.read_bytes() == b"approved" and other.read_bytes() == b"untouched"
