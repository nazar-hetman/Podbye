"""Row descriptions move to a column of their own when there is room for one.

A settings row is a label, a control, and a sentence explaining the control.
The sentence used to live under the label, which meant a 1900px window showed
two narrow columns on the left and 800px of nothing on the right.

Above a breakpoint the sentence moves beside the control instead. The whole
point is that it lands in a *column*: every description at the same x, on every
section, whatever its own row happens to contain. A description that followed
its own control would put each row's prose in a different place and would be
worse than leaving it where it was. So that is what these measure, along with
the two things the column must not cost - a compressed control, and a status
message that drags the column around as it changes.
"""
import collections

import pytest
from PySide6.QtGui import QFont
from PySide6.QtWidgets import QLabel

from app.fonts import FONT_UI, load_fonts
from app.i18n import get_language, set_language
from app.themes.theme_manager import build_qss

import app.screens.settings as se


LANGUAGES = ("English", "Ukrainian", "German", "Spanish", "French", "Polish")
BREAKPOINT = se._DESC_SIDE_MIN_WIDTH


@pytest.fixture
def dressed(qapp):
    previous_font, previous_lang = qapp.font(), get_language()
    load_fonts()
    qapp.setFont(QFont(FONT_UI, 10))
    qapp.setStyleSheet(build_qss("forest"))
    yield qapp
    qapp.setFont(previous_font)
    set_language(previous_lang)


@pytest.fixture
def screen(dressed):
    s = se.SettingsScreen()
    s.show()
    yield s
    s.deleteLater()
    dressed.processEvents()


def _settled(screen, qapp, width, section):
    screen.resize(width, 900)
    screen._switch_section(section)
    for _ in range(10):
        qapp.processEvents()
    return screen._stack.currentWidget()


def _description_xs(screen, page):
    xs = collections.Counter()
    for d in screen.findChildren(QLabel):
        if d.property("pbDescription") and d.isVisibleTo(page):
            xs[d.mapTo(page, d.rect().topLeft()).x()] += 1
    return xs


def _clipped(screen, page):
    return [d.text()[:40] for d in screen.findChildren(QLabel)
            if d.isVisibleTo(page) and d.text() and d.wordWrap()
            and d.heightForWidth(d.width()) > d.height() + 1]


# ── the column ────────────────────────────────────────────────────

@pytest.mark.parametrize("language", LANGUAGES)
def test_every_description_on_a_page_shares_one_x(dressed, screen, language):
    set_language(language)
    for section, _ in se._SECTIONS:
        page = _settled(screen, dressed, 1900, section)
        xs = _description_xs(screen, page)
        assert len(xs) == 1, f"{section}: descriptions at {dict(xs)}"


@pytest.mark.parametrize("language", LANGUAGES)
def test_the_column_is_the_same_one_on_every_section(dressed, screen, language):
    """Sections differ in what their controls are. The prose column must not."""
    set_language(language)
    seen = {}
    for section, _ in se._SECTIONS:
        page = _settled(screen, dressed, 1900, section)
        xs = _description_xs(screen, page)
        if xs:
            seen[section] = next(iter(xs))
    assert len(set(seen.values())) == 1, f"one column per section: {seen}"


def test_the_column_does_not_follow_the_widest_control(dressed, screen):
    """It starts after a fixed control column, not after whatever this row
    holds - otherwise a row with a checkbox and a row with a dropdown would
    put their sentences 500px apart."""
    page = _settled(screen, dressed, 1900, "ai")
    x = next(iter(_description_xs(screen, page)))
    expected = se._LABEL_COL_WIDTH + se._ROW_SPACING + se._CONTROL_COL_WIDTH \
        + se._ROW_SPACING
    assert x >= expected, f"description at {x}, control column ends at {expected}"


# ── the fallback ──────────────────────────────────────────────────

def test_a_narrow_window_puts_descriptions_back_under_their_labels(
        dressed, screen):
    page = _settled(screen, dressed, 1100, "ai")
    assert screen._desc_beside is False
    x = next(iter(_description_xs(screen, page)))
    assert x < se._LABEL_COL_WIDTH, f"still in a side column at {x}"


def _orphaned_layout_item_wrappers():
    """Python wrappers of layout items that no live layout holds any more.

    PySide wraps a sub-layout's items when the sub-layout is added to another
    layout. If Qt then deletes one of those items without PySide knowing, the
    wrapper stays registered at a freed address, and the next object
    allocated there - a worker thread in practice - is handed the old wrapper
    and crashes the interpreter.
    """
    import shiboken6
    from PySide6.QtCore import QObject
    from PySide6.QtWidgets import QApplication, QLayoutItem, QWidget

    live = set()
    for top in QApplication.topLevelWidgets():
        for w in [top, *top.findChildren(QWidget)]:
            stack = [w.layout()] if w.layout() is not None else []
            while stack:
                current = stack.pop()
                for i in range(current.count()):
                    item = current.itemAt(i)
                    live.add(shiboken6.getCppPointer(item)[0])
                    if item.layout() is not None:
                        stack.append(item.layout())
    return {shiboken6.getCppPointer(o)[0]
            for o in shiboken6.Shiboken.getAllValidWrappers()
            if isinstance(o, QLayoutItem) and not isinstance(o, QObject)} - live


