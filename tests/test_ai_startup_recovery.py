"""Fresh Ask AI requests use the configured server without a Settings visit."""
import json
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.error import HTTPError, URLError

import pytest
from PySide6.QtWidgets import QApplication

from app.config.settings_store import SettingsStore
from app.models.finding import Finding
from app.services import ollama_client as oc
from app.services.ai_explainer import AIExplainer
from app.widgets.ask_ai_dialog import AskAIDialog


@pytest.fixture
def api():
    state = {"posts": [], "ready": False}
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args): pass
        def send_json(self, data):
            body = json.dumps(data).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        def do_GET(self):
            if self.path == "/api/tags":
                self.send_json({"models": [{"name": "fixture:1b", "size": 100}]})
            else:
                self.send_error(404)
        def do_POST(self):
            data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            state["posts"].append((self.path, data))
            self.send_json({"response": "Fixture explanation."})
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    server.server_close()
    state["endpoint"] = "http://127.0.0.1:%d" % port
    def start():
        nonlocal server
        server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
        state["ready"] = True
        threading.Thread(target=server.serve_forever, daemon=True).start()
    state["start"] = start
    oc.reset_backend_cache()
    yield state
    if state["ready"]: server.shutdown()
    server.server_close()
    oc.reset_backend_cache()


def settle(qapp, predicate, timeout=20):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        qapp.processEvents()
        if predicate(): return
        time.sleep(.01)
    assert predicate(), "AI request did not finish"


@pytest.mark.parametrize("delay", [0, .3], ids=["available-at-startup", "late-server"])
@pytest.mark.parametrize("mode", ["local", "server"])
def test_original_ask_finishes_without_test_or_refresh(qapp, api, delay, mode, monkeypatch):
    monkeypatch.setattr("app.services.ai_explainer._load_cached", lambda *a: None)
    store = SettingsStore()
    store.set("ai_model", "fixture:1b")
    store.set("ai_endpoint", api["endpoint"])
    store.set("ai_endpoint_mode", mode)
    store.set("ai_findings_enabled", False)
    ai = AIExplainer(store)
    timers = []
    if delay:
        # Start only after the first real generation connection is refused.
        # Scheduling relative to process startup was timing-dependent because
        # backend detection performs its own connection attempts first.
        # A closed port is now noticed before the prompt is sent, so the
        # trigger is the first failed connection check on the way to sending
        # it, wherever that happens.
        original_open = oc.urlopen
        original_port_check = oc._port_is_open
        def start_late():
            if not timers:
                timer = threading.Timer(delay, api["start"])
                timers.append(timer)
                timer.start()
        def late_open(req, *args, **kwargs):
            try:
                return original_open(req, *args, **kwargs)
            except URLError:
                if req.get_method() == "POST":
                    start_late()
                raise
        def late_port_check(*args, **kwargs):
            is_open = original_port_check(*args, **kwargs)
            if not is_open:
                start_late()
            return is_open
        monkeypatch.setattr(oc, "urlopen", late_open)
        monkeypatch.setattr(oc, "_port_is_open", late_port_check)
    else: api["start"]()
    item = Finding(path="T:/fixture/startup.bin", name="startup.bin", is_dir=False,
                   size_bytes=1, extension=".bin", modified=0, accessed=0, parent="T:/fixture")
    dialog = AskAIDialog(item, ai)
    dialog.show()
    try:
        settle(qapp, lambda: item.ai_status in ("ready", "failed"))
        assert item.ai_status == "ready", item.ai_error
        assert dialog._body.toPlainText() == "Fixture explanation."
        assert len(api["posts"]) == 1
        assert api["posts"][0][1]["model"] == "fixture:1b"
        assert store.get("ai_endpoint") == api["endpoint"]
        assert store.get("ai_findings_enabled") is False
    finally:
        for timer in timers: timer.join()
        ai.stop()
        settle(qapp, lambda: ai._active_count == 0)
        dialog.close()
        dialog.deleteLater()


