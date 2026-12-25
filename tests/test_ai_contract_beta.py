"""The AI contract for the open beta.

A batch stops at the first sign the server is gone instead of failing one
connection at a time; Stop says "stopping" until the request in flight really
returns and then "cancelled", never "ready"; a request sent after Settings
changed goes to the new server and model; errors say what to do; embedding
models are recognised; a cancelled request ends without waiting for the server.
"""
import io
import json
import socket
import threading
import time
from urllib.error import HTTPError

import pytest

from app.config.settings_store import SettingsStore
from app.models.finding import Finding
from app.services import ai_explainer as ax
from app.services import ollama_client as oc


def item(name):
    return Finding(path=f"T:/fixture/{name}", name=name, is_dir=False,
                   size_bytes=1, extension="", modified=0, accessed=0,
                   parent="T:/fixture")


def settle(qapp, predicate, seconds=5):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        qapp.processEvents()
        if predicate():
            return
        time.sleep(.005)
    assert predicate(), "controlled AI operation did not settle"


@pytest.fixture
def store(monkeypatch, tmp_path):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    s = SettingsStore()
    s.set("ai_endpoint", "http://127.0.0.1:11434")
    s.set("ai_model", "model-a")
    s.set("ai_max_concurrent", 1)
    s.set("ai_timeout", 60)
    s.set("ai_findings_enabled", True)
    return s


@pytest.fixture
def ai(store, monkeypatch, qapp):
    monkeypatch.setattr(ax, "_load_cached", lambda *a: None)
    service = ax.AIExplainer(store)
    yield service
    service.stop()
    settle(qapp, lambda: service._active_count == 0)
    qapp.processEvents()


# ── error kinds and wording ─────────────────────────────────────

@pytest.mark.parametrize("message,kind", [
    ("server offline · nothing is answering at http://127.0.0.1:1", oc.AI_ERROR_OFFLINE),
    ("connection error · [WinError 10061]", oc.AI_ERROR_OFFLINE),
    ("model not found · model-a", oc.AI_ERROR_MODEL_MISSING),
    ("HTTP 400 · \"nomic-embed-text\" does not support generate", oc.AI_ERROR_INCOMPATIBLE),
    ("HTTP 400 · not a chat model", oc.AI_ERROR_INCOMPATIBLE),
    ("emergency timeout after 60s", oc.AI_ERROR_TIMEOUT),
    ("cancelled", oc.AI_ERROR_CANCELLED),
    ("HTTP 500 · llama runner process has terminated", oc.AI_ERROR_SERVER),
])
def test_error_kinds(message, kind):
    assert oc.ai_error_kind(message) == kind


def test_explanations_name_the_action_and_keep_the_detail():
    text = ax.explain_ai_error("HTTP 500 · llama runner process has terminated")
    assert text.startswith("The AI server returned an error.")
    assert "llama runner process has terminated" in text
    assert ax.explain_ai_error("server offline · x").startswith("The AI server is not answering")
    assert "embedding" in ax.explain_ai_error("HTTP 400 · does not support generate")


@pytest.mark.parametrize("body,expected", [
    (b'{"error": "model \\"x\\" not found, try pulling it first"}',
     'model "x" not found, try pulling it first'),
    (b'{"error": {"message": "This is not a chat model"}}', "This is not a chat model"),
    (b"plain   text\nbody", "plain text body"),
])
def test_server_error_bodies_are_read(body, expected):
    err = HTTPError("http://x", 400, "Bad Request", {}, io.BytesIO(body))
    assert oc._http_error_detail(err) == expected


def test_embedding_models_are_recognised(monkeypatch):
    for name in ("nomic-embed-text:latest", "mxbai-embed-large", "bge-m3", "all-minilm:l6"):
        assert oc.looks_like_embedding_model(name), name
    for name in ("llama3.2:3b", "qwen2.5:7b", "gemma3:4b"):
        assert not oc.looks_like_embedding_model(name), name
    monkeypatch.setattr(oc, "model_details", lambda *a, **k: {"capabilities": ["embedding"]})
    assert oc.generation_support("http://127.0.0.1:11434", "llama-looking") is False
    monkeypatch.setattr(oc, "model_details", lambda *a, **k: {"capabilities": ["completion"]})
    assert oc.generation_support("http://127.0.0.1:11434", "x") is True
    monkeypatch.setattr(oc, "model_details", lambda *a, **k: {})
    assert oc.generation_support("http://127.0.0.1:1234", "some-model") is None
    assert oc.generation_support("http://127.0.0.1:1234", "text-embedding-3") is False


# ── the client ──────────────────────────────────────────────────

def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_nothing_listening_fails_fast_as_offline(monkeypatch):
    monkeypatch.setattr(oc, "detect_backend", lambda *a, **k: None)
    port = free_port()
    started = time.monotonic()
    ok, message = oc.generate(f"http://127.0.0.1:{port}", "m", "p", timeout=60)
    assert not ok and oc.ai_error_kind(message) == oc.AI_ERROR_OFFLINE
    assert time.monotonic() - started < 3


