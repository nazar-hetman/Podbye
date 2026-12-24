"""A folder that holds something kept, and the rest is too large for the bin.

The check before a cleanup found that nothing fits and offered nothing more.
What fits by itself is offered first; permanent deletion only where nothing
does, for the parts that hold nothing kept or protected, through the question
Findings already has. Real files, all made here; the deletion itself is
recorded instead of made, except where a test is marked destructive.
"""
import os
import time
from types import SimpleNamespace

import pytest
from PySide6.QtWidgets import QMessageBox

from app.models import detail_actions as da
from app.models.permanent_policy import advice, remaining
from app.models.smart_entity import SmartEntity
from app.screens import folder_files
from app.screens import permanent_cleanup as pc
from app.screens.cleanup_dialog import CleanupConfirmDialog
from app.screens.findings_dashboard import CategoryDetailView
from app.screens.folder_files import FolderFileDialog
from app.services import cleanup_engine as engine
from app.services.keep_list import keep
from app.services.recycle_api import BatchReceipt
from app.services.recycle_bin import RecyclePolicy
from app.services.scanner import ScanWorker
from app.state.scan_state import ScanState
from app.state.session_store import cleanup_totals, load_cleanup_detail, load_cleanup_records

pytestmark = pytest.mark.qt
DELETE_ONE = engine._delete_one
LIMIT = 10
VIEWS = []       # left open, each would be restyled by every later test


def _until(qapp, done, seconds=20):
    deadline = time.monotonic() + seconds
    while not done():
        assert time.monotonic() < deadline, "it did not finish"
        qapp.processEvents()
        time.sleep(0.005)


@pytest.fixture
def deleted(qapp, monkeypatch):
    """A bin that holds LIMIT bytes. Nothing may reach it; deletions are only recorded."""
    gone = []

    def delete(entries, *_):
        gone.extend(entries)

    policy = RecyclePolicy(False, LIMIT)
    for where in (da, folder_files):
        monkeypatch.setattr(where, "_drive_refusal", lambda _p: "")
        monkeypatch.setattr(where, "_policy", lambda _p: policy)
    monkeypatch.setattr(engine, "_refuses_to_recycle", lambda _p, size: policy.refuses(size))
    monkeypatch.setattr(engine, "_cloud_roots", lambda: {})
    monkeypatch.setattr(engine, "_recycle_one", lambda *_: pytest.fail("recycled"))
    monkeypatch.setattr(engine, "recycle_batch", lambda *_: pytest.fail("recycled"))
    monkeypatch.setattr(engine, "_delete_one", delete)
    for box in ("information", "question"):
        monkeypatch.setattr(QMessageBox, box, lambda *a: pytest.fail(str(a[1:3])))
    yield gone
    while VIEWS:
        view = VIEWS.pop()
        view.close()
        view.deleteLater()
    qapp.processEvents()


def tree(root, files):
    for name, size in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x" * size)
    return root


