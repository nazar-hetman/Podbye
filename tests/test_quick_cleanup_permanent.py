"""Quick Cleanup: what no Recycle Bin can take is asked about as Findings asks.

That the bin refuses an item authorizes nothing. It has to pass what Findings
asks of a permanent deletion as well: not kept, not Protected, nothing of
another row's inside it, every file as the scan found it. The planner and the
dialog are Findings' own. Real files, all made here; the deletion itself is
recorded instead of made, except where a test is marked destructive.
"""
import os
import stat
import time

import pytest
from PySide6.QtWidgets import QMessageBox

from app.models import detail_actions as da
from app.screens import quick_cleanup as qc
from app.screens.permanent_cleanup import PermanentCleanupDialog
from app.services import cleanup_engine as engine
from app.services.keep_list import keep
from app.services.quick_cleanup_detector import QuickCleanupCategory
from app.state.session_store import cleanup_totals, load_cleanup_detail, load_cleanup_records

pytestmark = pytest.mark.qt
DELETE = "Delete permanently…"
DELETE_ONE = engine._delete_one


def _until(qapp, done, seconds=20):
    deadline = time.monotonic() + seconds
    while not done():
        assert time.monotonic() < deadline, "it did not finish"
        qapp.processEvents()
        time.sleep(0.005)


@pytest.fixture
def bin_off(monkeypatch):
    """No bin on any drive. Nothing may reach one; deletions are only recorded."""
    deleted = []

    def delete(entries, *_):
        deleted.extend(p for p, info in entries.items() if stat.S_ISREG(info.st_mode))

    monkeypatch.setattr(da, "_drive_refusal", lambda _p: "bin_disabled")
    monkeypatch.setattr(engine, "_refuses_to_recycle", lambda *_: "bin_disabled")
    monkeypatch.setattr(engine, "_cloud_roots", lambda: {})
    monkeypatch.setattr(engine, "_recycle_one", lambda *_: pytest.fail("recycled"))
    monkeypatch.setattr(engine, "recycle_batch", lambda *_: pytest.fail("recycled"))
    monkeypatch.setattr(engine, "_delete_one", delete)
    return deleted


def folder(root, name, size=100):
    path = root / name
    path.mkdir(parents=True)
    (path / "data").write_bytes(b"x" * size)
    return str(path)


def found(paths, key="browser_cache", risk="Safe", label="Browser Cache"):
    """A category as the detector reports it, with its record of every file."""
    seen, scope = [], {}
    for path in paths:
        scope[path], files = engine.observe_cleanup_files(path, lambda: None)
        seen.extend(files)
    return QuickCleanupCategory(
        key, label, "", list(paths), sum(f.size for f in seen), len(seen), risk=risk,
        scan_scope=scope if key == "user_temp" else {}, scan_files=tuple(seen))


class Run:
    """Press Clean, answer the question and, if it opens, the permanent one."""

    def __init__(self, qapp, monkeypatch, *categories, choose=DELETE, confirm=True,
                 before=lambda: None, unchecked=()):
        self.box = self.asked = None

        def answer(box):
            self.box = {b.text(): (b.isEnabled(), box.defaultButton() is b)
                        for b in box.buttons()}
            self.info = box.informativeText()
            button = next((b for b in box.buttons() if b.text() == choose), None)
            before()
            if button is not None:
                button.click()
            return 0

        def ask(dialog):
            _until(qapp, lambda: dialog._plan is None)
            self.asked = dict(
                paths=dialog._paths.toPlainText().splitlines(),
                left=dialog._stay_paths.toPlainText().splitlines(), why=dialog._why.text(),
                size=dialog._estimate.text(), warning=dialog._warning.text(),
                cancel=dialog._cancel.isDefault(), can=dialog._delete.isEnabled(),
                hidden=dialog._delete.isHidden())
            if confirm and dialog._delete.isEnabled():
                dialog._delete.click()
                _until(qapp, lambda: dialog.result is not None)
            else:
                dialog._cancel.click()
            return 0

        monkeypatch.setattr(QMessageBox, "exec", answer)
        monkeypatch.setattr(PermanentCleanupDialog, "exec", ask)
        self.screen = screen = qc.QuickCleanupScreen()
        for category in categories:
            screen._on_category_found(category)
        for index in unchecked:
            screen._rows[index]._check.setChecked(False)
        screen._on_scan_done()
        screen._btn_clean.click()
        _until(qapp, lambda: self.box is not None and screen._state != qc._VERIFYING)

    @property
    def offered(self):
        return DELETE in self.box


