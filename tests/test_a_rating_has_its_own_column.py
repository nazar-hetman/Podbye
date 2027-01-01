"""In the Findings list the rating stands before the size, in a column.

It used to start the line under the name, where it left "617 fil…" of how much
there is and what it is. That line now holds the files, the folders and the
kind, and nothing else, in every category.
"""
import pytest
from PySide6.QtGui import QFont
from PySide6.QtWidgets import QApplication, QLabel

from app.fonts import FONT_UI, load_fonts
from app.i18n import LANGUAGES, get_language, set_language, tr
from app.models.smart_entity import SmartEntity
from app.screens import findings_dashboard as fd
from app.themes.theme_manager import build_qss

NARROW, WIDE = 904, 1700          # the smallest window leaves a screen 904 px


@pytest.fixture
def view(qapp):
    font, sheet, language = qapp.font(), qapp.styleSheet(), get_language()
    load_fonts()
    qapp.setFont(QFont(FONT_UI, 10))
    qapp.setStyleSheet(build_qss("forest"))
    made = []

    def make(category, entities, width=NARROW, language="English"):
        set_language(language)
        made.append(fd.CategoryDetailView())
        made[-1].resize(width, 640)
        made[-1].show()
        made[-1].set_category(category, entities, len(entities))
        for _ in range(4):
            qapp.processEvents()
        return made[-1]
    yield make
    for one in made:
        one.close()
        one.deleteLater()
    qapp.setFont(font)
    qapp.setStyleSheet(sheet)
    set_language(language)


def entity(name, kind="cache_folder", risk="Safe", files=617, folders=31, size=1 << 30, **over):
    return SmartEntity(**{**dict(path=f"T:/demo/{name}", name=name, entity_type=kind, risk=risk,
                                 file_count=files, folder_count=folders, size_bytes=size),
                          **over}).to_dict()


def ratings():
    return [entity("Contoso cache", risk="Safe"), entity("Fabrikam", risk="Optional", size=1023 << 20),
            entity("Northwind logs", risk="Review", size=3 << 40), entity("System", risk="Protected")]


def copies(*paths, size=100):
    return SmartEntity(
        path=paths[0], name=paths[0].rsplit("/", 1)[-1], entity_type="duplicate_group",
        risk="Optional", file_count=len(paths), size_bytes=size * len(paths),
        duplicate_locations=[{"path": p, "size_bytes": size, "volume": "T:"} for p in paths],
        removable_duplicate_paths=list(paths[1:]), dup_reclaimable=size * (len(paths) - 1)).to_dict()


def rows(view):
    return [row for row in view._row_pool if row.isVisible()]


def left(widget, view):
    return widget.mapTo(view, widget.rect().topLeft()).x()


@pytest.mark.parametrize("width", [NARROW, WIDE])
@pytest.mark.parametrize("language", LANGUAGES)
def test_ratings_and_sizes_each_have_a_column(view, language, width):
    v = view("Cache & Temp", ratings(), width, language)
    v._model.set_checked_rows({0, 1}, True)          # "selected" must not move them
    shown = rows(v)
    assert len(shown) == 4
    # The open row has a wider border, which moves what is in it by a pixel or two.
    assert max(left(r._risk_badge, v) for r in shown) - min(
        left(r._risk_badge, v) for r in shown) <= 3
    for row in shown:
        badge, size = row._risk_badge, row._size_lbl
        assert left(badge, v) + badge.width() < left(size, v)
        assert left(row._name_lbl, v) + row._name_lbl.width() <= left(badge, v)
        assert badge.width() >= badge.sizeHint().width()
        assert size.width() >= size.sizeHint().width()
        assert row._name_lbl.width() >= 105, "no room left for the name"
        middle = [w.mapTo(v, w.rect().center()).y() for w in (row._name_lbl, badge, size)]
        assert max(middle) - min(middle) <= 2
        assert row._meta_lbl.y() > row._name_lbl.y()


