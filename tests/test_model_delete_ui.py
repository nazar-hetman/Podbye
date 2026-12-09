"""AI Settings: removing a model, and showing what Ollama says about one.

The handlers are driven directly and every Ollama call is replaced, so no
request is made and no model is deleted. The confirmation dialog is never
opened - _remove_model is called past it, and a separate test checks the
button routes through the confirmation rather than deleting on click.
"""
import pytest

from app.screens.settings import SettingsScreen
from app.services import ollama_client as oc


class _Store(dict):
    def get(self, key, default=None):
        return super().get(key, default)

    def set(self, key, value):
        self[key] = value

    def set_and_save(self, key, value):
        self[key] = value
        return True

    config_path = ""


@pytest.fixture
def ai(qapp, monkeypatch):
    store = _Store({"ai_model": "gemma3:4b"})
    s = SettingsScreen()
    s._on_connection_result(oc.STATUS_NO_MODELS, oc.BACKEND_OLLAMA, [], "", s._pull_endpoint())
    s._operation_dialogs = []
    monkeypatch.setattr("PySide6.QtWidgets.QMessageBox.exec",
                        lambda box: s._operation_dialogs.append(box) or 0)
    monkeypatch.setattr(oc, "model_details", lambda *a, **k: {})
    s._store = store
    s.resize(1400, 900)
    s.show()
    s._switch_section("ai")
    qapp.processEvents()
    yield s, store
    s.deleteLater()
    qapp.processEvents()


def _library(screen, *pairs):
    screen._model_combo.blockSignals(True)
    try:
        screen._model_combo.clear()
        for name, size in pairs:
            screen._model_combo.addItem(name, size)
    finally:
        screen._model_combo.blockSignals(False)
    screen._update_model_meta()


# ── when the button is offered ────────────────────────────────────

def test_remove_is_offered_for_an_installed_model(ai, qapp):
    s, _ = ai
    _library(s, ("gemma3:4b", 3_338_801_804))
    assert s._btn_remove_model.isVisible()


def test_remove_is_not_offered_for_an_unverified_model(ai, qapp):
    """A model restored from settings but never confirmed against a server
    carries None, not a size. Offering to delete it would be offering to
    delete something Podbye has not seen."""
    s, _ = ai
    s._model_combo.blockSignals(True)
    s._model_combo.clear()
    s._model_combo.addItem("gemma3:4b", None)
    s._model_combo.blockSignals(False)
    s._update_model_meta()
    assert not s._btn_remove_model.isVisible()


def test_the_button_asks_before_deleting(ai, monkeypatch):
    """Clicking must reach the confirmation, not the deletion."""
    s, _ = ai
    _library(s, ("gemma3:4b", 1))
    removed = []
    monkeypatch.setattr(s, "_remove_model", lambda n: removed.append(n))
    monkeypatch.setattr(
        "PySide6.QtWidgets.QMessageBox.exec",
        lambda self: __import__("PySide6.QtWidgets", fromlist=["QMessageBox"])
        .QMessageBox.Cancel)
    s._confirm_remove_model()
    assert removed == [], "cancelling still deleted the model"


# ── outcomes ──────────────────────────────────────────────────────

def test_a_successful_removal_refreshes_the_library(ai, monkeypatch):
    s, _ = ai
    _library(s, ("gemma3:4b", 1))
    refreshed = []
    monkeypatch.setattr(s, "_test_connection", lambda: refreshed.append(1))
    s._on_model_deleted(oc.DELETE_OK, "gemma3:4b", "gemma3:4b")
    assert refreshed == [1], "the list was not re-read from the server"
    assert "removed" in s._pull_status_lbl.text().lower()


def test_removing_the_active_model_clears_the_saved_choice(ai, monkeypatch):
    """ai_model must not keep naming something that is gone - the refresh
    then adopts whatever is really installed."""
    s, store = ai
    _library(s, ("gemma3:4b", 1))
    monkeypatch.setattr(s, "_test_connection", lambda: None)
    assert store["ai_model"] == "gemma3:4b"
    s._on_model_deleted(oc.DELETE_OK, "gemma3:4b", "gemma3:4b")
    assert store["ai_model"] == ""


