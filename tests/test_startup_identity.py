"""One registration, another program behind it.

Windows knows a startup entry by its name. An installer can put a different
program under the same name while Podbye is open, and then nothing said or
asked about the old one may reach the new one: not the verdict on screen, not
a saved answer, not one still on its way, not the switch.
"""
import pytest

import app.screens.startups as st
import app.services.startup_detector as det
from app.models.ai_answers import stand_in
from app.models.startup_entry import StartupEntry
from app.services import startup_control as sc

pytestmark = pytest.mark.qt


def _entry(path="C:/old/app.exe", args="", name="Updater", **over):
    return StartupEntry(**{**dict(
        name=name, command=f'"{path}"{args}', path=path, publisher="Acme",
        source="run_hkcu", source_label="User startup registry", enabled=True,
        risk="Optional", risk_reason="r", impact="Update helper"), **over})


def _replacement():
    return _entry("C:/new/tunnel.exe", " --vpn", risk="Review",
                  impact="Remote access service",
                  risk_reason=det.REMOTE_EVIDENCE_REASON)


def _answered(**over):
    return _entry(ai_status="ready", ai_explanation="Alt und harmlos.",
                  ai_language="German",
                  ai_detailed={"status": "ready", "text": "Alt, genauer."}, **over)


@pytest.fixture
def windows(monkeypatch):
    """What Windows has registered, and every write asked of it."""
    class Windows:
        entries: list = []
        writes: list = []
    windows = Windows()
    windows.writes = []
    # None of these programs exist, and that is not what is being tested.
    monkeypatch.setattr(st, "_target_missing", lambda entry: False)
    monkeypatch.setattr(det, "detect_startup_entries", lambda: list(windows.entries))
    monkeypatch.setattr(sc, "set_enabled", lambda entry, on: (
        windows.writes.append((entry.path, on)) or (sc.OK, entry.name)))
    monkeypatch.setattr(sc, "read_state", lambda entry: (
        windows.writes[-1][1] if windows.writes else True))
    return windows


@pytest.fixture
def open_screen(qapp, windows):
    made = []

    def make(*entries, select=0):
        windows.entries = list(entries)
        screen = st.StartupsScreen()
        made.append(screen)
        screen._entries = list(entries)
        screen._show_results()
        screen._select_entry(entries[select].key)
        return screen
    yield make
    for screen in made:
        screen.deleteLater()
    qapp.processEvents()


def _reread(screen, windows, *entries):
    windows.entries = list(entries)
    st.StartupsScreen._last_refresh = 0.0
    screen._refresh_entries()


def _panel(screen):
    return screen._right_sidebar.detail_widget


def _cards(screen):
    return [number.text() for number, _unit in screen._summary_labels]


def test_a_replacement_takes_nothing_from_the_program_before_it(open_screen, windows):
    """The review's case: selected, replaced under its name, then a late answer."""
    old, new = _answered(), _replacement()
    screen = open_screen(old)
    late = stand_in(old)
    _reread(screen, windows, new)

    panel = _panel(screen)
    assert panel._current_entry is new
    assert "tunnel.exe" in panel._path_lbl.full_text()
    assert panel._risk_badge.text().lower() == "review"
    assert "remotely" in panel._bottom_lbl.text()
    assert (new.ai_explanation, new.ai_language, new.ai_detailed) == ("", "", {})

    old.ai_explanation, old.ai_status = "Alt, spät.", "ready"
    screen._on_ai_entry_updated(old)
    late.ai_explanation, late.ai_status = "Alt, spät und genau.", "ready"
    screen._on_ai_entry_updated(late)
    assert (new.ai_status, new.ai_explanation, new.ai_language, new.ai_detailed) == (
        "none", "", "", {})
    assert panel._current_entry is new


@pytest.mark.parametrize("changed", [
    dict(path="C:/new/app.exe"), dict(args=" --other"), dict(name="Another"),
    dict(source="startup_folder")])
def test_every_part_of_the_identity_counts(changed):
    assert _entry().identity != _entry(**changed).identity


def test_the_same_entry_read_again_keeps_its_answers_and_its_switch(open_screen, windows):
    screen = open_screen(_answered())
    again = _entry(enabled=False)
    _reread(screen, windows, again)
    assert again.ai_explanation == "Alt und harmlos."
    assert again.ai_detailed["text"] == "Alt, genauer."
    assert _panel(screen)._current_entry is again
    assert not _panel(screen)._toggle_btn.is_on()


