"""Findings: what no Recycle Bin can take stays until a question of its own.

For a while Findings offered nothing at all here, which left a file on a memory
stick, or one larger than the bin, with no way out. Now it asks as Windows
does: how many, how much, why the bin cannot take it, and that it is final.
Cancel is the default, nothing can switch the question off, and what was
deleted is recorded as deleted.

Who is never asked matters as much, and is decided by the cleanup engine, not
only by which buttons a screen shows. Real files, all made here; the bin's
answer is set by the test.
"""
import time
from pathlib import Path

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QCheckBox, QPushButton

from app.models import detail_actions as da
from app.screens.cleanup_dialog import CleanupConfirmDialog
from app.screens.permanent_cleanup import PermanentCleanupDialog, PlanWorker
from app.services import cleanup_engine as engine
from app.services.keep_list import keep
from app.services.recycle_api import BatchReceipt
from app.services.workers import stop_worker
from app.state.session_store import (
    cleanup_totals, load_cleanup_detail, load_cleanup_records)


def _until(qapp, done, seconds=20):
    deadline = time.monotonic() + seconds
    while not done():
        assert time.monotonic() < deadline, "the cleanup did not finish"
        qapp.processEvents()
        # Not QTest.qWait: it keeps Python's lock, and a worker that needs
        # 0.02 seconds took eleven.
        time.sleep(0.01)


@pytest.fixture
def refuses(monkeypatch):
    """The Recycle Bin's answer to everything; nothing may reach it."""
    def says(why):
        monkeypatch.setattr(engine, "_refuses_to_recycle", lambda *_: why)
    monkeypatch.setattr(engine, "_cloud_roots", lambda: {})
    monkeypatch.setattr(engine, "_recycle_one", lambda *_: pytest.fail("unexpected recycle"))
    monkeypatch.setattr(engine, "recycle_batch", lambda *_: pytest.fail("unexpected recycle"))
    says("too_large")
    return says


@pytest.fixture
def big(tmp_path):
    path = tmp_path / "big.iso"
    path.write_bytes(b"fixture" * 128)
    return path


def _item(path, **extra):
    return {"path": str(path), "name": path.name, "risk": "Optional",
            "is_dir": path.is_dir(), "entity_type": "archive", "size_bytes": 896, **extra}


@pytest.fixture
def ask(qapp):
    """Open the question for *items* and wait until it is ready."""
    opened = []

    def show(*items):
        dialog = PermanentCleanupDialog.for_findings(list(items), session_id="s1")
        opened.append(dialog)
        dialog.show()
        _until(qapp, lambda: dialog._plan is None)
        return dialog

    yield show
    for dialog in opened:
        if dialog._worker is not None:
            assert stop_worker(dialog._worker, 20000)
        qapp.processEvents()
        dialog.close()
        dialog.deleteLater()
        qapp.processEvents()


# ── the question ─────────────────────────────────────────────────

@pytest.mark.qt
@pytest.mark.parametrize("why,said", [
    ("too_large", "Too large for the Recycle Bin on"),
    ("no_recycle_bin", "has no Recycle Bin."),
    ("bin_disabled", "The Recycle Bin is turned off for"),
])
def test_it_says_how_much_why_and_that_it_is_final(big, refuses, ask, why, said):
    refuses(why)
    dialog = ask(_item(big))
    assert dialog._estimate.text() == "1 item · 896 B"
    assert said in dialog._why.text()
    assert dialog._warning.text() == "This can't be undone."
    assert dialog._paths.toPlainText() == str(big)
    assert big.exists()


@pytest.mark.qt
def test_cancel_is_the_default_and_nothing_can_switch_the_question_off(big, refuses, ask, qapp):
    dialog = ask(_item(big))
    assert dialog._cancel.isDefault() and not dialog._delete.isDefault()
    assert not dialog._delete.autoDefault()
    assert not dialog.findChildren(QCheckBox)
    QTest.keyClick(dialog, Qt.Key_Return)
    qapp.processEvents()
    assert not dialog.isVisible() and dialog.result is None
    assert big.exists() and not load_cleanup_records()


# ── what Podbye advises keeping ──────────────────────────────────

