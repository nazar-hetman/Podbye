"""Removing an installed Ollama model.

Every response is fabricated and urlopen is replaced per test. No model on
this machine is deleted, no request leaves the process, and Ollama does not
need to be installed.
"""
import io
import json

import pytest

from app.services import ollama_client as oc


LOCAL = "http://127.0.0.1:11434"


@pytest.fixture(autouse=True)
def native_runtime(monkeypatch):
    monkeypatch.setattr(oc, "detect_backend", lambda *args, **kwargs: oc.BACKEND_OLLAMA)


class _Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False


def _tags(*names_and_sizes):
    return {"models": [{"name": n, "size": s, "modified_at": ""}
                       for n, s in names_and_sizes]}


@pytest.fixture
def server(monkeypatch):
    """A fake Ollama: a library, and a record of what was asked of it."""
    state = {
        "library": _tags(("gemma3:4b", 3_338_801_804),
                         ("mistral:7b", 4_113_301_824)),
        "requests": [],
        "delete_raises": None,
        "delete_removes": True,
    }

    def fake_urlopen(req, timeout=None):
        url = req.full_url
        method = req.get_method()
        state["requests"].append((method, url))
        if url.endswith("/api/tags"):
            return _Resp(json.dumps(state["library"]).encode())
        if url.endswith("/api/delete"):
            if state["delete_raises"] is not None:
                raise state["delete_raises"]
            if state["delete_removes"]:
                name = json.loads(req.data.decode())["model"]
                state["library"]["models"] = [
                    m for m in state["library"]["models"]
                    if m["name"] != name]
            return _Resp(b"")
        return _Resp(b"{}")

    monkeypatch.setattr(oc, "urlopen", fake_urlopen)
    # detect_backend caches per endpoint; force Ollama and skip the probe
    monkeypatch.setattr(oc, "detect_backend",
                        lambda *a, **k: oc.BACKEND_OLLAMA)
    return state


# ── what may be deleted ───────────────────────────────────────────

def test_an_installed_model_is_removed(server):
    assert oc.delete_model(LOCAL, "gemma3:4b") == (oc.DELETE_OK, "gemma3:4b")
    assert [m["name"] for m in server["library"]["models"]] == ["mistral:7b"]


def test_a_model_the_server_does_not_have_is_not_requested(server):
    code, detail = oc.delete_model(LOCAL, "llama3.2:3b")
    assert code == oc.DELETE_NOT_INSTALLED
    assert not any(m == "DELETE" for m, _u in server["requests"]), \
        "a model the library does not list was still sent for deletion"


def test_a_typo_never_reaches_the_server(server):
    code, _ = oc.delete_model(LOCAL, "not a model")
    assert code == oc.DELETE_NOT_INSTALLED
    assert not any(m == "DELETE" for m, _u in server["requests"])


def test_deletion_is_case_insensitive_about_the_name(server):
    assert oc.delete_model(LOCAL, "GEMMA3:4B")[0] == oc.DELETE_OK


def test_a_remote_endpoint_is_refused_without_a_request(server):
    code, _ = oc.delete_model("http://api.example.com", "gemma3:4b")
    assert code == oc.DELETE_REFUSED
    assert server["requests"] == []


def test_the_cli_is_never_used():
    """The API, not `ollama rm`, and never the models directory by hand."""
    import inspect

    src = inspect.getsource(oc)
    for forbidden in ("subprocess", "os.remove", "shutil.rmtree", "ollama rm"):
        assert forbidden not in src, f"{forbidden} in the client"


def test_the_delete_request_is_shaped_the_way_ollama_expects(server):
    oc.delete_model(LOCAL, "gemma3:4b")
    methods = [m for m, u in server["requests"] if u.endswith("/api/delete")]
    assert methods == ["DELETE"], methods


# ── the library is what decides ───────────────────────────────────

def test_installed_model_reports_the_size_for_the_confirmation(server):
    record = oc.installed_model(LOCAL, "mistral:7b")
    assert record["size"] == 4_113_301_824
    assert oc.format_model_size(record["size"]) == "3.8 GB"


def test_installed_model_is_empty_for_something_absent(server):
    assert oc.installed_model(LOCAL, "nothing:1b") == {}


# ── failures ──────────────────────────────────────────────────────

def test_a_404_is_reported_as_not_found(server):
    from urllib.error import HTTPError

    server["delete_raises"] = HTTPError(
        LOCAL, 404, "not found", {}, io.BytesIO(b'{"error":"model not found"}'))
    code, _ = oc.delete_model(LOCAL, "gemma3:4b")
    assert code == oc.DELETE_NOT_FOUND


def test_a_server_error_reports_its_reason(server):
    from urllib.error import HTTPError

    server["delete_raises"] = HTTPError(
        LOCAL, 500, "boom", {}, io.BytesIO(b'{"error":"model is in use"}'))
    code, detail = oc.delete_model(LOCAL, "gemma3:4b")
    assert code == oc.DELETE_FAILED
    assert "in use" in detail


def test_a_dead_connection_is_reported_as_offline(server):
    from urllib.error import URLError

    server["delete_raises"] = URLError("connection refused")
    code, _ = oc.delete_model(LOCAL, "gemma3:4b")
    assert code == oc.DELETE_OFFLINE


def test_a_delete_that_leaves_the_model_installed_fails_closed(server):
    """Ollama answered 200 and the model is still there. The UI must never
    tell the user disk space was reclaimed on the strength of a status code."""
    server["delete_removes"] = False
    code, detail = oc.delete_model(LOCAL, "gemma3:4b")
    assert code == oc.DELETE_FAILED
    assert "still installed" in detail
    assert oc.installed_model(LOCAL, "gemma3:4b"), "the model really is still there"
