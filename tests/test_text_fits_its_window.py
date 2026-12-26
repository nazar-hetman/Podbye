"""Text in dialogs and popups is never cut off, in any language.

Reported: the Ask AI error dialog cut off the last line of its message
(Ukrainian, "server offline" error). The dialog was sized for the one-line
"Queued" status it opened with and never grew when three lines replaced it.
An audit of every dialog in six languages, four themes and five display
scales found the same family elsewhere: paths and URLs that word wrap cannot
break, message boxes taller than the screen, a wrapped guarantee in Quick
Cleanup (French) and a sidebar header (Spanish). app/widgets/text_fit.py is
the shared fix; tests/layout_checks.py measures what Qt would cut off.
"""
from __future__ import annotations

import types

import pytest
from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QApplication, QMessageBox

from app.i18n import set_language
from app.widgets import text_fit
from app.widgets.text_fit import ZWSP, breakable, unbreakable, wrapped_tooltip
from tests.layout_checks import layout_problems

REPORTED_PATH = "C:\\Users\\Admin\\AppData\\Local\\Packages\\Clipchamp.Clipchamp_yxz26nhyzhsrt"
LONG_PATH = (REPORTED_PATH + "\\LocalCache\\Roaming\\Clipchamp\\IndexedDB\\"
             "https_app.clipchamp.com_0.indexeddb.leveldb\\000123.ldb")
OFFLINE = "server offline · nothing is answering at http://127.0.0.1:1234"


def pump(qapp, n=4):
    for _ in range(n):
        qapp.processEvents()


@pytest.fixture
def language():
    def use(name):
        set_language(name)
    yield use
    set_language("English")


@pytest.fixture
def podbye_look(qapp):
    """Podbye's own fonts and theme: widths are only true with these."""
    from PySide6.QtGui import QFont

    from app.fonts import FONT_UI, load_fonts
    from app.themes.theme_manager import build_qss

    font, sheet = qapp.font(), qapp.styleSheet()
    load_fonts()
    ui = QFont(FONT_UI, 10)
    ui.setHintingPreference(QFont.PreferFullHinting)
    qapp.setFont(ui)
    qapp.setStyleSheet(build_qss("forest"))
    yield
    qapp.setStyleSheet(sheet)
    qapp.setFont(font)


@pytest.fixture
def guard(qapp):
    installed = text_fit.install(qapp)
    yield installed
    qapp.removeEventFilter(installed)
    text_fit._GUARD = None


class _Explainer(QObject):
    finding_updated = Signal(object)

    def __init__(self, answer="queued"):
        super().__init__()
        self.answer = answer

    def explain_item(self, item, **_kw):
        return self.answer


def _ask_ai(qapp, path=REPORTED_PATH, error=OFFLINE):
    from app.widgets.ask_ai_dialog import AskAIDialog

    item = types.SimpleNamespace(name="Clipchamp (app data)", path=path, ai_status="",
                                 ai_explanation="", ai_error="")
    explainer = _Explainer()
    dialog = AskAIDialog(item, explainer)
    dialog.show()
    pump(qapp)  # the event loop runs on before the answer comes back
    item.ai_status, item.ai_error = "failed", error
    explainer.finding_updated.emit(item)
    pump(qapp)
    return dialog


# ── breaking long runs ────────────────────────────────────────────

def test_a_path_gets_break_points_and_ordinary_words_do_not():
    assert breakable("Start it, or check the address in Settings.") == \
        "Start it, or check the address in Settings."
    broken = breakable(LONG_PATH)
    assert ZWSP in broken
    assert unbreakable(broken) == LONG_PATH
    assert all(len(part) <= 24 for part in broken.split(ZWSP))


def test_a_long_id_without_separators_still_breaks():
    assert all(len(p) <= 20 for p in breakable("x" * 90).split(ZWSP))


# ── the reported dialog ───────────────────────────────────────────

@pytest.mark.parametrize("lang", ["English", "Ukrainian", "German", "Spanish", "French", "Polish"])
def test_the_ask_ai_error_is_shown_in_full(qapp, language, lang):
    language(lang)
    dialog = _ask_ai(qapp)
    try:
        status = dialog._status
        assert status.height() >= status.heightForWidth(status.width()), \
            "the last line of the error was cut off"
        assert layout_problems(dialog) == []
    finally:
        dialog.close()


def test_a_long_path_wraps_instead_of_widening_the_dialog(qapp, language):
    language("Ukrainian")
    dialog = _ask_ai(qapp, path=LONG_PATH)
    try:
        assert dialog.width() < 700, "the path set the dialog's width (914 px before)"
        assert layout_problems(dialog) == []
    finally:
        dialog.close()


def test_a_path_without_a_place_to_break_is_not_cut_off(qapp):
    dialog = _ask_ai(qapp, path="C:/Cache/" + "0123456789abcdef" * 8)
    try:
        assert dialog.width() < 700
        # A scroll area cuts a wider label off without a scroll bar.
        content = dialog._header.widget()
        assert content.width() <= dialog._header.viewport().width()
        assert layout_problems(dialog) == []
    finally:
        dialog.close()


def test_a_huge_error_scrolls_and_keeps_the_buttons_on_screen(qapp):
    body = 'HTTP 500: ' + '{"error":"model runner has unexpectedly stopped"} ' * 200
    dialog = _ask_ai(qapp, path="C:\\Temp\\x", error=body)
    try:
        avail = dialog.screen().availableGeometry()
        assert dialog.frameGeometry().height() <= avail.height()
        assert layout_problems(dialog) == []  # buttons inside the window
        assert dialog._header.verticalScrollBar().maximum() > 0
    finally:
        dialog.close()


