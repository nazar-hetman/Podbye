"""The first opening of a large category builds the rows on screen, then the rest.

250 rows took half a second in one go. What a row shows, what is ticked and the
order must be the same as when they were all built at once.
"""
import pytest

import app.screens.findings_dashboard as fd
from tests.test_stays_responsive import _entities

View = fd.CategoryDetailView


@pytest.fixture
def opened(qapp):
    """A list just opened: no step has run yet."""
    view = View()
    view._app_index_cache = {}
    view.resize(1500, 900)
    view.set_category("Applications", _entities(200))
    yield view
    view.deleteLater()
    qapp.processEvents()


def _shown(view):
    return [row for row in view._row_pool if not row.isHidden()]


def _finish(view):
    steps = 0
    while view._rows_waiting:
        view._build_more_rows()
        steps += 1
    return steps


def test_the_first_rows_are_there_at_once_and_the_rest_follow(opened, qapp):
    assert len(_shown(opened)) == View._FIRST_ROWS
    while opened._rows_waiting:
        qapp.processEvents()
    assert [row.key() for row in _shown(opened)] == list(opened._things_by_key)


def test_a_screen_is_never_taller_than_the_first_rows(opened):
    assert View._FIRST_ROWS * 54 > 2100


def test_what_was_ticked_meanwhile_is_ticked_on_a_later_row(opened):
    last = list(opened._things_by_key)[-1]
    for thing in opened._things_by_key.values():
        opened._model.set_checked_rows(set(thing["rows"]), True)
    _finish(opened)
    row = _shown(opened)[-1]
    assert row.key() == last and row._thing["armed"] == len(row._thing["rows"]) > 0


def test_an_item_whose_row_is_still_to_come_can_be_opened(opened):
    last = list(opened._things_by_key)[-1]
    opened._select_thing(last)
    _finish(opened)
    assert [row.key() for row in _shown(opened) if row._selected] == [last]


def test_a_refresh_does_not_shorten_the_list(opened):
    _finish(opened)
    opened._rebuild_entity_rows()
    assert not opened._rows_waiting and len(_shown(opened)) == 200


def test_another_category_opened_meanwhile_gets_only_its_own_rows(opened):
    assert opened._rows_waiting
    opened.set_category("Applications", _entities(3))
    assert _finish(opened) == 0
    opened._build_more_rows()       # a step that was already on its way
    assert len(_shown(opened)) == 3


def test_a_search_that_finds_nothing_ends_the_building(opened):
    opened._search.setText("no such thing")
    opened._apply_search_now()
    assert _finish(opened) == 0 and not _shown(opened)


def test_every_row_gives_the_ratings_the_same_room(opened):
    _finish(opened)
    assert len({row._badge_col.width() for row in _shown(opened)}) == 1


def test_the_programs_copies_stay_under_the_users_own(opened):
    after_them = []
    while True:
        layout = opened._list_layout
        at = layout.indexOf(opened._apps_header)
        own = [layout.indexOf(row) for row in opened._row_pool[:opened._own_rows]]
        after_them.append(at > max(own))
        if not opened._rows_waiting:
            break
        opened._build_more_rows()
    assert all(after_them) and len(after_them) > 5