def test_a_late_answer_brings_only_the_depth_that_was_asked_for(open_screen, windows):
    old = _entry()
    screen = open_screen(old)
    twin = stand_in(old)
    again = _entry()
    _reread(screen, windows, again)

    again.ai_detailed = {"status": "ready", "text": "Newer detail."}
    old.ai_status, old.ai_explanation = "ready", "Quick."
    old.ai_detailed = {"status": "ready", "text": "Older detail."}
    screen._on_ai_entry_updated(old)
    assert again.ai_explanation == "Quick."
    assert again.ai_detailed["text"] == "Newer detail."

    old.ai_explanation = "Older quick."
    twin.ai_status, twin.ai_explanation = "ready", "Deep."
    screen._on_ai_entry_updated(twin)
    assert again.ai_detailed["text"] == "Deep."
    assert again.ai_explanation == "Quick."


def test_an_answer_for_a_removed_entry_is_dropped(open_screen, windows):
    old, other = _entry(), _entry("C:/b.exe", name="Other")
    screen = open_screen(old, other)
    _reread(screen, windows, other)
    assert _panel(screen)._current_entry is None
    old.ai_status, old.ai_explanation = "ready", "Late."
    screen._on_ai_entry_updated(old)
    assert screen._entries == [other] and other.ai_explanation == ""
    assert _panel(screen)._current_entry is None


def test_only_the_latest_request_may_answer(open_screen, windows):
    """Asked, read again, asked again: the first request comes back last."""
    first = _entry()
    screen = open_screen(first)
    second = _entry(ai_status="pending")
    _reread(screen, windows, second)
    second.ai_status = "pending"
    screen._ask_workers = [st.StartupAIWorker([first], {}, parent=screen),
                           st.StartupAIWorker([second], {}, parent=screen)]
    first.ai_status, first.ai_explanation = "ready", "From the first request."
    screen._on_ai_entry_updated(first)
    assert (second.ai_status, second.ai_explanation) == ("pending", "")


def test_the_cards_count_the_list_on_screen(open_screen, windows):
    screen = open_screen(_entry())
    assert _cards(screen) == ["1", "1", "0", "1"]
    tunnel = _replacement()
    tunnel.name, tunnel.enabled = "Tunnel", False
    _reread(screen, windows, _entry(), tunnel)
    assert _cards(screen) == ["2", "1", "1", "1"]


# ── the switch ────────────────────────────────────────────────────

def test_the_switch_does_not_reach_a_replacement(open_screen, windows):
    old, new = _entry(), _replacement()
    screen = open_screen(old)
    windows.entries = [new]             # replaced while the page is open
    screen._on_toggle_startup(old, False)
    assert windows.writes == []
    assert _panel(screen)._current_entry is new
    assert "another program" in _panel(screen)._change_note.text()


def test_the_switch_does_not_reach_an_entry_that_is_gone(open_screen, windows):
    old, other = _entry(), _entry("C:/b.exe", name="Other")
    screen = open_screen(old, other)
    windows.entries = [other]
    screen._on_toggle_startup(old, False)
    assert windows.writes == []
    assert screen._entries == [other] and _panel(screen)._current_entry is None
    assert "no longer lists" in _panel(screen)._publisher_lbl.text()


def test_the_switch_stays_put_when_the_list_cannot_be_read(
        open_screen, windows, monkeypatch):
    entry = _entry()
    screen = open_screen(entry)

    def fail():
        raise OSError("registry unavailable")
    monkeypatch.setattr(det, "detect_startup_entries", fail)
    screen._on_toggle_startup(entry, False)
    assert windows.writes == [] and entry.enabled
    assert "could not read" in _panel(screen)._change_note.text()


def test_a_confirmed_change_updates_the_cards_and_the_filtered_list(open_screen, windows):
    entry, other = _entry(), _entry("C:/b.exe", name="Other")
    screen = open_screen(entry, other)
    screen._set_status_filter("Enabled")
    screen._on_toggle_startup(entry, False)
    assert windows.writes == [(entry.path, False)]
    assert _cards(screen)[1] == "1"
    assert [e.name for e in screen._filtered] == ["Other"]