class Run:
    """Move a folder to the Recycle Bin from its row, and take the way on offered."""

    def __init__(self, qapp, monkeypatch, root, *, press, risk="Review", kind="media_collection",
                 contained=(), choose=None, confirm=True, before_delete=lambda: None,
                 after_scan=lambda: None, beside=()):
        from app.services.entity_detector import CLASSIFIER_VERSION
        seen = []
        for folder in (root, *beside):
            scan = ScanWorker(str(folder))
            scan.batch_ready.connect(seen.extend)
            scan.run()
        after_scan()
        state = self.state = ScanState()
        state._session_id, state._scan_mode = "s", "smart"
        state._classifier_version = CLASSIFIER_VERSION
        state.add_findings(seen)
        for folder in (root, *beside):
            files = [f for f in seen if not f.is_dir and f.path.replace("\\", "/").startswith(
                folder.as_posix() + "/")]
            state._entities.append(SmartEntity(
                path=str(folder), name=folder.name, entity_type=kind, risk=risk,
                size_bytes=sum(f.size_bytes for f in files), file_count=len(files),
                contained_paths=list(map(str, contained if folder is root else ()))))
        self.box = self.asked = self.picked = self.result = None

        def confirm_dialog(dialog):
            _until(qapp, lambda: dialog._approved_scope is not None)
            self.box = SimpleNamespace(
                move=dialog._btn_confirm.isEnabled(), text=dialog._capacity_lbl.text(),
                fit=not dialog._btn_fit.isHidden(), delete=not dialog._btn_permanent.isHidden(),
                cancel=dialog._btn_cancel.isDefault())
            if press == "move":
                dialog._btn_confirm.click()
                _until(qapp, lambda: dialog._result is not None)
                self.moved = dialog._result
                if not dialog._btn_permanent.isHidden():
                    dialog._btn_permanent.click()
                dialog.reject()
                return 0
            {"fit": dialog._btn_fit, "delete": dialog._btn_permanent,
             "cancel": dialog._btn_cancel}[press].click()
            return 0

        def pick(dialog):
            _until(qapp, lambda: dialog.files is not None)
            self.picked = (set(dialog.files.paths), set(dialog.files.checked))
            return 1

        def ask(dialog):
            _until(qapp, lambda: dialog._plan is None)
            self.asked = SimpleNamespace(
                goes=dialog._estimate.text(), stays=dialog._stays.text(),
                paths=dialog._paths.toPlainText().splitlines(),
                left=dialog._stay_paths.toPlainText().splitlines(),
                tick=dialog._understood is not None, can=dialog._delete.isEnabled(),
                cancel=dialog._cancel.isDefault(), targets=set(dialog._targets))
            if dialog._understood is not None:
                dialog._understood.setChecked(True)
            before_delete()
            if confirm and dialog._delete.isEnabled():
                dialog._delete.click()
                _until(qapp, lambda: dialog.result is not None)
            else:
                dialog._cancel.click()
            self.result = dialog.result
            return 0

        monkeypatch.setattr(CleanupConfirmDialog, "exec", confirm_dialog)
        monkeypatch.setattr(FolderFileDialog, "exec", pick)
        monkeypatch.setattr(pc.PermanentCleanupDialog, "exec", ask)
        self.view = view = CategoryDetailView()
        view.set_scan_state(state)
        view.set_category("Media", [e.to_dict() for e in state._entities])
        if choose is None:
            view._model.set_checked_rows(range(1 + len(beside)), True)
        else:
            view._model.set_file_selection(0, list(choose), folder_sizes=choose)
        try:
            view._show_cleanup()
        finally:
            view.stop_background_work()
            VIEWS.append(view)


def paths(root, *names):
    return {str(root / name) for name in names}


# ── permanent deletion, where nothing fits ────────────────────────

@pytest.mark.parametrize("real", [
    False, pytest.param(True, marks=pytest.mark.destructive)])
def test_only_what_is_not_kept_is_offered_and_deleted(qapp, monkeypatch, tmp_path, deleted, real):
    if real:
        monkeypatch.setattr(engine, "_delete_one", DELETE_ONE)
    root = tree(tmp_path / "films", {
        "big": 50, "more/one": 20, "more/two": 30, "deep/kept/k": 5, "deep/other": 40})
    assert keep(str(root / "deep" / "kept"))
    run = Run(qapp, monkeypatch, root, press="delete")
    assert (run.box.move, run.box.fit, run.box.delete, run.box.cancel) == (
        False, False, True, True)
    assert "can't be undone" in run.box.text

    ask = run.asked
    assert ask.goes == "Will be permanently deleted: 4 files · 140 B"
    assert ask.stays == "Will stay on disk: 1 file · 5 B"
    assert ask.paths == [f"{size} B  ·  {root / name}" for size, name in (
        (50, "big"), (50, "more"), (40, "deep/other"))]
    assert ask.left == [f"5 B  ·  {root / 'deep' / 'kept'}  —  You excluded it from cleanup"]
    assert ask.tick and not ask.can and ask.cancel
    assert {os.path.normpath(p) for p in ask.targets} == paths(root, "big", "more", "deep/other")

    if real:
        assert (root / "deep" / "kept" / "k").exists()
        assert sorted(p.name for p in root.rglob("*")) == ["deep", "k", "kept"]
    else:
        assert set(deleted) == paths(
            root, "big", "more", "more/one", "more/two", "deep/other")
    [row] = [run.view._model.get_entity(i) for i in range(run.view._model.rowCount())]
    assert (row["size_bytes"], row["file_count"]) == (5, 1)
    [record] = load_cleanup_records()
    assert record["mode"] == "permanent" and record["total_bytes_freed"] == 140
    assert len(load_cleanup_detail(record)["outcomes"]["not_recycled"]) == 3
    assert cleanup_totals()["permanent_bytes"] == 140


def test_cancel_deletes_nothing(qapp, monkeypatch, tmp_path, deleted):
    root = tree(tmp_path / "films", {"big": 50, "kept": 5})
    keep(str(root / "kept"))
    run = Run(qapp, monkeypatch, root, press="cancel")
    assert run.asked is None
    run = Run(qapp, monkeypatch, root, press="delete", confirm=False)
    assert run.asked.targets and not deleted and not load_cleanup_records()


