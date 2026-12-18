"""A cleanup with nothing eligible cannot be started, and says why.

Saved and compact results can reach the confirmation dialog with no file
that matches the scan: results saved by an earlier version carry no per-file
checks, and a compact save drops the per-file rows. The scope check then
approves zero files. Confirming used to stay possible, so the "cleanup" ran
only to report every item as not verified. Now Confirm stays disabled, the
auto-confirm route ("Don't ask again") does not start either, and the dialog
says whether a new scan is what is needed.

The recycler is stubbed (see test_cleanup_scope_check_ui): nothing reaches
the Recycle Bin, and these tests never get as far as asking it.
"""
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.screens import cleanup_dialog as cd
from app.services.cleanup_engine import SCOPE_REASONS
from tests.test_cleanup_scope_check_ui import folder, recycler, until  # noqa: F401

NOTHING_TO_MOVE = "Nothing to move"
SUBLINE = "Nothing in this selection can be moved to the Recycle Bin."
RESCAN = ("These files could not be matched to the scan, so nothing can be moved. "
          "Results saved by an earlier version of Podbye, or saved in compact form "
          "after a large scan, do not include the file checks cleanup needs. Scan "
          "again, then clean up from the new results.")
UNVERIFIED = "None of these files could be verified, so nothing can be moved."
CHANGED = ("None of these files still match the scan, so nothing can be moved. "
           "They may have changed since the scan, often because an app is still "
           "using them. Close that app, scan again, then clean up from the new results.")
NO_FILES = ("This selection contains no files. Folders stay in place, so there "
            "is nothing to move.")


def saved_results():
    """A reopened session whose per-file rows are absent (compact or older)."""
    return SimpleNamespace(session_context=("saved", 1), findings=[], is_running=False)


def checked(qapp, dialog):
    assert until(qapp, lambda: dialog._approved_scope is not None)
    qapp.processEvents()  # let a queued auto-confirm run, if any
    return dialog


def assert_nothing_started(dialog, recycler):
    dialog._on_confirm()
    assert dialog._worker is None
    assert dialog.cleanup_result() is None
    assert recycler == []


def close(dialog):
    dialog._stop_scope_capture()
    dialog.deleteLater()


def test_saved_results_with_no_matching_file_cannot_be_confirmed(qapp, tmp_path, recycler):
    dialog = checked(qapp, cd.CleanupConfirmDialog([folder(tmp_path)],
                                                   scan_state=saved_results()))
    try:
        assert dialog._approved_scope.file_count == 0
        assert not dialog._btn_confirm.isEnabled()
        assert dialog._header_lbl.text() == NOTHING_TO_MOVE
        assert dialog._sub_lbl.text() == SUBLINE
        assert dialog._scope_lbl.text() == RESCAN
        assert dialog._btn_cancel.text() == "Close"
        assert_nothing_started(dialog, recycler)
    finally:
        close(dialog)


def test_no_move_plan_is_left_on_screen(qapp, tmp_path, recycler):
    # Second QA round: the guard held, but "Everything this will move" and its
    # list stayed visible under "Nothing to move".
    dialog = checked(qapp, cd.CleanupConfirmDialog([folder(tmp_path)],
                                                   scan_state=saved_results()))
    try:
        dialog.show()
        qapp.processEvents()
        plan = [w for w in dialog._confirm_only if w is not dialog._scope_lbl]
        assert plan, "the dialog tags its plan widgets"
        assert not any(w.isVisible() for w in plan)
        assert not dialog._btn_confirm.isVisible()
        assert dialog._scope_lbl.isVisible()
        assert "will move" not in "\n".join(
            w.text() for w in dialog.findChildren(cd.QLabel) if w.isVisible())
    finally:
        close(dialog)


def test_the_rescan_instruction_is_not_clipped(qapp, tmp_path, recycler, monkeypatch):
    # Second QA round: the label had 35 px and needed 50 at the dialog's size.
    # A saved scan is checked in the background, so the dialog is already on
    # screen, sized for its plan and a one-line status, when the result lands.
    monkeypatch.setattr(cd, "capture_cleanup_scope_inline", lambda *a, **k: None)
    dialog = cd.CleanupConfirmDialog([folder(tmp_path)], scan_state=saved_results())
    try:
        dialog.show()
        qapp.processEvents()
        checked(qapp, dialog)
        qapp.processEvents()
        label = dialog._scope_lbl
        assert label.text() == RESCAN
        assert label.height() >= label.heightForWidth(label.width())
    finally:
        close(dialog)


