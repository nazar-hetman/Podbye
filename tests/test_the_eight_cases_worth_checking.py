"""The cases the separate review asked to check first.

Numbered as in docs/ui-case-matrix.md. Cases 2 and 6 were covered while the
rules they test were written: tests/test_items_that_share_a_path.py,
tests/test_detail_actions.py and tests/test_two_ai_answers.py. What
stands here is the rest. Nothing is moved, launched or switched: every
callback is a recorder.
"""
from types import SimpleNamespace

import pytest

import app.screens.findings_dashboard as fd
from app.models import detail_actions as da
from app.screens.startups import StartupInspectorPanel
from tests.test_detail_panel import GB, _entity, panel  # noqa: F401
from tests.test_finding_cases import _group, _open, view  # noqa: F401
from tests.test_startup_toggle_ui import FakeState, _entry, _screen


# ── 1. a saved cache that owns nothing itself ─────────────────────

def test_1_a_saved_folder_that_owns_nothing_is_not_called_empty(panel, qapp):  # noqa: F811
    panel.state.blocked = "Nothing can be removed from saved results."
    panel.populate(_entity(
        size_bytes=0, file_count=0, ai_status="ready", ai_explanation="A saved answer.",
        contained_total_bytes=3 * GB,
        contained_items=[{"path": "C:/none/thing/a", "size": "3 GB", "size_bytes": 3 * GB,
                          "name": "a", "category": "Cache & Temp", "risk": "Safe"}]))
    qapp.processEvents()
    assert not panel._btn_recycle.isEnabled()
    assert panel._btn_open.isEnabled(), "its folders can still be looked at"
    assert "A saved answer." in panel._answers.text.toPlainText()
    said = " ".join(w.text() for w in panel.findChildren(fd.QLabel) if w.isVisible()).lower()
    assert "empty" not in said


# ── 3. a group with something kept inside ─────────────────────────

def test_3_keeping_the_chosen_part_leaves_an_empty_plan(view, monkeypatch):  # noqa: F811
    entities = _group("Safe", "Safe", "Review")
    kept = []
    monkeypatch.setattr(fd, "is_kept", lambda p: p in kept)
    monkeypatch.setattr(fd, "can_keep", lambda _p: True)
    monkeypatch.setattr(fd, "keep_path", lambda p: kept.append(p) or True)
    monkeypatch.setattr("app.services.keep_list.is_kept", lambda p: p in kept)
    group = _open(view, *entities, category="Cache & Temp")
    view._set_checked_state(0, True)
    view._toggle_keep(entities[0]["path"])
    view._inspect_parent()
    assert group._parts_scope() == ([], True)
    group._btn_primary.click()
    assert view.cleaned == []


# ── 4. too big, and protected or a database ───────────────────────

@pytest.fixture
def tiny_bin(monkeypatch):
    monkeypatch.setattr(da, "_policy", lambda _p: SimpleNamespace(
        max_bytes=GB, refuses=lambda size: "too_large" if size > GB else ""))


def test_4_protection_is_said_before_size(panel, tiny_bin):  # noqa: F811
    panel.populate(_entity(path="C:/none/pagefile.sys", risk="Protected",
                           entity_type="system_file", size_bytes=17 * GB))
    assert panel._btn_recycle.isHidden() and panel._btn_primary.isHidden()
    assert panel._bottom_lbl.text().startswith("Leave this alone.")
    assert "Recycle Bin" not in panel._recycle_step.note.text()


@pytest.mark.parametrize("is_dir", [False, True])
def test_4_a_database_that_does_not_fit_never_leads_with_deletion(panel, tiny_bin, is_dir):  # noqa: F811
    """It may go for good like anything else too large, but only as the second
    button, with the reason and that it is final. The review wanted no such
    button; beta.9 gives one to every file and folder the user may remove."""
    panel.populate(_entity(path="C:/none/library.db", risk="Review", is_dir=is_dir,
                           entity_type="database", size_bytes=5 * GB))
    assert panel._btn_recycle.text().startswith("Delete permanently…")
    assert "ermanent" not in panel._btn_primary.text()
    note = panel._recycle_step.note.text()
    assert "Recycle Bin can hold" in note and "can't be undone" in note
    assert panel._btn_open.isEnabled()


