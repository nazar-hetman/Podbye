"""A setting's label, its control and its description stand on one line.

The control of "Duplicate comparison" sat well above its label: the label was
centred against the whole description, five lines long, and the control was not.
Each kind of row had a rule of its own. Now there is one, for every tab.
"""
import pytest
from PySide6.QtGui import QFont
from PySide6.QtWidgets import QLabel

import app.screens.settings as se
from app.fonts import FONT_UI, load_fonts
from app.i18n import LANGUAGES, get_language, set_language
from app.themes.theme_manager import build_qss


@pytest.fixture
def dressed(qapp, monkeypatch):
    font, sheet, language = qapp.font(), qapp.styleSheet(), get_language()
    load_fonts()
    qapp.setFont(QFont(FONT_UI, 10))
    qapp.setStyleSheet(build_qss("forest"))
    monkeypatch.setattr(se.SettingsScreen, "_auto_test_connection", lambda self: None)
    monkeypatch.setattr(se.SettingsScreen, "_refresh_model_facts", lambda self: None)
    yield qapp
    qapp.setFont(font)
    qapp.setStyleSheet(sheet)
    set_language(language)


@pytest.fixture
def screen(dressed):
    made = []

    def make(language="English", kept=()):
        from app.services import keep_list
        for path in kept:
            assert keep_list.keep(path)
        set_language(language)
        made.append(se.SettingsScreen())
        made[-1].show()
        return made[-1]
    yield make
    for one in made:
        one.deleteLater()
    dressed.processEvents()


def settle(qapp, screen, width=None, section=None):
    if width:
        screen.resize(width, 900)
    if section:
        screen.open_section(section)
    for _ in range(4):
        qapp.processEvents()


def crooked(screen) -> list:
    """What is off its line on the tab shown, in pixels."""
    def middle(widget, top=0, height=None):
        return (widget.mapTo(screen, widget.rect().topLeft()).y() + top
                + (height or widget.height()) / 2)
    found, seen = [], 0
    for row in screen.findChildren(se._RowLine):
        label, desc = row._label, row._desc
        if not label.isVisible():
            continue
        seen += 1
        first = row._first() if callable(row._first) else row._first
        if first.isVisible() and abs(middle(label) - middle(first)) > 1.5:
            found.append((label.text(), "control", middle(label), middle(first)))
        if desc is None:
            continue
        if screen._desc_beside:
            line = middle(desc, desc.contentsMargins().top(), desc.fontMetrics().height())
            if abs(middle(label) - line) > 1.5:
                found.append((label.text(), "description", middle(label), line))
        else:
            below = desc.mapTo(screen, desc.rect().topLeft()).y() - (
                label.mapTo(screen, label.rect().bottomLeft()).y())
            if not 0 <= below <= 8 or desc.contentsMargins().top():
                found.append((label.text(), "description below", below))
    assert seen, "no row on this tab"
    return found


def squeezed(screen) -> list:
    """Descriptions that touch what comes after them in their panel."""
    texts = [label for label in screen.findChildren(QLabel)
             if label.isVisible() and label.wordWrap()]
    boxes = [(label.mapTo(screen, label.rect().topLeft()), label) for label in texts]
    return [(a.text()[:30], b.text()[:30]) for at, a in boxes for under, b in boxes
            if a.property("pbDescription") and at.x() == under.x() and under.y() > at.y()
            and under.y() - at.y() - a.height() < 4]


def cut(screen) -> list:
    return [label.text()[:50] for label in screen.findChildren(QLabel)
            if label.isVisible() and label.wordWrap()
            and label.heightForWidth(label.width()) > label.height() + 1]


@pytest.mark.parametrize("width", [904, 1700])
@pytest.mark.parametrize("language", LANGUAGES)
def test_every_row_of_every_tab_is_on_one_line(dressed, screen, language, width):
    s = screen(language, kept=["T:/one", "T:/two"])
    for section, _ in se._SECTIONS:
        settle(dressed, s, width, section)
        assert not crooked(s), (section, crooked(s))
        assert not cut(s), (section, cut(s))
        assert not squeezed(s), (section, squeezed(s))


def test_they_stay_on_it_when_the_window_or_the_theme_changes(dressed, screen):
    s = screen()
    for width, theme in ((1700, "paper"), (904, "amber"), (1700, "mono"), (904, "forest")):
        dressed.setStyleSheet(build_qss(theme))
        s._on_theme_chip(se.THEME_KEYS.index(theme))
        for section, _ in se._SECTIONS:
            settle(dressed, s, width, section)
            assert not crooked(s), (width, theme, section, crooked(s))


def test_a_button_that_appears_takes_its_label_along(dressed, screen):
    """ "Start Ollama" makes the connection row's first line taller."""
    s = screen()
    settle(dressed, s, 1700, "ai")
    s._conn_status_lbl.setText("found, not running")
    for shown in (True, False):
        s._btn_start_ollama.setVisible(shown)
        s._sync_connection_hint()
        settle(dressed, s)
        assert not crooked(s), (shown, crooked(s))


def test_a_shorter_description_gives_its_height_back(dressed, screen):
    s = screen()
    settle(dressed, s, 1700, "ai")
    desc = s._pull_help_lbl
    tall = desc.minimumHeight()
    desc.setText("Short.")
    desc.pb_line.align()
    assert desc.minimumHeight() < tall
