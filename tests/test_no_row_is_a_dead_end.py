"""A row without a checkbox leads somewhere.

Real: a folder of several projects, 381 GB, said "Programs have no checkbox",
listed 30 of the 2,677 findings inside it, and summed up the other 37.2 GB in a
line that opened nothing. Nothing here deletes: cleanup is a recorder.
"""
import time

import pytest

from app.models import finding_case as fc
from app.models.entity_contents import child_entities, items_summary
from app.models.item_key import item_key
from app.models.smart_entity import SmartEntity
from app.services import uninstall_lookup as ul
from app.state.scan_state import ScanState
from tests.test_detail_panel import _entity
from tests.test_finding_cases import view  # noqa: F401

MB = 1024 ** 2
ROOT = "D:/none/work"
HINT = "Folders that hold several projects have no checkbox."


def _finding(name, category="Dev Artifacts", kind="dev_project", **over):
    return _entity(**{**dict(path=f"{ROOT}/{name}", name=name.rpartition("/")[2],
                             category=category, entity_type=kind, risk="Review",
                             size_bytes=MB), **over})


def _workspace(inside, **over):
    return _entity(**{**dict(
        path=ROOT, name="work", category="Dev Artifacts", entity_type="dev_workspace",
        risk="Review", size_bytes=300 * MB, contained_paths=[e["path"] for e in inside],
        contained_bytes=sum(e["size_bytes"] for e in inside)), **over})


class _State:
    has_entities = True
    session_context = None
    ai_explainer = None

    def __init__(self, items):
        self.items = items

    def display_items(self):
        return self.items

    def find_by_key(self, key):
        return next((e for e in self.items if item_key(e) == key), None)


INSIDE = [
    _finding("app", size_bytes=9 * MB),
    _finding("a/b/c/d/e/f/deep", size_bytes=8 * MB),
    _finding("db/data.db", "Databases", "database", size_bytes=7 * MB),
    _finding("cache", "Cache & Temp", "cache_folder", size_bytes=6 * MB, risk="Safe",
             confidence_label="Strong"),
    _finding("unknown", "Unknown", "unknown_folder", size_bytes=5 * MB),
    _finding("tool", "Applications", "portable_app", size_bytes=4 * MB),
]


@pytest.fixture
def opened(view, monkeypatch):  # noqa: F811
    monkeypatch.setattr(fc, "_known_to_windows", lambda _path: False)

    def _show(inside=INSIDE, **over):
        workspace = _workspace(inside, **over)
        view._scan_state = _State([workspace, *inside])
        view.set_category("Dev Artifacts", [workspace, *(
            e for e in inside if e["category"] == "Dev Artifacts")])
        view.select_item(workspace)
        return view._detail_widget
    return _show


def _rows(panel):
    return [w for w in panel._content_row_pool if not w.isHidden()]


def test_every_finding_inside_is_listed_and_opens_its_own_panel(opened, view):  # noqa: F811
    panel = opened()
    panel._on_contents_more()
    rows = _rows(panel)
    assert [w._key for w in rows] == [item_key(e) for e in INSIDE], (
        "other categories and any depth, largest first")
    assert all(w._drillable and not w._chevron.isHidden() for w in rows)
    for finding in INSIDE:
        view._drill_into(item_key(finding))
        assert panel._current_entity["path"] == finding["path"]
        assert panel._bottom_lbl.text()
        view._drill_back()
        assert panel._current_entity["path"] == ROOT, "and back again"


def test_a_long_list_arrives_in_pages_and_can_be_folded_again(opened):
    inside = [_finding(f"p{n}", size_bytes=(200 - n) * MB) for n in range(120)]
    panel = opened(inside)
    counts = [len(_rows(panel))]
    for _ in range(4):
        panel._btn_contents_more.click()
        counts.append(len(_rows(panel)))
    assert counts == [5, 55, 105, 120, 5]


def test_an_item_from_another_category_has_its_buttons_and_no_dead_checkbox(
        opened, view):  # noqa: F811
    panel = opened()
    cache = INSIDE[3]
    view._drill_into(item_key(cache))
    assert panel._check_btn.isHidden(), "there is no row here to tick"
    assert not panel._btn_recycle.isHidden() and panel._btn_recycle.isEnabled()
    panel._btn_recycle.click()
    assert [[e["path"] for e in items] for items in view.cleaned] == [[cache["path"]]]
    view._drill_back()
    view._drill_into(item_key(INSIDE[0]))
    assert not panel._check_btn.isHidden(), "this one has a row"


