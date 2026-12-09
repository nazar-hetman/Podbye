"""Exercise the real Qt layouts and queued download signals with test data."""
import threading

import pytest
from PySide6.QtCore import QPoint
from PySide6.QtWidgets import QMessageBox

from app.screens.settings import SettingsScreen
from app.services import ollama_client as oc
from app.themes.theme_manager import build_qss, get_palette, theme_signaller


@pytest.fixture
def screen(qapp, monkeypatch):
    monkeypatch.setattr(SettingsScreen, "_auto_test_connection", lambda self: None)
    monkeypatch.setattr(SettingsScreen, "_refresh_model_facts", lambda self: None)
    monkeypatch.setattr(oc, "detect_backend", lambda *args, **kwargs: oc.BACKEND_OLLAMA)
    qapp.setStyleSheet(build_qss("forest"))
    s = SettingsScreen()
    s._on_connection_result(oc.STATUS_NO_MODELS, oc.BACKEND_OLLAMA, [], "", s._pull_endpoint())
    s.resize(1100, 650)
    s.show()
    s._switch_section("ai")
    for _ in range(3): qapp.processEvents()
    yield s
    s._pull_cancel = True
    if s._pull_thread: s._pull_thread.join(2)
    s.close()
    s.deleteLater()
    qapp.processEvents()


@pytest.mark.parametrize("theme", ["amber", "forest", "mono", "paper"])
def test_download_input_follows_live_theme(screen, qapp, theme):
    qapp.setStyleSheet(build_qss(theme))
    theme_signaller().theme_changed.emit(theme)
    qapp.processEvents()
    assert screen._pull_input.styleSheet() == screen._endpoint_input.styleSheet()
    assert get_palette()["panel"] in screen._pull_input.styleSheet()


def test_multigigabyte_progress_survives_the_queued_qt_signal(screen, qapp):
    t = threading.Thread(target=lambda: screen._emit_pull_progress("pulling layer", 4*1024**3, 8*1024**3))
    t.start()
    t.join()
    qapp.processEvents()
    assert screen._pull_bar.value() == 50
    assert "4.0 GB" in screen._pull_status_lbl.text()
    assert "8.0 GB" in screen._pull_status_lbl.text()


@pytest.mark.parametrize("width", [900, 1100, 1900])
@pytest.mark.parametrize("text,busy", [("Starting…", True), ("Download failed. "*100, False)], ids=["loading", "long-status"])
def test_download_controls_and_status_have_separate_space(screen, qapp, width, text, busy):
    screen.resize(width, 650)
    screen._show_pull_state(text, busy)
    for _ in range(5): qapp.processEvents()
    parent = screen._pull_bar.parentWidget()
    def rect(w):
        result = w.rect()
        result.moveTopLeft(w.mapTo(parent, QPoint()))
        return result
    buttons = [screen._btn_download, screen._btn_cancel_pull]
    for status in [screen._pull_bar, screen._pull_status_lbl]:
        if not status.isVisible(): continue
        for control in [screen._pull_input, *buttons]:
            if control.isVisible(): assert not rect(status).intersects(rect(control))
        assert rect(status).bottom() < parent.height()
    assert screen._pull_status_lbl.height() >= screen._pull_status_lbl.heightForWidth(screen._pull_status_lbl.width())


def test_upgrade_failure_has_a_concise_dialog_and_no_inline_error(screen, monkeypatch):
    seen = []
    def run(box):
        seen.append(box)
        return 0
    monkeypatch.setattr(QMessageBox, "exec", run)
    screen._on_pull_done(oc.PULL_FAILED, "pull model manifest: 412: this model requires a newer version of Ollama.\n" + "details "*500)
    assert seen
    box = seen[0]
    assert box.windowTitle() == "Ollama update required"
    assert box.text() == "Your Ollama version is too old to download this model. Update Ollama and try again."
    assert {b.text() for b in box.buttons()} == {"Update Ollama", "OK"}
    assert box.standardButton(box.button(QMessageBox.Ok)) == QMessageBox.Ok
    assert box.detailedText() == ""
    assert not screen._pull_status_lbl.isVisible()
    assert screen._pull_status_lbl.text() == ""


