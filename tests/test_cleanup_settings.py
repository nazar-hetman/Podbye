"""T10: missing sources and corrupt safeguards never mean a clean bill of health."""
from __future__ import annotations

import json
import os

import pytest

from app.config import settings_store as config
from app.services import cloud_detector as cloud, keep_list


def _write(payload):
    path = config._config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(payload if isinstance(payload, str) else json.dumps(payload), encoding="utf-8")
    return path


def test_new_install_and_old_settings_keep_protections():
    assert config.SettingsStore().cleanup_issues() == ()
    path = _write({"theme": "amber", "kept_paths": ["D:/Keep"]})
    before = path.read_bytes()
    store = config.SettingsStore()
    assert store.cleanup_issues() == ()
    assert path.read_bytes() == before
    assert store.set_and_save("sync_roots", ["D:/Qsync"])
    assert store.set_and_save("cleanup_disabled_actions", ["permanent_retry"])
    assert store.set_and_save("cleanup_disabled_profiles", ["dep_node"])
    assert store.reset()
    keep_list.set_store(config.SettingsStore())
    assert keep_list.is_kept("D:/Keep/x")
    assert keep_list.sync_roots() == ("D:/Qsync",)
    assert keep_list.cleanup_settings_issue("recycle") == ""
    assert keep_list.cleanup_settings_issue("permanent_retry") == "disabled"
    assert keep_list.cleanup_settings_issue("recycle", "dep_node") == "disabled"
    assert keep_list.cleanup_settings_issue("recycle", "dep_venv") == ""
    assert keep_list.cleanup_settings_issue("future_action") == "disabled"
    assert keep_list.cleanup_settings_issue("recycle", "future_profile") == "disabled"


@pytest.mark.parametrize("raw", ["{", "null", "[]", '"text"'])
def test_damaged_file_not_overwritten_by_preferences_or_reset(raw):
    path = _write(raw)
    store = config.SettingsStore()
    assert store.cleanup_issues() == ("disabled", "sync_unknown")
    assert not store.set_and_save("theme", "paper")
    assert not store.reset()
    assert path.read_text(encoding="utf-8") == raw


@pytest.mark.parametrize("key,bad,reason", [
    ("cleanup_settings_version", True, "disabled"),
    ("cleanup_settings_version", 2, "disabled"),
    ("kept_paths", [1, "D:/Keep"], "disabled"),
    ("kept_paths", ["../keep"], "disabled"),
    ("sync_roots", "D:/sync", "sync_unknown"),
    ("sync_roots", ["D:/sync", ""], "sync_unknown"),
    ("sync_roots", ["relative"], "sync_unknown"),
    ("cleanup_disabled_actions", ["unknown"], "disabled"),
    ("cleanup_disabled_actions", 1, "disabled"),
    ("cleanup_disabled_profiles", [{}], "disabled"),
    ("cleanup_disabled_profiles", ["not-a-profile"], "disabled"),
])
def test_invalid_safety_fields_are_validated_before_display_filtering(key, bad, reason):
    path = _write({**config._fresh_defaults(), key: bad})
    before = path.read_bytes()
    assert keep_list.cleanup_settings_issue("recycle") == reason
    with pytest.raises(OSError):
        keep_list.sync_roots()
    assert not keep_list.keep("D:/Another")
    assert path.read_bytes() == before


@pytest.mark.parametrize("key", config._SAFETY_KEYS)
def test_new_file_requires_all_cleanup_settings(key):
    saved = config._fresh_defaults()
    saved.pop(key)
    _write(saved)
    assert config.SettingsStore().cleanup_issues()


def test_check_again_during_operation_and_recover_after_reload():
    store = config.SettingsStore()
    keep_list.set_store(store)
    assert store.set_and_save("kept_paths", ["D:/Keep"])
    assert keep_list.cleanup_settings_issue("recycle") == ""
    path = _write({**store.all(), "sync_roots": ["D:/Sync"]})
    assert keep_list.cleanup_settings_issue("recycle") == "disabled"
    store.load()
    assert keep_list.sync_roots() == ("D:/Sync",)
    path.unlink()
    assert keep_list.cleanup_settings_issue("recycle") == "disabled"
    assert not store.save()
    assert not path.exists()


def test_pending_change_cannot_release_restrictions():
    store = config.SettingsStore()
    keep_list.set_store(store)
    assert store.set_and_save("cleanup_disabled_actions", ["recycle"])
    store.set("cleanup_disabled_actions", [])
    assert keep_list.cleanup_settings_issue("recycle") == "disabled"
    assert store.save()
    assert keep_list.cleanup_settings_issue("recycle") == ""


