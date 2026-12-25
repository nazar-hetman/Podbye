"""Podbye's UI font is set by one function, used by the app and by tests that
measure text, so a measurement never depends on test order."""
import inspect

import pytest
from PySide6.QtGui import QFont, QFontInfo


@pytest.fixture
def restore_font(qapp):
    previous = qapp.font()
    yield
    qapp.setFont(previous)


def test_the_ui_font_is_the_bundled_inter_at_ten_points(qapp, restore_font):
    from app.fonts import FONT_UI, apply_ui_font
    apply_ui_font(qapp)
    font = qapp.font()
    assert font.family() == FONT_UI
    assert font.pointSize() == 10
    assert font.hintingPreference() == QFont.PreferFullHinting
    assert QFontInfo(font).family() == FONT_UI      # the bundled file, not a fallback


def test_the_app_uses_the_same_function():
    from app import main
    source = inspect.getsource(main.main)
    assert "apply_ui_font(app)" in source
    assert "QFont(" not in source
