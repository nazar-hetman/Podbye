r"""Switching an app package's startup task, as Settings > Apps > Startup does.

What Windows 11 writes was watched with ChatGPT: on is State 2 and
UserEnabledStartupOnce 1, off is State 1 and the time in LastDisabledTime.

The registry and the packages are made up. Nothing here touches the PC's own.
"""
import pytest

from app.services import startup_control as sc
from app.services import startup_detector as sd
from tests.test_packaged_startup_apps import (  # noqa: F401
    CODEX, CODEX_FAMILY, FakeRegistry, _app, pc)

NOW = 1_798_826_750


class Writable(FakeRegistry):
    KEY_READ, KEY_SET_VALUE, REG_DWORD, REG_QWORD = 1, 2, 4, 11

    def __init__(self, keys):
        self.keys, self.writes = keys, []
        self.denied = self.ignored = False

    def OpenKey(self, parent, path, _reserved=0, access=1):
        if self.denied and access & self.KEY_SET_VALUE:
            raise PermissionError("denied")
        return super().OpenKey(parent, path)

    def SetValueEx(self, key, name, _reserved, kind, value):
        self.writes.append((name, kind, value))
        if not self.ignored:
            self.keys[key.path][name] = value


@pytest.fixture
def chatgpt(pc, monkeypatch):  # noqa: F811
    """chatgpt(state) installs it; .entry is its row, .values what is stored."""
    registry = Writable(pc.registry.keys)
    monkeypatch.setattr(sc, "_winreg", lambda: registry)
    monkeypatch.setattr(sc.time, "time", lambda: NOW + 0.9)
    pc.install(CODEX, _app())

    class App:
        def __init__(self, state):
            pc.set_state(CODEX_FAMILY, "App", state)
            self.registry = registry
            self.values = registry.keys[sc.task_key(CODEX_FAMILY, "App")]
            self.values["UserEnabledStartupOnce"] = 0

        @property
        def entry(self):
            [entry] = sd._read_packaged_apps()      # read again, as a restart does
            return entry
    return App


def test_off_writes_what_windows_writes_and_outlives_a_restart(chatgpt):
    app = chatgpt(2)
    assert app.entry.enabled
    assert sc.set_enabled(app.entry, False) == (sc.OK, f"{CODEX_FAMILY}!App")
    assert app.values == {"State": 1, "UserEnabledStartupOnce": 0, "LastDisabledTime": NOW}
    assert app.registry.writes == [("LastDisabledTime", 11, NOW), ("State", 4, 1)]
    assert sc.read_state(app.entry) is False and app.entry.enabled is False


def test_on_writes_what_windows_writes_and_outlives_a_restart(chatgpt):
    app = chatgpt(1)
    app.values["LastDisabledTime"] = 5
    assert sc.set_enabled(app.entry, True)[0] == sc.OK
    assert app.values == {"State": 2, "UserEnabledStartupOnce": 1, "LastDisabledTime": 5}
    assert app.registry.writes == [("UserEnabledStartupOnce", 4, 1), ("State", 4, 2)]
    assert sc.read_state(app.entry) is True and app.entry.enabled is True


def test_a_task_that_was_never_on_can_be_turned_on(chatgpt):
    app = chatgpt(0)
    assert not app.entry.enabled
    assert sc.set_enabled(app.entry, True)[0] == sc.OK and app.values["State"] == 2


@pytest.mark.parametrize("state, wanted", [(0, False), (1, False), (2, True)])
def test_what_is_already_so_is_not_written(chatgpt, state, wanted):
    app = chatgpt(state)
    assert sc.set_enabled(app.entry, wanted)[0] == sc.OK
    assert app.registry.writes == [] and app.values["State"] == state


@pytest.mark.parametrize("state, wanted", [(3, True), (4, False), (3, False)])
def test_a_policy_is_never_overridden(chatgpt, state, wanted):
    app = chatgpt(state)
    assert sc.set_enabled(app.entry, wanted)[0] == sc.BY_POLICY
    assert app.registry.writes == [] and app.values["State"] == state


def test_a_state_podbye_does_not_know_is_left(chatgpt):
    app = chatgpt(9)
    assert sc.set_enabled(app.entry, True)[0] == sc.FAILED and app.registry.writes == []


def test_a_refusal_and_a_write_that_did_not_hold_are_reported(chatgpt):
    app = chatgpt(2)
    app.registry.denied = True
    assert sc.set_enabled(app.entry, False)[0] == sc.DENIED
    app.registry.denied, app.registry.ignored = False, True
    assert sc.set_enabled(app.entry, False)[0] == sc.FAILED
    assert app.values["State"] == 2


def test_no_task_is_ever_created(chatgpt):
    app = chatgpt(2)
    entry = app.entry
    before = {k: dict(v) for k, v in app.registry.keys.items()}
    for registration in ("Gone.App_abc!App", CODEX_FAMILY, "", "!App"):
        entry.registration = registration
        assert sc.set_enabled(entry, False)[0] == sc.FAILED
        assert sc.read_state(entry) is None
    assert app.registry.keys == before and not app.registry.writes


def test_only_the_task_that_was_clicked_changes(pc, chatgpt):  # noqa: F811
    app = chatgpt(2)
    pc.set_state(CODEX_FAMILY, "Other", 2)
    pc.set_state("Else_abc", "App", 2)
    sc.set_enabled(app.entry, False)
    assert pc.registry.keys[sc.task_key(CODEX_FAMILY, "Other")] == {"State": 2}
    assert pc.registry.keys[sc.task_key("Else_abc", "App")] == {"State": 2}


@pytest.mark.qt
def test_the_switch_on_the_screen(qapp, chatgpt, monkeypatch):
    from app.screens import startups as st
    app = chatgpt(2)
    monkeypatch.setattr(sd, "detect_startup_entries", lambda *_a, **_k: sd._read_packaged_apps())
    monkeypatch.setattr(st.StartupsScreen, "_last_refresh", 0.0)
    screen = st.StartupsScreen()
    try:
        screen._entries = screen._filtered = [app.entry]
        screen.resize(1400, 900)
        screen.show()
        screen._show_results()
        qapp.processEvents()
        entry = screen._entries[0]
        screen._select_entry(entry.key)
        panel = screen._right_sidebar.detail_widget
        assert panel._toggle_btn.isVisibleTo(panel) and not panel._tm_btn.isVisibleTo(panel)
        panel._toggle_btn.click()
        qapp.processEvents()
        assert app.values["State"] == 1 and entry.enabled is False
        panel._toggle_btn.click()
        qapp.processEvents()
        assert app.values["State"] == 2 and entry.enabled is True
        app.values["State"] = 4
        screen._on_toggle_startup(entry, False)
        assert "policy" in panel._change_note.text() and entry.enabled is True
        assert app.values["State"] == 4
    finally:
        screen.hide()
        screen.deleteLater()
        qapp.processEvents()
