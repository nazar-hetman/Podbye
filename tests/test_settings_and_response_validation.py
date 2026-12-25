"""Invalid JSON values are isolated from valid preferences and API data."""
import json
import io

import pytest

from app.config import settings_store as config
from app.services import ollama_client as oc
from app.screens.settings import SettingsScreen


def test_invalid_individual_settings_do_not_prevent_settings_startup(monkeypatch, qapp):
    path = config._config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    saved = dict(ai_timeout="slow", ai_max_concurrent=None, ui_language=[],
                 theme="amber", ai_model="fixture:1b", kept_paths=["T:/kept"])
    path.write_text(json.dumps(saved), encoding="utf-8")
    before = path.read_bytes()
    store = config.SettingsStore()
    assert store.get("ai_timeout") == 180
    assert store.get("ai_max_concurrent") == 3
    assert store.get("ui_language") == "English"
    assert store.get("theme") == "amber" and store.get("ai_model") == "fixture:1b"
    monkeypatch.setattr(SettingsScreen, "_auto_test_connection", lambda self: None)
    monkeypatch.setattr(SettingsScreen, "_refresh_model_facts", lambda self: None)
    screen = SettingsScreen(settings_store=store)
    screen.close()
    screen.deleteLater()
    assert path.read_bytes() == before


@pytest.mark.parametrize("payload", [{"models": None}, {"models": [None, 7]}, ["unexpected"]])
def test_malformed_model_lists_do_not_raise(monkeypatch, payload):
    monkeypatch.setattr(oc, "detect_backend", lambda *args, **kwargs: oc.BACKEND_OLLAMA)
    monkeypatch.setattr(oc, "_get_json", lambda *args, **kwargs: payload)
    assert oc.list_models("http://127.0.0.1:11434") == []


@pytest.mark.parametrize("key,value,expected", [
    ("ai_timeout", True, 180), ("ai_timeout", 0, 180), ("ai_timeout", 301, 180),
    ("ai_timeout", [], 180), ("ai_timeout", 180.0, 180),
    ("ai_max_concurrent", 0, 3), ("ai_max_concurrent", 9, 3),
    ("ai_max_concurrent", "3", 3), ("ai_max_concurrent", False, 3),
    ("ai_findings_enabled", "false", False), ("ai_startups_enabled", None, False),
    ("ai_model", {}, ""), ("ai_endpoint", [], oc.LOCAL_ENDPOINT),
    ("ai_tone", 10, "Neutral"), ("ai_length", {}, "Standard"),
    ("ui_language", None, "English"), ("theme", "missing-theme", "forest"),
    ("close_behavior", [], "ask"), ("ai_endpoint_mode", "unknown", "local"),
    ("kept_paths", "T:/kept", []),
])
def test_invalid_settings_recover_per_value_without_rewriting_file(key, value, expected):
    path = config._config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({key: value, "ai_server_endpoint": "http://192.168.1.50:11434"}), encoding="utf-8")
    before = path.read_bytes()
    store = config.SettingsStore()
    assert store.get(key) == expected
    assert type(store.get(key)) is type(expected)
    assert store.get("ai_server_endpoint") == "http://192.168.1.50:11434"
    assert path.read_bytes() == before


def test_mixed_keep_paths_preserve_valid_exclusions():
    path = config._config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"kept_paths": ["T:/one", None, 3, "T:/two", ""]}), encoding="utf-8")
    assert config.SettingsStore().get("kept_paths") == ["T:/one", "T:/two"]


def test_valid_nondefault_preferences_survive_ui_restore_byte_for_byte(monkeypatch, qapp):
    path = config._config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    saved = {**config._fresh_defaults(), "ai_tone": "Friendly", "ai_length": "Detailed",
             "ai_explanation_language": "French", "ui_language": "Ukrainian",
             "theme": "paper", "ai_timeout": 300, "ai_max_concurrent": 8,
             "ai_findings_enabled": True, "ai_startups_enabled": False,
             "confirm_risky_cleanup": False, "scan_cross_volumes": True,
             "kept_paths": ["T:/fixture"], "ai_model": "fixture:1b"}
    path.write_text(json.dumps(saved, separators=(",", ":")), encoding="utf-8")
    before = path.read_bytes()
    store = config.SettingsStore()
    assert store.all() == saved
    monkeypatch.setattr(SettingsScreen, "_auto_test_connection", lambda self: None)
    monkeypatch.setattr(SettingsScreen, "_refresh_model_facts", lambda self: None)
    screen = SettingsScreen(settings_store=store)
    try:
        qapp.processEvents()
        assert store.all() == saved and path.read_bytes() == before
    finally:
        screen.close()
        screen.deleteLater()


@pytest.mark.parametrize("backend,key", [(oc.BACKEND_OLLAMA, "models"), (oc.BACKEND_OPENAI, "data")])
@pytest.mark.parametrize("value", [None, 42, "text", {}, [None, [], "bad"]])
def test_invalid_model_payloads_are_diagnosed(monkeypatch, backend, key, value):
    monkeypatch.setattr(oc, "detect_backend", lambda *args, **kwargs: backend)
    monkeypatch.setattr(oc, "_port_is_open", lambda *args: True)
    monkeypatch.setattr(oc, "_get_json", lambda *args: {key: value})
    response = oc.probe(oc.LOCAL_ENDPOINT)
    assert response["models"] == []
    assert response["status"] == oc.STATUS_INVALID_RESPONSE
    assert "invalid" in response["error"]


