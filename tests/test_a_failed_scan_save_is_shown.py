"""A scan that could not be saved is shown to the user, once.

A failed save used to say nothing: the scan was simply missing from History
later. ScanState now looks at what the save returned and emits save_failed, and
the main window shows a warning:

* once per run and kind, so an autosave that keeps failing on a full disk does
  not raise the same box every two minutes;
* "progress" for autosaves and for the save before the duplicate comparison,
  because another save follows; "result" for the final one;
* while Podbye closes, from the closing code itself, before the window goes.
"""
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
    s.save_failed.connect(lambda kind, detail: seen.append((kind, detail)))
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
    kind, detail = state.seen[0]
    assert kind == "result"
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
    assert [s for s, _ in state.seen] == ["progress"]
    state.save_session_final("stopped")
    assert [s for s, _ in state.seen] == ["progress", "result"]


def test_the_save_before_the_duplicate_stage_does_not_call_the_scan_lost(
        state, disk_full, qapp, monkeypatch):
    state.save_results_so_far()
    assert state.wait_for_saves(5)
    assert _pump(qapp, lambda: state.seen)
    assert [kind for kind, _ in state.seen] == ["progress"]


def test_a_continued_scan_can_announce_again(state, disk_full):
    state.save_session_final("stopped")
    state.set_running(True, "T:/fixture")       # same session, scanning on
    state._autosave.stop()
    state._throttle.stop()
    state.save_session_final("stopped")
    assert len(state.seen) == 2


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
        _save_failed_box = main_mod.PodbyeWindow._save_failed_box

    main_mod.PodbyeWindow._on_save_failed(_Window(), "progress", "disk full")
    assert shown and shown[0].opened
    assert "cannot be resumed" in shown[0].texts["text"]
    assert "disk full" in shown[0].texts["info"]

    shown.clear()
    main_mod.PodbyeWindow._on_save_failed(_Window(), "result", "")
    assert "may be missing from History" in shown[0].texts["text"]
    assert "info" not in shown[0].texts

    shown.clear()
    closing = _Window()
    closing._shutting_down = True
    main_mod.PodbyeWindow._on_save_failed(closing, "result", "x")
    assert shown == []


@pytest.mark.parametrize("signing_out, in_tray, asked", [
    (False, False, True), (False, True, True), (True, False, False)])
def test_closing_says_it_before_the_window_goes(qapp, monkeypatch, state, disk_full,
                                                signing_out, in_tray, asked):
    from app import main as main_mod
    window = main_mod.PodbyeWindow()
    window._scan_state._session_id = "closing"
    window._scan_state._is_running = True
    if in_tray:
        window._in_background = True
    else:
        window.show()
    said = []

    class _Box:
        def __init__(self, kind, detail):
            self.what = kind, detail

        def open(self):
            raise AssertionError("closing must not leave a box behind")

        def exec(self):
            assert window._scan_state._stopped, "the scan must not go on behind the box"
            said.append(self.what)

    monkeypatch.setattr(window, "_save_failed_box", _Box)
    monkeypatch.setattr(type(qapp), "isSavingSession", lambda self: signing_out)
    window._shutdown()
    assert [kind for kind, _ in said] == (["progress"] if asked else [])
    assert all("not enough space" in detail for _, detail in said)


def test_the_messages_are_translated():
    import json
    from pathlib import Path
    from app.main import _save_failure_text
    keys = [_save_failure_text("progress"), _save_failure_text("result"),
            "Scan not saved", "Details: {detail}"]
    locales = Path(__file__).resolve().parents[1] / "app" / "locales"
    for code in ("uk", "pl", "de", "fr", "es"):
        table = json.loads((locales / f"{code}.json").read_text(encoding="utf-8"))
        for key in keys:
            assert key in table, (code, key)