def test_protected_nested_and_changed_content_stays_and_is_named(
        qapp, monkeypatch, tmp_path, deleted):
    root = tree(tmp_path / "films", {
        "big": 50, "kept": 5, "home/.ssh/id": 60, "home/film": 70, "listed/x": 30,
        "changed/c": 40})
    keep(str(root / "kept"))
    run = Run(qapp, monkeypatch, root, press="delete", contained=[root / "listed"],
              after_scan=lambda: (root / "changed" / "c").write_bytes(b"y" * 41))
    assert set(deleted) == paths(root, "big")
    why = dict(line.split("  ·  ")[1].split("  —  ") for line in run.asked.left)
    assert set(why) == paths(root, "home", "changed/c", "listed", "kept")
    assert why[str(root / "listed")] == "Listed as a separate item"
    assert "changed" in why[str(root / "changed" / "c")].lower()
    assert run.asked.stays == "Will stay on disk: 5 files · 206 B"


def test_a_part_with_one_changed_file_stays_whole_and_says_why(
        qapp, monkeypatch, tmp_path, deleted):
    root = tree(tmp_path / "films", {"big": 50, "sub/kept": 5, "sub/part/same": 20,
                                     "sub/part/changed": 30})
    keep(str(root / "sub" / "kept"))
    run = Run(qapp, monkeypatch, root, press="delete",
              after_scan=lambda: (root / "sub/part/changed").write_bytes(b"y" * 31))
    assert set(deleted) == paths(root, "big")
    line, _ = run.asked.left
    assert line.startswith(f"51 B  ·  {root / 'sub' / 'part'}  —  ") and "changed" in line.lower()


def test_a_part_kept_while_the_question_is_open_is_left(qapp, monkeypatch, tmp_path, deleted):
    root = tree(tmp_path / "films", {"big": 50, "more/one": 60, "kept": 5})
    keep(str(root / "kept"))
    run = Run(qapp, monkeypatch, root, press="delete",
              before_delete=lambda: keep(str(root / "more" / "one")))
    assert set(deleted) == paths(root, "big")
    assert [os.path.normpath(p) for p in run.result.skipped_kept] == [str(root / "more")]


def test_a_bin_that_is_off_shows_both_sides_too(qapp, monkeypatch, tmp_path, deleted):
    """There the question comes at once, without the dialog for a move."""
    monkeypatch.setattr(da, "_drive_refusal", lambda _p: "bin_disabled")
    monkeypatch.setattr(engine, "_refuses_to_recycle", lambda *_: "bin_disabled")
    root = tree(tmp_path / "films", {"small": 4, "kept": 5})
    keep(str(root / "kept"))
    run = Run(qapp, monkeypatch, root, press="delete")
    assert run.box is None and set(deleted) == paths(root, "small")
    assert run.asked.stays == "Will stay on disk: 1 file · 5 B" and run.asked.tick


def test_long_lists_name_ten_paths_of_each(qapp, monkeypatch, tmp_path, deleted):
    sizes = {f"go{i:02}": 20 + i for i in range(13)}
    root = tree(tmp_path / "films", {**sizes, **{f"stay{i:02}": 11 + i for i in range(12)}})
    for i in range(12):
        keep(str(root / f"stay{i:02}"))
    run = Run(qapp, monkeypatch, root, press="delete", confirm=False)
    goes, stays = run.asked.paths, run.asked.left
    assert len(goes) == len(stays) == 11
    assert (goes[-1], stays[-1]) == ("+3 more", "+2 more")
    assert goes[0].endswith(str(root / "go12")), "the largest first"
    assert run.asked.goes.endswith("13 files · 338 B")
    assert run.asked.stays.endswith("12 files · 198 B")


@pytest.mark.parametrize("risk, kind, name, tick", [
    ("Review", "archive_group", "data.zip", True),
    ("Optional", "archive_group", "holiday.jpg", True),
    ("Optional", "archive_group", "sub/letter.docx", True),
    ("Optional", "archive_group", "data.zip", False),
    ("Optional", "node_modules", "readme.md", False),
])
def test_review_and_personal_files_need_the_tick(
        qapp, monkeypatch, tmp_path, deleted, risk, kind, name, tick):
    root = tree(tmp_path / "things", {name: 50, "kept.zip": 5})
    keep(str(root / "kept.zip"))
    run = Run(qapp, monkeypatch, root, press="delete", risk=risk, kind=kind, confirm=False)
    assert run.asked.tick is tick and run.asked.can is not tick