# ── 5. startup entries Podbye cannot switch ───────────────────────

@pytest.mark.parametrize("source,enabled,system,button", [
    ("run_hklm", False, True, "Task Manager"),
    ("scheduled_task", True, False, "Task Scheduler"),
])
def test_5_state_and_missing_program_are_both_said(
        qapp, monkeypatch, tmp_path, source, enabled, system, button):
    FakeState().install(monkeypatch)
    entry = _entry(source=source, enabled=enabled)
    entry.path, entry.system_managed = str(tmp_path / "gone.exe"), system
    screen = _screen(qapp, monkeypatch, [entry])
    try:
        side = screen.findChild(StartupInspectorPanel)
        assert side._state_lbl.text() == ("ON" if enabled else "OFF")
        assert "no longer there" in side._bottom_lbl.text()
        # A task may do more than start this program, so no advice to turn it off.
        assert "turn it off" not in side._bottom_lbl.text()
        assert ("Look at the task" in side._bottom_lbl.text()) is enabled
        assert not side._toggle_btn.isVisible(), "no switch where Podbye has none"
        assert side._tm_btn.isVisible() and button in side._tm_btn.text()
    finally:
        screen.deleteLater()
        qapp.processEvents()


# ── 7. two saved answers, a failed and a cancelled refresh, a restart ──

def test_7_a_failed_refresh_does_not_cost_an_answer_at_the_next_start():
    """Views, stopping and replacing are in tests/test_two_ai_answers.py."""
    from app.models.smart_entity import SmartEntity
    from app.state import session_store as store
    from app.state.scan_state import _entity_from_dict
    item = SmartEntity(path="C:/none/a", name="a", entity_type="cache_folder")
    item.ai_status, item.ai_explanation = "ready", "The quick one."
    item.ai_error = "The model did not answer."
    item.ai_detailed = {"status": "ready", "text": "The detailed one.",
                        "error": "The model did not answer.", "language": "English"}
    saved = store._strip_derived_fields([item.to_dict()], store._DERIVED_ENTITY_KEYS)[0]
    back = _entity_from_dict(saved)
    assert (back.ai_status, back.ai_explanation) == ("ready", "The quick one.")
    assert back.ai_detailed["text"] == "The detailed one."


# ── 8. one moved, one locked, one nobody can vouch for ────────────

def test_8_what_was_not_confirmed_stays_listed_and_uncounted(
        view, monkeypatch, qapp):  # noqa: F811
    from app.services.cleanup_engine import CleanupResult
    files = [f"C:/none/bucket/{n}.log" for n in ("moved", "locked", "unsure")]
    result = CleanupResult()
    result.succeeded, result.in_use = [files[0]], [files[1]]
    result.failed, result.unverified = [files[2]], [files[2]]
    result.bytes_by_path, result.total_bytes_freed = {files[0]: 100}, 100
    asked = []
    monkeypatch.setattr(fd, "CleanupConfirmDialog", lambda **k: asked.append(k["items"])
                        or SimpleNamespace(exec=lambda: 0, cleanup_result=lambda: result,
                                           for_good=(), pick_files=None))
    monkeypatch.setattr("app.state.result_freshness.cleanup_gate", lambda _s: "")
    toasts = []
    monkeypatch.setattr(view, "_show_toast", lambda text, *a: toasts.append(text))
    monkeypatch.setattr(view, "_fits_the_bin", lambda _items: True)
    context = ("s", 1)
    bucket = _entity(path="C:/none/bucket", name="bucket", entity_type="loose_files",
                     removable_file_paths=files, file_count=3, size_bytes=300,
                     _session_context=context)
    view.set_category("Cache & Temp", [bucket])
    view._scan_state, view._session_context = SimpleNamespace(session_context=context), context
    assert fd.CategoryDetailView._run_cleanup(view, [bucket]) is True
    left = view._model._entities[0]
    assert left["removable_file_paths"] == files[1:] and left["size_bytes"] == 200
    assert "1 item" in toasts[0] and "100 B" in toasts[0]
    assert len(asked) == 1, "nothing is tried again by itself"
    assert view._model.checked_entities() == []