@pytest.mark.qt
@pytest.mark.parametrize("name,change,why", [
    ("big.iso", {"risk": "Review", "entity_type": "download_item"},
     "Podbye cannot tell whether you still need it."),
    ("photos.zip", {"risk": "Review", "entity_type": "photo_collection"},
     "No program can make these files again."),
    # Whatever they were rated.
    ("a.bin", {"entity_type": "document_folder"}, "No program can make these files again."),
    ("a.bin", {"entity_type": "database"}, "Removing it deletes that data."),
    ("film.MP4", {"entity_type": "download_item"}, "No program can make these files again."),
    ("notes.pdf", {"entity_type": "download_item"}, "No program can make these files again."),
    ("app.sqlite", {"entity_type": "download_item"}, "Removing it deletes that data."),
])
def test_deleting_what_podbye_advises_keeping_needs_a_tick(
        tmp_path, refuses, ask, qapp, name, change, why):
    path = tmp_path / name
    path.write_bytes(b"mine")
    dialog = ask(_item(path, **change))
    assert dialog._advice.isVisibleTo(dialog)
    assert dialog._advice.text().startswith("Podbye advises keeping this.\n")
    assert why in dialog._advice.text()
    [tick] = dialog.findChildren(QCheckBox)
    assert tick.text() == "I understand this can't be recovered" and not tick.isChecked()
    assert dialog._cancel.isDefault() and not dialog._delete.isEnabled()
    QTest.mouseClick(dialog._delete, Qt.LeftButton)
    dialog._start()
    assert dialog._worker is None and path.exists(), "started without the tick"

    tick.click()
    assert dialog._delete.isEnabled() and dialog._cancel.isDefault()
    tick.click()
    assert not dialog._delete.isEnabled(), "the tick was taken back"
    tick.click()
    QTest.mouseClick(dialog._delete, Qt.LeftButton)
    _until(qapp, lambda: dialog.result is not None)
    assert not path.exists() and not tick.isVisibleTo(dialog)
    assert not dialog._advice.isVisibleTo(dialog)


@pytest.mark.qt
@pytest.mark.parametrize("change", [
    {"entity_type": "archive_group"}, {"entity_type": "installer"},
    {"risk": "Safe", "entity_type": "temp_folder"}])
def test_an_ordinary_item_keeps_the_ordinary_question(big, refuses, ask, change):
    dialog = ask(_item(big, **change))
    assert not dialog._advice.isVisibleTo(dialog) and not dialog.findChildren(QCheckBox)
    assert dialog._delete.isEnabled() and dialog._cancel.isDefault()


@pytest.mark.qt
def test_a_mixed_selection_says_which_ones(tmp_path, big, refuses, ask):
    mine = tmp_path / "photos.bin"
    mine.write_bytes(b"mine")
    dialog = ask(_item(big), _item(mine, risk="Review", entity_type="photo_collection"))
    text = dialog._advice.text()
    assert text.startswith("Podbye advises keeping 1 of these 2 items.")
    assert "photos.bin: No program" in text and "big.iso" not in text
    assert not dialog._delete.isEnabled()


@pytest.mark.qt
def test_the_reason_is_never_a_stored_english_sentence(big, refuses, ask):
    from app.i18n import get_language, set_language
    before = get_language()
    set_language("Ukrainian")
    try:
        dialog = ask(_item(big, risk="Review", entity_type="ai_models",
                           risk_reason="ollama appears to be installed — keep this data"))
        head, why = dialog._advice.text().split("\n")
        assert head == "Podbye радить це залишити."
        assert why.startswith("Програм") and "keep this data" not in why
    finally:
        set_language(before)


@pytest.mark.qt
def test_the_list_of_what_would_go_can_be_read(qapp, big, refuses, ask):
    """It was pale text on white wherever Windows itself is set to light."""
    from app.themes.theme_manager import build_qss
    before = qapp.styleSheet()
    qapp.setStyleSheet(build_qss("forest"))
    try:
        dialog = ask(_item(big))
        qapp.processEvents()
        image = dialog._paths.grab().toImage()
        corner = image.pixelColor(image.width() - 12, image.height() - 12)
        assert corner.lightness() < 80
    finally:
        qapp.setStyleSheet(before)


@pytest.mark.qt
@pytest.mark.parametrize("language", ["English", "Ukrainian", "German",
                                      "Spanish", "French", "Polish"])