def test_a_narrow_first_layout_deletes_no_wrapped_layout_item(dressed):
    """The first decision in a narrow window leaves every description where it
    already is. Re-adding a label to the column it is in makes Qt delete the
    label's old layout item - one PySide had wrapped - and leaves a dangling
    wrapper behind."""
    before = _orphaned_layout_item_wrappers()
    s = se.SettingsScreen()
    try:
        s.resize(BREAKPOINT - 200, 900)
        s.show()
        for _ in range(5):
            dressed.processEvents()
        assert s._desc_beside is False
        assert _orphaned_layout_item_wrappers() - before == set()
    finally:
        s.deleteLater()
        dressed.processEvents()


@pytest.mark.parametrize("width,beside", [
    (BREAKPOINT - 1, False),
    (BREAKPOINT, True),
    (BREAKPOINT + 1, True),
])
def test_the_breakpoint_is_where_it_says_it_is(dressed, screen, width, beside):
    _settled(screen, dressed, width, "ai")
    assert screen._desc_beside is beside


@pytest.mark.parametrize("language", LANGUAGES)
def test_resizing_across_the_breakpoint_leaves_nothing_stale(
        dressed, screen, language):
    """Both directions, more than once: the descriptions are moved between two
    layouts rather than rebuilt, so a one-way test would not notice a widget
    left behind at its old size."""
    set_language(language)
    for section, _ in se._SECTIONS:
        for width in (1100, 1900, 1200, BREAKPOINT, BREAKPOINT - 1, 1900, 1100):
            page = _settled(screen, dressed, width, section)
            xs = _description_xs(screen, page)
            assert len(xs) <= 1, f"{section} at {width}: {dict(xs)}"
            assert _clipped(screen, page) == [], f"{section} at {width}"


# ── what the column must not cost ─────────────────────────────────

@pytest.mark.parametrize("language", LANGUAGES)
def test_no_control_is_narrower_because_a_description_moved(
        dressed, screen, language):
    """The column is a floor the description starts after, never a cap on the
    control. Every control must be the same width in both layouts."""
    set_language(language)
    for section, _ in se._SECTIONS:
        _settled(screen, dressed, 1100, section)
        widths_stacked = _control_widths(screen)
        _settled(screen, dressed, 1900, section)
        widths_beside = _control_widths(screen)
        for key, was in widths_stacked.items():
            now = widths_beside.get(key)
            assert now is None or now >= was, (
                f"{section}: {key} shrank from {was} to {now}")


def _control_widths(screen):
    """Each description's control holder and the control inside it."""
    out = {}
    for d in screen.findChildren(QLabel):
        if not d.property("pbDescription") or not d.isVisibleTo(screen):
            continue
        holder = d.pb_holder
        inner = holder.layout().itemAt(0).widget()
        if inner is not None:
            out[d.text()[:24]] = inner.width()
    return out


@pytest.mark.parametrize("language", LANGUAGES)
def test_no_connection_state_moves_the_column(dressed, screen, language):
    """The connection status is the one control on the page whose width comes
    from a message chosen at runtime, and it is deliberately not capped: it is
    the sentence a reader in trouble needs all of, so it is allowed to be as
    wide as it needs and the button beside it moves instead.

    That stays harmless only while the row still fits the control column the
    descriptions start after. So this walks every state in every language,
    rather than one invented sentence - an invented one long enough to break
    the column proves nothing except that it was long enough. What matters is
    what the application can actually show.
    """
    from app.services import ollama_client as oc

    set_language(language)
    page = _settled(screen, dressed, 1900, "ai")
    expected = _description_xs(screen, page)
    states = [v for k, v in vars(oc).items()
              if k.startswith("STATUS_") and isinstance(v, str)]
    assert states, "no connection states found to check"
    for state in states:
        for backend in ("ollama", "", "lm studio"):
            for count in (0, 3):
                text = screen._connection_message(state, backend, count)[0]
                screen._conn_status_lbl.setText(text)
                screen._btn_start_ollama.setVisible(True)
                for _ in range(6):
                    dressed.processEvents()
                assert _description_xs(screen, page) == expected,                     f"{state}/{backend}/{count} moved the column: {text!r}"
                assert _clipped(screen, page) == [], f"{state}: {text!r}"


@pytest.mark.parametrize("language", LANGUAGES)
def test_no_row_outgrows_the_control_column(dressed, screen, language):
    """The floor the descriptions start after is only one column while every
    row fits inside it. A row that outgrew it would take its own description
    with it, and this is the test that would say so."""
    set_language(language)
    for section, _ in se._SECTIONS:
        _settled(screen, dressed, 1900, section)
        for name, width in _control_widths(screen).items():
            assert width <= se._CONTROL_COL_WIDTH,                 f"{section}: {name!r} is {width}px in a "                 f"{se._CONTROL_COL_WIDTH}px column"
