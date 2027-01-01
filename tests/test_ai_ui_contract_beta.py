"""The AI contract where users meet it: Settings, Startups and Qt's own
dialog buttons.

Settings never adopts a model that cannot write text. Startups asks once
whether a server is there before sending one request per entry, stops a batch
the moment the server goes away, and says "stopping" until the request in
flight returns. Yes/No on a message box follow the chosen language.
"""
import threading
from types import SimpleNamespace

import pytest
from PySide6.QtWidgets import QMessageBox

from app.config.settings_store import SettingsStore
from app.services import ollama_client as oc


# ── Settings ────────────────────────────────────────────────────

@pytest.fixture
def screen(qapp):
    from app.screens.settings import SettingsScreen
    store = SettingsStore()
    s = SettingsScreen(settings_store=store)
    yield s, store
    s.deleteLater()


def combo_state(s):
    combo = s._model_combo
    enabled = [combo.model().item(i).isEnabled() for i in range(combo.count())]
    return combo.currentText(), enabled


def test_an_embedding_model_listed_first_is_not_adopted(screen):
    s, store = screen
    store.set("ai_model", "")
    s._on_connection_result(oc.STATUS_ONLINE, oc.BACKEND_OLLAMA, [
        {"name": "nomic-embed-text:latest", "size": 1, "generates": False},
        {"name": "llama3.2:3b", "size": 2, "generates": True},
    ], "")
    current, enabled = combo_state(s)
    assert current == "llama3.2:3b"
    assert enabled == [False, True]
    assert store.get("ai_model") == "llama3.2:3b"


def test_a_server_with_only_embedding_models_selects_nothing(screen):
    s, store = screen
    store.set("ai_model", "")
    s._on_connection_result(oc.STATUS_ONLINE, oc.BACKEND_OLLAMA, [
        {"name": "nomic-embed-text:latest", "size": 1, "generates": False},
    ], "")
    assert s._model_combo.currentIndex() == -1
    assert store.get("ai_model", "") == ""
    assert "embedding" in s._conn_hint_lbl.text()


def test_no_server_does_not_claim_a_library(screen):
    s, store = screen
    store.set("ai_model", "my-own-model")
    s._on_connection_result(oc.STATUS_NOT_RUNNING, "", [], "")
    assert s._server_model_count is None
    assert store.get("ai_model") == "my-own-model"


# ── Startups ────────────────────────────────────────────────────

def entry(name, status="pending"):
    return SimpleNamespace(
        name=name, publisher_display="Fixture", path="C:/fixture.exe",
        source_label="Run", status_label="Enabled", risk="Review", risk_reason="",
        system_managed=False, ai_status=status, ai_error="", ai_explanation="",
        explanation_fallback="")


@pytest.fixture
def startup_store():
    store = SettingsStore()
    store.set("ai_model", "fixture")
    store.set("ai_endpoint", "http://127.0.0.1:11434")
    return store


def run_worker(entries, store):
    from app.screens.startups import StartupAIWorker
    worker = StartupAIWorker(entries, store)
    worker.run()
    return worker


def test_startups_ask_once_when_no_server_is_there(startup_store, monkeypatch):
    sent = []
    monkeypatch.setattr(oc, "detect_backend", lambda *a, **k: None)
    monkeypatch.setattr(oc, "_port_is_open", lambda *a, **k: False)
    monkeypatch.setattr(oc, "generate", lambda *a, **k: sent.append(a) or (True, "x"))
    entries = [entry(f"e{i}") for i in range(5)]
    run_worker(entries, startup_store)
    assert sent == []
    assert all(e.ai_status == "failed" for e in entries)
    assert all(oc.ai_error_kind(e.ai_error) == oc.AI_ERROR_OFFLINE for e in entries)


def test_startups_stop_the_batch_when_the_server_goes_away(startup_store, monkeypatch):
    sent = []
    monkeypatch.setattr(oc, "detect_backend", lambda *a, **k: oc.BACKEND_OLLAMA)

    def generate(*args, **kwargs):
        sent.append(args)
        if len(sent) == 1:
            return True, "first answer"
        return False, "server offline · nothing is answering at http://127.0.0.1:11434"

    monkeypatch.setattr(oc, "generate", generate)
    entries = [entry(f"e{i}") for i in range(6)]
    run_worker(entries, startup_store)
    assert len(sent) == 2
    assert entries[0].ai_status == "ready"
    assert all(e.ai_status == "failed" for e in entries[1:])


def test_startups_cancel_says_stopping_until_the_request_returns(startup_store, monkeypatch):
    from app.screens.startups import StartupAIWorker
    entered, release = threading.Event(), threading.Event()
    monkeypatch.setattr(oc, "detect_backend", lambda *a, **k: oc.BACKEND_OLLAMA)

    def generate(*args, **kwargs):
        entered.set()
        release.wait(10)
        return True, "late answer"

    monkeypatch.setattr(oc, "generate", generate)
    entries = [entry("a"), entry("b")]
    worker = StartupAIWorker(entries, startup_store)
    thread = threading.Thread(target=worker.run, daemon=True)
    thread.start()
    assert entered.wait(3)
    worker.cancel()
    assert entries[0].ai_status == "stopping"
    assert entries[1].ai_status == "cancelled"
    release.set()
    thread.join(5)
    assert entries[0].ai_status == "cancelled"
    assert not entries[0].ai_explanation


# ── Qt's own buttons ────────────────────────────────────────────

def test_message_box_buttons_follow_the_language(qapp):
    from app import i18n
    i18n.install_qt_button_translator(qapp)
    previous = i18n.get_language()
    try:
        i18n.set_language("Ukrainian")
        box = QMessageBox()
        box.setStandardButtons(QMessageBox.Yes | QMessageBox.No | QMessageBox.Cancel)
        texts = {box.button(b).text() for b in (QMessageBox.Yes, QMessageBox.No,
                                                 QMessageBox.Cancel)}
        assert texts == {"&Так", "&Ні", "Скасувати"}
        i18n.set_language("English")
        box = QMessageBox()
        box.setStandardButtons(QMessageBox.Yes | QMessageBox.No)
        assert {box.button(b).text() for b in (QMessageBox.Yes, QMessageBox.No)} == {"&Yes", "&No"}
    finally:
        i18n.set_language(previous)


def test_the_right_click_menu_of_a_text_field_follows_the_language(qapp):
    from PySide6.QtWidgets import QLineEdit
    from app import i18n
    i18n.install_qt_button_translator(qapp)
    previous = i18n.get_language()
    try:
        i18n.set_language("Ukrainian")
        field = QLineEdit("text")
        menu = field.createStandardContextMenu()
        words = [action.text().partition("\t")[0].replace("&", "")
                 for action in menu.actions() if not action.isSeparator()]
        assert words == ["Скасувати", "Повторити", "Вирізати", "Копіювати", "Вставити",
                         "Видалити", "Виділити все"]
    finally:
        i18n.set_language(previous)


def test_qt_button_words_are_in_every_locale():
    import json
    import pathlib
    from app.i18n import _QT_MENU_KEYS, QT_BUTTON_KEYS
    locales = pathlib.Path(__file__).resolve().parents[1] / "app" / "locales"
    for code in ("uk", "de", "es", "fr", "pl"):
        table = json.loads((locales / f"{code}.json").read_text(encoding="utf-8"))
        missing = [k for k in (*QT_BUTTON_KEYS.values(), *_QT_MENU_KEYS.values()) if not table.get(k)]
        assert not missing, f"{code}: {missing}"
