"""Several findings at one path, each its own item.

The loose files of a folder are listed by kind, so AppData/Local/Temp is a
mixed rest, logs, documents and media at once. On a real scan 18 paths held 42
findings. Answers, ticks and clicks went by path, so an answer about the logs
could be shown under the media, and a tick could land on the wrong one.
"""
import threading
import time
from types import SimpleNamespace

import pytest

import app.screens.findings_dashboard as fd
import app.services.ai_explainer as ax
from app.config.settings_store import SettingsStore
from app.models.item_key import AMBIGUOUS, index_by_key, item_key
from app.models.smart_entity import SmartEntity
from app.state.scan_state import ScanState

TEMP = "C:/Users/n/AppData/Local/Temp"
KINDS = {"mixed_folder": "a.dat", "log_folder": "a.log",
         "document_folder": "a.pdf", "media_collection": "a.png"}


def _bucket(kind, **over):
    files = [f"{TEMP}/{KINDS[kind]}", f"{TEMP}/2{KINDS[kind]}"]
    return SmartEntity(**{"path": TEMP, "name": f"{kind} in Temp", "entity_type": kind,
                          "risk": "Review", "size_bytes": 10, "file_count": 2,
                          "modified": 5.0, "removable_file_paths": files, **over})


@pytest.fixture
def state(qapp):
    s = ScanState()
    s._autosave.stop()
    s._scan_mode = "smart"
    s._entities = [_bucket(kind) for kind in KINDS]
    yield s
    s.deleteLater()


@pytest.fixture
def view(qapp, state):
    v = fd.CategoryDetailView()
    v._app_index_cache = {}
    v.resize(1400, 800)
    v.set_scan_state(state)
    v.set_category("Cache & Temp", [e.to_dict() for e in state._entities])
    yield v
    v.stop_background_work()
    v.close()
    v.deleteLater()
    qapp.processEvents()


def _row(view, kind):
    return next(r for r in range(view._model.rowCount())
                if view._model.get_entity(r)["entity_type"] == kind)


def test_every_item_is_found_by_its_own_key(state):
    for entity in state._entities:
        assert state.find_by_key(item_key(entity)) is entity
        assert item_key(entity.to_dict()) == item_key(entity)


def test_two_items_with_one_key_are_not_guessed_between(state):
    twin = _bucket("log_folder", name="another")
    state._entities.append(twin)
    state._invalidate_path_index()
    assert state.find_by_key(item_key(twin)) is None
    assert index_by_key(state._entities)[item_key(twin)] is AMBIGUOUS
    assert state.find_by_key(item_key(state._entities[0])) is state._entities[0]


def test_opening_one_opens_that_one_and_highlights_it_alone(view):
    view._select_source_row(_row(view, "media_collection"))
    panel = view._detail_widget
    assert panel._current_entity["entity_type"] == "media_collection"
    selected = [r.entity()["entity_type"] for r in view._row_widgets.values()
                if r._selected]
    assert len(view._row_widgets) == 0 or selected == ["media_collection"]
    assert view.select_item(view._model.get_entity(_row(view, "log_folder")))
    assert panel._current_entity["entity_type"] == "log_folder"


def test_ticking_in_the_panel_ticks_the_item_it_shows(view):
    view._select_source_row(_row(view, "media_collection"))
    view._detail_widget._arm_cb(item_key(view._detail_widget._current_entity), True)
    assert [e["entity_type"] for e in view._model.checked_entities()] == ["media_collection"]
    assert view._model.checked_entities()[0]["removable_file_paths"] == [
        f"{TEMP}/a.png", f"{TEMP}/2a.png"]


def test_an_answer_is_shown_only_under_the_item_it_is_about(view, state, monkeypatch):
    """Ask about the logs, move on to the media, then the answer arrives."""
    asked = []
    state._ai_explainer = SimpleNamespace(
        _session_id="", explain_item=lambda item, **_kw: asked.append(item) or "")
    monkeypatch.setattr(ScanState, "ai_explainer", property(lambda s: s._ai_explainer),
                        raising=False)
    view._select_source_row(_row(view, "log_folder"))
    view._on_ask_ai(view._detail_widget._current_entity)
    assert [e.entity_type for e in asked] == ["log_folder"]

    view._select_source_row(_row(view, "media_collection"))
    asked[0].ai_status, asked[0].ai_explanation = "ready", "These are logs."
    view.update_entity(asked[0].to_dict())
    panel = view._detail_widget
    assert panel._current_entity["entity_type"] == "media_collection"
    assert not panel._current_entity.get("ai_explanation")
    answered = [view._model.get_entity(r)["entity_type"]
                for r in range(view._model.rowCount())
                if view._model.get_entity(r).get("ai_explanation")]
    assert answered == ["log_folder"]


def test_two_questions_about_one_folder_are_both_answered(qapp, monkeypatch, tmp_path):
    """The second used to replace the first, which then never came back."""
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    store = SettingsStore()
    store.set("ai_model", "fixture")
    first_started = threading.Event()
    go_on = threading.Event()

    def generate(prompt="", **_kw):
        first_started.set()
        go_on.wait(5)
        return True, "logs" if "log_folder" in prompt else "media"
    monkeypatch.setattr(ax, "generate", generate)
    service = ax.AIExplainer(store)
    logs, media = _bucket("log_folder"), _bucket("media_collection")
    try:
        service.explain_item(logs)
        assert first_started.wait(5)
        service.explain_item(media)
        go_on.set()
        end = time.monotonic() + 5
        while time.monotonic() < end and not (logs.ai_explanation and media.ai_explanation):
            qapp.processEvents()
            time.sleep(.005)
        assert (logs.ai_explanation, media.ai_explanation) == ("logs", "media")
        # And neither is handed the other's answer from the disk cache.
        assert logs.cache_key != media.cache_key
    finally:
        go_on.set()
        service.stop()
        service.wait(3000)


def test_a_folder_keeps_the_answers_it_already_has_on_disk():
    folder = SmartEntity(path="C:/x", name="x", entity_type="cache_folder",
                         size_bytes=7, modified=3.0)
    assert folder.cache_key == "entity|c:/x|7|3"


# ── a row with an arrow opens what it names ───────────────────────

def test_what_a_project_keeps_can_be_opened_from_its_panel(qapp):
    """The rows had their arrow and no key, so a click did nothing."""
    from tests.test_detail_panel import GB, PARTS, PROJECT, _entity
    logs = _entity(path="C:/none/app/logs", name="logs", entity_type="log_folder",
                   category="System Logs", size_bytes=GB)
    opened = []
    panel = fd._PreallocDetailPanel(
        lambda *_a: None, lambda *_a: None, recycle_cb=lambda *_a: None,
        entities_cb=lambda: [PROJECT, *PARTS, logs], drill_cb=opened.append,
        review_parts_cb=lambda *_a: None)
    try:
        panel.resize(420, 1300)
        panel.show()
        panel.populate(PROJECT)
        qapp.processEvents()
        rows = [w for w in panel._remain_row_pool if w.isVisible() and w._drillable]
        assert rows, "the other finding is named beside the project"
        rows[0].clicked.emit(rows[0]._key)
        assert opened == [item_key(logs)]
    finally:
        panel.stop_background_work()
        panel.close()
        panel.deleteLater()
        qapp.processEvents()
