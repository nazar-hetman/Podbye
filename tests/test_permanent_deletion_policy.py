"""Every way to a permanent deletion asks the same question by the same rules.

One dialog asks, and app.models.permanent_policy says what it shows and when it
needs the tick. The first part reads the source, so that a new way in has to be
added here; the second walks through each way there is, with a policy that says
something recognisable. Deletions are recorded instead of made.
"""
import ast
from pathlib import Path

import pytest
from PySide6.QtWidgets import QCheckBox

from app.models import detail_actions as da
from app.models import permanent_policy as policy
from app.screens import permanent_cleanup as pc
from app.services import cleanup_engine as engine
from app.services.keep_list import keep
from tests import test_a_folder_with_kept_items_too_large as findings
from tests import test_quick_cleanup_permanent as quick
from tests.test_a_folder_with_kept_items_too_large import (  # noqa: F401
    deleted, recycled, tree)

APP = Path(__file__).resolve().parents[1] / "app"
DIALOG = "screens/permanent_cleanup.py"
ENTRY_POINTS = {
    ("screens/cleanup_dialog.py", "_review_permanent"),
    ("screens/findings_dashboard.py", "_delete_for_good"),
    ("screens/quick_cleanup.py", "_delete_for_good"),
    ("screens/quick_cleanup.py", "_review_permanent"),
}


# ── from the source ───────────────────────────────────────────────

def _calls():
    """(file, enclosing function, called name, call) for every call in the app."""
    for path in sorted(APP.rglob("*.py")):
        name = path.relative_to(APP).as_posix()

        def visit(node, inside):
            for child in ast.iter_child_nodes(node):
                if isinstance(child, ast.Call):
                    yield name, inside, ast.unparse(child.func), child
                yield from visit(child, child.name if isinstance(
                    child, (ast.FunctionDef, ast.AsyncFunctionDef)) else inside)
        yield from visit(ast.parse(path.read_text(encoding="utf-8")), "")


def test_every_entry_point_opens_the_dialog_with_what_the_policy_needs():
    found = set()
    for name, inside, called, call in _calls():
        given = {k.arg for k in call.keywords}
        if called.endswith("PermanentCleanupDialog.for_findings"):
            assert call.args or "items" in given, (name, inside)
        elif called.split(".")[-1] == "PermanentCleanupDialog":
            assert {"items", "found"} <= given, (name, inside)
        else:
            continue
        found.add((name, inside))
    assert found == ENTRY_POINTS, "a new way in belongs in the walk below as well"


def test_only_that_dialog_can_start_a_permanent_deletion():
    started = {(name, inside) for name, inside, called, _ in _calls()
               if called.endswith("for_permanent_retry")}
    assert started == {(DIALOG, "_start")}
    for name, inside, called, call in _calls():
        if called.split(".")[-1] in ("CleanupWorker", "cls") and name != "services/cleanup_engine.py":
            assert "MODE_PERMANENT" not in ast.unparse(call), (name, inside)
            assert not {"permanent_plan"} & {k.arg for k in call.keywords}, (name, inside)


def test_the_tick_is_decided_in_one_place():
    """No screen reads the advice, or makes that tick, by itself."""
    users = {name for name, _, called, _ in _calls()
             if called.split(".")[-1] == "keep_advice"}
    assert users == {"models/permanent_policy.py"}
    ticks = {name for name, _, _, call in _calls()
             if any(isinstance(a, ast.Constant)
                    and a.value == "I understand this can't be recovered" for a in call.args)}
    assert ticks == {DIALOG}


# ── through each of them ──────────────────────────────────────────

SAID = "The shared policy says so."


@pytest.fixture
def told(monkeypatch):
    """A policy with an answer of its own; what it was asked is kept."""
    asked = []

    def look(targets, items, result, should_stop=lambda: False, *, follow_up=False):
        return policy.Sides([policy.Remaining("T:/stays", 3, 7)], {})

    def advice(targets, items, personal=None):
        asked.append((set(targets), [item["path"] for item in items]))
        return SAID

    monkeypatch.setattr(policy, "look", look)
    monkeypatch.setattr(policy, "advice", advice)
    return asked


def _findings(files, press, beside=(), off=False):
    def go(qapp, monkeypatch, tmp_path):
        root = tree(tmp_path / "films", files)
        other = [tree(tmp_path / "other", {"small": 6})] if beside else []
        if "kept" in files:
            keep(str(root / "kept"))
        findings.Run(qapp, monkeypatch, root, press=press, beside=other, confirm=False,
                     risk="Optional", kind="archive_group")
        return root
    return go