def test_mixed_model_entries_retain_real_models_and_sanitize_sizes(monkeypatch):
    monkeypatch.setattr(oc, "detect_backend", lambda *args, **kwargs: oc.BACKEND_OLLAMA)
    monkeypatch.setattr(oc, "_get_json", lambda *args: {"models": [None, {"name": []},
        {"name": "fixture", "size": "bad"}, {"name": "other", "size": -1}]})
    assert [(row["name"], row["size"]) for row in oc.list_models(oc.LOCAL_ENDPOINT)] == [("fixture", 0), ("other", 0)]


@pytest.mark.parametrize("payload", [{"details": []}, {"details": "bad", "license": 4},
    {"details": {"parameter_size": []}, "capabilities": "bad"}, [], None])
def test_model_details_ignore_invalid_fields(monkeypatch, payload):
    monkeypatch.setattr(oc, "detect_backend", lambda *args, **kwargs: oc.BACKEND_OLLAMA)
    monkeypatch.setattr(oc, "urlopen", lambda *args, **kwargs: io.BytesIO(json.dumps(payload).encode()))
    assert oc.model_details(oc.LOCAL_ENDPOINT, "fixture:1b") == {}


@pytest.mark.parametrize("payload", [[], None, {"response": ["bad"]}, {"choices": {}},
    {"choices": [None]}, {"choices": [{"message": ["bad"]}]}])
def test_malformed_inference_response_is_a_failure_not_an_exception(monkeypatch, payload):
    monkeypatch.setattr(oc, "detect_backend", lambda *args, **kwargs: oc.BACKEND_OPENAI)
    monkeypatch.setattr(oc, "urlopen", lambda *args, **kwargs: io.BytesIO(json.dumps(payload).encode()))
    ok, detail = oc.generate(oc.LOCAL_ENDPOINT, "fixture", "fixture")
    assert not ok and detail


@pytest.mark.parametrize("field,value", [("total", "bad"), ("total", -1),
                                        ("completed", {}), ("completed", [1]), ("status", []),
                                        ("total", 10**1000), ("completed", 10**1000)])
def test_malformed_download_progress_is_reported(monkeypatch, field, value):
    monkeypatch.setattr(oc, "detect_backend", lambda *args, **kwargs: oc.BACKEND_OLLAMA)
    payload = dict(status="pulling layer", total=100, completed=1)
    payload[field] = value
    monkeypatch.setattr(oc, "urlopen", lambda *args, **kwargs: io.BytesIO(json.dumps(payload).encode() + b"\n"))
    code, detail = oc.pull_model(oc.LOCAL_ENDPOINT, "fixture:1b")
    assert code == oc.PULL_FAILED and "invalid" in detail


def test_settings_accepts_malformed_probe_fields_without_losing_saved_model(monkeypatch, qapp):
    monkeypatch.setattr(SettingsScreen, "_auto_test_connection", lambda self: None)
    monkeypatch.setattr(SettingsScreen, "_refresh_model_facts", lambda self: None)
    store = config.SettingsStore()
    store.set("ai_model", "chosen:1b")
    screen = SettingsScreen(settings_store=store)
    try:
        screen._on_connection_result(oc.STATUS_ONLINE, [], None, {}, [])
        assert store.get("ai_model") == "chosen:1b"
        assert not screen._btn_download.isEnabled()
        assert "Invalid" in screen._conn_status_lbl.text()
    finally:
        screen.close()
        screen.deleteLater()


def test_partial_invalid_model_list_does_not_replace_valid_saved_preference(monkeypatch, qapp):
    monkeypatch.setattr(SettingsScreen, "_auto_test_connection", lambda self: None)
    monkeypatch.setattr(SettingsScreen, "_refresh_model_facts", lambda self: None)
    store = config.SettingsStore()
    store.set("ai_model", "chosen:1b")
    screen = SettingsScreen(settings_store=store)
    try:
        screen._on_connection_result(oc.STATUS_ONLINE, oc.BACKEND_OLLAMA,
                                     [None, {"name": "other:1b", "size": 10}], "", oc.LOCAL_ENDPOINT)
        assert store.get("ai_model") == "chosen:1b"
        assert not screen._btn_download.isEnabled()
    finally:
        screen.close()
        screen.deleteLater()


def test_malformed_model_list_cannot_falsely_confirm_removal(monkeypatch):
    deleted = []
    monkeypatch.setattr(oc, "detect_backend", lambda *args, **kwargs: oc.BACKEND_OLLAMA)
    def request(req, **kwargs):
        if req.get_method() == "DELETE":
            deleted.append(True)
            return io.BytesIO(b"")
        return io.BytesIO(json.dumps({"models": None} if deleted else
                                    {"models": [{"name": "fixture:1b", "size": 10}]}).encode())
    monkeypatch.setattr(oc, "urlopen", request)
    code, detail = oc.delete_model(oc.LOCAL_ENDPOINT, "fixture:1b")
    assert deleted == [True]
    assert code == oc.DELETE_FAILED and "invalid" in detail


def test_model_size_overflow_is_unknown_without_crashing_settings(monkeypatch, qapp):
    monkeypatch.setattr(SettingsScreen, "_auto_test_connection", lambda self: None)
    monkeypatch.setattr(SettingsScreen, "_refresh_model_facts", lambda self: None)
    screen = SettingsScreen()
    try:
        screen._on_connection_result(oc.STATUS_ONLINE, oc.BACKEND_OLLAMA,
                                     [{"name": "fixture", "size": 10**1000}], "", oc.LOCAL_ENDPOINT)
        assert screen._model_combo.currentData() == 0
        assert "size not reported" in screen._model_meta_lbl.text()
    finally:
        screen.close()
        screen.deleteLater()
