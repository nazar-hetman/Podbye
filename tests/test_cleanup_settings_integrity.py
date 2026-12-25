"""The settings file is part of cleanup authorization."""
import json

import pytest

from app.config.settings_store import SettingsStore, _config_path
from app.services import cleanup_engine as engine, keep_list


def execute(worker):
    results = []
    worker.finished.connect(results.append)
    worker.run()
    return results[0]


@pytest.fixture
def target(tmp_path, monkeypatch):
    path = tmp_path / "candidate"
    path.write_bytes(b"fixture")
    monkeypatch.setattr(engine, "_cloud_roots", lambda: {})
    monkeypatch.setattr(engine, "_refuses_to_recycle", lambda *_: "")
    monkeypatch.setattr(engine, "_recycle_one", lambda *_: pytest.fail("unauthorized recycle"))
    return str(path)


@pytest.mark.parametrize("raw", [
    b"{", b"[]", b"\xff", b'{"kept_paths":false}', b'{"kept_paths":[null]}',
    b'{"kept_paths":["T:/keep"],"kept_paths":[]}', b'{"kept_paths":["relative"]}',
    b'{"confirm_risky_cleanup":0}',
])
def test_broken_config_cannot_be_overwritten_or_authorize_cleanup(target, raw):
    file = _config_path()
    file.parent.mkdir(exist_ok=True)
    file.write_bytes(raw)
    store = SettingsStore()
    keep_list.set_store(store)
    scope = engine.capture_cleanup_scope([target])
    result = execute(engine.CleanupWorker([target], approved_scope=scope))
    assert result.failed == [target] and not result.permanent_candidates
    assert not store.set_and_save("theme", "amber")
    assert file.read_bytes() == raw


def test_other_instance_keep_wins_over_stale_save_and_approval(target, monkeypatch):
    old = SettingsStore()
    keep_list.set_store(old)
    assert old.save()
    scope = engine.capture_cleanup_scope([target])
    new = SettingsStore()
    assert new.set_and_save("kept_paths", [target])
    assert not old.set_and_save("theme", "amber")
    assert json.loads(_config_path().read_text())["kept_paths"] == [target]
    monkeypatch.setattr(engine, "_refuses_to_recycle", lambda *_: "bin_disabled")
    result = execute(engine.CleanupWorker([target], approved_scope=scope))
    assert result.failed == [target] and not result.permanent_candidates
    old.load()
    assert execute(engine.CleanupWorker([target], approved_scope=scope)).skipped_kept == [target]


def test_removing_loaded_config_blocks_a_confirmed_retry(target, monkeypatch):
    store = SettingsStore()
    keep_list.set_store(store)
    assert store.save()
    monkeypatch.setattr(engine, "_refuses_to_recycle", lambda *_: "bin_disabled")
    scope = engine.capture_cleanup_scope([target])
    offered = execute(engine.CleanupWorker([target], approved_scope=scope)).permanent_candidates
    assert target in offered
    _config_path().unlink()
    monkeypatch.setattr(engine, "_delete_one", lambda *_: pytest.fail("unauthorized retry"))
    assert execute(engine.CleanupWorker.for_permanent_retry(offered)).failed == [target]


def test_settings_readers_cannot_unkeep_without_saving(target):
    store = SettingsStore()
    assert store.set_and_save("kept_paths", [target])
    keep_list.set_store(store)
    store.get("kept_paths").clear()
    store.all()["kept_paths"].clear()
    assert keep_list.is_kept(target)
    store.set("kept_paths", [])
    assert execute(engine.CleanupWorker([target])).failed == [target]
