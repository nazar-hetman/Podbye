"""First-open geometry after a connection result arrives on a hidden page."""
import pytest
from PySide6.QtGui import QFont
from PySide6.QtWidgets import QPushButton

from app.fonts import FONT_UI, load_fonts
from app.i18n import get_language, set_language
from app.screens.settings import SettingsScreen
from app.services import ollama_client as oc
from app.themes.theme_manager import build_qss


@pytest.mark.parametrize("status", [oc.STATUS_NOT_RUNNING, oc.STATUS_NOT_INSTALLED])
def test_hidden_probe_result_keeps_first_ai_layout_compact(qapp, status):
    previous_font, previous_qss, previous_language = qapp.font(), qapp.styleSheet(), get_language()
    load_fonts()
    qapp.setFont(QFont(FONT_UI, 10))
    qapp.setStyleSheet(build_qss("forest"))
    set_language("English")
    screen = SettingsScreen()
    screen.resize(1100, 900)
    screen.show()
    try:
        qapp.processEvents()
        screen._on_connection_result(status, "", [], "T:/fixture/ollama.exe")
        qapp.processEvents()
        screen._nav_btns["ai"].click()
        for _ in range(4):
            qapp.processEvents()

        hint = screen._conn_hint_lbl
        connection = hint.parentWidget()
        visible_buttons = [button for button in connection.findChildren(QPushButton)
                           if button.isVisible()]
        assert visible_buttons and hint.isVisible()
        assert hint.height() >= hint.heightForWidth(hint.width())
        assert connection.rect().contains(hint.geometry())
        assert connection.height() <= connection.layout().sizeHint().height()
    finally:
        screen.close()
        screen.deleteLater()
        set_language(previous_language)
        qapp.setStyleSheet(previous_qss)
        qapp.setFont(previous_font)
