"""Settings tells the truth about a custom AI address, and lists each model once.

* A Server address the user typed that does not answer was reported as
  "Ollama is installed but not running - Start it and Podbye will connect on
  its own, nothing here needs to be filled in": advice about this machine's
  Ollama, not about the address, and wrong on both counts for a custom server.
* Ollama listed one model twice; the dropdown showed it twice and the library
  said "3 models" for two.
"""
import pytest

from app.services import ollama_client as oc


@pytest.fixture
def screen(qapp):
    from app.screens.settings import SettingsScreen
    s = SettingsScreen()
    yield s
    s.deleteLater()
    qapp.processEvents()


def _server(screen, endpoint):
    screen._rb_ep_server.setChecked(True)
    screen._endpoint_input.setText(endpoint)


@pytest.mark.parametrize("status", [oc.STATUS_NOT_RUNNING, oc.STATUS_NOT_INSTALLED])
def test_a_silent_custom_address_is_described_as_an_address(screen, status):
    _server(screen, "http://127.0.0.1:9999")
    screen._on_connection_result(status, "", [], r"C:\ollama.exe" if
                                 status == oc.STATUS_NOT_RUNNING else "")
    text = screen._conn_status_lbl.text()
    hint = screen._conn_hint_lbl.text()
    assert text == "no answer from that address"
    assert "address" in hint and "Local" in hint
    assert "Ollama" not in text + hint
    assert "nothing here needs to be filled in" not in hint
    # Starting Ollama would not make port 9999 answer.
    assert screen._btn_start_ollama.isHidden()
    assert all(b.isHidden() for b in getattr(screen, "_runtime_links", ()))


def test_ollamas_own_address_in_server_mode_keeps_the_start_advice(screen):
    _server(screen, "http://localhost:11434")
    screen._on_connection_result(oc.STATUS_NOT_RUNNING, "", [], r"C:\ollama.exe")
    assert screen._conn_status_lbl.text() == "Ollama is installed but not running"
    assert not screen._btn_start_ollama.isHidden()


def test_local_mode_keeps_the_start_advice(screen):
    screen._rb_ep_local.setChecked(True)
    screen._on_connection_result(oc.STATUS_NOT_RUNNING, "", [], r"C:\ollama.exe")
    assert screen._conn_status_lbl.text() == "Ollama is installed but not running"
    assert not screen._btn_start_ollama.isHidden()


def test_a_model_listed_twice_is_offered_once():
    entries = [{"name": "gemma4:e2b", "size": 1}, {"name": "llama3.2:3b", "size": 2},
               {"name": "gemma4:e2b", "size": 1}]
    assert [m["name"] for m in oc.validated_models(entries, strict=True)] == [
        "gemma4:e2b", "llama3.2:3b"]


def test_the_dropdown_and_count_show_each_model_once(screen):
    screen._rb_ep_local.setChecked(True)
    models = [{"name": "gemma4:e2b", "size": 1}, {"name": "llama3.2:3b", "size": 2},
              {"name": "gemma4:e2b", "size": 1}]
    screen._on_connection_result(oc.STATUS_ONLINE, oc.BACKEND_OLLAMA, models, "")
    names = [screen._model_combo.itemText(i) for i in range(screen._model_combo.count())]
    assert sorted(set(names)) == sorted(names)
    assert screen._server_model_count == 2
    assert "2 model(s)" in screen._conn_status_lbl.text()