@pytest.mark.parametrize("error,retries", [
    (URLError(ConnectionRefusedError(10061, "refused")), 2),
    (HTTPError("http://127.0.0.1:1", 404, "missing", {}, None), 1),
    (HTTPError("http://127.0.0.1:1", 500, "error", {}, None), 1),
    (URLError(PermissionError(10013, "denied")), 1),
    (URLError(socket.timeout("connect timed out")), 1),
    (socket.timeout("generation timed out"), 1),
    (URLError(ConnectionResetError("reset")), 1),
])
def test_recovery_is_bounded_and_only_for_connection_refusal(monkeypatch, error, retries):
    monkeypatch.setattr(oc, "detect_backend", lambda *a, **k: oc.BACKEND_OLLAMA)
    calls = []
    def fail(*a, **k):
        calls.append(1)
        raise error
    monkeypatch.setattr(oc, "urlopen", fail)
    ok, text = oc.generate("http://127.0.0.1:1", "fixture:1b", "fixture prompt")
    assert not ok and text
    assert len(calls) == retries


def test_cancel_during_recovery_does_not_send_another_request(monkeypatch):
    flag = threading.Event()
    calls, timers = [], []
    monkeypatch.setattr(oc, "detect_backend", lambda *a, **k: oc.BACKEND_OLLAMA)
    def fail(*a, **k):
        calls.append(1)
        timer = threading.Timer(.1, flag.set)
        timers.append(timer)
        timer.start()
        raise URLError(ConnectionRefusedError(10061, "refused"))
    monkeypatch.setattr(oc, "urlopen", fail)
    assert oc.generate("http://127.0.0.1:1", "fixture:1b", "fixture", cancel_flag=flag) == (False, "cancelled")
    for timer in timers: timer.join()
    assert len(calls) == 1


def test_unavailable_server_finishes_with_existing_error(qapp, api, monkeypatch):
    monkeypatch.setattr("app.services.ai_explainer._load_cached", lambda *a: None)
    store = SettingsStore()
    store.set("ai_endpoint", api["endpoint"])
    store.set("ai_model", "fixture:1b")
    ai = AIExplainer(store)
    item = Finding(path="T:/fixture/offline.bin", name="offline.bin", is_dir=False,
                   size_bytes=1, extension=".bin", modified=0, accessed=0, parent="T:/fixture")
    dialog = AskAIDialog(item, ai)
    dialog.show()
    try:
        settle(qapp, lambda: item.ai_status == "failed", timeout=35)
        assert "server offline" in item.ai_error
        # Says what to do about it, then the detail.
        settle(qapp, lambda: "AI server is not answering" in dialog._status.text())
        assert "server offline" in dialog._status.text()
        assert not api["posts"]
    finally:
        ai.stop()
        settle(qapp, lambda: ai._active_count == 0)
        dialog.close()
        dialog.deleteLater()


def test_disabled_automatic_ai_does_not_attempt_recovery(qapp, monkeypatch):
    store = SettingsStore()
    store.set("ai_findings_enabled", False)
    ai = AIExplainer(store)
    calls = []
    monkeypatch.setattr("app.services.ai_explainer.generate", lambda *a, **k: calls.append(1))
    ai.start()
    qapp.processEvents()
    assert not ai.is_running and calls == []


@pytest.mark.parametrize("button", ["_btn_test", "_btn_refresh_models"])
def test_settings_buttons_refresh_same_shared_server_state(qapp, api, monkeypatch, button):
    from app.screens.settings import SettingsScreen
    monkeypatch.setattr(SettingsScreen, "_auto_test_connection", lambda self: None)
    monkeypatch.setattr(SettingsScreen, "_refresh_model_facts", lambda self: None)
    # Discovery must never redirect Server mode to a different local runtime.
    monkeypatch.setattr(oc, "discover_local_endpoint", lambda *a, **k: pytest.fail("Server mode discovered another endpoint"))
    api["start"]()
    store = SettingsStore()
    store.set("ai_endpoint", api["endpoint"])
    store.set("ai_endpoint_mode", "server")
    store.set("ai_model", "fixture:1b")
    screen = SettingsScreen(settings_store=store)
    screen.open_section("ai")
    screen.show()
    try:
        getattr(screen, button).click()
        settle(qapp, lambda: "connected" in screen._conn_status_lbl.text())
        assert screen._model_combo.currentText() == "fixture:1b"
        assert store.get("ai_model") == "fixture:1b"
        assert store.get("ai_endpoint") == api["endpoint"]
        assert oc._BACKEND_CACHE[api["endpoint"]] == oc.BACKEND_OLLAMA
    finally:
        screen.close()
        screen.deleteLater()