def test_the_window_shrinks_back_when_the_status_gets_shorter(qapp):
    dialog = _ask_ai(qapp, error=OFFLINE + " " + OFFLINE * 3)
    try:
        tall = dialog.height()
        dialog._set_status("Stopped")
        assert dialog.height() < tall
        assert layout_problems(dialog) == []
    finally:
        dialog.close()


def test_the_busy_dialog_grows_for_a_wrapped_message(qapp):
    from app.widgets.progress import BusyDialog

    dialog = BusyDialog("Opening the saved analysis… " + LONG_PATH)
    dialog.show()
    pump(qapp)
    try:
        assert layout_problems(dialog) == []
    finally:
        dialog.hide()


def test_the_close_question_grows_with_a_longer_activity(qapp):
    from app.widgets.close_dialog import CloseRunningDialog

    dialog = CloseRunningDialog("Scan")
    dialog.show()
    pump(qapp)
    try:
        dialog.set_activity_label("Comparing duplicates on every connected drive " * 6)
        pump(qapp)
        assert layout_problems(dialog) == []
    finally:
        dialog.hide()


def test_the_app_installs_the_guard():
    """Message boxes and tooltips fit only when main() turns it on."""
    import inspect

    from app import main
    assert "text_fit.install(app)" in inspect.getsource(main.main)


# ── every message box and tooltip ─────────────────────────────────

def test_a_message_box_wraps_a_path(qapp, guard):
    box = QMessageBox(QMessageBox.Question, "Run uninstaller",
                      f"Run the official uninstaller for {LONG_PATH}?")
    box.show()
    pump(qapp)
    try:
        assert layout_problems(box) == []
    finally:
        box.hide()


def test_a_message_box_taller_than_the_screen_scrolls(qapp, guard):
    text = " ".join(["Run the official uninstaller for this program?"] * 400)
    box = QMessageBox(QMessageBox.Warning, "Long", text,
                      QMessageBox.Yes | QMessageBox.No)
    box.show()
    pump(qapp)
    try:
        avail = box.screen().availableGeometry()
        assert box.frameGeometry().height() <= avail.height()
        assert box.findChild(text_fit.ScrollBody, "qt_msgbox_scroll") is not None
        for button in box.buttons():
            assert box.rect().contains(button.geometry().translated(
                button.parentWidget().mapTo(box, button.parentWidget().rect().topLeft())))
    finally:
        box.hide()


def test_a_path_copied_from_a_message_box_has_no_break_points(qapp, guard):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    box = QMessageBox(QMessageBox.Question, "Run uninstaller", LONG_PATH)
    box.show()
    pump(qapp)
    try:
        assert ZWSP in box.text()
        QTest.keyClick(box, Qt.Key_C, Qt.ControlModifier)
        pump(qapp)
        copied = qapp.clipboard().text()
        assert LONG_PATH in copied and ZWSP not in copied
    finally:
        box.hide()


def test_rich_text_message_boxes_are_left_alone(qapp, guard):
    box = QMessageBox(QMessageBox.Information, "Rich", "<b>" + "x" * 60 + "</b>")
    box.show()
    pump(qapp)
    try:
        assert ZWSP not in box.text()
    finally:
        box.hide()


def test_long_plain_tooltips_wrap_and_short_ones_do_not():
    from app.widgets.close_dialog import _BACKGROUND_HELP

    assert wrapped_tooltip("Open the Recycle Bin") == ""
    assert wrapped_tooltip("<b>already rich</b> " + "x " * 80) == ""
    rich = wrapped_tooltip(_BACKGROUND_HELP)
    assert rich.startswith("<p") and "<br>" in rich


# ── what the screen audit found ───────────────────────────────────

def test_the_french_guarantee_is_not_cut_off(qapp, language, podbye_look, monkeypatch):
    from app.screens.quick_cleanup import QuickCleanupScreen

    monkeypatch.setattr(QuickCleanupScreen, "_start_scan", lambda self: None)
    monkeypatch.setattr(QuickCleanupScreen, "refresh_recycle_bin", lambda self: None)
    language("French")
    screen = QuickCleanupScreen()
    screen.resize(904, 700)  # the content area of the smallest main window
    screen.show()
    pump(qapp)
    try:
        rows = [lbl for lbl in screen.findChildren(type(screen._theme_checks[0]))
                if lbl.text().startswith("Uniquement")]
        assert rows, "the guarantee label was not found"
        label = rows[0]
        assert label.height() >= label.heightForWidth(label.width()), \
            "« d'applications. » was cut off"
    finally:
        screen.hide()


def test_the_spanish_sidebar_header_fits(qapp, language, podbye_look):
    from PySide6.QtWidgets import QLabel

    from app.widgets.sidebar import Sidebar

    language("Spanish")
    sidebar = Sidebar()
    sidebar.show()
    pump(qapp)
    try:
        headers = [lbl for lbl in sidebar.findChildren(QLabel)
                   if lbl.objectName() == "SectionHeader" and lbl.isVisibleTo(sidebar)]
        assert headers
        for header in headers:
            assert header.sizeHint().width() <= header.width(), header.text()
    finally:
        sidebar.hide()
