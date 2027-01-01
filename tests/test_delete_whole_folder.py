"""A folder of several projects can go as a whole, after two questions.

Its row has no checkbox, and a cleanup of the row alone would leave the projects.
The button takes all of it: the first question names the projects and says
plainly when the Recycle Bin can't hold them, the second is the usual one. What
is protected, kept or has an uninstaller stays, whatever the button says.

Real files, all made here. Recycling and deleting are recorded instead of made,
except where a test is marked destructive.
"""
import os
from types import SimpleNamespace

import pytest
from PySide6.QtWidgets import QMessageBox

from app.models import detail_actions as da
from app.models import finding_case as fc
from app.models import whole_folder as wf
from app.models.smart_entity import SmartEntity
from app.screens import whole_folder_dialog as wd
from app.screens import permanent_cleanup as pc
from app.screens.cleanup_dialog import CleanupConfirmDialog
from app.screens.findings_dashboard import CategoryDetailView
from app.services import cleanup_engine as engine
from app.services import folder_look, recycle_api
from app.services import uninstall_lookup as ul
from app.services.keep_list import keep
from app.services.recycle_api import BatchReceipt
from app.services.recycle_bin import RecyclePolicy
from app.services.scanner import ScanWorker
from app.state.scan_state import ScanState
from app.state.session_store import load_cleanup_records
from tests.test_a_folder_with_kept_items_too_large import _until, tree

pytestmark = pytest.mark.qt
DELETE_ONE = engine._delete_one
MB = 1024 ** 2
FILES = {"loose.txt": 7, "alpha/.git/HEAD": 3, "alpha/src/a.py": 30,
         "beta/b.py": 20, "beta/cache/c.bin": 15}


@pytest.fixture(autouse=True)
def no_programs(monkeypatch):
    monkeypatch.setattr(ul, "installed_entries", lambda: [])
    monkeypatch.setattr(fc, "_known_to_windows", lambda _path: False)


# ── what goes and what stays ──────────────────────────────────────

ROOT = "D:/none/work"


def row(name="", kind="dev_project", size=1, **over):
    return {"path": f"{ROOT}/{name}".rstrip("/"), "name": name.rpartition("/")[2] or "work",
            "entity_type": kind, "risk": "Review", "size_bytes": size * MB, **over}


def workspace(inside=100, **over):
    return row("", "dev_workspace", 5, contained_bytes=inside * MB,
               contained_paths=[f"{ROOT}/alpha"], **over)