def test_update_action_opens_only_the_official_page(screen, monkeypatch):
    from app.version import OLLAMA_URL
    opened = []
    def run(box):
        action = next(b for b in box.buttons() if b.text() == "Update Ollama")
        action.click()
        return 0
    monkeypatch.setattr(QMessageBox, "exec", run)
    monkeypatch.setattr(screen, "_open_external", opened.append)
    screen._on_pull_done(oc.PULL_FAILED, "model requires a newer version of Ollama")
    assert opened == [OLLAMA_URL] == ["https://ollama.com/download"]


def test_update_dialog_ok_acknowledges_without_opening_a_browser(screen, monkeypatch):
    opened = []
    monkeypatch.setattr(QMessageBox, "exec", lambda box: box.button(QMessageBox.Ok).click() or 0)
    monkeypatch.setattr(screen, "_open_external", opened.append)
    screen._on_pull_done(oc.PULL_FAILED, "HTTP 412: model requires a newer version of Ollama")
    assert opened == []
    assert screen._btn_download.isEnabled()
    assert not screen._pull_status_lbl.isVisible()


def test_removed_digest_is_concise_and_contained(screen, monkeypatch, qapp):
    monkeypatch.setattr(screen, "_test_connection", lambda: None)
    digest = "sha256:" + "abcdef0123456789" * 12
    screen._on_model_deleted(oc.DELETE_OK, digest, digest)
    for _ in range(8): qapp.processEvents()
    assert screen._pull_status_lbl.text() == "Model removed"
    assert screen._pull_box.parentWidget().rect().contains(screen._pull_box.geometry())
    assert screen._pull_status_lbl.height() >= screen._pull_status_lbl.heightForWidth(360)


def test_download_success_does_not_echo_backend_identifier(screen, monkeypatch):
    monkeypatch.setattr(screen, "_test_connection", lambda: None)
    screen._on_pull_done(oc.PULL_OK, "sha256:" + "a" * 128)
    assert screen._pull_status_lbl.text() == "Model downloaded successfully"


def test_active_status_does_not_echo_raw_backend_messages(screen):
    screen._show_pull_state("Starting…", True)
    screen._on_pull_progress("pulling sha256:" + "a" * 128, 0, 0)
    assert "sha256" not in screen._pull_status_lbl.text()
    assert screen._pull_bar.maximum() == 0


@pytest.mark.parametrize("code", [oc.DELETE_OK, oc.DELETE_FAILED])
def test_late_removal_result_preserves_active_download(screen, monkeypatch, code):
    monkeypatch.setattr(screen, "_test_connection", lambda: None)
    dialogs = []
    monkeypatch.setattr(QMessageBox, "exec", lambda box: dialogs.append(box) or 0)
    screen._show_pull_state("Starting…", True)
    screen._on_pull_progress("pulling layer", 50, 100)
    text = screen._pull_status_lbl.text()
    screen._on_model_deleted(code, "raw backend details", "fixture:old")
    assert screen._pull_busy
    assert screen._pull_status_lbl.text() == text
    assert screen._pull_bar.value() == 50 and screen._pull_bar.isVisible()
    assert not screen._btn_remove_model.isEnabled()
    assert not screen._btn_download.isEnabled()
    if code == oc.DELETE_FAILED:
        assert dialogs and "raw backend" not in dialogs[0].text()


def test_unexpected_worker_failure_restores_controls_and_logs_details(screen, monkeypatch, qapp, caplog):
    monkeypatch.setattr(oc, "pull_model", lambda *a, **k: (_ for _ in ()).throw(ValueError("raw fixture failure")))
    seen = []
    monkeypatch.setattr(QMessageBox, "exec", lambda box: seen.append(box) or 0)
    screen._pull_input.setText("fixture:failure")
    screen._start_pull()
    screen._pull_thread.join(2)
    qapp.processEvents()
    assert seen and "raw fixture" not in seen[0].text()
    assert seen[0].detailedText() == ""
    assert "raw fixture failure" in caplog.text
    assert seen[0].standardButtons() == QMessageBox.Ok
    assert not screen._pull_status_lbl.isVisible()
    assert screen._btn_download.isEnabled() and screen._pull_input.isEnabled()
    assert not screen._pull_bar.isVisible()


