"""Probe results are controlled; no real runtimes or network are used."""
import threading
import time
import pytest

from app.config.settings_store import SettingsStore
from app.screens.settings import SettingsScreen
from app.services import ollama_client as oc

AUTO_PROBE = SettingsScreen._auto_test_connection


def test_older_response_cannot_replace_new_endpoint(monkeypatch, qapp):
    monkeypatch.setattr(SettingsScreen, "_auto_test_connection", lambda self: None)
    monkeypatch.setattr(SettingsScreen, "_refresh_model_facts", lambda self: None)
    entered, release = threading.Event(), threading.Event()
    def probe(endpoint, discover=False):
        entered.set()
        assert release.wait(3)
        return dict(status=oc.STATUS_ONLINE, backend="ollama", models=[], runtime_path="",
                    endpoint=endpoint)
    monkeypatch.setattr(oc, "probe", probe)
    store = SettingsStore()
    screen = SettingsScreen(settings_store=store)
    screen._rb_ep_server.setChecked(True)
    screen._endpoint_input.setText("http://192.168.1.10:11434")
    screen._on_endpoint_edited()
    screen._test_connection()
    assert entered.wait(2)
    screen._endpoint_input.setText("http://192.168.1.20:11434")
    screen._on_endpoint_edited()
    release.set()
    try:
        deadline = time.monotonic() + 1
        while time.monotonic() < deadline:
            qapp.processEvents()
            time.sleep(.005)
        assert screen._endpoint_input.text() == "http://192.168.1.20:11434"
        assert store.get("ai_endpoint") == "http://192.168.1.20:11434"
    finally:
        release.set()
        screen.close()
        screen.deleteLater()


@pytest.fixture
def screen(monkeypatch, qapp):
    monkeypatch.setattr(SettingsScreen, "_auto_test_connection", lambda self: None)
    monkeypatch.setattr(SettingsScreen, "_refresh_model_facts", lambda self: None)
    view = SettingsScreen(settings_store=SettingsStore())
    yield view
    view.close()
    view.deleteLater()


def result(endpoint, model="fixture:1b", backend=oc.BACKEND_OLLAMA):
    return dict(status=oc.STATUS_ONLINE, backend=backend,
                models=[dict(name=model, size=123)], runtime_path="T:/fixture/ollama.exe",
                endpoint=endpoint)


def finish(qapp, thread, release):
    release.set()
    thread.join(2)
    assert not thread.is_alive()
    qapp.processEvents()
    qapp.processEvents()


@pytest.mark.parametrize("transition", ["local-server", "server-local", "round-trip"])
def test_mode_switch_invalidates_pending_discovery(screen, monkeypatch, qapp, transition):
    entered, release = threading.Event(), threading.Event()
    threads, calls = [], []
    if transition == "server-local":
        screen._rb_ep_server.setChecked(True)
        screen._endpoint_input.setText("http://192.168.1.10:11434")
        screen._on_endpoint_edited()
    def probe(endpoint, discover=False):
        threads.append(threading.current_thread())
        calls.append((endpoint, discover))
        entered.set()
        assert release.wait(3)
        return result("http://127.0.0.1:1234", "obsolete")
    monkeypatch.setattr(oc, "probe", probe)
    AUTO_PROBE(screen)
    assert entered.wait(2)
    try:
        if transition == "server-local":
            screen._rb_ep_local.setChecked(True)
        else:
            screen._rb_ep_server.setChecked(True)
            screen._endpoint_input.setText("http://192.168.1.20:11434")
            screen._on_endpoint_edited()
            if transition == "round-trip":
                screen._rb_ep_local.setChecked(True)
        expected = screen._endpoint_input.text()
        finish(qapp, threads[0], release)
        assert screen._endpoint_input.text() == screen._store.get("ai_endpoint") == expected
        assert screen._model_combo.findText("obsolete") == -1
        assert calls[0][1] is (transition != "server-local")
    finally:
        release.set()
        threads[0].join(2)


def test_newer_runtime_discovery_wins_even_for_identical_origin(screen, monkeypatch, qapp):
    entered = [threading.Event(), threading.Event()]
    release = [threading.Event(), threading.Event()]
    threads = []
    lock = threading.Lock()
    def probe(endpoint, discover=False):
        with lock:
            index = len(threads)
            threads.append(threading.current_thread())
        entered[index].set()
        assert release[index].wait(3)
        return (result("http://127.0.0.1:1234", "new-model", oc.BACKEND_OPENAI)
                if index else result("http://127.0.0.1:11434", "old-model"))
    monkeypatch.setattr(oc, "probe", probe)
    screen._test_connection()
    assert entered[0].wait(2)
    AUTO_PROBE(screen)
    assert entered[1].wait(2)
    try:
        finish(qapp, threads[1], release[1])
        assert screen._store.get("ai_endpoint") == "http://127.0.0.1:1234"
        assert screen._store.get("ai_model") == "new-model"
        finish(qapp, threads[0], release[0])
        assert screen._store.get("ai_endpoint") == "http://127.0.0.1:1234"
        assert screen._store.get("ai_model") == "new-model"
        assert screen._model_combo.findText("old-model") == -1
    finally:
        for event in release:
            event.set()
        for thread in threads:
            thread.join(2)


@pytest.mark.parametrize("local", [False, True])
def test_current_probe_preserves_lan_and_local_discovery(screen, monkeypatch, qapp, local):
    calls, threads = [], []
    if not local:
        screen._rb_ep_server.setChecked(True)
        screen._endpoint_input.setText("http://192.168.1.30:11434")
        screen._on_endpoint_edited()
    expected = "http://127.0.0.1:1234" if local else screen._endpoint_input.text()
    def probe(endpoint, discover=False):
        threads.append(threading.current_thread())
        calls.append((endpoint, discover))
        return result(expected)
    monkeypatch.setattr(oc, "probe", probe)
    screen._test_connection()
    end = time.monotonic() + 2
    while not calls and time.monotonic() < end:
        time.sleep(.005)
    assert calls and calls[0][1] is local
    threads[0].join(2)
    qapp.processEvents()
    assert screen._endpoint_input.text() == screen._store.get("ai_endpoint") == expected
    assert screen._model_combo.findText("fixture:1b") >= 0


def test_detached_settings_cannot_update_shared_configuration(screen, qapp):
    token = screen._connection_request()
    endpoint = screen._store.get("ai_endpoint")
    screen.detach_download_view()
    screen._on_probe_result(token, **result("http://127.0.0.1:1234", "obsolete"))
    assert screen._store.get("ai_endpoint") == endpoint
    assert screen._model_combo.findText("obsolete") == -1
