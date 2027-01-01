"""A folder of several projects gives one size wherever it is shown.

Real: the row and the panel of forge_3d_alt_research said 6.7 GB, the files that
belong to nothing else, and "Delete whole folder" said 33.2 GB. The row and the
panel give the whole folder now. What is inside has rows of its own, so every
sum goes on counting what each row owns. Nothing here deletes.
"""
from types import SimpleNamespace

import pytest

from app.models import finding_case as fc
from app.models import whole_folder as wf
from app.models.deletion_scope import as_whole, own_bytes, shown_bytes, shown_total
from app.models.findings_table_model import COL_SIZE, FindingsFilterProxy, FindingsTableModel
from app.models.item_key import item_key
from app.models.smart_entity import SmartEntity
from app.state.scan_state import ScanState
from tests.test_finding_cases import view  # noqa: F401

GB = 1024 ** 3
ROOT = "D:/none/forge"
CAT = "Dev Artifacts"


def _item(path, size, kind="dev_project", **over):
    return SmartEntity(path=path, name=path.rpartition("/")[2], entity_type=kind,
                       size_bytes=int(size * GB), risk="Review",
                       file_count=10, folder_count=2, **over)


def _scan(second="dev_project"):
    """6.7 GB of loose files, 26.4 GB in two findings, and a 20 GB neighbour."""
    inside = [_item(f"{ROOT}/app", 20.4), _item(f"{ROOT}/data", 6.0, second)]
    folder = _item(ROOT, 6.75, "dev_workspace", contained_files=20,
                   contained_paths=[e.path for e in inside],
                   contained_bytes=sum(e.size_bytes for e in inside))
    return [folder, *inside, _item("D:/none/big", 21.0)]


@pytest.fixture
def opened(view, monkeypatch):  # noqa: F811
    monkeypatch.setattr(fc, "_known_to_windows", lambda _path: False)

    def _show(entities):
        state = ScanState()
        state._scan_mode, state._entities = "smart", entities
        view._scan_state = state
        items, total = state.findings_for_category(CAT)
        view.set_category(CAT, items, total)
        view.select_by_path(ROOT)
        return state
    return _show


def _list(view):  # noqa: F811
    return {row._name_lbl.full_text(): row._size_lbl.text()
            for row in view._row_pool if not row.isHidden()}


def test_the_row_the_panel_and_the_question_give_one_size(opened, view):  # noqa: F811
    state = opened(_scan())
    shown = _list(view)
    assert shown["forge"] == "33.1 GB"
    panel = view._detail_widget
    assert panel._split_lbl.text() == (
        "33.1 GB total: 26.4 GB in projects inside, 6.8 GB other files")
    assert not panel._split_lbl.isHidden() and panel._split_lbl.wordWrap()
    assert panel._scale_lbl.text().startswith("30 files"), "the size is said once"
    folder = next(e for e in state.display_items() if e["path"] == ROOT)
    assert wf.plan(folder, state.display_items()).size == shown_bytes(folder)


def test_what_is_inside_is_not_called_projects_when_some_of_it_is_not(opened, view):  # noqa: F811
    opened(_scan("database"))
    assert "26.4 GB in projects and other items inside, 6.8 GB other files" in (
        view._detail_widget._split_lbl.text())


@pytest.mark.parametrize("own, inside", [(6, 0), (0, 6)])
def test_no_split_when_there_is_only_one_part(opened, view, own, inside):  # noqa: F811
    rows = _scan()
    rows[0].size_bytes, rows[0].contained_bytes = own * GB, inside * GB
    rows[0].refresh_metrics()
    opened(rows)
    text = view._detail_widget._scale_lbl.text()
    assert text.startswith("6.0 GB · ")
    assert view._detail_widget._split_lbl.isHidden()
    view.select_by_path("D:/none/big")
    assert view._detail_widget._split_lbl.isHidden()
    assert _list(view)["forge"] == "6.0 GB"