def test_successful_stream_runs_off_the_ui_thread_and_keeps_large_progress(screen, monkeypatch, qapp):
    from tests.test_model_download import _stream, _pull_lines
    monkeypatch.setattr(oc, "urlopen", lambda *a, **k: _stream(*_pull_lines(8*1024**3)))
    monkeypatch.setattr(oc, "free_space_bytes", lambda: 100*1024**3)
    refreshed = []
    monkeypatch.setattr(screen, "_test_connection", lambda: refreshed.append(True))
    screen._pull_input.setText("fixture:success")
    screen._start_pull()
    screen._pull_thread.join(2)
    qapp.processEvents()
    assert refreshed == [True]
    assert screen._pending_select_model == "fixture:success"
    assert screen._pull_status_lbl.text() == "Model downloaded successfully"
    assert screen._btn_download.isEnabled() and not screen._btn_cancel_pull.isVisible()


def test_busy_download_ignores_repeat_press_even_with_invalid_input(screen, monkeypatch):
    entered, release = threading.Event(), threading.Event()
    def pull(*args, **kwargs):
        entered.set()
        release.wait(2)
        return oc.PULL_CANCELLED, ""
    monkeypatch.setattr(oc, "pull_model", pull)
    screen._pull_input.setText("fixture:1b")
    screen._start_pull()
    assert entered.wait(1)
    try:
        screen._pull_input.setText("not a model")
        screen._start_pull()
        assert not screen._btn_download.isEnabled()
        assert not screen._pull_input.isEnabled()
    finally:
        release.set()


def test_cancelled_progress_does_not_overwrite_stopping(screen):
    screen._show_pull_state("Starting…", True)
    screen._cancel_pull()
    screen._on_pull_progress("pulling layer", 20, 100)
    assert "stopping" in screen._pull_status_lbl.text().lower()
    assert not screen._btn_cancel_pull.isEnabled()


@pytest.mark.parametrize("width", [1100, 1900])
@pytest.mark.parametrize("theme", ["amber", "forest"])
def test_download_status_fits_all_content_containers_and_shrinks(screen, qapp, width, theme):
    qapp.setStyleSheet(build_qss(theme))
    theme_signaller().theme_changed.emit(theme)
    screen.resize(width, 500)
    screen._show_pull_state("A long status message describing the current model download. " * 20, True)
    for _ in range(10): qapp.processEvents()
    long_height = screen._pull_box.height()
    widget = screen._pull_status_lbl
    scroll = screen._stack.currentWidget()
    while widget.parentWidget() is not scroll.viewport():
        parent = widget.parentWidget()
        assert parent.rect().contains(widget.geometry()), (widget, widget.geometry(), parent.rect())
        widget = parent
    scroll.ensureWidgetVisible(screen._pull_status_lbl)
    for _ in range(5): qapp.processEvents()
    holder = screen._pull_box.parentWidget()
    assert holder.rect().contains(screen._pull_box.geometry())
    screen._cancel_pull()
    for _ in range(10): qapp.processEvents()
    assert screen._pull_box.height() < long_height
    assert holder.rect().contains(screen._pull_box.geometry())
    screen._on_pull_done(oc.PULL_CANCELLED, "")
    for _ in range(10): qapp.processEvents()
    assert holder.rect().contains(screen._pull_box.geometry())


def test_category_navigation_resets_scroll_but_refresh_keeps_it(qapp):
    from app.screens.findings_dashboard import FindingsDashboard
    dashboard = FindingsDashboard()
    dashboard.resize(1200, 650)
    items = [dict(path=f"T:/fixture/folder{i}", name=f"Folder {i}", size_bytes=10,
                  size="10 B", risk="Review", entity_type="generic_folder", ai_status="none") for i in range(80)]
    dashboard._get_entities_for_category = lambda category: (items, len(items))
    dashboard.show()
    try:
        dashboard._show_category("Unknown")
        for _ in range(5): qapp.processEvents()
        scroll = dashboard._category_view._list_scroll.verticalScrollBar()
        assert scroll.maximum() > 100
        scroll.setValue(100)
        dashboard._category_view.set_category("Unknown", items)
        qapp.processEvents()
        assert scroll.value() == 100
        dashboard._on_back_to_dashboard()
        dashboard._show_category("Cache & Temp")
        for _ in range(5): qapp.processEvents()
        assert scroll.value() == 0
        scroll.setValue(100)
        dashboard._on_back_to_dashboard()
        dashboard._show_category("Cache & Temp")
        qapp.processEvents()
        assert scroll.value() == 0
    finally:
        dashboard._category_view.stop_background_work()
        dashboard.close()
        dashboard.deleteLater()
