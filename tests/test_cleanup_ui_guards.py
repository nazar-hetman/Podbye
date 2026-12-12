"""Safety boundaries between Quick, Findings, and the shared scan state."""
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QObject, Qt, Signal, QTimer
from PySide6.QtWidgets import QMessageBox

from app.i18n import tr
from app.main import PodbyeWindow
from app.screens import quick_cleanup as quick
from app.screens.cleanup_dialog import CleanupConfirmDialog, remaining_temp_selection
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


@pytest.mark.parametrize("flag", ["cancelled", "session_changed", None])
@pytest.mark.parametrize("moved", [False, True])
def test_interrupted_receipt_is_never_reported_as_complete(
        screen, monkeypatch, tmp_path, flag, moved):
    a, b = (str(tmp_path / name) for name in ("a.tmp", "b.tmp"))
    category = QuickCleanupCategory("user_temp", "Temp Files", str(tmp_path), [a, b], 80, 2)
    monkeypatch.setattr(screen, "refresh_recycle_bin", lambda: None)
    monkeypatch.setattr("app.state.session_store.save_cleanup_record", lambda **kw: True)
    screen._on_category_found(category)
    screen._on_scan_done()
    screen._cleaning_plan = [(screen._rows[0], category)]
    result = engine.CleanupResult(
        succeeded=[a] if moved else [], bytes_by_path={a: 40} if moved else {},
        unattempted=[b] if moved else [a, b], cancelled=flag == "cancelled",
        session_changed=flag == "session_changed")
    screen._on_cleanup_done(result)
    assessment = screen._rows[0].assessment
    assert assessment.state == (quick.STATE_PARTIAL if moved else quick.STATE_SKIPPED)
    assert assessment.skipped_count == len(result.unattempted)
    assert tr("Not attempted") in assessment.breakdown_label
    assert screen._btn_clean.text() != tr("Cleanup complete")
    assert screen._info_key_labels["categories"].text() == tr("Not attempted")
    assert tr("Not attempted") in screen._cat_summary_lbl.text()
    assert "categories cleaned" not in screen._subtitle_lbl.text()
    dialog = CleanupConfirmDialog([{"path": p, "risk": "Review"} for p in (a, b)])
    try:
        dialog._on_finished(result)
        assert dialog._header_lbl.text() == (tr("Cleanup cancelled") if result.cancelled
                                              else tr("Cleanup finished with issues"))
        assert [path for reason, path, _ in dialog._issues
                if reason == tr("Not attempted")] == result.unattempted
    finally:
        dialog.close()
        dialog.deleteLater()


@pytest.mark.parametrize("new_session", [False, True])
def test_receipt_uses_session_identity_without_renewing_revoked_guard(
        qapp, tmp_path, monkeypatch, new_session):
    isolated_disk(monkeypatch)
    monkeypatch.setattr("app.state.session_store.save_cleanup_record", lambda **kw: True)
    path = _temp_file(tmp_path, monkeypatch).paths[0]
    other = tmp_path / "kept.txt"
    other.write_bytes(b"x")
    state = completed_scan(path, other)
    dialog = CleanupConfirmDialog(
        [{"path": path, "risk": "Safe", "size_bytes": 40}], scan_state=state)
    try:
        assert dialog._scope_worker.wait(3000)
        qapp.processEvents()
        guard = dialog._guard
        assert guard()
        if new_session:
            state.clear()
        else:
            state.remove_entities_by_path({str(other)}, bytes_by_path={str(other): 1})
        assert not guard()
        calls = []
        remove = state.remove_entities_by_path
        monkeypatch.setattr(state, "remove_entities_by_path",
                            lambda paths, **kw: calls.append(paths) or remove(paths, **kw))
        dialog._on_finished(engine.CleanupResult(
            succeeded=[path], bytes_by_path={path: 40},
            permanent_candidates={str(other): object()}))
        assert calls == ([] if new_session else [{path}])
        assert dialog._guard is guard and not dialog._is_session_current()
        assert dialog._btn_permanent.isHidden()
    finally:
        dialog.close()
        dialog.deleteLater()


