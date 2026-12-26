"""A scan that could not be saved leaves a trace in the diagnostics log.

Saving a scan failed without a word. session_store.save_session() and
append_to_history() caught OSError (a full disk, a locked file, a profile
folder Podbye may not write) and returned False, and no caller looked at the
value. ScanState._save_session(), the save that runs on Stop and on closing
the app, also swallowed every other exception with a bare ``pass``. The
background save logged some failures, but the packaged app has no console, so
that log went nowhere either. A user who stopped a scan and closed Podbye
found the scan missing from History, and nothing on disk said why.

Failures now go to the local diagnostics log, redacted like every other entry
there. Nothing about the save itself changes: it is still best-effort, still
returns False, and still never raises into the UI.
"""
import os

import pytest

from app import diagnostics
from app.models.finding import Finding
from app.state import session_store
from app.state.scan_state import ScanState

DISK_FULL = 28  # ENOSPC


@pytest.fixture
def log(tmp_path):
    path = diagnostics.install(tmp_path / "diagnostics")
    yield lambda: path.read_text(encoding="utf-8")
    diagnostics.uninstall()


@pytest.fixture
def disk_full(monkeypatch):
    profile = os.environ.get("USERPROFILE") or os.path.expanduser("~")
    where = os.path.join(profile, "AppData", "Roaming", "Podbye", "sessions", "last_run.json")

    def refuse(path, data, **kwargs):
        raise OSError(DISK_FULL, "There is not enough space on the disk", where)

    monkeypatch.setattr(session_store, "_write_json_atomic", refuse)
    return profile


def _snapshot():
    return {"session_id": "fixture", "target": "T:/fixture", "status": "stopped",
            "findings": [], "entities": []}


def _state(tmp_path, monkeypatch):
    monkeypatch.setattr(session_store, "_sessions_dir", lambda: tmp_path / "sessions")
    state = ScanState()
    state._session_id = "fixture"
    state._target = "T:/fixture"
    state.add_findings([Finding(path="T:/fixture/a", name="a", is_dir=False, size_bytes=1,
                                extension="", modified=0, accessed=0, parent="T:/fixture")])
    return state


def test_a_full_disk_while_saving_a_scan_is_recorded(log, disk_full):
    assert session_store.save_session(_snapshot()) is False
    text = log()
    assert "=== ERROR " in text and "not enough space" in text
    assert "saving the scan" in text
    assert disk_full not in text  # redacted, like every other entry


def test_a_full_disk_while_adding_to_history_is_recorded(log, disk_full):
    assert session_store.append_to_history(_snapshot()) is False
    text = log()
    assert "=== ERROR " in text and "adding the scan to History" in text


def test_the_save_on_stop_and_close_no_longer_swallows_errors(log, tmp_path, monkeypatch):
    state = _state(tmp_path, monkeypatch)

    def broken(status, **kwargs):
        raise RuntimeError("snapshot could not be built")

    monkeypatch.setattr(state, "_build_snapshot", broken)
    state.save_session_final("stopped")          # still never raises into the UI
    text = log()
    assert "RuntimeError: snapshot could not be built" in text


def test_a_background_save_that_hits_a_full_disk_is_recorded(log, disk_full, tmp_path,
                                                             monkeypatch):
    state = _state(tmp_path, monkeypatch)
    state._save_session_background("completed", lightweight=False, append_history=True)
    assert state.wait_for_saves(5)
    assert "not enough space" in log()


def test_a_save_that_works_records_nothing(log, tmp_path, monkeypatch):
    state = _state(tmp_path, monkeypatch)
    state.save_session_final("stopped")
    assert session_store.load_session()["session_id"] == "fixture"
    assert "=== ERROR " not in log()


def test_answers_and_groups_added_later_are_recorded_too(log, disk_full):
    from app.state.later_results import LaterResults
    LaterResults("fixture").save([])()          # as the save thread runs it
    text = log()
    assert "saving later results" in text and "not enough space" in text