def test_long_advice_is_never_cut_off(qapp, tmp_path, refuses, ask, language):
    from app.i18n import get_language, set_language
    from app.themes.theme_manager import build_qss
    before, style = get_language(), qapp.styleSheet()
    set_language(language)
    qapp.setStyleSheet(build_qss("forest"))
    try:
        items = []
        for n in range(6):
            path = tmp_path / f"a rather long name for one folder of models {n}"
            path.write_bytes(b"mine")
            items.append(_item(path, risk="Review", entity_type="ai_models"))
        dialog = ask(*items)
        qapp.processEvents()
        for label in (dialog._advice, dialog._why, dialog._warning):
            assert label.height() >= label.heightForWidth(label.width())
        assert "2" in dialog._advice.text().split("\n")[-1], "+2 more"
        assert dialog._paths.height() >= 60
    finally:
        set_language(before)
        qapp.setStyleSheet(style)


@pytest.mark.qt
def test_the_extra_copy_of_a_photo_is_no_reason_to_warn(tmp_path, refuses, ask):
    """One copy stays, and it is compared again before the other goes."""
    first, extra = tmp_path / "a.jpg", tmp_path / "b.jpg"
    for path in (first, extra):
        path.write_bytes(b"same")
    dialog = ask(_copies(first, extra))
    assert dialog._delete.isEnabled() and not dialog.findChildren(QCheckBox)


@pytest.mark.qt
def test_the_question_after_a_cleanup_gives_the_same_advice(qapp, big, refuses, monkeypatch):
    """The other way to it: a recycle that left the file behind."""
    dialog = CleanupConfirmDialog([_item(big, risk="Review", entity_type="photo_collection")])
    seen = []

    def look(question):
        seen.append((question._advice.text(), question._delete.isEnabled()))
    monkeypatch.setattr(PermanentCleanupDialog, "exec", look)
    try:
        _until(qapp, lambda: dialog._approved_scope is not None)
        capture = dialog._approved_scope
        paths = [str(big)]
        worker = engine.CleanupWorker(paths, approved_scope=capture,
                                      selection_scopes=dialog._items)
        worker.finished.connect(lambda result: setattr(dialog, "_result", result))
        worker.run()
        assert list(dialog._result.permanent_candidates) == paths
        dialog._review_permanent()
    finally:
        assert stop_worker(dialog._scope_worker, 20000)
        dialog.close()
        dialog.deleteLater()
        qapp.processEvents()
    assert seen[0][0].startswith("Podbye advises keeping this.") and not seen[0][1]


@pytest.mark.qt
def test_deleting_is_recorded_and_counted_as_permanent(big, refuses, ask, qapp):
    dialog = ask(_item(big))
    QTest.mouseClick(dialog._delete, Qt.LeftButton)
    _until(qapp, lambda: dialog.result is not None)
    assert not big.exists()
    assert dialog.result.not_recycled == [str(big)]
    [record] = load_cleanup_records()
    assert record["mode"] == "permanent" and record["total_bytes_freed"] == 896
    assert load_cleanup_detail(record)["outcomes"]["not_recycled"] == [str(big)]
    totals = cleanup_totals()
    assert (totals["permanent_bytes"], totals["permanent_items"]) == (896, 1)
    assert totals["recycled_bytes"] == 0 and totals["cleanups"] == 1


@pytest.mark.qt
def test_a_file_changed_while_the_question_was_open_is_left(big, refuses, ask, qapp):
    dialog = ask(_item(big))
    big.write_bytes(b"something new")
    QTest.mouseClick(dialog._delete, Qt.LeftButton)
    _until(qapp, lambda: dialog.result is not None)
    assert big.read_bytes() == b"something new" and not dialog.result.succeeded


# ── after a recycle that took the rest ───────────────────────────