@pytest.mark.parametrize("language", LANGUAGES)
def test_nothing_in_a_row_is_cut_when_the_list_scrolls(view, language):
    """A list too long for its panel squeezed its rows to a height set by hand,
    and the badge paid for it with its bottom edge: on the open row, whose
    border takes two pixels more, and on every row at 150% and 200%."""
    v = view("Cache & Temp",
             [entity(f"{one['name']} {n}", risk=one["risk"], size=(n + 1) << 30)
              for n in range(4) for one in ratings()], NARROW, language)
    shown = rows(v)
    assert len(shown) == 16
    before = [row.y() for row in shown]
    opened = shown[5]
    opened.clicked.emit(opened.key())
    for _ in range(3):
        QApplication.processEvents()
    assert opened._selected
    for row in shown:
        assert row.height() >= row.sizeHint().height()
        for widget in (row._risk_badge, row._name_lbl, row._size_lbl, row._meta_lbl):
            assert widget.height() >= widget.minimumSizeHint().height(), widget.text()
        assert row._badge_col.rect().contains(row._risk_badge.geometry())
    assert [row.y() for row in shown] == before, "opening a row moved the others"


@pytest.mark.parametrize("language", LANGUAGES)
def test_files_folders_and_kind_can_be_read_in_the_smallest_window(view, language):
    v = view("Development", [entity("site", "dev_artifacts", files=617, folders=31)],
             NARROW, language)
    label = rows(v)[0]._meta_lbl
    files, folders, kind = label.full_text().split(" · ")
    # The longest kind there is may lose its end, but not more than that.
    assert label.text().startswith(f"{files} · {folders} · {kind[:14]}"), label.text()


@pytest.mark.parametrize("item,line", [
    (entity("Contoso cache"), "617 files · 31 folders · Cache / Temp Folder"),
    (entity("x", path="C:/Users/me/AppData/Local/Contoso"), "617 files · 31 folders · Cache / Temp Folder"),
    (entity("Loose", "loose_files", files=2, folders=0,
            removable_file_paths=["T:/d/a.pdf", "T:/d/b.docx"]), "2 files · Documents"),
    (entity("one.zip", "loose_files", files=1, folders=0, path="T:/d/one.zip",
            removable_file_paths=["T:/d/one.zip"]), "1 file · Archives"),
    (copies("T:/a/p.jpg", "T:/b/p.jpg", "T:/b/p2.jpg"),
     "200 B can be freed · 300 B in all copies · 2 folders · Images"),
])
def test_the_line_under_a_name_says_only_that(item, line):
    before = get_language()
    set_language("English")
    try:
        assert fd._row_meta_text(item) == line
    finally:
        set_language(before)


def test_a_group_says_it_too_and_the_rest_is_on_hover(view):
    v = view("Cache & Temp", [
        entity("a", path="C:/Users/me/AppData/Local/Contoso/Cache", files=10, folders=2),
        entity("b", path="C:/Users/me/AppData/Roaming/Contoso/Cache", files=5, folders=1)])
    row, = rows(v)
    assert row._meta_lbl.full_text() == "15 files · 3 folders · Cache / Temp Folder"
    assert "Roaming" in row._meta_lbl.toolTip() and "2 parts" in row._meta_lbl.toolTip()


def test_duplicates_look_the_same(view):
    v = view("Duplicates", [copies("T:/a/p.jpg", "T:/b/p.jpg")])
    row, = rows(v)
    assert row._risk_badge.text() == tr("Optional").upper()
    assert row._meta_lbl.full_text() == (
        "100 B can be freed · 200 B in all copies · 2 folders · Images")
    assert "Locations: " in row._meta_lbl.toolTip()


def test_the_column_is_as_wide_as_what_is_in_it(view):
    only_safe = view("Cache & Temp", [entity("a"), entity("b")])
    all_four = view("Cache & Temp", ratings())
    assert rows(only_safe)[0]._badge_col.width() < rows(all_four)[0]._badge_col.width()


def test_the_panel_beside_a_wider_list_cuts_nothing(view):
    v = view("Cache & Temp", ratings(), NARROW, "Spanish")
    for label in v._right_sidebar.findChildren(QLabel):
        if label.isVisible() and label.wordWrap() and label.text():
            assert label.heightForWidth(label.width()) <= label.height() + 1, label.text()