def test_everything_inside_is_named_projects_first_and_adds_up():
    alpha = row("alpha", size=60, contained_bytes=10 * MB)
    world = [workspace(), row("big", "media_collection", 25), alpha,
             row("alpha/cache", "cache_folder", 10), row("beta", size=5),
             row("alpha/x", "duplicate_group", 900),
             {**row("alpha"), "path": "D:/none/workshop"}]
    whole = wf.plan(world[0], world)
    assert [(one.name, one.size // MB, one.project) for one in whole.going] == [
        ("alpha", 70, True), ("beta", 5, True), ("big", 25, False)]
    assert whole.staying == [] and whole.loose == 5 * MB
    assert whole.size == sum(one.size for one in whole.going) + whole.loose == 105 * MB
    assert whole.item["contained_paths"] == [] and fc.can_tick(whole.item)


@pytest.mark.parametrize("change", [
    {"risk": "Protected"}, {"actionability": "protected"}, {"actionability": "kept"},
    {"entity_type": "application", "uninstall_string": "C:/x/unins.exe"},
    {"entity_type": "game"},
], ids=lambda c: "-".join(c.values())[:30])
def test_what_must_not_go_stays_with_all_that_is_in_it(change, monkeypatch):
    if change.get("uninstall_string"):
        monkeypatch.setattr(ul, "find_uninstaller", lambda *_a, **_k: ul.Match(
            ul.Entry("Kit", change["uninstall_string"], "machine"), 1, True))
    world = [workspace(), row("alpha", size=40),
             row("kit", size=50, contained_bytes=10 * MB, **{"kind": change.get(
                 "entity_type", "dev_project")}, **{k: v for k, v in change.items()
                                                    if k != "entity_type"}),
             row("kit/part", "cache_folder", 10)]
    whole = wf.plan(world[0], world)
    assert [one.name for one in whole.staying] == ["kit"]
    assert [one.name for one in whole.going] == ["alpha"]
    assert whole.item["contained_paths"] == [f"{ROOT}/kit"]
    assert whole.size == (105 - 60) * MB


def test_a_portable_program_is_its_folder_and_goes(tmp_path):
    tree(tmp_path, {"tool/tool.exe": 4})
    folder = {**row("", "dev_workspace"), "path": str(tmp_path)}
    tool = {**row("tool", "portable_app"), "path": str(tmp_path / "tool")}
    whole = wf.plan(folder, [folder, tool])
    assert [one.name for one in whole.going] == ["tool"] and not whole.staying


def test_a_keep_mark_without_a_row_stays(tmp_path):
    tree(tmp_path, {"alpha/notes/n": 4})
    folder = {**row("", "dev_workspace"), "path": str(tmp_path)}
    assert keep(str(tmp_path / "alpha" / "notes"))
    whole = wf.plan(folder, [folder])
    assert [os.path.normpath(p) for p in whole.item["contained_paths"]] == [
        str(tmp_path / "alpha" / "notes")]


@pytest.mark.parametrize("change", [
    {"risk": "Protected"}, {"actionability": "protected"}, {"actionability": "kept"},
    {"gone": "missing"}, {"path": ""}, {"entity_type": "dev_project"}, {"is_group": True}])
def test_a_folder_that_may_not_go_has_no_plan(change):
    folder = {**workspace(), **change}
    assert not wf.may_go(folder) and wf.plan(folder, [folder]) is None


def test_a_kept_folder_has_no_plan(tmp_path):
    folder = {**workspace(), "path": str(tmp_path)}
    assert wf.may_go(folder)
    assert keep(str(tmp_path))
    assert not wf.may_go(folder) and wf.plan(folder, [folder]) is None


def test_the_mark_opens_nothing_that_is_protected_or_a_program():
    for change in ({"risk": "Protected"}, {"actionability": "kept"}, {"gone": "missing"},
                   {"entity_type": "application"}):
        assert not fc.can_tick({**workspace(), fc.WHOLE_FOLDER: True, **change})
    assert not fc.can_tick(workspace())


def test_no_finding_of_a_scan_carries_the_mark():
    assert fc.WHOLE_FOLDER not in SmartEntity(path=ROOT, name="work", entity_type="dev_workspace",
                                              risk="Review").to_dict()


# ── from the button to the bin ────────────────────────────────────

class World:
    """A scanned folder of projects, open in Findings, with the questions answered."""

    def __init__(self, qapp, monkeypatch, root, limit, real=False):
        self.qapp, self.root, self.gone, self.recycled = qapp, root, [], []
        self.first = self.second = self.asked = None
        self.agree, self.confirm = True, True
        policy = RecyclePolicy(False, limit)
        monkeypatch.setattr(da, "_drive_refusal", lambda _p: "")
        monkeypatch.setattr(da, "_policy", lambda _p: policy)
        monkeypatch.setattr(engine, "_refuses_to_recycle", lambda _p, size: policy.refuses(size))
        monkeypatch.setattr(engine, "_cloud_roots", lambda: {})
        if not real:
            monkeypatch.setattr(engine, "_delete_one",
                                lambda entries, *_: self.gone.extend(entries))

        def recycle(paths, verify, _expected):
            assert all(map(verify, paths))
            self.recycled.extend(map(os.path.normpath, paths))
            return BatchReceipt(confirmed=tuple(paths))
        monkeypatch.setattr(engine, "recycle_batch", recycle)
        # A single file has a route of its own. Nothing may reach the real bin.
        monkeypatch.setattr(recycle_api, "recycle_batch", recycle)
        for box in ("information", "question"):
            monkeypatch.setattr(QMessageBox, box, lambda *a: pytest.fail(str(a[1:3])))
        monkeypatch.setattr(wd.WholeFolderDialog, "exec", lambda dialog: self._first(dialog))
        monkeypatch.setattr(CleanupConfirmDialog, "exec", lambda dialog: self._second(dialog))
        monkeypatch.setattr(pc.PermanentCleanupDialog, "exec", lambda dialog: self._final(dialog))
        self.view = None

    def open(self, *more):
        from app.services.entity_detector import CLASSIFIER_VERSION
        seen = []
        scan = ScanWorker(str(self.root))
        scan.batch_ready.connect(seen.extend)
        scan.run()
        state = self.state = ScanState()
        state._session_id, state._scan_mode = "s", "smart"
        state._classifier_version = CLASSIFIER_VERSION
        state.add_findings(seen)
        # As the detector adds it up: with what the scan only measured, .git.
        sizes = {f.path.replace("\\", "/"): f.size_bytes + f.undescended_bytes for f in seen}

        def size(folder):
            return sum(s for p, s in sizes.items() if p.startswith(folder.as_posix() + "/"))

        inside = [(self.root / "alpha", "dev_project", {}), (self.root / "beta", "dev_project", {}),
                  *((self.root / name, kind, over) for name, kind, over in more)]
        whole, parts = size(self.root), sum(size(folder) for folder, *_ in inside)
        state._entities = [SmartEntity(
            path=str(self.root), name="work", entity_type="dev_workspace", risk="Review",
            size_bytes=whole - parts, contained_bytes=parts,
            file_count=1, contained_paths=[str(folder) for folder, *_ in inside])]
        state._entities += [SmartEntity(
            path=str(folder), name=folder.name, entity_type=kind,
            size_bytes=size(folder), file_count=1, **{"risk": "Review", **over})
            for folder, kind, over in inside]
        self.view = view = CategoryDetailView()
        view.set_scan_state(state)
        view.set_category("Dev Artifacts", state.display_items())
        assert view.select_by_path(str(self.root))
        return view._detail_widget

    def _first(self, dialog):
        assert not dialog._continue.isEnabled(), "not before the folder was looked through"
        _until(self.qapp, lambda: not dialog._look.isRunning())
        self.qapp.processEvents()
        assert dialog._continue.isEnabled()
        self.first = SimpleNamespace(
            head=dialog._head.text(), inside=dialog._inside.text(),
            going=dialog._going.toPlainText().splitlines(),
            staying=dialog._staying.toPlainText().splitlines(),
            warning=dialog._warning.text(), button=dialog._continue.text(),
            cancel=dialog._cancel.isDefault() and not dialog._continue.isDefault())
        assert not self.recycled and not self.gone
        return int(self.agree)

    def _second(self, dialog):
        _until(self.qapp, lambda: dialog._approved_scope is not None)
        self.second = SimpleNamespace(text=dialog._sub_lbl.text(), fit=not dialog._btn_fit.isHidden(),
                                      delete=not dialog._btn_permanent.isHidden())
        assert not self.recycled
        if self.second.delete:
            dialog._btn_permanent.click()
        elif self.confirm:
            dialog._btn_confirm.click()
            _until(self.qapp, lambda: dialog._result is not None)
            self.result = dialog._result
        return 0

    def _final(self, dialog):
        _until(self.qapp, lambda: dialog._plan is None)
        self.asked = SimpleNamespace(
            targets=set(map(os.path.normpath, dialog._targets)), can=dialog._delete.isEnabled(),
            tick=dialog._understood is not None, advice=dialog._advice.text(),
            warning=dialog._warning.text(), left=dialog._stay_paths.toPlainText())
        if dialog._understood is not None:
            dialog._understood.setChecked(True)
        if self.confirm and dialog._delete.isEnabled():
            dialog._delete.click()
            _until(self.qapp, lambda: dialog.result is not None)
            self.result = dialog.result
        else:
            dialog._cancel.click()
        return 0

    def rows(self):
        return [e.path for e in self.state._entities]


@pytest.fixture
def world(qapp, monkeypatch, tmp_path):
    made = []

    def build(limit=10_000, files=FILES, real=False):
        one = World(qapp, monkeypatch, tree(tmp_path / "work", files), limit, real)
        made.append(one)
        return one
    yield build
    for one in made:
        if one.view is not None:
            one.view.stop_background_work()
            one.view.close()
            one.view.deleteLater()
    qapp.processEvents()


def test_the_folder_moves_to_the_bin_after_two_questions(world):
    w = world()
    panel = w.open()
    assert panel._check_btn.isHidden(), "still no checkbox"
    assert not panel._btn_recycle.isHidden() and panel._btn_recycle.isEnabled()
    assert panel._btn_recycle.text() == "Delete whole folder… · 75 B"
    assert "asks twice" in panel._recycle_step.note.text()
    panel._btn_recycle.click()
    assert w.first.head == f"{w.root}  ·  75 B" and w.first.cancel
    assert w.first.inside == "Everything in it goes: 2 projects."
    assert w.first.going == ["35 B  ·  beta", "33 B  ·  alpha",
                             "7 B  ·  files that belong to none of these"]
    assert w.first.warning.startswith("Moves to the Recycle Bin") and w.first.button == "Continue…"
    assert "5 items" in w.second.text
    assert set(w.recycled) == {str(w.root / name) for name in FILES} and not w.gone
    # Nothing of it is left to act on.
    assert sum(e.size_bytes for e in w.state._entities) == 0


@pytest.mark.parametrize("agree, confirm", [(False, True), (True, False)])
@pytest.mark.parametrize("limit", [10_000, 20])
def test_either_no_leaves_everything(world, limit, agree, confirm):
    w = world(limit)
    w.agree, w.confirm = agree, confirm
    w.open()._btn_recycle.click()
    assert w.first and bool(w.second or w.asked) is agree
    assert not w.recycled and not w.gone and not load_cleanup_records()
    assert len(w.rows()) == 3


@pytest.mark.parametrize("real", [
    False, pytest.param(True, marks=pytest.mark.destructive)])
def test_too_large_for_the_bin_is_said_first_and_deleted_only_when_confirmed(world, real):
    w = world(limit=20, real=real)
    panel = w.open()
    assert "Larger than this drive's Recycle Bin can hold (20 B)" in panel._recycle_step.note.text()
    panel._btn_recycle.click()
    drive = os.path.splitdrive(str(w.root))[0]
    assert w.first.warning == (
        f"This folder does not fit in the Recycle Bin. It is 75 B, and the bin on {drive} holds "
        "20 B. It can only be deleted permanently, and that can't be undone.")
    assert w.first.button == "Continue to permanent deletion…" and w.first.cancel
    assert w.asked.tick and not w.asked.can, "a tick of its own before the button works"
    assert "source code" in w.asked.advice and "can't be undone" in w.asked.warning
    assert w.asked.targets == {str(w.root)} and not w.recycled
    assert w.root.exists() is not real
    assert real or str(w.root / "alpha" / "src" / "a.py") in w.gone
    [record] = load_cleanup_records()
    assert record["mode"] == "permanent" and record["total_bytes_freed"] == 75
    assert w.rows() == [], "the folder and the projects in it are off the list"


@pytest.mark.parametrize("why, said", [("bin_disabled", "is turned off for"),
                                       ("no_recycle_bin", "has no Recycle Bin.")])
def test_a_drive_without_a_bin_says_so_first(world, monkeypatch, why, said):
    w = world()
    monkeypatch.setattr(da, "_drive_refusal", lambda _p: why)
    monkeypatch.setattr(engine, "_refuses_to_recycle", lambda *_: why)
    w.confirm = False
    w.open()._btn_recycle.click()
    assert said in w.first.warning and "only be deleted permanently" in w.first.warning
    assert w.asked and not w.gone


@pytest.mark.parametrize("why", ["policy_unknown", "filesystem_unsupported"])
def test_where_the_bin_is_not_known_the_button_is_off(world, monkeypatch, why):
    w = world()
    monkeypatch.setattr(da, "_drive_refusal", lambda _p: why)
    panel = w.open()
    assert not panel._btn_recycle.isHidden() and not panel._btn_recycle.isEnabled()
    assert panel._recycle_step.note.text()


def test_kept_protected_and_installed_things_stay(world):
    w = world(files={**FILES, "kept/k": 9, "home/.ssh/id": 11, "kit/kit.exe": 13})
    assert keep(str(w.root / "kept"))
    panel = w.open(("kit", "application", {"risk": "Protected"}),
                   ("home", "user_profile", {"risk": "Protected"}))
    panel._btn_recycle.click()
    assert w.first.inside.startswith("Everything listed here goes: 2 projects")
    assert {line.split("  ·  ")[-2] for line in w.first.staying} == {"kit", "home", "kept"}
    assert {line.split("  ·  ")[-1] for line in w.first.staying} == {
        "protected, kept or has an uninstaller"}
    assert set(w.recycled) == {str(w.root / name) for name in FILES}


ODD = {**FILES, "alpha/.ssh/id": 11, "beta/Windows/w.cpp": 12}


@pytest.mark.parametrize("limit", [10_000, 20])
def test_what_the_engine_refuses_stays_and_the_rest_goes(world, limit):
    """The engine refuses a folder that holds any of these. One library with a
    folder called "windows" would otherwise stop all of it."""
    w = world(limit, files=ODD)
    w.open()._btn_recycle.click()
    assert w.first.head.endswith("75 B")
    assert sorted(w.first.staying) == [
        "11 B  ·  alpha\\.ssh  ·  named like a Windows folder",
        "12 B  ·  beta\\Windows  ·  named like a Windows folder"]
    went = set(w.recycled) | {path for path in w.gone if os.path.isfile(path)}
    assert went == {str(w.root / name) for name in FILES}
    assert bool(w.gone) is (limit == 20)


def test_the_engine_itself_still_refuses_them(world, monkeypatch):
    """The look only says what to leave. Were it blind, nothing would go."""
    monkeypatch.setattr(folder_look, "protected_by_name", lambda _path: False)
    for limit in (10_000, 20):
        w = world(limit, files=ODD)
        w.open()._btn_recycle.click()
        assert not w.first.staying and not w.gone and not w.recycled


@pytest.mark.parametrize("target", ["outside", "nowhere"])
def test_a_link_stays_and_so_does_what_it_points_to(world, tmp_path, target):
    import _winapi
    w = world()
    (tmp_path / target).mkdir()
    (tmp_path / target / "mine").write_bytes(b"x")
    _winapi.CreateJunction(str(tmp_path / target), str(w.root / "alpha" / "env"))
    if target == "nowhere":
        (tmp_path / target / "mine").unlink()
        (tmp_path / target).rmdir()
    w.open()._btn_recycle.click()
    assert w.first.staying == ["alpha\\env  ·  a link"]
    assert set(w.recycled) == {str(w.root / name) for name in FILES} and not w.gone
    assert os.path.lexists(w.root / "alpha" / "env")


def test_a_path_too_long_to_open_leaves_only_its_folder(world, monkeypatch):
    """Windows lists it and can't open it. It used to stop all of the cleanup."""
    w = world(files={**FILES, "beta/deep/far/x": 5, "beta/deep/y": 6})
    far = str(w.root / "beta" / "deep" / "far")
    monkeypatch.setattr(folder_look, "_out_of_reach", lambda path: path == far)
    w.open()._btn_recycle.click()
    assert w.first.staying == ["11 B  ·  beta\\deep  ·  could not be read"]
    assert set(w.recycled) == {str(w.root / name) for name in FILES}


def test_what_is_out_of_reach_is_measured_by_windows_itself(tmp_path):
    near, far = str(tmp_path), str(tmp_path / ("x" * 300))
    assert not folder_look._out_of_reach(near) and folder_look._out_of_reach(far)


def test_history_newer_than_the_scan_stays(world):
    """A commit made since: nobody has looked at it, so it is not deleted."""
    w = world()
    panel = w.open()
    (w.root / "alpha" / ".git" / "new").write_bytes(b"commit")
    panel._btn_recycle.click()
    assert w.first.staying == [
        "3 B  ·  alpha\\.git  ·  changed since the scan, or could not be checked"]
    assert w.first.head.endswith("72 B")
    assert set(w.recycled) == {str(w.root / n) for n in FILES if ".git" not in n}


def test_a_folder_that_cannot_be_looked_through_removes_nothing(world, monkeypatch):
    def broken(*_):
        raise OSError("gone")
    w = world()
    monkeypatch.setattr(folder_look, "look", broken)
    seen = []

    def first(dialog):
        _until(w.qapp, lambda: not dialog._look.isRunning())
        w.qapp.processEvents()
        seen.append((dialog._continue.isEnabled(), dialog._next.text()))
        return 0
    monkeypatch.setattr(wd.WholeFolderDialog, "exec", first)
    w.open()._btn_recycle.click()
    assert seen[0][0] is False and "nothing can be removed" in seen[0][1]


def test_closing_the_question_stops_the_look(world, monkeypatch):
    w = world()
    panel, asked = w.open(), []

    def slow(_root, _stays, _findings, should_stop, _progress):
        while not should_stop():
            pass
        return folder_look.Look(cancelled=True)
    monkeypatch.setattr(folder_look, "look", slow)

    def first(dialog):
        dialog.reject()
        asked.append(dialog._look.isRunning())
        return 0
    monkeypatch.setattr(wd.WholeFolderDialog, "exec", first)
    panel._btn_recycle.click()
    assert asked == [False] and not w.recycled


def test_sizes_still_add_up_around_what_stays():
    whole = wf.WholeFolder(
        {"path": ROOT, "size_bytes": 100, "contained_paths": [], "contained_bytes": 0},
        [wf.Inside("alpha", f"{ROOT}/alpha", 60, True), wf.Inside("sub", f"{ROOT}/alpha/sub", 30),
         wf.Inside("link", f"{ROOT}/link", 0)], [], 10)
    found = folder_look.Look({f"{ROOT}\\alpha\\sub\\boot": ("system_name", 20),
                              f"{ROOT}\\windows": ("system_name", 4),
                              f"{ROOT}\\link": ("link", 0)}, ("h",))
    after = wf.with_look(whole, found)
    assert [(one.name, one.size) for one in after.going] == [("alpha", 60), ("sub", 10)]
    assert after.loose == 6 and after.size == 76 and after.history == ("h",)
    assert after.size == sum(one.size for one in after.going) + after.loose
    assert after.item["contained_bytes"] == 24 and len(after.item["contained_paths"]) == 3


def test_a_folder_with_something_kept_may_not_fit_and_says_so(world):
    w = world(limit=70, files={**FILES, "kept/k": 9})
    keep(str(w.root / "kept"))
    w.confirm = False
    w.open()._btn_recycle.click()
    assert "may not fit in the Recycle Bin" in w.first.warning
    assert w.second.delete and not w.second.fit, "all of it was asked for, not some files"
    assert w.asked and not w.gone


def test_the_row_alone_is_never_cleaned(world):
    """Not from a tick, a second row, or a caller that skips the first question."""
    w = world()
    w.open()
    items = [w.view._model.get_entity(i) for i in range(3)]
    folder = next(e for e in items if e["entity_type"] == "dev_workspace")
    others = [e for e in items if e is not folder]
    whole = wf.plan(folder, items).item
    for wrong in ([folder], [folder, *others], [whole, *others]):
        assert w.view._run_cleanup(wrong, review=True) is False
    row = next(i for i in range(3)
               if w.view._model.get_entity(i)["path"] == folder["path"])
    for risk in ("Safe", "Optional", "Review", None):
        assert row not in w.view._eligible_rows(risk), "no bulk selection takes it"
    # A tick that got there some other way still starts nothing.
    w.view._model.set_checked_rows([row], True)
    w.view._update_selection_display()
    assert not w.view._btn_clean.isEnabled()
    w.view._show_cleanup()
    assert w.second is None and w.asked is None and not w.recycled


def test_results_that_need_a_new_scan_remove_nothing(world, monkeypatch):
    w = world()
    panel = w.open()
    monkeypatch.setattr(w.view, "_cleanup_blocked_reason", lambda: "Scan again.")
    monkeypatch.setattr(panel, "_blocked_cb", w.view._cleanup_blocked_reason)
    panel._sync_actions()
    assert not panel._btn_recycle.isEnabled()
    assert w.view._delete_whole_folder(panel._current_entity) is False and w.first is None


@pytest.mark.parametrize("language", ["English", "Ukrainian", "German",
                                      "Spanish", "French", "Polish"])
def test_the_question_is_readable_in_every_language(qapp, monkeypatch, language):
    from app.i18n import get_language, set_language
    from app.themes.theme_manager import build_qss
    from PySide6.QtWidgets import QLabel, QPushButton
    before, sheet = get_language(), qapp.styleSheet()
    path = "D:/" + "/".join(["a_long_folder_name"] * 6)
    going = [wf.Inside(f"p{n}", f"{path}/p{n}", 9 * MB, n % 2 == 0) for n in range(300)]
    whole = wf.WholeFolder({"path": path, "size_bytes": 400 * 1024 * MB,
                            "contained_paths": [], "contained_bytes": 0},
                           going, [wf.Inside("kit", f"{path}/kit", MB)], 5 * MB)
    monkeypatch.setattr(da, "bin_outlook", lambda _item: da.BinOutlook(
        da.FOLDER_TOO_LARGE, 55 * 1024 * MB))
    monkeypatch.setattr(da, "may_not_fit", lambda _item: True)
    monkeypatch.setattr(folder_look.LookWorker, "start", lambda _self: None)
    dialog = None
    try:
        set_language(language)
        qapp.setStyleSheet(build_qss("forest"))
        dialog = wd.WholeFolderDialog(whole)
        dialog._on_looked(folder_look.Look(
            {f"{path}/p1/{why}": (why, MB) for why in (
                "link", "system_name", "unreadable", "changed")}))
        dialog.show()
        qapp.processEvents()
        assert dialog._going.toPlainText().count("\n") == 201      # 200, the rest, loose files
        for label in dialog.findChildren(QLabel):
            if label.isVisible():
                assert label.height() >= label.heightForWidth(label.width()), label.text()
        for button in dialog.findChildren(QPushButton):
            if button.isVisible():
                assert button.width() >= button.minimumSizeHint().width(), button.text()
    finally:
        if dialog is not None:
            dialog.close()
            dialog.deleteLater()
        qapp.setStyleSheet(sheet)
        set_language(before)
        qapp.processEvents()


# ── programs ──────────────────────────────────────────────────────

def test_every_program_has_an_uninstall_button_or_its_folder(world, monkeypatch, tmp_path):
    from app.screens import findings_dashboard as fd
    tools = tree(tmp_path / "tools", {"portable/p.exe": 3})
    view = CategoryDetailView()
    opened = []
    monkeypatch.setattr(os, "startfile", opened.append, raising=False)

    def program(path, kind, **over):
        return {"path": path, "name": "x", "entity_type": kind, "risk": "Review",
                "category": "Applications", "size_bytes": MB, **over}
    monkeypatch.setattr(ul, "find_uninstaller", lambda path, *_a, **_k: ul.Match(
        ul.Entry("Miniconda3", "C:/m/Uninstall.exe", "user"), 1, True)
        if "miniconda" in path else ul.Match(None, 0, False))
    monkeypatch.setattr(fd, "_has_uninstaller", lambda e: bool(e.get("uninstall_string")))
    try:
        for entity, button, text in (
                (program("C:/none/miniconda3", "development_environment"),
                 "_btn_uninstall", "Uninstall…"),
                (program("C:/Program Files (x86)/Microsoft SDKs", "development_environment"),
                 "_btn_primary", "Uninstall in Settings…"),
                (program("E:/none/steamapps/common/Old", "game"),
                 "_btn_primary", "Uninstall in Settings…"),
                (program(str(tools / "portable"), "portable_app"),
                 "_btn_recycle", "Remove program folder…")):
            view.set_category("Applications", [entity])
            assert view.select_by_path(entity["path"])
            shown = getattr(view._detail_widget, button)
            assert not shown.isHidden() and shown.isEnabled(), entity["path"]
            assert shown.text().startswith(text)
            assert view._detail_widget._check_btn.isHidden()
            if button == "_btn_primary":
                shown.click()
        assert opened == ["ms-settings:appsfeatures"] * 2
    finally:
        view.stop_background_work()
        view.close()
        view.deleteLater()


def test_a_protected_program_still_has_no_button(qapp):
    view = CategoryDetailView()
    try:
        view.set_category("Applications", [{
            "path": "C:/Program Files/Common Files", "name": "Common Files", "risk": "Review",
            "entity_type": "application", "category": "Applications", "size_bytes": MB}])
        assert view.select_by_path("C:/Program Files/Common Files")
        panel = view._detail_widget
        assert panel._btn_uninstall.isHidden() and panel._btn_primary.isHidden()
        assert panel._btn_recycle.isHidden()
    finally:
        view.stop_background_work()
        view.close()
        view.deleteLater()