# ── the way through ───────────────────────────────────────────────

@pytest.mark.parametrize("real", [
    False, pytest.param(True, marks=pytest.mark.destructive)])
def test_it_asks_deletes_and_is_recorded(qapp, monkeypatch, tmp_path, bin_off, real):
    if real:
        monkeypatch.setattr(engine, "_delete_one", DELETE_ONE)
    paths = [folder(tmp_path, "a", 100), folder(tmp_path, "b", 50)]
    other = folder(tmp_path, "other")
    run = Run(qapp, monkeypatch, found(paths))
    assert run.box["Move to Recycle Bin"] == (False, False)
    assert run.box[DELETE] == (True, False) and run.box["Cancel"] == (True, True)
    assert "Items that can only be deleted permanently: 2." in run.info

    asked = run.asked
    assert asked["paths"] == paths and asked["size"] == "2 items · 150 B"
    assert "is turned off for" in asked["why"]
    assert asked["warning"] == "This can't be undone."
    assert asked["cancel"] and asked["can"]

    if real:
        assert not any(map(os.path.exists, paths)) and os.path.exists(other)
    else:
        assert sorted(bin_off) == [os.path.join(p, "data") for p in paths]

    record, = load_cleanup_records()
    assert record["mode"] == "permanent" and record["session_id"] == "quick_cleanup"
    assert record["total_bytes_freed"] == 150 and record["succeeded_count"] == 2
    assert load_cleanup_detail(record)["outcomes"]["not_recycled"] == paths
    totals = cleanup_totals()
    assert (totals["permanent_bytes"], totals["permanent_items"]) == (150, 2)
    assert (totals["recycled_bytes"], totals["cleanups"]) == (0, 1)

    screen = run.screen
    assert screen._state == qc._DONE and screen._worker is None
    assert "2 permanently deleted" in screen._progress_lbl.full_text()
    assert screen._recovery_lbl.isHidden() and screen._btn_permanent.isHidden()
    assert screen._btn_rescan.isEnabled() and not screen._btn_clean.isEnabled()


@pytest.mark.parametrize("choose, confirm", [(DELETE, False), ("Cancel", True), ("", True)])
def test_either_question_can_be_left(qapp, monkeypatch, tmp_path, bin_off, choose, confirm):
    run = Run(qapp, monkeypatch, found([folder(tmp_path, "a")]), choose=choose, confirm=confirm)
    assert run.offered and (run.asked is None) == (choose != DELETE)
    assert bin_off == [] and not load_cleanup_records()
    assert run.screen._state == qc._READY and run.screen._btn_clean.isEnabled()


def test_a_dont_ask_setting_does_not_skip_either_question(qapp, monkeypatch, tmp_path, bin_off):
    monkeypatch.setattr(qc.QuickCleanupScreen, "_settings_store",
                        {"confirm_risky_cleanup": False}, raising=False)
    run = Run(qapp, monkeypatch, found([folder(tmp_path, "a")]), confirm=False)
    assert run.offered and run.asked["cancel"] and bin_off == []


# ── who is never asked about ──────────────────────────────────────

def test_the_bins_refusal_alone_offers_nothing(qapp, monkeypatch, tmp_path, bin_off):
    def changed(category):
        with open(os.path.join(category.paths[0], "data"), "ab") as f:
            f.write(b"more")

    def added(category):
        with open(os.path.join(category.paths[0], "new"), "wb") as f:
            f.write(b"new")

    def unscanned(category):
        category.scan_files = None

    for name, spoil in {
            "kept": lambda c: keep(c.paths[0]),
            "above": lambda c: keep(os.path.dirname(c.paths[0])),
            "Protected": lambda c: setattr(c, "risk", "Protected"),
            "added": added, "changed": changed, "unscanned": unscanned}.items():
        category = found([folder(tmp_path / name, "cache")])
        spoil(category)
        if name == "changed":       # nothing verified: no question at all
            (tmp_path / name / "cache" / "x").write_bytes(b"")
            screen = qc.QuickCleanupScreen()
            monkeypatch.setattr(QMessageBox, "exec", lambda _b: pytest.fail("asked"))
            screen._on_category_found(category)
            screen._on_scan_done()
            screen._btn_clean.click()
            _until(qapp, lambda: screen._state == qc._READY)
            continue
        run = Run(qapp, monkeypatch, category)
        assert not run.offered and run.asked is None, name
        assert run.box["Move to Recycle Bin"][0] is False
        assert "deleted permanently" not in run.info
    assert bin_off == []