@pytest.mark.qt
def test_a_refused_file_stays_and_the_dialog_offers_the_separate_question(
        qapp, big, refuses, monkeypatch):
    monkeypatch.setattr(engine, "_delete_one", lambda *_: pytest.fail("a permanent deletion"))
    dialog = CleanupConfirmDialog([_item(big)])
    dialog.show()
    try:
        _until(qapp, dialog._btn_confirm.isEnabled)
        assert dialog._btn_permanent.isHidden(), "offered before anything was refused"
        QTest.mouseClick(dialog._btn_confirm, Qt.LeftButton)
        _until(qapp, lambda: dialog.cleanup_result() is not None)
        result = dialog.cleanup_result()
        assert big.exists() and not result.succeeded and not result.not_recycled
        assert result.skipped_not_recyclable == {str(big): "too_large"}
        shown = [b.text() for b in dialog.findChildren(QPushButton) if b.isVisibleTo(dialog)]
        assert "Close" in shown and "Delete permanently…" in shown
    finally:
        assert stop_worker(dialog._scope_worker, 20000)
        assert stop_worker(dialog._worker, 20000)
        qapp.processEvents()
        dialog.close()
        dialog.deleteLater()
        qapp.processEvents()
    [record] = load_cleanup_records()
    assert record["mode"] == "recycle_bin"
    assert load_cleanup_detail(record)["outcomes"]["not_recycled"] == []


# ── never asked ──────────────────────────────────────────────────

def _plan(*items):
    results = []
    worker = PlanWorker(list(items))
    worker.finished.connect(results.append)
    worker.run()
    return results[0]


def test_control_an_ordinary_file_is_offered(big, refuses):
    plan = _plan(_item(big))
    assert list(plan.permanent_candidates) == [str(big)]
    assert plan.permanent_candidates[str(big)].reason == "too_large"
    assert big.exists() and not plan.succeeded


_COPIES = {"entity_type": "duplicate_group"}


@pytest.mark.parametrize("change", [
    {"risk": "Protected"},
    {"actionability": "protected"},
    {"actionability": "kept"},
    {"entity_type": "application"},
    {"entity_type": "application", "uninstall_string": "C:/x/unins.exe"},
    {"entity_type": "portable_app"},
    {"entity_type": "game"},
    {"entity_type": "development_environment"},
    {"entity_type": "dev_workspace"},
    {"gone": "missing"},
], ids=lambda c: "-".join(map(str, c.values()))[:40])
def test_these_are_never_offered(tmp_path, refuses, change):
    folder = tmp_path / "thing"
    folder.mkdir()
    (folder / "file.bin").write_bytes(b"x")
    item = _item(folder, **{"entity_type": "cache_folder", **change})
    assert not _plan(item).permanent_candidates
    assert not da.only_permanently([item])


def test_a_kept_item_is_never_offered(big, refuses):
    assert keep(str(big))
    assert not _plan(_item(big)).permanent_candidates
    assert not da.only_permanently([_item(big)])


def test_a_protected_place_is_never_offered_whatever_the_finding_says(tmp_path, refuses):
    folder = tmp_path / ".ssh"
    folder.mkdir()
    secret = folder / "id"
    secret.write_bytes(b"x")
    plan = _plan(_item(secret))
    assert plan.skipped_protected == [str(secret)] and not plan.permanent_candidates


def _copies(keeper, extra, **more):
    rows = [{"path": str(p), "size_bytes": 896, "drive": p.drive, "volume": p.anchor}
            for p in (keeper, extra)]
    return {"path": str(keeper), "name": "copies", "risk": "Safe",
            "entity_type": "duplicate_group", "removable_duplicate_paths": [str(extra)],
            "duplicate_count": 2, "duplicate_locations": rows, "size_bytes": 896, **more}


def test_duplicates_shown_for_inspection_are_never_offered(tmp_path, big, refuses):
    extra = tmp_path / "copy.iso"
    extra.write_bytes(big.read_bytes())
    # Control: complete, on one drive, and the kept copy is compared first.
    assert _plan(_copies(big, extra)).permanent_candidates[str(extra)].keeper == str(big)

    elsewhere = _copies(big, extra)
    elsewhere["duplicate_locations"][1]["volume"] = "Q:\\"
    incomplete = _copies(big, extra, duplicate_locations=[])
    for item in (elsewhere, incomplete):
        assert not _plan(item).permanent_candidates
        assert not da.only_permanently([item])


@pytest.mark.parametrize("why", ["policy_unknown", "filesystem_unsupported"])
def test_not_knowing_is_no_reason_to_offer_it(big, refuses, why):
    refuses(why)
    plan = _plan(_item(big))
    assert plan.skipped_not_recyclable == {str(big): why} and not plan.permanent_candidates


