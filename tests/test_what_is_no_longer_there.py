"""Saved results name things that may be gone by the time they are opened.

A missing item says so, offers nothing, and its bytes are not counted as space
to win back. The saved scan itself is not rewritten.
"""
import time

import pytest
from PySide6.QtWidgets import QApplication

from app.models import finding_case
from app.models.item_key import item_key
from app.models.smart_entity import SmartEntity
from app.services import still_there
from app.services.still_there import (
    LAST_COPY, MISSING, OFFLINE, Presence, answer, look, overlay, question)
from app.state.scan_state import ScanState


def _entity(path, **over):
    return SmartEntity(**{**dict(path=str(path), name="Thing", entity_type="cache",
                                 size_bytes=1000, risk="Safe", file_count=3), **over})


def _shown(entity):
    return overlay(entity.to_dict(), answer(question(entity), {}))


def _wait(state, want, seconds=5):
    end = time.time() + seconds
    while time.time() < end and not want():
        QApplication.processEvents()
        time.sleep(0.01)
    return want()


# ── looking ───────────────────────────────────────────────────────

def test_only_a_clear_no_means_missing(tmp_path, monkeypatch):
    assert look(str(tmp_path)) == ""
    assert look(str(tmp_path / "nope")) == MISSING

    def refuse(_path):
        raise PermissionError("not yours")
    monkeypatch.setattr(still_there.os, "lstat", refuse)
    assert look(str(tmp_path)) == "", "being refused a look is not an answer"


def test_an_unplugged_drive_is_not_a_missing_item(monkeypatch):
    monkeypatch.setattr(still_there.os.path, "isdir", lambda _p: False)
    assert look("Q:/Backups/old") == OFFLINE


# ── what is shown ─────────────────────────────────────────────────

def test_missing_bytes_are_not_recoverable(tmp_path):
    here = tmp_path / "here"
    here.mkdir()
    assert _shown(_entity(here))["reclaimable_bytes"] == 1000
    gone = _shown(_entity(tmp_path / "gone"))
    assert (gone["gone"], gone["reclaimable_bytes"], gone["size_bytes"]) == (MISSING, 0, 0)
    assert not finding_case.can_tick(gone)


def test_a_file_list_keeps_only_the_files_that_are_left(tmp_path):
    left, gone = tmp_path / "a.log", tmp_path / "b.log"
    left.write_bytes(b"x" * 400)
    shown = _shown(_entity(tmp_path, entity_type="loose_files", file_count=2,
                           removable_file_paths=[str(left), str(gone)]))
    assert shown["removable_file_paths"] == [str(left)]
    assert (shown["file_count"], shown["size_bytes"], shown["reclaimable_bytes"],
            shown["gone_files"]) == (1, 400, 400, 1)
    left.unlink()
    assert _shown(_entity(tmp_path, removable_file_paths=[str(left), str(gone)]))["gone"] == MISSING


def _copies(*paths, removable):
    return _entity(paths[0], entity_type="duplicate_group", risk="Optional",
                   dup_reclaimable=100 * len(removable),
                   duplicate_locations=[{"path": str(p), "size_bytes": 100} for p in paths],
                   removable_duplicate_paths=[str(p) for p in removable])


def test_the_last_copy_is_never_offered(tmp_path):
    a, b, c = (tmp_path / n for n in "abc")
    for path in (a, b, c):
        path.write_bytes(b"x" * 100)
    b.unlink()
    shown = _shown(_copies(a, b, c, removable=[b, c]))
    assert (shown["removable_duplicate_paths"], shown["reclaimable_bytes"]) == ([str(c)], 100)
    c.unlink()
    assert _shown(_copies(a, b, c, removable=[b, c]))["gone"] == LAST_COPY


def test_when_the_copy_to_keep_is_gone_the_others_stay(tmp_path):
    a, b, c = (tmp_path / n for n in "abc")
    b.write_bytes(b"x"), c.write_bytes(b"x")
    shown = _shown(_copies(a, b, c, removable=[b, c]))
    assert shown["gone"] == LAST_COPY and not finding_case.can_tick(shown)


# ── through the state ─────────────────────────────────────────────

@pytest.fixture
def state(qapp, tmp_path, real_presence):
    (tmp_path / "here").mkdir()
    scan = ScanState()
    scan._autosave.stop()
    source = [_entity(tmp_path / name, size_bytes=size).to_dict()
              for name, size in (("here", 1000), ("gone", 5000))]
    scan.restore_saved_results({"session_id": "s1", "status": "completed",
                                "scan_mode": "smart", "entities": source,
                                "classifier_version": 5})
    yield scan
    scan.clear()


def test_opening_saved_results_finds_what_is_gone(state, tmp_path):
    assert _wait(state, lambda: state._presence)
    shown = {d["name"] + d["path"][-4:]: d for d in state.entities_as_dicts()}
    assert shown["Thinggone"]["gone"] == MISSING
    assert "gone" not in shown["Thinghere"]
    assert sum(c["size_bytes"] for c in state.category_summary().values()) == 1000


def test_the_saved_scan_keeps_what_it_recorded(state):
    assert _wait(state, lambda: state._presence)
    saved = state._build_snapshot("completed")
    assert sorted(e["size_bytes"] for e in saved["entities"]) == [1000, 5000]
    assert not any("gone" in e for e in saved["entities"])


def test_something_that_comes_back_is_offered_again(state, tmp_path):
    assert _wait(state, lambda: state._presence)
    (tmp_path / "gone").mkdir()
    state.look_for_missing([item_key(e) for e in state._entities])
    assert _wait(state, lambda: not state._presence)


def test_a_late_answer_about_other_results_is_dropped(state):
    state.clear()
    state._on_presence_found(state._analysis_generation - 1, {"x|cache": Presence(MISSING)})
    assert not state._presence


# ── on the screen ─────────────────────────────────────────────────

def test_the_panel_says_it_is_gone_and_offers_nothing(state, tmp_path):
    from app.screens.findings_dashboard import FindingsDashboard
    screen = FindingsDashboard()
    screen.set_scan_state(state)
    category = state._entities[0].category
    screen._show_category(category)
    view = screen._category_view
    gone = next(d for d in state.entities_as_dicts() if d["path"].endswith("gone"))
    view.select_item(gone)
    row = view._model.row_for_key(item_key(gone))
    view._model.set_checked_rows([row], checked=True)
    assert _wait(state, lambda: state._presence)
    panel = view._detail_widget
    assert panel._rec_text_lbl.text() == "No longer found at this path"
    assert panel._risk_badge.text() == "NOT FOUND"
    assert panel._btn_recycle.isHidden() and panel._btn_primary.isHidden()
    assert not panel._btn_open.isEnabled() and panel._btn_copy.isEnabled()
    assert view._model.checked_entities() == []
    assert view._stats_lbl.text() == "// 2 items · 1000 B"
    screen.deleteLater()
