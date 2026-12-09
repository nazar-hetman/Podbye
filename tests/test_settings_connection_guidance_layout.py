"""Recovery text must have enough height inside the actual minimum shell."""
from PySide6.QtGui import QFont
from PySide6.QtCore import QRect
from PySide6.QtWidgets import QScrollArea
import pytest
from app.i18n import get_language, set_language

from app.fonts import FONT_UI, load_fonts
from app.main import PodbyeWindow
from app.screens.settings import SettingsScreen
from app.services import ollama_client as oc


@pytest.mark.parametrize("language", ["English", "Ukrainian", "German", "French", "Spanish", "Polish"])
@pytest.mark.parametrize("status", [oc.STATUS_NO_MODELS, oc.STATUS_NOT_INSTALLED, oc.STATUS_NOT_RUNNING,
                                  oc.STATUS_UNREACHABLE])
def test_recovery_guidance_fits_at_minimum_window_size(monkeypatch, qapp, language, status):
    monkeypatch.setattr(SettingsScreen, "_auto_test_connection", lambda self: None)
    monkeypatch.setattr(SettingsScreen, "_refresh_model_facts", lambda self: None)
    load_fonts()
    original = qapp.font()
    old_language = get_language()
    qapp.setFont(QFont(FONT_UI, 10))
    window = PodbyeWindow()
    set_language(language)
    window._build_ui()
    try:
        window.resize(1100, 700)
        window.show()
        window._navigate("Settings")
        screen = window._screens["Settings"]
        screen.open_section("ai")
        screen._on_connection_result(status, oc.BACKEND_OLLAMA, [], "T:/fixture/ollama.exe",
                                     "http://127.0.0.1:11434")
        for _ in range(8):
            qapp.processEvents()
        label = screen._conn_hint_lbl
        assert window.width() == 1100 and window.height() == 700
        assert label.text()
        assert label.height() >= label.heightForWidth(label.width()), (
            label.size(), label.heightForWidth(label.width()))
        assert label.geometry().bottom() < label.parentWidget().height(), (
            label.geometry(), label.parentWidget().size())
        parent = label.parentWidget()
        while parent is not None and not isinstance(parent.parentWidget(), QScrollArea):
            bounds = QRect(label.mapTo(parent, label.rect().topLeft()), label.size())
            assert parent.rect().contains(bounds), (type(parent).__name__, parent.size(), bounds)
            parent = parent.parentWidget()
        scroll = screen._stack.currentWidget()
        bounds = QRect(label.mapTo(scroll.viewport(), label.rect().topLeft()), label.size())
        assert bounds.left() >= 0 and bounds.right() < scroll.viewport().width(), (
            bounds, scroll.viewport().size())
        window.resize(1900, 1000)
        for _ in range(4):
            qapp.processEvents()
        assert label.height() >= label.heightForWidth(label.width())
        assert label.geometry().bottom() < label.parentWidget().height()
    finally:
        window._force_quit = True
        window.close()
        window.deleteLater()
        qapp.processEvents()
        qapp.setFont(original)
        set_language(old_language)