@pytest.fixture
def holds_15(monkeypatch, refuses):
    """A bin that holds 15 bytes; what it takes is recorded, not moved."""
    taken = []
    monkeypatch.setattr(engine, "_refuses_to_recycle",
                        lambda _path, size: "too_large" if size > 15 else "")
    monkeypatch.setattr(engine, "recycle_batch", lambda paths, *_: (
        taken.extend(paths) or BatchReceipt(tuple(paths))))
    return taken


def _folder(root, **files):
    root.mkdir()
    for name, size in files.items():
        (root / name).write_bytes(b"x" * size)
    return root


def _recycle(*items):
    paths = [i["path"] for i in items]
    results = []
    worker = engine.CleanupWorker(
        paths, approved_scope=engine.capture_cleanup_scope(paths), selection_scopes=list(items))
    worker.finished.connect(results.append)
    worker.run()
    return results[0]


@pytest.mark.qt
def test_a_folder_too_large_by_itself_gets_the_question_a_file_gets(
        tmp_path, holds_15, ask, qapp):
    folder = _folder(tmp_path / "many", a=10, b=10)
    dialog = ask(_item(folder, entity_type="cache_folder", size_bytes=20))
    assert "Too large for the Recycle Bin on" in dialog._why.text()
    assert dialog._warning.text() == "This can't be undone."
    assert dialog._cancel.isDefault() and folder.exists()
    QTest.mouseClick(dialog._delete, Qt.LeftButton)
    _until(qapp, lambda: dialog.result is not None)
    assert not folder.exists() and dialog.result.not_recycled == [str(folder)]
    [record] = load_cleanup_records()
    assert record["mode"] == "permanent" and record["total_bytes_freed"] == 20


def test_a_folder_is_weighed_whole_when_something_inside_it_is_kept(tmp_path, holds_15):
    """Its parts would each fit, but half a folder is not what was chosen."""
    folder = _folder(tmp_path / "many", a=10, b=10, mine=10)
    assert keep(str(folder / "mine"))
    plan = _plan(_item(folder, entity_type="cache_folder"))
    assert {Path(p).name for p in plan.permanent_candidates} == {"a", "b"}
    assert set(plan.skipped_not_recyclable.values()) == {"too_large"}
    assert (folder / "mine").exists()


def test_items_too_large_only_together_go_until_the_bin_is_full(tmp_path, holds_15):
    items = [_item(_folder(tmp_path / n, f=10), entity_type="cache_folder") for n in "abc"]
    assert not _plan(*items).permanent_candidates
    result = _recycle(*items)
    assert holds_15 == [str(tmp_path / "a" / "f")]
    assert result.skipped_not_recyclable == {
        str(tmp_path / "b"): "bin_full", str(tmp_path / "c"): "bin_full"}
    assert not result.permanent_candidates
    assert (tmp_path / "b" / "f").exists() and (tmp_path / "c" / "f").exists()


def test_a_smaller_item_still_goes_after_one_that_no_longer_fits(tmp_path, holds_15):
    items = [_item(_folder(tmp_path / n, f=size), entity_type="cache_folder")
             for n, size in (("a", 10), ("b", 10), ("c", 5))]
    result = _recycle(*items)
    assert list(result.skipped_not_recyclable) == [str(tmp_path / "b")]
    assert holds_15 == [str(tmp_path / "a" / "f"), str(tmp_path / "c" / "f")]


def test_making_the_plan_removes_nothing_even_when_the_bin_has_room(big, refuses):
    refuses("")
    plan = _plan(_item(big))
    assert plan.failed == [str(big)] and big.exists()
    assert plan.errors_by_path[str(big)] == engine.BIN_TAKES_IT


def test_a_program_is_never_offered_for_permanent_deletion(monkeypatch):
    monkeypatch.setattr(da, "_drive_refusal", lambda _p: "no_recycle_bin")
    program = {"path": "E:/Tools/Thing", "name": "Thing", "entity_type": "portable_app",
               "risk": "Review", "size_bytes": 5}
    assert da.together_outlook([program]).refused
    assert not da.only_permanently([program])