@pytest.fixture
def split_temp(tmp_path, monkeypatch):
    isolated_disk(monkeypatch)
    stale, ready = tmp_path / "stale.tmp", tmp_path / "ready.tmp"
    stale.write_bytes(b"x" * 51)
    ready.write_bytes(b"y" * 20)
    synthetic_temp(monkeypatch, [stale, ready])
    calls, history = [], []
    monkeypatch.setattr(engine, "_recycle_one", calls.append)
    monkeypatch.setattr("app.state.session_store.save_cleanup_record",
                        lambda **kw: history.append(kw) or True)
    paths = [str(stale), str(ready)]
    category = QuickCleanupCategory(
        "user_temp", "Temp Files", str(tmp_path), paths, 71, 2,
        scan_scope=scan_scope_for(paths), rule_id="temp_file", policy_code="verified_temp")
    return category, calls, history


def _temp_row(path, **kwargs):
    return dict(path=path, risk="Safe", rule_id="temp_file", policy_code="verified_temp", **kwargs)


@pytest.mark.parametrize("kind", ["files", "list", "cancel"])
def test_findings_review_after_temp_disappears(qapp, split_temp, kind):
    from pathlib import Path

    category, calls, history = split_temp
    stale, ready = category.paths
    state = completed_scan(stale, ready)
    items = [_temp_row(p, is_dir=False) for p in category.paths]
    if kind == "list":
        items = [_temp_row(category.subtitle, entity_type="temp_folder", size_bytes=71,
                           removable_file_paths=category.paths)]
    Path(stale).unlink()
    dialog = CleanupConfirmDialog(items, auto_confirm=True, scan_state=state)
    try:
        assert dialog._scope_worker.wait(5000)
        qapp.processEvents()
        assert dialog._worker is None and not calls
        assert dialog._btn_confirm.isEnabled() and not dialog._may_skip_confirmation()
        assert "20 B" in dialog._sub_lbl.text() and "20 B" in dialog._safe_count_lbl.text()
        assert [(t["path"], t["size_bytes"]) for t in dialog._armed_targets()] == [(ready, 20)]
        assert tr("Excluded temporary files") in dialog._scope_lbl.text()
        assert dialog._plan_list.model().rowCount() == 1
        assert ready in dialog._plan_list.model().index(0, 0).data()
        if kind == "cancel":
            dialog._btn_cancel.click()
            assert not calls and not history
            return
        dialog._btn_confirm.click()
        assert dialog._worker.wait(5000)
        qapp.processEvents()
        assert calls == [ready]
        assert [item["path"] for item in history[0]["items"]] == [ready]
        assert history[0]["items"][0]["size"] == 20
    finally:
        dialog.close()
        dialog.deleteLater()