def test_a_system_path_is_never_offered(qapp, monkeypatch, tmp_path, bin_off):
    from app.services import entity_detector
    category = found([folder(tmp_path, "cache")])
    monkeypatch.setattr(entity_detector, "_is_protected_path", lambda _p: True)
    run = Run(qapp, monkeypatch, category)
    assert not run.offered and bin_off == []


@pytest.mark.parametrize("why", ["policy_unknown", "filesystem_unsupported"])
def test_a_bin_that_may_have_room_offers_nothing(qapp, monkeypatch, tmp_path, bin_off, why):
    monkeypatch.setattr(da, "_drive_refusal", lambda _p: why)
    run = Run(qapp, monkeypatch, found([folder(tmp_path, "a")]))
    assert not run.offered


def test_nothing_is_offered_while_something_fits(qapp, monkeypatch, tmp_path, bin_off):
    from app.services.recycle_bin import RecyclePolicy
    monkeypatch.setattr(da, "_drive_refusal", lambda _p: "")
    monkeypatch.setattr(da, "_policy", lambda _p: RecyclePolicy(False, 60))
    run = Run(qapp, monkeypatch, found([folder(tmp_path, "a", 100), folder(tmp_path, "b", 50)]),
              choose="Cancel")
    assert not run.offered and run.box["Move to Recycle Bin"][0]


def test_only_the_eligible_items_are_listed_and_the_rest_reads_as_left(
        qapp, monkeypatch, tmp_path, bin_off):
    free, kept = folder(tmp_path, "free"), folder(tmp_path, "kept")
    category = found([free, kept])
    assert keep(kept)
    run = Run(qapp, monkeypatch, category)
    assert "permanently: 1." in run.info and run.asked["paths"] == [free]
    assert bin_off == [os.path.join(free, "data")]
    assert run.screen._last_result.unattempted == [kept]
    assert run.screen._rows[0].assessment.state == "partial"


# ── checked again after the button ────────────────────────────────

def test_the_planner_checks_every_item_again(qapp, monkeypatch, tmp_path, bin_off):
    free, kept, changed = (folder(tmp_path, n) for n in ("free", "kept", "changed"))

    def meanwhile():
        assert keep(kept)
        with open(os.path.join(changed, "data"), "ab") as f:
            f.write(b"!")

    run = Run(qapp, monkeypatch, found([free, kept, changed]), before=meanwhile)
    assert "permanently: 3." in run.info
    assert run.asked["paths"] == [free] and "are left out" in run.asked["warning"]
    assert bin_off == [os.path.join(free, "data")]


def test_nothing_left_after_the_check_leaves_no_button(qapp, monkeypatch, tmp_path, bin_off):
    path = folder(tmp_path, "a")
    run = Run(qapp, monkeypatch, found([path]), before=lambda: keep(path))
    assert run.asked["size"] == "Nothing here can be deleted." and run.asked["hidden"]
    assert bin_off == [] and not load_cleanup_records()


@pytest.mark.parametrize("unchecked", [(), (1,)])
def test_another_rows_folder_inside_stays_where_it_is(
        qapp, monkeypatch, tmp_path, bin_off, unchecked):
    outer = folder(tmp_path, "outer")
    inner = folder(tmp_path / "outer", "inner")
    run = Run(qapp, monkeypatch, found([outer]),
              found([inner], key="other", label="Other"), unchecked=unchecked)
    own = os.path.join(outer, "data")
    assert run.asked["paths"] == [f"100 B  ·  {own}"]
    assert run.asked["left"] == [f"100 B  ·  {inner}  —  Listed as a separate item"]
    assert [os.path.normpath(p) for p in bin_off] == [own]
    if not unchecked:
        assert run.screen._last_result.unattempted == [inner]   # and it says so


def test_temp_items_must_still_be_a_week_old_and_unchanged(qapp, monkeypatch, tmp_path, bin_off):
    old = time.time() - 8 * 86400

    def aged(name, when):
        path = folder(tmp_path, name)
        for spot in (os.path.join(path, "data"), path):
            os.utime(spot, (when, when))
        return path

    fine, recent, changed = aged("fine", old), aged("recent", time.time()), aged("changed", old)
    category = found([fine, recent, changed], key="user_temp", label="Temp Files")
    category.scan_scope[changed] = b"another"
    run = Run(qapp, monkeypatch, category)
    assert run.asked["paths"] == [fine]
    assert bin_off == [os.path.join(fine, "data")]