def test_it_is_sorted_by_the_size_it_shows(opened, view):  # noqa: F811
    state = opened(_scan())
    assert list(_list(view)) == ["forge", "big", "app", "data"]
    assert [e["name"] for e in state.display_items()] == ["forge", "big", "app", "data"]
    model, proxy = FindingsTableModel(), FindingsFilterProxy()
    model.set_entities(state.display_items())
    proxy.setSourceModel(model)
    for key, names in (("largest", ["forge", "big", "app", "data"]),
                       ("smallest", ["data", "app", "big", "forge"])):
        proxy.set_sort_key(key)
        proxy.sort(0)
        order = [proxy.mapToSource(proxy.index(r, 0)).row() for r in range(proxy.rowCount())]
        assert [model.get_entity(r)["name"] for r in order] == names
    assert model.index(0, COL_SIZE).data() == "33.1 GB"


def test_no_sum_counts_what_is_inside_twice(opened, view):  # noqa: F811
    state = opened(_scan("database"))
    summary = state.category_summary()
    assert {c: round(s["size_bytes"] / GB, 2) for c, s in summary.items()} == {
        CAT: 48.15, "Databases": 6.0}
    disk = 6.75 + 20.4 + 6.0 + 21.0
    assert sum(s["size_bytes"] for s in summary.values()) == pytest.approx(disk * GB, abs=9)
    assert "48.1 GB" in view._stats_lbl.text() or "48.2 GB" in view._stats_lbl.text()
    folder = state.display_items()[0]
    assert folder["size_bytes"] == own_bytes(folder) == int(6.75 * GB), "the row itself is as it was"


def test_rows_listed_together_count_each_byte_once():
    folder, app, data, big = [e.to_dict() for e in _scan()]
    assert shown_total([folder, app, data, big]) == shown_bytes(folder) + big["size_bytes"]
    assert shown_total([folder]) == shown_bytes(folder)
    assert shown_total([app, big]) == app["size_bytes"] + big["size_bytes"]
    loose = {**app, "path": ROOT, "removable_file_paths": [f"{ROOT}/a.bin"]}
    assert shown_total([folder, loose]) == shown_bytes(folder)


def test_only_a_folder_of_projects_shows_more_than_it_owns():
    folder, app, *_ = [e.to_dict() for e in _scan()]
    assert as_whole(app) is app
    holder = {**app, "contained_bytes": GB}
    assert shown_bytes(holder) == app["size_bytes"], "its button takes only its own"
    assert as_whole({**folder, "gone": "missing", "size_bytes": 0, "size": "—"})["size"] == "—"


@pytest.mark.parametrize("gone, shown", [("app", "12.8 GB"), ("data", "27.1 GB")])
def test_the_size_follows_when_something_inside_is_cleaned(opened, view, gone, shown):  # noqa: F811
    """A reopened scan, which has no list of single files."""
    state = opened(_scan())
    path = f"{ROOT}/{gone}"
    size = next(e.size_bytes for e in state._entities if e.path == path)
    state.remove_entities_by_path({path}, bytes_by_path={path: size})
    items, total = state.findings_for_category(CAT)
    assert {e["name"]: as_whole(e)["size"] for e in items}["forge"] == shown
    view._model.remove_cleaned([path], bytes_by_path={path: size})
    view._sync_shrunk_rows([path])
    row = view._model.row_for_key(item_key(items[0]))
    assert as_whole(view._model.get_entity(row))["size"] == as_whole(items[0])["size"]


def test_the_ai_is_told_the_size_on_screen(monkeypatch):
    from app.services import ai_explainer as ai
    told = {}

    class Told(Exception):
        pass

    def prompt(**kwargs):
        told.update(kwargs)
        raise Told
    monkeypatch.setattr(ai, "build_entity_prompt", prompt)
    explainer = ai.AIExplainer.__new__(ai.AIExplainer)
    monkeypatch.setattr(explainer, "_current_request", lambda _request: True)
    request = SimpleNamespace(context={"force_refresh": True}, in_flight=1, run=SimpleNamespace(
        mode="new", settings={"ai_model": "m", "ai_endpoint": "http://127.0.0.1:1"}))
    with pytest.raises(Told):
        explainer._explain_entity(_scan()[0], request)
    assert (told["size"], told["file_count"]) == ("33.1 GB", 30)