@pytest.mark.parametrize("action", ["accept", "cancel", "changed_again"])
def test_quick_review_after_temp_becomes_busy(
        qapp, screen, split_temp, monkeypatch, action):
    from pathlib import Path

    category, calls, history = split_temp
    busy, ready = category.paths
    monkeypatch.setattr(engine.cleanup_policy, "temp_issue",
                        lambda path, **kwargs: "busy" if path == busy else "")
    screen._on_category_found(category)
    screen._on_scan_done()
    seen = []
    execute = QMessageBox.exec

    def review(dialog):
        seen.append((dialog.text(), dialog.informativeText(), dialog.detailedText()))
        if action == "changed_again":
            Path(ready).write_bytes(b"new")
        role = QMessageBox.RejectRole if action == "cancel" else QMessageBox.AcceptRole
        button = next(b for b in dialog.buttons() if dialog.buttonRole(b) == role)
        QTimer.singleShot(0, dialog, button.click)
        QTimer.singleShot(2000, dialog, dialog.reject)
        return execute(dialog)

    monkeypatch.setattr(QMessageBox, "exec", review)
    screen._btn_clean.click()
    assert screen._scope_worker.wait(5000)
    qapp.processEvents()
    assert len(seen) == 1
    title, info, details = seen[0]
    assert "20 B" in title and "20 B" in info and "71 B" not in info
    assert details.startswith(ready) and busy in details and tr("Excluded temporary files") in info
    if action == "cancel":
        assert screen._worker is None and not calls and not history
        return
    assert screen._worker.wait(5000)
    qapp.processEvents()
    assert calls == ([ready] if action == "accept" else [])
    assert screen._cleaning_plan[0][1].paths == [ready]
    assert screen._rows[0].category.paths == [ready]
    assert screen._rows[0].category.size_bytes == 20
    assert [item["path"] for item in history[0]["items"]] == [ready]
    assert category.paths == [busy, ready]


def test_temp_subset_rejects_global_errors_ambiguous_owners_and_trees(split_temp):
    from pathlib import Path

    category, _, _ = split_temp
    stale, ready = category.paths
    Path(stale).write_bytes(b"changed")
    rows = [_temp_row(stale), _temp_row(ready)]
    capture = engine.capture_cleanup_scope(
        category.paths, selection_scopes=rows, scan_scope=category.scan_scope)
    assert capture.reasons == {stale: "changed"}
    assert remaining_temp_selection(capture, rows)[0]["path"] == ready
    for field in ({"risk": "Optional"}, {"is_dir": True}, {"policy_code": ""},
                  {"entity_type": "duplicate_group"}, {"cloud_sync_provider": "OneDrive"}):
        assert not remaining_temp_selection(capture, [dict(rows[0], **field), rows[1]])
    assert not remaining_temp_selection(capture, rows + [rows[0]])
    for reason in ("sync_unknown", "elevated", "disabled", "link", "unreadable", "kept"):
        capture.reasons[stale] = reason
        assert not remaining_temp_selection(capture, rows)
    capture.reasons[stale] = "missing"
    assert remaining_temp_selection(capture, rows)[0]["path"] == ready
    capture.revision -= 1
    assert not remaining_temp_selection(capture, rows)


def test_one_policy_refusal_blocks_partial_temp_review_in_both_forms(
        qapp, screen, split_temp, tmp_path, monkeypatch):
    category, calls, history = split_temp
    busy, ready = category.paths
    third = tmp_path / "blocked.tmp"
    third.write_bytes(b"x" * 8)
    category.paths.append(str(third))
    category.scan_scope.update(scan_scope_for([third]))
    category.file_count += 1
    category.size_bytes += 8
    synthetic_temp(monkeypatch, category.paths)
    monkeypatch.setattr(engine.cleanup_policy, "temp_issue",
                        lambda path, **kwargs: {busy: "busy", str(third): "disabled"}.get(path, ""))
    prompts = []
    monkeypatch.setattr(QMessageBox, "exec", lambda dialog: prompts.append(dialog.text()))
    screen._on_category_found(category)
    screen._on_scan_done()
    screen._btn_clean.click()
    assert screen._scope_worker.wait(5000)
    qapp.processEvents()
    assert screen._worker is None and not prompts
    dialog = CleanupConfirmDialog(
        [_temp_row(p) for p in category.paths], auto_confirm=True,
        scan_state=completed_scan(*category.paths))
    try:
        assert dialog._scope_worker.wait(5000)
        qapp.processEvents()
        assert ready in dialog._approved_scope.plans
        assert set(dialog._approved_scope.reasons.values()) == {"busy", "disabled"}
        assert not dialog._btn_confirm.isEnabled()
        dialog._on_confirm()
        assert dialog._worker is None and not calls and not history
    finally:
        dialog.close()
        dialog.deleteLater()
