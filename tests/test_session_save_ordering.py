"""Deliberately reorder real snapshot work without touching the user's store."""
import threading

import pytest

from app.models.finding import Finding
from app.state import session_store
from app.state.scan_state import ScanState


def _finding(name):
    return Finding(path=f"T:/fixture/{name}", name=name, is_dir=False,
                   size_bytes=10, extension="", modified=0, accessed=0,
                   parent="T:/fixture")


@pytest.fixture
def state(tmp_path, monkeypatch):
    monkeypatch.setattr(session_store, "_sessions_dir", lambda: tmp_path / "sessions")
    state = ScanState()
    state._session_id = "fixture"
    state._target = "T:/fixture"
    state.add_findings([_finding("first")])
    yield state
    assert state.wait_for_saves(5), "save threads did not settle"


def test_delayed_autosave_cannot_overwrite_completed_snapshot(state, monkeypatch):
    entered, release = threading.Event(), threading.Event()
    original = state._build_snapshot

    def delayed(status, **kwargs):
        if status == "running":
            entered.set()
            assert release.wait(5)
        return original(status, **kwargs)

    monkeypatch.setattr(state, "_build_snapshot", delayed)
    state._save_session_background("running")
    final_done = threading.Event()

    def final_save():
        state.save_session_final("completed")
        final_done.set()

    final = threading.Thread(target=final_save)
    try:
        assert entered.wait(2)
        state.add_findings([_finding("newer")])
        final.start()
        # Either serialize the requests or discard the stale write. Both are
        # valid; what matters is which snapshot survives after both finish.
        final_done.wait(.1)
    finally:
        release.set()
        if final.ident is not None:
            final.join(5)
        assert state.wait_for_saves(5)
    assert final_done.is_set()
    loaded = session_store.load_session()
    assert loaded["status"] == "completed"
    assert loaded["scanned_count"] == 2
    assert {f["name"] for f in loaded["findings"]} == {"first", "newer"}


def test_delayed_final_save_cannot_replace_newer_session_or_history(state, monkeypatch):
    entered, release, newer_written = (threading.Event() for _ in range(3))
    original_build, original_save = state._build_snapshot, session_store.save_session

    def delayed(status, **kwargs):
        if status == "stopped":
            entered.set()
            assert release.wait(5)
        return original_build(status, **kwargs)

    def save(data):
        result = original_save(data)
        if data["session_id"] == "new-session":
            newer_written.set()
        return result

    monkeypatch.setattr(state, "_build_snapshot", delayed)
    monkeypatch.setattr(session_store, "save_session", save)
    state._save_session_background("stopped", append_history=True)
    try:
        assert entered.wait(2)
        state._session_id = "new-session"
        state.add_findings([_finding("newer")])
        state._save_session_background("completed", append_history=True)
        newer_written.wait(.1)
    finally:
        release.set()
        assert state.wait_for_saves(5)
    assert session_store.load_session()["session_id"] == "new-session"
    assert session_store.load_history()[0]["session_id"] == "new-session"
    assert {r["session_id"] for r in session_store.load_history()} == {"fixture", "new-session"}


def test_writes_are_serialized_even_when_an_older_write_has_started(state, monkeypatch):
    entered, release, newer_entered = (threading.Event() for _ in range(3))
    original = session_store.save_session

    def save(data):
        if data["status"] == "running":
            entered.set()
            assert release.wait(5)
        else:
            newer_entered.set()
        return original(data)

    monkeypatch.setattr(session_store, "save_session", save)
    state._save_session_background("running")
    try:
        assert entered.wait(2)
        state._save_session_background("completed", append_history=True)
        assert not newer_entered.wait(.1), "newer write raced an in-flight older write"
    finally:
        release.set()
        assert state.wait_for_saves(5)
    assert newer_entered.is_set()
    assert session_store.load_session()["status"] == "completed"


@pytest.mark.parametrize("failure_at", ["build", "write"])
def test_failed_save_releases_the_next_save(state, monkeypatch, failure_at):
    original_build, original_save = state._build_snapshot, session_store.save_session

    def build(status, **kwargs):
        if status == "running" and failure_at == "build":
            raise RuntimeError("fixture snapshot failure")
        return original_build(status, **kwargs)

    def save(data):
        if data["status"] == "running" and failure_at == "write":
            raise OSError("fixture write failure")
        return original_save(data)

    monkeypatch.setattr(state, "_build_snapshot", build)
    monkeypatch.setattr(session_store, "save_session", save)
    state._save_session_background("running")
    state._save_session_background("completed", append_history=True)
    assert state.wait_for_saves(5)
    assert session_store.load_session()["status"] == "completed"
    assert session_store.load_history()[0]["status"] == "completed"


def test_failed_thread_launch_does_not_block_later_saves(state, monkeypatch):
    def fail_start(thread):
        raise RuntimeError("fixture thread launch failure")

    with monkeypatch.context() as patch:
        patch.setattr(threading.Thread, "start", fail_start)
        with pytest.raises(RuntimeError, match="thread launch failure"):
            state._save_session_background("running")
    assert state.wait_for_saves(.1)
    state._save_session_background("completed", append_history=True)
    assert state.wait_for_saves(5)
    assert session_store.load_session()["status"] == "completed"

