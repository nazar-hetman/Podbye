"""Each copy of a file opens and copies its own path, and the list gives the
space that would be freed. Nothing here deletes or starts Explorer."""
import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QLabel

import app.screens.findings_dashboard as fd
from app.models import finding_case
from app.models.deletion_scope import own_bytes, shown_bytes
from app.services import duplicate_detector as dd
from app.widgets.copy_rows import PAGE, CopyRows

GB = 1024 ** 3


def _group(size, *paths):
    return dd.build_group([dd._File(p, int(size * GB), 1_700_000_000 + n, p[:3], None, (p, n))
                           for n, p in enumerate(paths)]).to_dict()


SPARE = _group(1.8, "D:\\a\\film.mkv", "D:\\b\\film.mkv")
THREE = _group(1, "D:\\a\\x.iso", "D:\\b\\x.iso", "D:\\c\\x.iso")
SHOWN_ONLY = _group(3, "D:\\a\\y.iso", "F:\\a\\y.iso")


@pytest.fixture
def panel(qapp):
    opened, copied = [], []
    made = fd._PreallocDetailPanel(opened.append, copied.append, recycle_cb=lambda *_: None)
    made.opened, made.copied = opened, copied
    yield made
    made.stop_background_work()
    made.deleteLater()
    qapp.processEvents()


def test_every_copy_opens_and_copies_its_own_path(panel):
    panel.populate(finding_case.prepare(dict(THREE)))
    rows = [r for r in panel._dup_rows.rows if r.isVisibleTo(panel)]
    assert len(rows) == 3
    for row in rows:
        QTest.mouseClick(row.show_btn, Qt.LeftButton)
        QTest.mouseClick(row.copy_btn, Qt.LeftButton)
    want = {"D:/a/x.iso", "D:/b/x.iso", "D:/c/x.iso"}
    assert set(panel.opened) == set(panel.copied) == want and len(panel.opened) == 3
    assert panel._btn_open.isHidden() and panel._btn_copy.isHidden(), "no shared button"


def test_the_panel_gives_both_sizes_by_name_and_no_split(panel):
    panel.populate(finding_case.prepare(dict(SPARE)))
    assert panel._split_lbl.isHidden() and not panel._split_lbl.text()
    said = [label.text() for label in panel.findChildren(QLabel) if not label.isHidden()]
    assert any("1.8 GB can be freed · 3.6 GB in all copies" in text for text in said)
    assert not any("-" in text and " B " in text for text in said), said


def test_the_shared_buttons_are_back_for_everything_else(panel):
    panel.populate(finding_case.prepare(dict(THREE)))
    panel.populate({"path": "D:/x", "name": "x", "entity_type": "cache_folder",
                    "risk": "Safe", "size_bytes": 5, "size": "5 B"})
    assert not panel._btn_open.isHidden() and not panel._btn_copy.isHidden()
    assert panel._dup_section.isHidden()


def test_a_copy_on_a_drive_that_is_away_cannot_be_opened(panel):
    group = finding_case.prepare(dict(THREE))
    group["duplicate_locations"] = [dict(r) for r in group["duplicate_locations"]]
    group["duplicate_locations"][1]["offline"] = True
    panel.populate(group)
    assert [r.show_btn.isEnabled() for r in panel._dup_rows.rows] == [True, False, True]
    assert all(r.copy_btn.isEnabled() for r in panel._dup_rows.rows)


def test_many_copies_come_a_page_at_a_time(qapp):
    rows = CopyRows(lambda *_: None, lambda *_: None)
    copies = [(f"{n}.", f"D:/{n}/a.iso", "1 GB", True) for n in range(PAGE * 2 + 3)]
    try:
        rows.set_copies(copies)
        seen = []
        while True:
            seen.append(sum(not r.isHidden() for r in rows.rows))
            if rows.more.isHidden():
                break
            rows.more.click()
        assert seen == [PAGE, PAGE * 2, PAGE * 2 + 3]
        rows.set_copies(copies[:2])
        assert [r._path for r in rows.rows if not r.isHidden()] == ["D:/0/a.iso", "D:/1/a.iso"]
    finally:
        rows.deleteLater()


def test_the_list_gives_what_would_be_freed():
    assert shown_bytes(SPARE) == int(1.8 * GB) and own_bytes(SPARE) == 2 * int(1.8 * GB)
    assert shown_bytes(THREE) == 2 * GB
    assert shown_bytes(SHOWN_ONLY) == 6 * GB
    assert fd._duplicate_sizes_text(SPARE) == "1.8 GB can be freed · 3.6 GB in all copies"
    assert fd._duplicate_sizes_text(SHOWN_ONLY) == "6.0 GB in all copies"


def test_the_order_follows_the_size_on_the_row():
    from app.models.findings_table_model import FindingsFilterProxy, FindingsTableModel
    model, proxy = FindingsTableModel(), FindingsFilterProxy()
    model.set_entities([dict(THREE), dict(SPARE), dict(SHOWN_ONLY)])
    proxy.setSourceModel(model)

    def smaller(a, b):
        return shown_bytes(model.get_entity(a)) < shown_bytes(model.get_entity(b))
    rows = range(model.rowCount())
    want = [[smaller(a, b) for b in rows] for a in rows]
    got = [[proxy.lessThan(model.index(a, 0), model.index(b, 0)) for b in rows] for a in rows]
    # Whichever way the proxy sorts by size, it is by the size the row gives.
    assert got in (want, [list(column) for column in zip(*want)])


# ── "Actions ↓" ───────────────────────────────────────────────────

@pytest.fixture
def sidebar(qapp):
    side = fd.RightSidebar(open_cb=lambda p: None, copy_cb=lambda p: None,
                           recycle_cb=lambda *_: None)
    yield side
    side.close()
    side.deleteLater()
    qapp.processEvents()


def _settle(qapp):
    for _ in range(6):
        qapp.processEvents()


def test_the_jump_is_there_only_while_the_buttons_are_out_of_sight(qapp, sidebar):
    sidebar.resize(365, 260)
    sidebar.show()
    sidebar.populate(finding_case.prepare(_group(
        1, *(f"D:\\{n}\\x.iso" for n in range(9)))))
    _settle(qapp)
    assert sidebar._jump.isVisible()
    sidebar._jump.click()
    _settle(qapp)
    assert sidebar._jump.isHidden(), "the buttons are on screen now"
    sidebar._scroll.verticalScrollBar().setValue(0)
    _settle(qapp)
    assert sidebar._jump.isVisible()
    sidebar.resize(365, 3000)
    _settle(qapp)
    assert sidebar._jump.isHidden(), "everything fits"
    sidebar.clear()
    assert sidebar._jump.isHidden()