def test_removing_another_model_leaves_the_active_choice_alone(ai, monkeypatch):
    s, store = ai
    _library(s, ("mistral:7b", 1))
    monkeypatch.setattr(s, "_test_connection", lambda: None)
    s._on_model_deleted(oc.DELETE_OK, "mistral:7b", "mistral:7b")
    assert store["ai_model"] == "gemma3:4b"


@pytest.mark.parametrize("code,expected", [
    (oc.DELETE_NOT_INSTALLED, "not in the library"),
    (oc.DELETE_NOT_FOUND,     "not in the library"),
    (oc.DELETE_REFUSED,       "local or lan"),
    (oc.DELETE_OFFLINE,       "no answer"),
])
def test_each_failure_says_what_happened(ai, monkeypatch, code, expected):
    s, _ = ai
    monkeypatch.setattr(s, "_test_connection", lambda: None)
    s._on_model_deleted(code, "", "gemma3:4b")
    assert expected in s._operation_dialogs[-1].text().lower()
    assert not s._pull_status_lbl.isVisible()


def test_a_failed_removal_keeps_the_saved_choice(ai, monkeypatch):
    s, store = ai
    monkeypatch.setattr(s, "_test_connection", lambda: None)
    s._on_model_deleted(oc.DELETE_OFFLINE, "", "gemma3:4b")
    assert store["ai_model"] == "gemma3:4b", "the model is still installed"


def test_a_server_error_logs_its_reason_without_echoing_it(ai, monkeypatch, caplog):
    s, _ = ai
    monkeypatch.setattr(s, "_test_connection", lambda: None)
    s._on_model_deleted(oc.DELETE_FAILED, "model is in use", "gemma3:4b")
    assert "in use" in caplog.text
    assert "in use" not in s._operation_dialogs[-1].text()
    assert s._operation_dialogs[-1].detailedText() == ""
    assert not s._pull_status_lbl.isVisible()


def test_the_button_comes_back_after_a_failure(ai, monkeypatch):
    s, _ = ai
    _library(s, ("gemma3:4b", 1))
    monkeypatch.setattr(s, "_test_connection", lambda: None)
    s._btn_remove_model.setEnabled(False)
    s._on_model_deleted(oc.DELETE_OFFLINE, "", "gemma3:4b")
    assert s._btn_remove_model.isEnabled(), "the user cannot try again"


# ── metadata ──────────────────────────────────────────────────────

def test_facts_show_only_what_the_server_returned(ai, qapp):
    s, _ = ai
    _library(s, ("gemma3:4b", 1))
    s._on_model_facts("gemma3:4b", {
        "parameter_size": "4.3B", "quantization": "Q4_K_M",
        "family": "gemma3", "capabilities": ["completion"]})
    text = s._model_facts_lbl.text()
    assert "4.3B" in text and "Q4_K_M" in text and "gemma3" in text
    assert s._model_facts_lbl.isVisible()


def test_absent_fields_are_left_out_rather_than_faked(ai):
    s, _ = ai
    _library(s, ("gemma3:4b", 1))
    s._on_model_facts("gemma3:4b", {"parameter_size": "4.3B"})
    assert s._model_facts_lbl.text() == "4.3B parameters"


def test_no_facts_leaves_the_line_empty(ai):
    s, _ = ai
    _library(s, ("gemma3:4b", 1))
    s._on_model_facts("gemma3:4b", {})
    assert s._model_facts_lbl.text() == ""
    assert not s._model_facts_lbl.isVisible()


def test_a_late_answer_for_another_model_is_ignored(ai):
    """The selection can move while /api/show is still open."""
    s, _ = ai
    _library(s, ("gemma3:4b", 1))
    s._on_model_facts("mistral:7b", {"parameter_size": "7B"})
    assert s._model_facts_lbl.text() == "", "stale facts were shown"
