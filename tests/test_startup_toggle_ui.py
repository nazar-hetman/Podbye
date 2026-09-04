r"""The Startups screen switching an entry, and believing Windows afterwards.

The registry is faked for every test. Nothing here reads or writes the real
HKCU\...\StartupApproved, and the detector is stubbed so the host's own
startup programs never appear.
"""
import pytest

import app.screens.startups as st
from app.models.startup_entry import StartupEntry
from app.services import startup_control as sc


class FakeState:
    """The persisted Windows state, as a dict the fake winreg stands on."""

    def __init__(self):
        self.enabled = {}          # (source, name) -> bool
        self.denied = False

    def install(self, monkeypatch):
        def read_state(entry):
            if not sc.is_supported(entry.source):
                return None
            return self.enabled.get((entry.source, entry.name), True)

        def set_enabled(entry, enable):
            if not sc.is_supported(entry.source):
                return sc.UNSUPPORTED, entry.source
            if self.denied:
                return sc.DENIED, "access denied"
            self.enabled[(entry.source, entry.name)] = enable
            return sc.OK, entry.name

        monkeypatch.setattr(sc, "read_state", read_state)
        monkeypatch.setattr(sc, "set_enabled", set_enabled)


def _entry(name="Grammarly", source="run_hkcu", enabled=True):
    return StartupEntry(
        name=name, command="C:/g.exe", path="C:/g.exe", publisher="Acme",
        source=source, source_label="User startup registry", enabled=enabled,
        risk="Optional", risk_reason="r", impact="Creative helper")


@pytest.fixture
def state(monkeypatch):
    s = FakeState()
    s.install(monkeypatch)
    return s


def _screen(qapp, monkeypatch, entries):
    """A populated screen whose detector reports exactly *entries*."""
    import app.services.startup_detector as detector
    monkeypatch.setattr(detector, "detect_startup_entries",
                        lambda *a, **k: list(entries))
    st.StartupsScreen._last_refresh = 0.0
    screen = st.StartupsScreen()
    screen._entries = list(entries)
    screen._filtered = list(entries)
    screen.resize(1400, 900)
    screen.show()
    screen._show_results()
    for _ in range(6):
        qapp.processEvents()
    screen._select_entry(entries[0].key)
    for _ in range(6):
        qapp.processEvents()
    return screen


def test_disable_then_the_screen_shows_disabled(qapp, monkeypatch, state):
    entry = _entry()
    s = _screen(qapp, monkeypatch, [entry])
    try:
        assert entry.enabled is True
        s._on_toggle_startup(entry, False)
        for _ in range(4):
            qapp.processEvents()
        assert state.enabled[("run_hkcu", "Grammarly")] is False
        assert entry.enabled is False, "the row still claims it runs at login"
    finally:
        s.deleteLater()
        qapp.processEvents()


def test_enable_puts_it_back(qapp, monkeypatch, state):
    entry = _entry(enabled=False)
    state.enabled[("run_hkcu", "Grammarly")] = False
    s = _screen(qapp, monkeypatch, [entry])
    try:
        s._on_toggle_startup(entry, True)
        for _ in range(4):
            qapp.processEvents()
        assert state.enabled[("run_hkcu", "Grammarly")] is True
        assert entry.enabled is True
    finally:
        s.deleteLater()
        qapp.processEvents()


def test_repeated_toggles_stay_in_step(qapp, monkeypatch, state):
    entry = _entry()
    s = _screen(qapp, monkeypatch, [entry])
    try:
        for want in (False, True, False, True):
            s._on_toggle_startup(entry, want)
            for _ in range(3):
                qapp.processEvents()
            assert entry.enabled is want
            assert state.enabled[("run_hkcu", "Grammarly")] is want
    finally:
        s.deleteLater()
        qapp.processEvents()


def test_a_fresh_screen_reflects_the_persisted_state(qapp, monkeypatch, state):
    """Disable, throw the screen away, build a new one from the detector."""
    entry = _entry()
    s = _screen(qapp, monkeypatch, [entry])
    s._on_toggle_startup(entry, False)
    for _ in range(3):
        qapp.processEvents()
    s.deleteLater()
    qapp.processEvents()

    # a new launch: the detector reports what Windows has, which the fake
    # state now says is disabled
    fresh = _entry(enabled=state.enabled[("run_hkcu", "Grammarly")])
    s2 = _screen(qapp, monkeypatch, [fresh])
    try:
        assert fresh.enabled is False
        assert s2._entries[0].enabled is False
    finally:
        s2.deleteLater()
        qapp.processEvents()


def test_a_refused_write_leaves_the_row_alone(qapp, monkeypatch, state):
    entry = _entry()
    state.denied = True
    s = _screen(qapp, monkeypatch, [entry])
    try:
        s._on_toggle_startup(entry, False)
        for _ in range(4):
            qapp.processEvents()
        assert entry.enabled is True, "the row moved although nothing changed"
        note = s._right_sidebar.detail_widget._change_note.text().lower()
        assert "refused" in note or "nothing was altered" in note, note
    finally:
        s.deleteLater()
        qapp.processEvents()


def test_an_elevated_source_is_not_written(qapp, monkeypatch, state):
    entry = _entry(source="run_hklm")
    s = _screen(qapp, monkeypatch, [entry])
    try:
        s._on_toggle_startup(entry, False)
        for _ in range(4):
            qapp.processEvents()
        assert state.enabled == {}, "an elevated source was written"
        assert entry.enabled is True
    finally:
        s.deleteLater()
        qapp.processEvents()


def test_the_switch_is_offered_only_where_it_works(qapp, monkeypatch, state):
    supported = _entry()
    s = _screen(qapp, monkeypatch, [supported])
    try:
        panel = s._right_sidebar.detail_widget
        assert panel._toggle_btn.isVisibleTo(panel)
        assert "disable" in panel._toggle_btn.text().lower()

        panel.set_entry(_entry(source="scheduled_task"))
        for _ in range(3):
            qapp.processEvents()
        assert not panel._toggle_btn.isVisibleTo(panel)
    finally:
        s.deleteLater()
        qapp.processEvents()


def test_the_button_names_the_action_that_will_happen(qapp, monkeypatch, state):
    s = _screen(qapp, monkeypatch, [_entry()])
    try:
        panel = s._right_sidebar.detail_widget
        panel.set_entry(_entry(enabled=True))
        for _ in range(3):
            qapp.processEvents()
        assert "disable" in panel._toggle_btn.text().lower()

        panel.set_entry(_entry(enabled=False))
        for _ in range(3):
            qapp.processEvents()
        assert "enable" in panel._toggle_btn.text().lower()
    finally:
        s.deleteLater()
        qapp.processEvents()
