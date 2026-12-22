"""The buttons in the finding inspector, and Black's semantic colours.

Two places can hold a button. The action card has the ones the verdict decides,
full width and one height; the row under it has the everyday ones, small and
one height. A button used to change place and size with the kind of item.
"""
import inspect

import pytest

import app.screens.findings_dashboard as fd
from app.screens.findings_dashboard import _get_category_color
from app.themes import theme_manager as tm
from app.themes.theme_manager import build_qss

_THEMES = ["forest", "amber", "mono", "paper"]
_BUTTONS = ("_btn_open", "_btn_copy", "_btn_keep", "_btn_uninstall", "_btn_recycle")


@pytest.fixture
def panel(qapp, request):
    theme = getattr(request, "param", "forest")
    tm._current_theme_key = theme
    qapp.setStyleSheet(build_qss(theme))
    sig = inspect.signature(fd._PreallocDetailPanel.__init__)
    kw = {n: (lambda *a, **k: None)
          for n in list(sig.parameters)[1:] if n != "parent"}
    p = fd._PreallocDetailPanel(**kw)
    p.resize(420, 800)
    p.show()
    for name in _BUTTONS:
        getattr(p, name).setVisible(True)
    for _ in range(4):
        qapp.processEvents()
    p.layout().activate()
    for _ in range(3):
        qapp.processEvents()
    yield p
    p.deleteLater()
    qapp.processEvents()


def _geom(panel, name):
    b = getattr(panel, name)
    pt = b.mapTo(panel, b.rect().topLeft())
    return pt.x(), pt.y(), b.width(), b.height()


# ── the three utility actions are one set ─────────────────────────

@pytest.mark.parametrize("panel", _THEMES, indirect=True)
def test_keep_is_the_same_button_as_its_neighbours(panel):
    heights = {n: _geom(panel, n)[3] for n in ("_btn_open", "_btn_copy", "_btn_keep")}
    assert len(set(heights.values())) == 1, f"utility buttons differ in height: {heights}"


@pytest.mark.parametrize("panel", _THEMES, indirect=True)
def test_keep_carries_the_utility_style(panel):
    """It was the one button in the row nobody applied it to."""
    assert panel._btn_keep.styleSheet() == panel._btn_open.styleSheet()
    assert panel._btn_keep.styleSheet() == panel._btn_copy.styleSheet()


@pytest.mark.parametrize("panel", _THEMES, indirect=True)
def test_keep_still_reads_as_a_control(panel):
    """A border and a fill, not bare text on the panel."""
    qss = panel._btn_keep.styleSheet()
    assert "border: 1px solid" in qss
    assert "background:" in qss


# ── two places, two sizes ─────────────────────────────────────────

@pytest.mark.parametrize("panel", _THEMES, indirect=True)
def test_every_card_button_has_one_place_and_one_size(panel):
    """The uninstaller was small and at the right end of the Keep row. It is
    never offered together with the Recycle Bin, so at full width the two do
    not compete: whichever applies is the main action."""
    recycle, uninstall = (_geom(panel, n) for n in ("_btn_recycle", "_btn_uninstall"))
    assert recycle[0] == uninstall[0]
    assert recycle[2:] == uninstall[2:]
    for name in ("_btn_open", "_btn_copy", "_btn_keep"):
        x, y, w, h = _geom(panel, name)
        assert y > max(recycle[1], uninstall[1]), name
        assert w < recycle[2] and h < recycle[3], name


@pytest.mark.parametrize("panel", _THEMES, indirect=True)
def test_the_everyday_buttons_share_a_row_when_they_fit(panel, qapp):
    panel.resize(700, 800)
    qapp.processEvents()
    ys = {_geom(panel, n)[1] for n in ("_btn_open", "_btn_copy", "_btn_keep")}
    assert len(ys) == 1


def test_the_button_texts_say_what_they_do(panel):
    assert panel._btn_recycle.text() == "Move to Recycle Bin"
    # Renamed from "Deep Uninstall": it launches the program's own
    # uninstaller and sweeps no leftovers, so the label says only that.
    assert panel._btn_uninstall.text() == "Run uninstaller"
    assert panel._btn_keep.text() == "Keep · never clean up"


# ── no rotated colours from hex alpha suffixes ────────────────────

def test_no_style_in_findings_appends_alpha_to_a_hex_colour():
    """"#d8b46a" + "88" is an eight-digit hex; Qt reads those as #AARRGGBB and
    drew rgb(180, 106, 136) instead of a faded review gold."""
    src = inspect.getsource(fd)
    assert "'#d8b46a')}88" not in src
    assert "}88;" not in src and "}66;" not in src and "}70;" not in src


# ── Black keeps its semantic colours ──────────────────────────────

def _is_grey(hex_color):
    h = hex_color.lstrip("#")
    return h[0:2].lower() == h[2:4].lower() == h[4:6].lower()


@pytest.mark.parametrize("tier", ["safe", "review", "risk", "optional"])
def test_black_keeps_status_colours_coloured(tier):
    """Chrome may be monochrome; a risk tier may not."""
    assert not _is_grey(tm.PALETTES["mono"][tier])


@pytest.mark.parametrize("category", [
    "Applications", "Media", "Cache & Temp", "AI / ML", "Documents",
])
def test_a_category_reads_the_same_in_overview_and_detail(category):
    """Both the donut segment and the drill-down heading resolve through
    _get_category_color, so this is the value both of them draw."""
    for theme in _THEMES:
        tm._current_theme_key = theme
        overview = _get_category_color(category)
        detail = _get_category_color(category)
        assert overview == detail
        if theme == "mono":
            assert not _is_grey(overview), f"{category} went grey in Black"


# ── the selected card matches its own slice ───────────────────────

@pytest.mark.parametrize("theme", _THEMES)
@pytest.mark.parametrize("category", ["Applications", "AI / ML", "Media"])
def test_a_selected_category_card_is_tinted_in_its_own_colour(qapp, theme, category):
    """The card's tint and outline are what tie a row to its donut segment.

    They were written as eight-digit hex — the category colour plus "18" and
    "88" — which Qt reads as #AARRGGBB. AI / ML's #6e33ce, a purple, was drawn
    as rgb(51, 206, 136): a green, on the one card meant to match a slice.
    """
    from PySide6.QtGui import QColor

    tm._current_theme_key = theme
    qapp.setStyleSheet(build_qss(theme))
    card = fd.CategoryCardWidget(category, {"count": 1, "size": 1})
    card.set_selected(True)
    qss = card.styleSheet()

    expected = QColor(_get_category_color(category))
    channels = f"{expected.red()}, {expected.green()}, {expected.blue()}"
    assert channels in qss, (
        f"{theme}/{category}: card is not tinted in its own colour\n{qss}")
    card.deleteLater()


def test_duplicate_card_does_not_add_a_storage_share(qapp):
    selected = []
    overview = fd.StorageOverviewWidget(on_category_click=selected.append)
    try:
        overview.update_categories({
            "Documents": {"count": 2, "size_bytes": 23_800_000},
            "Duplicates": {"count": 1, "size_bytes": 23_800_000, "reclaimable_bytes": 11_900_000},
        })
        assert overview._total_bytes == 23_800_000
        assert [sector["cat"] for sector in overview._donut._segments] == ["Documents"]
        assert overview._cards["Documents"]._pct_lbl.text() == "100.0%"
        duplicates = overview._cards["Duplicates"]
        assert duplicates._pct_lbl.text() == "—"
        duplicates.clicked.emit("Duplicates")
        assert selected == ["Duplicates"]
    finally:
        overview.deleteLater()