def test_chosen_files_that_are_each_too_large_are_no_dead_end(
        qapp, monkeypatch, tmp_path, deleted):
    root = tree(tmp_path / "films", {"a": 50, "b": 60, "c": 70})
    chosen = {str(root / "a"): 50, str(root / "b"): 60}
    run = Run(qapp, monkeypatch, root, press="delete", choose=chosen)
    assert set(deleted) == set(chosen)
    assert run.asked.stays == "" and run.asked.paths == list(chosen)


# ── what fits comes first ─────────────────────────────────────────

def test_what_fits_is_offered_first_and_only_ticks(qapp, monkeypatch, tmp_path, deleted):
    root = tree(tmp_path / "films", {"big": 50, "small": 6, "tiny": 3, "mid": 8, "kept": 2})
    keep(str(root / "kept"))
    run = Run(qapp, monkeypatch, root, press="fit")
    assert run.box.fit and not run.box.delete and not run.box.move and run.box.cancel
    assert "films fit on their own" in run.box.text
    assert run.picked == (paths(root, "big", "small", "tiny", "mid"), paths(root, "mid"))
    assert set(run.view._model.file_selection(0)) == paths(root, "mid")
    assert run.asked is None and not deleted


def test_a_protected_or_kept_file_is_not_what_fits(qapp, monkeypatch, tmp_path, deleted):
    root = tree(tmp_path / "films", {"big": 50, "home/.ssh/id": 3, "kept": 2})
    keep(str(root / "kept"))
    run = Run(qapp, monkeypatch, root, press="delete")
    assert not run.box.fit and set(deleted) == paths(root, "big")

    tree(root, {"small": 4})
    run = Run(qapp, monkeypatch, root, press="fit")
    assert run.picked == (paths(root, "big", "small"), paths(root, "small"))


# ── after a move that took the rest of the selection ──────────────

@pytest.fixture
def recycled(deleted, monkeypatch):
    """As *deleted*, with a bin that takes what fits. Recorded, not moved."""
    taken = []
    monkeypatch.setattr(engine, "recycle_batch", lambda sent, *_: (
        taken.extend(sent) or BatchReceipt(tuple(sent))))
    return taken


def test_a_mixed_selection_shows_both_sides_too(
        qapp, monkeypatch, tmp_path, deleted, recycled):
    root = tree(tmp_path / "films", {"big": 50, "deep/kept/k": 5, "deep/new": 40,
                                     "home/.ssh/id": 30})
    fits = tree(tmp_path / "other", {"small": 6})
    keep(str(root / "deep" / "kept"))
    run = Run(qapp, monkeypatch, root, press="move", beside=[fits])
    assert run.box.move and recycled == [str(fits / "small")]
    ask = run.asked
    assert ask.goes == "Will be permanently deleted: 2 files · 90 B"
    assert ask.paths == [f"50 B  ·  {root / 'big'}", f"40 B  ·  {root / 'deep' / 'new'}"]
    # Of the folder it takes part of. What was moved has been reported already.
    assert ask.stays == "Will stay on disk: 2 files · 35 B"
    assert [line.split("  —  ")[0] for line in ask.left] == [
        f"30 B  ·  {root / 'home'}", f"5 B  ·  {root / 'deep' / 'kept'}"]
    assert ask.tick and not ask.can and ask.cancel
    assert set(deleted) == paths(root, "big", "deep/new")
    assert [r["mode"] for r in load_cleanup_records()] == ["permanent", "recycle_bin"]


@pytest.mark.parametrize("kind, name, tick", [
    ("archive_group", "holiday.jpg", True), ("archive_group", "app.sqlite", True),
    ("archive_group", "data.zip", False), ("node_modules", "readme.md", False)])
def test_the_tick_after_a_mixed_selection(
        qapp, monkeypatch, tmp_path, deleted, recycled, kind, name, tick):
    # A personal file that was moved, or stays, says nothing about what goes.
    root = tree(tmp_path / "things", {name: 50, "kept.pdf": 5})
    fits = tree(tmp_path / "other", {"letter.docx": 6})
    keep(str(root / "kept.pdf"))
    run = Run(qapp, monkeypatch, root, press="move", beside=[fits], risk="Optional",
              kind=kind, confirm=False)
    assert run.asked.tick is tick and run.asked.can is not tick and run.asked.left
    assert not deleted


# ── a folder that goes whole ──────────────────────────────────────