def _quick(press, *sizes):
    def go(qapp, monkeypatch, tmp_path):
        roots = [quick.folder(tmp_path, f"cache{i}", size) for i, size in enumerate(sizes)]
        run = quick.Run(qapp, monkeypatch, quick.found(roots), choose=press, confirm=False)
        if press != quick.DELETE:
            quick._until(qapp, lambda: run.screen._state == quick.qc._DONE)
            run.screen._btn_permanent.click()
        run.screen.deleteLater()
        return Path(roots[0])
    return go


@pytest.mark.qt
@pytest.mark.parametrize("go", [
    pytest.param(_findings({"big": 50}, "delete"), id="findings-too-large"),
    pytest.param(_findings({"big": 50, "kept": 5}, "delete"), id="findings-nothing-fits"),
    pytest.param(_findings({"big": 50}, "move", beside=[1]), id="findings-after-a-move"),
    pytest.param(_quick(quick.DELETE, 50), id="quick-cleanup-nothing-fits"),
    pytest.param(_quick("Move to Recycle Bin", 50, 6), id="quick-cleanup-after-a-move"),
])
def test_every_way_there_shows_what_the_policy_says(
        qapp, monkeypatch, tmp_path, deleted, recycled, told, go):
    seen = []
    real = pc.PermanentCleanupDialog._ask

    def ask(dialog, *args):
        real(dialog, *args)
        [tick] = dialog.findChildren(QCheckBox)
        seen.append((dialog._advice.text(), dialog._delete.isEnabled(),
                     dialog._cancel.isDefault(), dialog._stay_paths.toPlainText()))
        dialog._start()
        assert dialog._worker is None, "started without the tick"
        tick.setChecked(True)
        assert dialog._delete.isEnabled()
        tick.setChecked(False)

    monkeypatch.setattr(pc.PermanentCleanupDialog, "_ask", ask)
    root = go(qapp, monkeypatch, tmp_path)
    assert seen == [(SAID, False, True, "7 B  ·  T:/stays")]
    [(targets, items)] = told
    assert targets and all(Path(t) == root or root in Path(t).parents for t in targets)
    assert str(root) in items
    assert deleted == []


# ── looking without holding up the window ─────────────────────────

def _after_a_move(root, budget, monkeypatch):
    monkeypatch.setattr(pc, "INLINE_SCOPE_BUDGET_S", budget)
    monkeypatch.setattr(da, "_drive_refusal", lambda _p: "")
    item = dict(path=str(root), name="films", entity_type="media_collection", risk="Review",
                is_dir=True)
    done = []
    worker = engine.CleanupWorker([str(root)], selection_scopes=[item],
                                  approved_scope=engine.capture_cleanup_scope([str(root)]))
    worker.finished.connect(done.append)
    worker.run()
    return pc.PermanentCleanupDialog(done[0].permanent_candidates, session_id="s",
                                     items=[item], found=done[0])


@pytest.mark.qt
@pytest.mark.parametrize("cancel", [False, True])
def test_a_long_look_is_finished_in_the_background(
        qapp, monkeypatch, tmp_path, deleted, cancel):
    root = tree(tmp_path / "films", {"big": 50, "kept": 5})
    keep(str(root / "kept"))
    dialog = _after_a_move(root, -1, monkeypatch)
    try:
        assert dialog._plan is not None and not dialog._delete.isEnabled()
        assert dialog._estimate.text() == "Checking what would be deleted…"
        dialog._start()
        assert dialog._worker is None, "nothing starts before both sides are known"
        if cancel:
            dialog._cancel.click()
        quick._until(qapp, lambda: dialog._plan is None)
        assert dialog._stays.text() == ("" if cancel else "Will stay on disk: 1 file · 5 B")
        assert not dialog._delete.isEnabled() and deleted == []
    finally:
        for worker in (dialog._plan, dialog._worker):
            assert worker is None or worker.wait(20000)
        qapp.processEvents()
        dialog.deleteLater()
        qapp.processEvents()


def test_stopping_gives_no_half_answer(tmp_path):
    root = tree(tmp_path / "films", {"big": 50, "kept": 5})
    item = dict(path=str(root), entity_type="media_collection", risk="Review", is_dir=True)
    assert policy.look({str(root / "big"): None}, [item], engine.CleanupResult(),
                       lambda: True) is None