def test_cancel_ends_a_request_the_server_never_answers(monkeypatch):
    monkeypatch.setattr(oc, "detect_backend", lambda *a, **k: oc.BACKEND_OLLAMA)
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen()
    held = []
    threading.Thread(target=lambda: held.append(server.accept()), daemon=True).start()
    cancel = threading.Event()
    threading.Timer(0.3, lambda: (cancel.set(), oc.abort_requests(cancel))).start()
    started = time.monotonic()
    try:
        ok, message = oc.generate(f"http://127.0.0.1:{server.getsockname()[1]}", "m", "p",
                                  timeout=60, cancel_flag=cancel)
    finally:
        server.close()
        for conn, _ in held:
            conn.close()
    assert (ok, message) == (False, "cancelled")
    assert time.monotonic() - started < 3


# ── the explainer ───────────────────────────────────────────────

def test_offline_stops_the_batch_after_one_attempt(ai, monkeypatch, qapp):
    calls = []

    def generate(**kwargs):
        calls.append(kwargs["model"])
        return False, "server offline · nothing is answering at http://127.0.0.1:11434"

    monkeypatch.setattr(ax, "generate", generate)
    findings = [item(f"f{i}") for i in range(6)]
    ai.enqueue(findings)
    ai.start()
    settle(qapp, lambda: not ai.is_running)
    assert len(calls) == 1
    assert all(f.ai_status == "failed" for f in findings)
    assert all(oc.ai_error_kind(f.ai_error) == oc.AI_ERROR_OFFLINE for f in findings)


def test_stop_reports_stopping_then_cancelled_never_ready(ai, monkeypatch, qapp):
    entered, release = threading.Event(), threading.Event()

    def generate(**kwargs):
        entered.set()
        release.wait(10)
        return True, "an answer nobody asked for any more"

    monkeypatch.setattr(ax, "generate", generate)
    first, second = item("first"), item("second")
    ai.enqueue([first, second])
    ai.start()
    assert entered.wait(3)
    settle(qapp, lambda: first.ai_status == "analyzing")
    ai.stop()
    assert first.ai_status == "stopping"
    assert second.ai_status == "cancelled"
    release.set()
    settle(qapp, lambda: not ai.is_running)
    qapp.processEvents()
    assert first.ai_status == "cancelled"
    assert not first.ai_explanation


def test_a_request_after_settings_change_uses_the_new_model(ai, store, monkeypatch, qapp):
    entered, release = threading.Event(), threading.Event()
    models = []

    def generate(**kwargs):
        models.append((kwargs["endpoint"], kwargs["model"]))
        if len(models) == 1:
            entered.set()
            release.wait(10)
        return True, "answer"

    monkeypatch.setattr(ax, "generate", generate)
    first, second = item("first"), item("second")
    ai.enqueue([first, second])
    ai.start()
    assert entered.wait(3)
    store.set("ai_endpoint", "http://127.0.0.1:1234")
    store.set("ai_model", "model-b")
    release.set()
    settle(qapp, lambda: second.ai_status == "ready", 8)
    assert models[0] == ("http://127.0.0.1:11434", "model-a")
    assert models[-1] == ("http://127.0.0.1:1234", "model-b")


def test_the_ai_cache_is_never_the_real_one():
    """A fixture explanation once landed in the developer's own cache."""
    import os
    local = os.environ["LOCALAPPDATA"].replace("\\", "/").lower()
    assert "localappdata" in local and "pytest" in local


# ── request timeout budget ──────────────────────────────────────

def test_timeout_budget_counts_requests_in_flight_not_the_limit():
    settings = {"ai_timeout": 180, "ai_max_concurrent": 3}
    # A lone request (Ask AI, or the last of a batch) waits for one answer.
    assert ax._request_timeout(settings) == 180
    assert ax._request_timeout(settings, 1) == 180
    assert ax._request_timeout(settings, 1, detailed=True) == 360
    assert ax._request_timeout(settings, 2) == 360
    assert ax._request_timeout(settings, 3) == 540
    # Never more than the limit allows to be queued ahead of it.
    assert ax._request_timeout(settings, 9) == 540


def test_a_lone_request_gets_one_answers_budget(ai, store, monkeypatch, qapp):
    store.set("ai_max_concurrent", 3)
    store.set("ai_timeout", 180)
    timeouts = []

    def generate(**kwargs):
        timeouts.append(kwargs["timeout"])
        return True, "answer"

    monkeypatch.setattr(ax, "generate", generate)
    one = item("one")
    ai.enqueue([one])
    ai.start()
    settle(qapp, lambda: not ai.is_running)
    assert timeouts == [180]


def test_concurrent_requests_are_budgeted_by_their_place(ai, store, monkeypatch, qapp):
    store.set("ai_max_concurrent", 3)
    store.set("ai_timeout", 100)
    release = threading.Event()
    timeouts = []
    lock = threading.Lock()

    def generate(**kwargs):
        with lock:
            timeouts.append(kwargs["timeout"])
        release.wait(5)
        return True, "answer"

    monkeypatch.setattr(ax, "generate", generate)
    batch = [item(f"b{i}") for i in range(3)]
    ai.enqueue(batch)
    ai.start()
    settle(qapp, lambda: len(timeouts) == 3)
    release.set()
    settle(qapp, lambda: not ai.is_running)
    assert sorted(timeouts) == [100, 200, 300]