@pytest.mark.parametrize("risk, kind, name, tick", [
    ("Review", "archive_group", "data.zip", True),
    ("Optional", "archive_group", "sub/letter.docx", True),
    ("Optional", "archive_group", "clip.mp4", True),
    ("Optional", "archive_group", "app.sqlite", True),
    ("Optional", "archive_group", "data.zip", False),
    ("Optional", "node_modules", "readme.md", False),
    ("Safe", "cache_folder", "thumb.png", False),
])
def test_a_whole_folder_needs_the_same_tick(
        qapp, monkeypatch, tmp_path, deleted, risk, kind, name, tick):
    root = tree(tmp_path / "things", {name: 50, "more.bin": 5})
    run = Run(qapp, monkeypatch, root, press="delete", risk=risk, kind=kind, confirm=False)
    assert run.asked.tick is tick and run.asked.can is not tick
    assert run.asked.stays == "" and run.asked.paths == [str(root)]


def test_the_extra_copy_of_a_document_needs_no_tick():
    """One copy stays, whatever is in it."""
    item = dict(path="T:/a.pdf", entity_type="duplicate_group", risk="Optional",
                removable_duplicate_paths=["T:/b.pdf"])
    assert advice({"T:/b.pdf": None}, [item], {"T:/b.pdf": "T:/b.pdf"}) == ""


# ── the gate ──────────────────────────────────────────────────────

@pytest.mark.parametrize("change, why, offered", [
    ({}, "too_large", True), ({}, "bin_disabled", True), ({}, "no_recycle_bin", True),
    ({}, "policy_unknown", False), ({}, "filesystem_unsupported", False), ({}, "bin_full", False),
    ({"risk": "Protected"}, "too_large", False),
    ({"entity_type": "application"}, "too_large", False),
    ({"entity_type": "dev_workspace"}, "too_large", False),
    ({"cloud_sync_provider": "OneDrive"}, "too_large", False),
])
def test_a_refusal_alone_authorizes_nothing(tmp_path, change, why, offered):
    item = dict(path=str(tmp_path), name="x", entity_type="media_collection", risk="Review",
                is_dir=True)
    item.update(change)
    forecast = da.RecycleForecast(0, 0, {}, {str(tmp_path): 1}, {str(tmp_path): why})
    assert da.only_permanent_now([item], forecast) == ([0] if offered else [])


def test_a_kept_folder_is_never_offered(tmp_path):
    keep(str(tmp_path))
    item = dict(path=str(tmp_path), entity_type="media_collection", risk="Review", is_dir=True)
    forecast = da.RecycleForecast(0, 0, {}, {}, {str(tmp_path): "too_large"})
    assert da.only_permanent_now([item], forecast) == []


def test_what_stays_is_read_from_the_disk(tmp_path):
    """Also what nothing gave a reason for, such as a file made since."""
    root = tree(tmp_path / "films", {"go": 9, "a/b/go": 9, "a/b/new": 4, "a/c/d": 5})
    left = remaining([str(root)], [str(root / "go"), str(root / "a/b/go")], {})
    assert [(r.path, r.files, r.size) for r in left] == [
        (str(root / "a" / "c"), 1, 5), (str(root / "a" / "b" / "new"), 1, 4)]
    assert remaining([str(root)], [str(root)], {}) == []


@pytest.mark.parametrize("language", ["English", "Ukrainian", "German",
                                      "Spanish", "French", "Polish"])
def test_both_sides_are_readable_in_every_language(
        qapp, monkeypatch, tmp_path, deleted, language):
    from app.i18n import get_language, set_language
    from app.themes.theme_manager import build_qss
    root = tree(tmp_path / "films", {**{f"go{i}.mp4": 50 for i in range(12)}, "kept": 5})
    keep(str(root / "kept"))
    before, style = get_language(), qapp.styleSheet()
    set_language(language)
    qapp.setStyleSheet(build_qss("forest"))
    item = dict(path=str(root), name="films", entity_type="media_collection", risk="Review",
                is_dir=True)
    seen = []
    scan = ScanWorker(str(root))
    scan.batch_ready.connect(seen.extend)
    scan.run()
    dialog = pc.PermanentCleanupDialog.for_findings([item], session_id="s", observations=seen)
    try:
        dialog.show()
        _until(qapp, lambda: dialog._plan is None)
        qapp.processEvents()
        for label in (dialog._estimate, dialog._stays, dialog._advice, dialog._why,
                      dialog._warning):
            assert label.isVisible() and label.height() >= label.heightForWidth(label.width())
        assert dialog._paths.height() >= 100 and dialog._stay_paths.height() >= 100
        text = dialog._stays.text() + dialog._estimate.text() + dialog._stay_paths.toPlainText()
        assert ("Will" in text) == (language == "English") == ("You excluded" in text)
    finally:
        dialog.close()
        dialog.deleteLater()
        set_language(before)
        qapp.setStyleSheet(style)
        qapp.processEvents()