def test_permission_error_on_settings_read_blocks_cleanup(monkeypatch):
    store = config.SettingsStore()
    assert store.save()
    keep_list.set_store(store)
    with monkeypatch.context() as patch:
        patch.setattr(type(store._path), "open", _denied)
        assert keep_list.cleanup_settings_issue("recycle") == "disabled"
        assert not store.save()
    assert store.save()


def test_save_failure_does_not_release_a_sync_root(monkeypatch):
    store = config.SettingsStore()
    keep_list.set_store(store)
    assert store.set_and_save("sync_roots", ["D:/Sync"])
    with monkeypatch.context() as patch:
        patch.setattr(os, "replace", _denied)
        assert not store.set_and_save("sync_roots", [])
        assert store.get("sync_roots") == ["D:/Sync"]
        assert keep_list.cleanup_settings_issue("recycle") == "disabled"
    assert store.save()
    assert keep_list.sync_roots() == ("D:/Sync",)


def _denied(*args, **kwargs):
    raise PermissionError("access denied")


@pytest.mark.skipif(os.name != "nt", reason="Windows sync registrations")
@pytest.mark.parametrize("source", ["_registry_roots", "registered_folders", "_profile_roots"])
def test_failed_source_does_not_look_empty(monkeypatch, source):
    assert cloud.detect_cloud_roots() == {}
    monkeypatch.setattr(cloud, source, _denied)
    with pytest.raises(OSError):
        cloud.detect_cloud_roots()


@pytest.mark.skipif(os.name != "nt", reason="Windows sync registrations")
def test_registered_and_manual_roots_in_both_directions(monkeypatch):
    store = config.SettingsStore()
    keep_list.set_store(store)
    assert store.set_and_save("sync_roots", ["D:/Local/Qsync"])
    monkeypatch.setattr(cloud, "_registry_roots", lambda: [("E:/Data/Photos", "OneDrive")])
    monkeypatch.setattr(cloud, "registered_folders", lambda: ["F:/Mirror/Root"])
    roots = cloud.detect_cloud_roots()
    for parent, path in (("D:/Local", "Qsync"), ("E:/Data", "Photos"), ("F:/Mirror", "Root")):
        assert cloud.is_cloud_path(parent, roots)
        assert cloud.is_cloud_path(parent + "/" + path + "/x", roots)
        assert not cloud.is_cloud_path(parent + "/" + path + "-old", roots)
    assert cloud.is_cloud_path(r"\\?\d:\Local\other\..\Qsync\letter", roots)


def test_provider_name_alone_is_not_a_sync_location():
    path = "D:/Qsync/team/user/doc.pdf"
    before = {"d:/qsync": "Cloud"}
    after = {**before, "d:/qsync/team": "Cloud"}
    assert cloud.is_cloud_path(path, before) == cloud.is_cloud_path(path, after)
    assert cloud.cloud_matches(path, before) != cloud.cloud_matches(path, after)
    assert cloud.cloud_matches(path, after) == cloud.cloud_matches(path, dict(reversed(after.items())))


@pytest.mark.skipif(os.name != "nt", reason="Windows registry")
def test_optional_registry_branch_missing_and_permission_failure(monkeypatch):
    import winreg
    def missing(*args):
        raise FileNotFoundError
    monkeypatch.setattr(winreg, "OpenKey", missing)
    assert list(cloud._registry_locations(None, "test", "", "test")) == []
    monkeypatch.setattr(winreg, "OpenKey", _denied)
    with pytest.raises(PermissionError):
        list(cloud._registry_locations(None, "test", "", "test"))


def test_manual_sync_folder_controls_and_restrictions(monkeypatch, qapp, tmp_path):
    from app.screens.settings import SettingsScreen, QFileDialog
    store = config.SettingsStore()
    keep_list.set_store(store)
    monkeypatch.setattr(SettingsScreen, "_auto_test_connection", lambda self: None)
    screen = SettingsScreen(settings_store=store)
    try:
        a = str(tmp_path / "a")
        b = str(tmp_path / "b")
        answers = iter([a, b, b, ""])
        monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *a: next(answers))
        screen._add_sync.click()
        assert keep_list.sync_roots() == (a,)
        screen._change_sync_root(a)
        screen._change_sync_root()
        screen._change_sync_root(b)
        assert config.SettingsStore().get("sync_roots") == [b]
        assert screen._sync_rows.count() == 1
        screen._change_sync_root(b, remove=True)
        assert keep_list.sync_roots() == ()
        for action, box in screen._action_blocks.items():
            box.click()
            assert keep_list.cleanup_settings_issue(action) == "disabled"
            box.click()
            assert keep_list.cleanup_settings_issue(action) == ""
    finally:
        screen.deleteLater()
