import time

import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QFont
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QPushButton, QScrollArea, QWidget

from app.config.settings_store import SettingsStore
from app.fonts import FONT_UI, load_fonts
from app.i18n import get_language, set_language
from app.screens.history import HistoryScreen
from app.screens.home import HomeScreen
from app.screens.quick_cleanup import QuickCleanupScreen
from app.screens.settings import SettingsScreen
from app.services.cleanup_engine import CleanupResult
from app.services.quick_cleanup_detector import QuickCleanupCategory
from app.state import session_store
from app.state.session_store import save_session
from app.themes.theme_manager import build_qss


@pytest.fixture
def app_font(qapp):
    previous = qapp.font()
    load_fonts()
    qapp.setFont(QFont(FONT_UI, 10))
    yield
    qapp.setFont(previous)


def _resize_sequence(qapp, screen, controls, scroll=None):
    # Model the window's 196 px sidebar. 904 px of content is available at
    # the supported 1100 px client width, before any vertical scrollbar.
    screen.setStyleSheet(build_qss("forest"))
    screen.show()
    scroll = scroll if scroll is not None else screen.findChild(QScrollArea)
    for width in (1724, 904, 1104, 984, 1244, 904, 1724, 904):
        screen.resize(width, 662)
        for _ in range(10):
            qapp.processEvents()
        assert scroll.horizontalScrollBar().maximum() == 0, (
            f"screen {width}px, viewport {scroll.viewport().width()}px, "
            f"content {scroll.widget().width()}px"
        )
        for control in controls:
            assert control.isVisible()
            scroll.ensureWidgetVisible(control)
            point = control.mapTo(scroll.viewport(), QPoint())
            assert point.x() >= 0
            assert point.x() + control.width() <= scroll.viewport().width()
            assert point.y() >= 0
            assert point.y() + control.height() <= scroll.viewport().height()


def test_quick_cleanup_results_and_actions_survive_window_restore(qapp, app_font, tmp_path, monkeypatch):
    screen = QuickCleanupScreen()
    target = str(tmp_path / "locked.tmp")
    subtitle = "C:/Temp/" + "long-profile-directory-" * 11
    category = QuickCleanupCategory("user_temp", "Temp Files", subtitle, [target], 4200, 1)
    # A permanent follow-up is offered only after History has committed an ID.
    from tests.cleanup_plan import isolated_disk
    isolated_disk(monkeypatch)
    monkeypatch.setattr("app.state.session_store.save_cleanup_record", lambda **kw: True)
    monkeypatch.setattr(screen, "refresh_recycle_bin", lambda: None)
    try:
        screen._on_category_found(category)
        screen._on_scan_done()
        screen._cleaning_plan = [(screen._rows[0], category)]
        screen._cleanup_start_time = time.monotonic()
        result = CleanupResult(skipped_not_recyclable={target: "too_large"},
                               permanent_candidates={target: object()})
        screen._on_cleanup_done(result)

        _resize_sequence(qapp, screen, (
            screen._btn_rescan, screen._btn_clean, screen._btn_permanent,
            screen._btn_empty_bin, screen._btn_switch_analyze,
        ))
        path_label = screen._rows[0]._sub_lbl
        assert path_label.toolTip() == subtitle
        assert "…" in path_label.text()
    finally:
        screen.close()
        screen.deleteLater()


def test_home_scan_actions_survive_a_long_saved_target(qapp, app_font, tmp_path):
    target = str(tmp_path / ("long-folder-name-" * 13))
    assert save_session({"session_id": "long-target", "target": target,
                         "status": "completed", "scan_mode": "all",
                         "scanned_count": 1, "total_size": 4200})
    screen = HomeScreen()
    try:
        _resize_sequence(qapp, screen, (screen._btn_header_new,))
    finally:
        screen.close()
        screen.deleteLater()


@pytest.mark.parametrize("language", ("English", "Ukrainian", "German", "Spanish", "French", "Polish"))
def test_model_facts_leave_settings_actions_reachable_after_resize(qapp, app_font, monkeypatch, language):
    monkeypatch.setattr(SettingsScreen, "_auto_test_connection", lambda self: None)
    monkeypatch.setattr(SettingsScreen, "_refresh_model_facts", lambda self: None)
    store = SettingsStore()
    previous_language = get_language()
    set_language(language)
    screen = SettingsScreen(theme_callback=lambda _key: None, settings_store=store)
    try:
        screen.open_section("ai")
        screen._model_facts_lbl.setText("8B parameters · Q4_K_M")
        screen._model_facts_lbl.show()
        screen._btn_remove_model.show()
        scroll = screen._stack.currentWidget()
        _resize_sequence(qapp, screen, (
            screen._btn_test, screen._model_combo, screen._btn_remove_model,
            screen._timeout_slider, screen._concurrent_slider,
        ), scroll)
        facts = screen._model_facts_lbl
        assert facts.mapTo(screen, QPoint()).y() > screen._model_combo.mapTo(screen, QPoint()).y()
        screen.resize(1724, 662)
        qapp.processEvents()
        assert facts.mapTo(screen, QPoint()).x() > screen._btn_remove_model.mapTo(screen, QPoint()).x()
    finally:
        screen.close()
        screen.deleteLater()
        set_language(previous_language)


def test_history_keeps_both_open_records_when_workspaces_stack(qapp, app_font, monkeypatch):
    monkeypatch.setattr(session_store, "load_history", lambda: [
        {"session_id": "resize", "status": "completed", "target": "C:/Fixture",
         "scan_mode": "all", "scanned_count": 1, "total_size": 9},
    ])
    monkeypatch.setattr(session_store, "load_cleanup_records", lambda: [
        {"timestamp": time.time(), "session_id": "resize", "mode": "recycle_bin",
         "result_state": "success", "succeeded_count": 1, "total_bytes_freed": 9},
    ])
    screen = HistoryScreen()
    screen.setStyleSheet(build_qss("forest"))
    screen.resize(1724, 662)
    screen.refresh()
    screen.show()
    try:
        qapp.processEvents()
        for table in (screen._cleanup_table, screen._sess_table):
            QTest.mouseClick(table.viewport(), Qt.LeftButton,
                             pos=table.visualItemRect(table.item(0, 0)).center())
        for width in (1724, 904, 1244, 904):
            screen.resize(width, 662)
            qapp.processEvents()
            assert screen._cleanup_detail_widget is not None
            assert screen._sess_detail_widget is not None
            scroll = next(area for area in screen.findChildren(QScrollArea)
                          if area.isAncestorOf(screen._sess_detail_widget))
            assert scroll.horizontalScrollBar().maximum() == 0
            for action in screen._sess_detail_widget.findChildren(QPushButton):
                assert action.isVisible()
                scroll.ensureWidgetVisible(action)
                assert scroll.viewport().rect().contains(
                    action.rect().translated(action.mapTo(scroll.viewport(), QPoint()))
                )
    finally:
        screen.close()
        screen.deleteLater()
