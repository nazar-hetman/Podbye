"""Fabricated runtimes and streams: never download or delete real models."""
import io
import json
import threading

import pytest

from app.services import ollama_client as oc
from app.screens.settings import SettingsScreen

LOCAL = "http://127.0.0.1:11434"
LAN = "http://192.168.1.25:11434"


def stream(*lines):
    return io.BytesIO(b"".join(json.dumps(line).encode() + b"\n" for line in lines))


def test_remote_download_never_checks_client_disk(monkeypatch):
    checked = []
    monkeypatch.setattr(oc, "detect_backend", lambda *args, **kwargs: oc.BACKEND_OLLAMA)
    monkeypatch.setattr(oc, "free_space_bytes", lambda *args: checked.append(True) or 1)
    monkeypatch.setattr(oc, "urlopen", lambda *args, **kwargs: stream(
        dict(status="pulling layer", total=1000, completed=1), dict(status="success")))
    assert oc.pull_model(LAN, "fixture:1b")[0] == oc.PULL_OK
    assert checked == []


@pytest.mark.parametrize("operation", ["pull", "delete"])
def test_openai_runtime_never_receives_ollama_mutation(monkeypatch, operation):
    mutations = []
    monkeypatch.setattr(oc, "detect_backend", lambda *args, **kwargs: oc.BACKEND_OPENAI)
    monkeypatch.setattr(oc, "installed_model", lambda *args, **kwargs: {"name": "fixture:1b"})
    def request(req, **kwargs):
        mutations.append(req.get_method())
        return stream(dict(status="success"))
    monkeypatch.setattr(oc, "urlopen", request)
    call = oc.pull_model if operation == "pull" else oc.delete_model
    code, _ = call(LOCAL, "fixture:1b")
    assert mutations == []
    assert code not in (oc.PULL_OK, oc.DELETE_OK)


def test_openai_inference_does_not_enable_model_management(monkeypatch, qapp):
    monkeypatch.setattr(SettingsScreen, "_auto_test_connection", lambda self: None)
    monkeypatch.setattr(SettingsScreen, "_refresh_model_facts", lambda self: None)
    screen = SettingsScreen()
    try:
        screen._on_connection_result(oc.STATUS_ONLINE, oc.BACKEND_OPENAI,
                                     [{"name": "fixture", "size": 0}], "", LOCAL)
        assert screen._model_combo.currentText() == "fixture"
        assert not screen._btn_download.isEnabled()
        assert screen._btn_remove_model.isHidden() or not screen._btn_remove_model.isEnabled()
    finally:
        screen.close()
        screen.deleteLater()


@pytest.mark.parametrize("endpoint,local", [
    (LOCAL, True), ("http://localhost:11434", True), ("http://[::1]:11434", True),
    (LAN, False), ("http://ollama.lan:11434", False), ("http://0.0.0.0:11434", False),
    ("http://127.runtime.lan:11434", False),
])
def test_disk_checks_require_an_explicit_local_target(monkeypatch, endpoint, local):
    checked = []
    monkeypatch.setattr(oc.socket, "gethostbyname", lambda host: "192.168.1.25")
    monkeypatch.setattr(oc, "detect_backend", lambda *args, **kwargs: oc.BACKEND_OLLAMA)
    monkeypatch.setattr(oc, "free_space_bytes", lambda *args: checked.append(True) or 1)
    monkeypatch.setattr(oc, "urlopen", lambda *args, **kwargs: stream(
        dict(status="pulling layer", total=1000, completed=1), dict(status="success")))
    code, _ = oc.pull_model(endpoint, "fixture:1b")
    assert code == (oc.PULL_NO_SPACE if local else oc.PULL_OK)
    assert bool(checked) is local


def test_client_capacity_override_does_not_reject_remote_download(monkeypatch):
    monkeypatch.setattr(oc, "detect_backend", lambda *args, **kwargs: oc.BACKEND_OLLAMA)
    monkeypatch.setattr(oc, "urlopen", lambda *args, **kwargs: stream(
        dict(status="pulling layer", total=1000), dict(status="success")))
    assert oc.pull_model(LAN, "fixture:1b", free_space=1)[0] == oc.PULL_OK
    assert oc.pull_model(LOCAL, "fixture:1b", free_space=1)[0] == oc.PULL_NO_SPACE


@pytest.mark.parametrize("operation", ["pull", "delete"])
def test_fresh_runtime_detection_rejects_stale_ollama_cache(monkeypatch, operation):
    oc.reset_backend_cache()
    oc._BACKEND_CACHE[LOCAL] = oc.BACKEND_OLLAMA
    mutations = []
    def request(req, **kwargs):
        if req.get_method() != "GET":
            mutations.append(req.full_url)
        return stream({"error": "not supported"} if req.full_url.endswith("/api/tags")
                      else {"data": [{"id": "fixture:1b"}]})
    monkeypatch.setattr(oc, "urlopen", request)
    try:
        code, _ = (oc.pull_model if operation == "pull" else oc.delete_model)(LOCAL, "fixture:1b")
        assert code == (oc.PULL_UNSUPPORTED if operation == "pull" else oc.DELETE_UNSUPPORTED)
        assert mutations == []
    finally:
        oc.reset_backend_cache()


def test_cancelled_pull_does_not_even_probe_or_start_a_mutation(monkeypatch):
    calls = []
    monkeypatch.setattr(oc, "urlopen", lambda *args, **kwargs: calls.append(True))
    assert oc.pull_model(LOCAL, "fixture:1b", should_cancel=lambda: True)[0] == oc.PULL_CANCELLED
    assert calls == []