def test_an_ai_answer_reaches_an_item_from_another_category(opened, view):  # noqa: F811
    panel = opened()
    view._drill_into(item_key(INSIDE[2]))
    view.update_entity(dict(INSIDE[2], ai_status="ready", ai_explanation="A database."))
    assert panel._current_entity["ai_explanation"] == "A database."
    view.update_entity(dict(INSIDE[4], ai_explanation="Something else."))
    assert panel._current_entity["path"] == INSIDE[2]["path"], "not this one's"


def test_a_file_that_is_gone_says_so_wherever_it_is_listed(opened, view):  # noqa: F811
    panel = opened()
    key = item_key(INSIDE[2])
    view._drill_into(key)
    view._scan_state.items = [dict(e, gone="missing") if item_key(e) == key else e
                              for e in view._scan_state.items]
    view.update_presence({key}, [])
    assert panel._current_entity["gone"] == "missing"


def test_the_folder_offers_only_all_of_it_and_says_what_else_it_holds(opened):
    panel = opened()
    assert panel._btn_recycle.text().startswith("Delete whole folder…")
    assert panel._check_btn.isHidden() and panel._btn_primary.isHidden()
    assert "What's inside" in panel._bottom_lbl.text()
    assert panel._consequence_lbl.text().startswith("300 MB more is in files")
    assert "0 B more" not in opened(size_bytes=0)._consequence_lbl.text()


def test_a_folder_with_nothing_listed_inside_points_to_explorer(opened):
    panel = opened([])
    assert "look at them in Explorer" in panel._bottom_lbl.text()
    assert panel._btn_open.isEnabled()


def test_the_hint_names_what_is_in_the_list(opened, view):  # noqa: F811
    opened()
    assert view._no_box_lbl.text().startswith(HINT) and not view._no_box_lbl.isHidden()
    view.set_category("Applications", [INSIDE[5]])
    assert view._no_box_lbl.text().startswith("Programs have no checkbox.")
    assert HINT not in view._no_box_lbl.text()
    view.set_category("Dev Artifacts", [_workspace([]), dict(
        INSIDE[5], entity_type="development_environment")])
    assert view._no_box_lbl.text().count("no checkbox") == 2


def test_the_whole_scan_is_searched_in_a_real_state(qapp, view):  # noqa: F811
    state = ScanState()
    state._scan_mode = "smart"
    state._entities = [SmartEntity(name="x", path="D:/none/x", entity_type="database",
                                   size_bytes=5)]
    state._entity_dict_dirty = True
    view._scan_state = state
    view.set_category("Dev Artifacts", [])
    found = view._finding_by_key(item_key(state._entities[0].to_dict()))
    assert found["path"] == "D:/none/x" and "_session_context" in found


def test_thousands_of_findings_do_not_hold_up_the_click():
    """Comparing each with every other took 7 million tests for 2,700."""
    many = [_finding(f"g{n % 50}/p{n}") for n in range(6000)]
    many += [_finding(f"g1/p1/inner{n}") for n in range(50)]
    start = time.perf_counter()
    children = child_entities(_workspace([]), many, None)
    assert len(children) == 6000, "what lies inside another finding is that one's"
    assert time.perf_counter() - start < 5
    summary = items_summary(_workspace([]), many, max_depth=None)
    assert not any(row.residual for row in summary.rows)
    assert all(row.key for row in summary.rows)


def test_a_bucket_of_files_owns_nothing_below_its_folder():
    bucket = _finding("g", removable_file_paths=[f"{ROOT}/g/a.txt"])
    below = _finding("g/p")
    assert child_entities(_workspace([]), [bucket, below]) == [bucket, below]


def test_the_new_texts_are_translated():
    from app.i18n import get_language, set_language
    from app.models.bottom_line import bottom_line
    before = get_language()
    try:
        texts = {}
        for language in ("English", "Ukrainian"):
            set_language(language)
            program = _entity(path="D:/tools/T", entity_type="portable_app", risk="Review")
            texts[language] = [
                *fc.describe(program), *fc.describe(_workspace(INSIDE)),
                *(bottom_line(e, action="", lead="") for e in (
                    program, _workspace(INSIDE), _workspace([])))]
        assert all(a != b for a, b in zip(texts["English"], texts["Ukrainian"]))
    finally:
        set_language(before)
