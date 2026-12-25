"""A scan that could not be saved is shown to the user, once.

beta.9 first wrote failed saves to the diagnostics log. That leaves a trace,
but the user still learns nothing until the scan is missing from History. Now
ScanState looks at what the save returned (it did not), emits save_failed,
and the main window shows a warning:

* once per scan and kind — an autosave that keeps failing on a full disk
  does not raise the same box every two minutes;
* for the final save and for autosaves ("progress"), from the UI thread and
  from the background save thread;
* never while Podbye closes through the signal: the close path asks itself,
  before the window goes, with the error text the failure left.
"""
import os

import pytest

from app.models.finding import Finding
from app.state import session_store
from app.state.scan_state import ScanState

DISK_FULL = 28


@pytest.fixture
def disk_full(monkeypatch):
    def refuse(path, data, **kwargs):
        raise OSError(DISK_FULL, "There is not enough space on the disk", str(path))

    monkeypatch.setattr(session_store, "_write_json_atomic", refuse)


@pytest.fixture
def state(tmp_path, monkeypatch, qapp):
    monkeypatch.setattr(session_store, "_sessions_dir", lambda: tmp_path / "sessions")
    s = ScanState()
    s._session_id = "fixture"
    s._target = "T:/fixture"
    s.add_findings([Finding(path="T:/fixture/a", name="a", is_dir=False, size_bytes=1,
                            extension="", modified=0, accessed=0, parent="T:/fixture")])
    seen = []
    s.save_failed.connect(lambda status, detail: seen.append((status, detail)))
    s.seen = seen
    return s


def _pump(qapp, until, tries=200):
    import time
    for _ in range(tries):
        qapp.processEvents()
        if until():
            return True
        time.sleep(0.01)
    return until()


def test_a_failed_final_save_is_announced_with_its_reason(state, disk_full):
    assert state.save_session_final("stopped") is False
    assert len(state.seen) == 1
    status, detail = state.seen[0]
    assert status == "stopped"
    assert "not enough space" in detail


def test_the_same_failure_is_announced_once(state, disk_full):
    state.save_session_final("stopped")
    state.save_session_final("stopped")
    state.save_session_final("completed")
    assert len(state.seen) == 1


def test_a_failing_autosave_is_announced_once_and_apart_from_the_result(state, disk_full, qapp):
    state._save_session_background("running")
    state._save_session_background("running")
    assert state.wait_for_saves(5)
    assert _pump(qapp, lambda: len(state.seen) >= 1)
    _pump(qapp, lambda: False, tries=20)
    assert [s for s, _ in state.seen] == ["running"]
    state.save_session_final("stopped")
    assert [s for s, _ in state.seen] == ["running", "stopped"]


def test_a_new_scan_can_announce_again(state, disk_full):
    state.save_session_final("stopped")
    state._session_id = "next"
    state.save_session_final("stopped")
    assert len(state.seen) == 2


def test_a_snapshot_that_cannot_be_built_is_announced(state, monkeypatch):
    def broken(status, **kwargs):
        raise RuntimeError("snapshot could not be built")

    monkeypatch.setattr(state, "_build_snapshot", broken)
    assert state.save_session_final("stopped") is False
    assert "snapshot could not be built" in state.seen[0][1]


def test_a_history_write_that_fails_alone_still_counts(state, monkeypatch):
    """save_session() worked, append_to_history() did not: the scan is not in
    History, which is what the user would go looking for."""
    monkeypatch.setattr(session_store, "append_to_history", lambda data: False)
    assert state.save_session_final("stopped") is False
    assert len(state.seen) == 1


def test_a_save_that_works_announces_nothing(state):
    assert state.save_session_final("stopped") is True
    assert state.seen == []


def test_the_large_scan_path_still_saves_in_the_background(state, monkeypatch):
    from app.state import scan_state
    monkeypatch.setattr(scan_state, "_LARGE_SCAN_THRESHOLD", 0)
    assert state.save_session_final("completed", background_large=True) is None
    assert state.wait_for_saves(5)


# ── the window ────────────────────────────────────────────────────

def test_the_window_shows_a_warning_that_does_not_block(qapp, monkeypatch):
    from PySide6.QtWidgets import QMessageBox
    from app import main as main_mod
    shown = []

    class _Box:
        class Icon:
            Warning = QMessageBox.Icon.Warning

        class StandardButton:
            Ok = QMessageBox.StandardButton.Ok

        def __init__(self, parent):
            shown.append(self)
            self.texts = {}

        def setIcon(self, icon): pass
        def setWindowTitle(self, t): self.texts["title"] = t
        def setText(self, t): self.texts["text"] = t
        def setInformativeText(self, t): self.texts["info"] = t
        def setStandardButtons(self, b): pass
        def setAttribute(self, a): pass
        def open(self): self.opened = True
        def exec(self): raise AssertionError("must not block a running scan")

    monkeypatch.setattr("PySide6.QtWidgets.QMessageBox", _Box)

    class _Window:
        _shutting_down = False

    main_mod.PodbyeWindow._on_save_failed(_Window(), "running", "disk full")
    assert shown and shown[0].opened
    assert "cannot be resumed" in shown[0].texts["text"]
    assert "disk full" in shown[0].texts["info"]

    shown.clear()
    main_mod.PodbyeWindow._on_save_failed(_Window(), "completed", "")
    assert "will not appear in History" in shown[0].texts["text"]
    assert "info" not in shown[0].texts

    shown.clear()
    closing = _Window()
    closing._shutting_down = True
    main_mod.PodbyeWindow._on_save_failed(closing, "completed", "x")
    assert shown == []


def test_the_messages_are_translated():
    import json
    from pathlib import Path
    from app.main import _save_failure_text
    from app.i18n import get_language, set_language
    keys = [_save_failure_text("running"), _save_failure_text("completed"),
            "Scan not saved", "Details: {detail}"]
    locales = Path(__file__).resolve().parents[1] / "app" / "locales"
    for code in ("uk", "pl", "de", "fr", "es"):
        table = json.loads((locales / f"{code}.json").read_text(encoding="utf-8"))
        for key in keys:
            assert key in table, (code, key)