def test_cancellation_during_runtime_detection_never_starts_download(monkeypatch):
    cancelled, mutations = [], []
    def detect(*args, **kwargs):
        cancelled.append(True)
        return oc.BACKEND_OLLAMA
    monkeypatch.setattr(oc, "detect_backend", detect)
    monkeypatch.setattr(oc, "urlopen", lambda *args, **kwargs: mutations.append(True))
    assert oc.pull_model(LOCAL, "fixture:1b", should_cancel=lambda: bool(cancelled))[0] == oc.PULL_CANCELLED
    assert mutations == []


def test_unknown_runtime_cannot_manage_models(monkeypatch):
    mutations = []
    monkeypatch.setattr(oc, "detect_backend", lambda *args, **kwargs: None)
    monkeypatch.setattr(oc, "urlopen", lambda *args, **kwargs: mutations.append(True))
    assert oc.pull_model(LOCAL, "fixture:1b")[0] != oc.PULL_OK
    assert oc.delete_model(LOCAL, "fixture:1b")[0] != oc.DELETE_OK
    assert mutations == []


def test_endpoint_switch_and_idle_updates_do_not_reenable_unsupported_actions(monkeypatch, qapp):
    monkeypatch.setattr(SettingsScreen, "_auto_test_connection", lambda self: None)
    monkeypatch.setattr(SettingsScreen, "_refresh_model_facts", lambda self: None)
    screen = SettingsScreen()
    try:
        screen._on_connection_result(oc.STATUS_ONLINE, oc.BACKEND_OLLAMA,
                                     [{"name": "fixture", "size": 10}], "", LOCAL)
        assert screen._btn_download.isEnabled() and screen._btn_remove_model.isEnabled()
        screen._rb_ep_server.setChecked(True)
        screen._endpoint_input.setText(LAN)
        screen._on_endpoint_edited()
        assert not screen._btn_download.isEnabled()
        screen._on_connection_result(oc.STATUS_ONLINE, oc.BACKEND_OPENAI,
                                     [{"name": "fixture", "size": 0}], "", LAN)
        screen._show_pull_state("fixture complete", False)
        assert not screen._btn_download.isEnabled()
        calls = []
        monkeypatch.setattr(oc, "pull_model", lambda *args, **kwargs: calls.append("pull"))
        monkeypatch.setattr(oc, "delete_model", lambda *args, **kwargs: calls.append("delete"))
        screen._start_pull()
        screen._remove_model("fixture")
        assert calls == []
    finally:
        screen.close()
        screen.deleteLater()


def test_remote_download_ui_does_not_show_client_free_space(monkeypatch, qapp):
    monkeypatch.setattr(SettingsScreen, "_auto_test_connection", lambda self: None)
    monkeypatch.setattr(SettingsScreen, "_refresh_model_facts", lambda self: None)
    monkeypatch.setattr(oc, "free_space_bytes", lambda *args: pytest.fail("client capacity is not server capacity"))
    monkeypatch.setattr(oc, "pull_model", lambda *args, **kwargs: (oc.PULL_CANCELLED, ""))
    screen = SettingsScreen()
    try:
        screen._rb_ep_server.setChecked(True)
        screen._on_connection_result(oc.STATUS_NO_MODELS, oc.BACKEND_OLLAMA, [], "", LAN)
        screen._pull_input.setText("fixture:1b")
        screen._start_pull()
        assert "free" not in screen._pull_status_lbl.text()
        assert screen._download.wait(2000)
        qapp.processEvents()
    finally:
        screen.close()
        screen.deleteLater()


def test_download_survives_recreation_and_runtime_switch_until_cooperative_exit(monkeypatch, qapp):
    from app.services.model_download import ModelDownload
    monkeypatch.setattr(SettingsScreen, "_auto_test_connection", lambda self: None)
    monkeypatch.setattr(SettingsScreen, "_refresh_model_facts", lambda self: None)
    monkeypatch.setattr(oc, "free_space_bytes", lambda *args: 0)
    entered, release = threading.Event(), threading.Event()
    captured = {}
    def pull(endpoint, model, on_progress, should_cancel):
        captured.update(endpoint=endpoint, cancelled=should_cancel)
        on_progress("pulling layer", 50, 100)
        entered.set()
        assert release.wait(4)
        return oc.PULL_CANCELLED, ""
    monkeypatch.setattr(oc, "pull_model", pull)
    job = ModelDownload()
    first = SettingsScreen(download=job)
    second = None
    try:
        first._on_connection_result(oc.STATUS_NO_MODELS, oc.BACKEND_OLLAMA, [], "", LOCAL)
        first._pull_input.setText("fixture:1b")
        first._start_pull()
        assert entered.wait(2)
        qapp.processEvents()
        first.detach_download_view()
        first.close()
        second = SettingsScreen(download=job)
        second._on_connection_result(oc.STATUS_ONLINE, oc.BACKEND_OPENAI,
                                     [{"name": "other", "size": 0}], "", LAN)
        assert second.busy_reason() and second._pull_busy
        assert second._pull_bar.value() == 50
        assert not second._btn_cancel_pull.isHidden()
        assert not second._btn_download.isEnabled()
        second._cancel_pull()
        assert captured["cancelled"]() and not job.wait(5)
        assert captured["endpoint"] == LOCAL
        release.set()
        assert job.wait(2000)
        qapp.processEvents()
        assert not job.is_running and not second._pull_busy
        assert not second._btn_download.isEnabled()
    finally:
        release.set()
        job.wait(2000)
        qapp.processEvents()
        first.deleteLater()
        if second is not None:
            second.close()
            second.deleteLater()