def test_the_auto_confirm_route_does_not_start_either(qapp, tmp_path, recycler):
    target = tmp_path / "cache.bin"
    target.write_bytes(b"fixture")
    item = {"path": str(target), "name": "cache.bin", "risk": "Safe", "is_dir": False,
            "size_bytes": 7}
    dialog = cd.CleanupConfirmDialog([item], scan_state=saved_results(), auto_confirm=True)
    try:
        assert dialog._btn_confirm.isHidden()  # dressed as progress, as before
        checked(qapp, dialog)
        assert dialog._worker is None and dialog.cleanup_result() is None
        assert recycler == []
        assert not dialog._confirm_pending
        assert dialog._progress_frame.isHidden()
        assert dialog._header_lbl.text() == NOTHING_TO_MOVE
        assert dialog._scope_lbl.text() == RESCAN
        assert dialog._btn_cancel.text() == "Close"
    finally:
        close(dialog)


def test_an_early_confirm_on_saved_results_is_dropped_not_run(
        qapp, tmp_path, recycler, monkeypatch):
    # Confirm pressed while the background check is still running waits for
    # it; when the check approves nothing, the pending confirm is dropped.
    monkeypatch.setattr(cd, "capture_cleanup_scope_inline", lambda *a, **k: None)
    dialog = cd.CleanupConfirmDialog([folder(tmp_path)], scan_state=saved_results())
    try:
        dialog._on_confirm()
        assert dialog._confirm_pending
        checked(qapp, dialog)
        assert not dialog._confirm_pending
        assert dialog._progress_frame.isHidden()
        assert not dialog._btn_confirm.isEnabled()
        assert_nothing_started(dialog, recycler)
    finally:
        close(dialog)


def test_unverifiable_items_name_their_reasons_without_asking_for_a_rescan(
        qapp, tmp_path, recycler):
    gone = {"path": str(tmp_path / "gone"), "name": "gone", "risk": "Safe",
            "is_dir": True, "size_bytes": 1}
    dialog = checked(qapp, cd.CleanupConfirmDialog([gone]))
    try:
        assert not dialog._btn_confirm.isEnabled()
        text = dialog._scope_lbl.text()
        assert text.startswith(UNVERIFIED)
        assert "• " + SCOPE_REASONS["missing"] in text
        assert RESCAN not in text
        assert_nothing_started(dialog, recycler)
    finally:
        close(dialog)


@pytest.mark.parametrize("asks_state", [True, False], ids=["scan-state", "rows-only"])
def test_a_fresh_scan_whose_files_changed_is_not_blamed_on_an_earlier_version(
        qapp, tmp_path, recycler, asks_state):
    # The scan recorded a check for the file, but the file no longer matches
    # it (an app still writing to a cache, typically). The rescan text said
    # the results came from an earlier version or a compact save: untrue here.
    item = folder(tmp_path)
    row = SimpleNamespace(path=str(Path(item["path"]) / "a.bin"), scan_stamp=b"\x01" * 32)
    fresh = SimpleNamespace(session_context=("scan", 1), findings=[row], is_running=False)
    if asks_state:
        fresh.restored_without_file_checks = lambda: False
    dialog = checked(qapp, cd.CleanupConfirmDialog([item], scan_state=fresh))
    try:
        assert dialog._approved_scope.file_count == 0
        assert dialog._approved_scope.reasons == {row.path: "changed"}
        assert not dialog._btn_confirm.isEnabled()
        assert dialog._header_lbl.text() == NOTHING_TO_MOVE
        assert dialog._scope_lbl.text() == CHANGED
        assert_nothing_started(dialog, recycler)
    finally:
        close(dialog)


def test_a_selection_of_empty_folders_says_there_are_no_files(qapp, tmp_path, recycler):
    empty = tmp_path / "empty"
    empty.mkdir()
    item = {"path": str(empty), "name": "empty", "risk": "Safe", "is_dir": True,
            "size_bytes": 0}
    dialog = checked(qapp, cd.CleanupConfirmDialog([item]))
    try:
        assert not dialog._btn_confirm.isEnabled()
        assert dialog._scope_lbl.text() == NO_FILES
        assert_nothing_started(dialog, recycler)
    finally:
        close(dialog)


def test_one_eligible_file_keeps_confirm_available(qapp, tmp_path, recycler):
    gone = {"path": str(tmp_path / "gone"), "name": "gone", "risk": "Safe",
            "is_dir": True, "size_bytes": 1}
    dialog = checked(qapp, cd.CleanupConfirmDialog([folder(tmp_path), gone]))
    try:
        assert dialog._approved_scope.file_count == 1
        assert dialog._btn_confirm.isEnabled()
        assert dialog._header_lbl.text() != NOTHING_TO_MOVE
        assert dialog._btn_cancel.text() == "Cancel"
    finally:
        close(dialog)


@pytest.mark.parametrize("key", [NOTHING_TO_MOVE, SUBLINE, RESCAN, UNVERIFIED, NO_FILES,
                                 CHANGED],
                         ids=["header", "subline", "rescan", "unverified", "no-files",
                              "changed"])
@pytest.mark.parametrize("code", ["de", "es", "fr", "pl", "uk"])
def test_every_line_is_translated(code, key):
    path = Path(__file__).resolve().parent.parent / "app" / "locales" / f"{code}.json"
    value = json.loads(path.read_text(encoding="utf-8")).get(key)
    assert value and value != key
