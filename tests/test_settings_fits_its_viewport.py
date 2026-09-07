"""No settings section may ask for more width than its viewport gives it.

Every check in test_text_fits_its_space measures a label against the space it
was given. None of them notice when the *page* is the thing that does not fit:
the labels are all intact, they are simply positioned past the right edge of a
scroll area that does not scroll sideways, so the last column is quietly cut.

Widening the model row by 2px produced exactly that - an AI section asking for
1094px inside a 1092px viewport at the 1100px minimum window width - and every
existing test passed. This measures the page instead of its contents.
"""
import pytest
from PySide6.QtGui import QFont
from PySide6.QtWidgets import QScrollArea

from app.fonts import FONT_UI, load_fonts
from app.i18n import get_language, set_language
from app.themes.theme_manager import build_qss

import app.screens.settings as se


LANGUAGES = ("English", "Ukrainian", "German", "Spanish", "French", "Polish")


@pytest.fixture
def dressed(qapp):
    previous_font, previous_lang = qapp.font(), get_language()
    load_fonts()
    qapp.setFont(QFont(FONT_UI, 10))
    qapp.setStyleSheet(build_qss("forest"))
    yield qapp
    qapp.setFont(previous_font)
    set_language(previous_lang)


def _overflows(screen, qapp):
    """Sections whose content is wider than the viewport showing it."""
    out = []
    for sec, _ in se._SECTIONS:
        screen._switch_section(sec)
        for _ in range(10):
            qapp.processEvents()
        for area in screen.findChildren(QScrollArea):
            inner = area.widget()
            if inner is None or not area.isVisibleTo(screen):
                continue
            room = area.viewport().width()
            want = max(inner.width(), inner.sizeHint().width(),
                       inner.minimumSizeHint().width())
            if want > room:
                out.append(f"{sec}: needs {want}px in a {room}px viewport")
    return out


@pytest.mark.parametrize("language", LANGUAGES)
@pytest.mark.parametrize("width", [1100, se._DESC_SIDE_MIN_WIDTH, 1900])
def test_no_section_is_wider_than_its_viewport(dressed, language, width):
    """1100 is the application's minimum window width, so it is the case that
    has to fit, and 1900 is the common maximised one. The third is the width
    at which descriptions move beside the controls: the tightest the wide
    layout is ever asked to be, and the one an estimated margin got wrong."""
    set_language(language)
    screen = se.SettingsScreen()
    screen.resize(width, 900)
    screen.show()
    try:
        assert _overflows(screen, dressed) == []
    finally:
        screen.deleteLater()
        dressed.processEvents()
