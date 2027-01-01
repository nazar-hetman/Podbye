"""A program installed for this account only is uninstalled without "runas".

Deep Uninstall launched every registered uninstaller with the "runas" verb.
That is right for an all-users program (HKLM), which writes to Program Files.
For a per-user one (HKCU) it asked for an administrator for no reason — and a
standard user who typed an administrator's password then ran the uninstaller
as that administrator, against the administrator's profile, not their own.

The registry hive now travels with the entry as ``uninstall_scope``. "user"
runs with the default verb: Windows still prompts when the uninstaller's own
manifest demands it. "machine" and "" (unknown: every scan saved before
beta.9) keep the elevated launch exactly as before.
"""
import sys
import types

import pytest

from app.services.uninstaller import LAUNCHED, launch_uninstaller


@pytest.fixture
def real_exe(tmp_path):
    exe = tmp_path / "unins000.exe"
    exe.write_bytes(b"MZ")
    return exe


def _recorder(calls):
    def executor(exe, args, **kw):
        calls.append((exe, args, kw))
        return 42
    return executor


def test_an_all_users_program_is_still_elevated(real_exe):
    calls = []
    outcome, _ = launch_uninstaller(f'"{real_exe}" /S', _executor=_recorder(calls))
    assert outcome == LAUNCHED
    assert calls[0][2] == {}                 # the default: "runas"


def test_a_per_user_program_is_not_forced_to_elevate(real_exe):
    calls = []
    outcome, _ = launch_uninstaller(f'"{real_exe}" /S', _executor=_recorder(calls),
                                    elevate=False)
    assert outcome == LAUNCHED
    assert calls[0][2] == {"verb": None}


def test_the_shell_call_uses_the_verb_it_is_given():
    import inspect
    from app.services import uninstaller
    source = inspect.getsource(uninstaller._shell_execute)
    assert "info.lpVerb = verb" in source
    assert inspect.signature(uninstaller._shell_execute).parameters["verb"].default == "runas"


# ── the hive travels with the entry ───────────────────────────────

class _Key:
    def __init__(self, entries):
        self.entries = entries

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _fake_winreg(hklm, hkcu):
    """A winreg with one Uninstall key per hive, each holding *entries*."""
    m = types.ModuleType("winreg")
    m.HKEY_LOCAL_MACHINE, m.HKEY_CURRENT_USER = "HKLM", "HKCU"

    def OpenKey(parent, path):
        if isinstance(parent, _Key):
            return _Key(parent.entries[path])
        if parent == "HKLM" and "WOW6432Node" not in path:
            return _Key(hklm)
        if parent == "HKCU":
            return _Key(hkcu)
        raise OSError("no such key")

    m.OpenKey = OpenKey
    m.QueryInfoKey = lambda key: (len(key.entries), 0, 0)
    m.EnumKey = lambda key, i: list(key.entries)[i]

    def QueryValueEx(key, name):
        if name in key.entries:
            return key.entries[name], 1
        raise OSError(name)

    m.QueryValueEx = QueryValueEx
    return m


def test_registry_entries_carry_their_hive(monkeypatch):
    from app.services import entity_detector as ed
    hklm = {"App": {"DisplayName": "Machine App", "InstallLocation": "C:/Program Files/MApp",
                    "UninstallString": '"C:/Program Files/MApp/unins.exe"'}}
    hkcu = {"App": {"DisplayName": "User App",
                    "InstallLocation": "C:/Users/n/AppData/Local/UApp",
                    "UninstallString": '"C:/Users/n/AppData/Local/UApp/unins.exe"'},
            "NoCmd": {"DisplayName": "No command",
                      "InstallLocation": "C:/Users/n/AppData/Local/NoCmd"}}
    monkeypatch.setitem(sys.modules, "winreg", _fake_winreg(hklm, hkcu))
    monkeypatch.setattr(ed, "_INSTALLED_PROGRAMS_CACHE", None)
    try:
        found = ed._get_installed_programs(force_refresh=True)
    finally:
        monkeypatch.setattr(ed, "_INSTALLED_PROGRAMS_CACHE", None)
    assert found["c:/program files/mapp"]["uninstall_scope"] == "machine"
    assert found["c:/users/n/appdata/local/uapp"]["uninstall_scope"] == "user"
    assert found["c:/users/n/appdata/local/nocmd"]["uninstall_scope"] == ""


def test_the_scope_survives_saving_and_reopening_a_scan(tmp_path, monkeypatch, qapp):
    from app.models.smart_entity import SmartEntity
    from app.state import session_store
    from app.state.scan_state import ScanState
    monkeypatch.setattr(session_store, "_sessions_dir", lambda: tmp_path / "s")
    e = SmartEntity(path="C:/Users/n/AppData/Local/UApp", name="User App",
                    entity_type="application", uninstall_string='"C:/x/unins.exe"',
                    uninstall_scope="user")
    snap = session_store.build_snapshot(
        session_id="s1", target="C:/", scan_mode="smart", status="completed",
        start_time=0.0, scanned_count=0, total_size=0, category_totals={},
        risk_totals={}, findings_dicts=[], entities_dicts=[e.to_dict()])
    session_store.save_session(snap)
    state = ScanState()
    state.restore_from_session(session_store.load_session())
    assert state._entities[0].uninstall_scope == "user"


def test_a_scan_saved_before_beta9_keeps_the_elevated_launch():
    from app.models.smart_entity import SmartEntity
    assert SmartEntity(path="C:/x", name="x", entity_type="application").uninstall_scope == ""


@pytest.mark.parametrize("scope,elevated", [("user", False), ("machine", True), ("", True)])
def test_deep_uninstall_elevates_only_what_needs_it(qapp, monkeypatch, real_exe, scope, elevated):
    from PySide6.QtWidgets import QMessageBox
    from app.screens import findings_dashboard as fd
    from app.services import uninstall_lookup, uninstaller
    calls, questions = [], []
    monkeypatch.setattr(uninstall_lookup, "_read_registry", lambda: [
        uninstall_lookup._make("App", f'"{real_exe}"', scope, "C:/x")])

    def fake_launch(command, _executor=None, *, elevate=True):
        calls.append(elevate)
        return uninstaller.CANCELLED, ""

    monkeypatch.setattr(uninstaller, "launch_uninstaller", fake_launch)

    def ask(parent, title, text, *a, **k):
        questions.append(text)
        return QMessageBox.Yes

    monkeypatch.setattr(QMessageBox, "question", staticmethod(ask))
    handler = None
    for cls in vars(fd).values():
        if isinstance(cls, type) and hasattr(cls, "_handle_deep_uninstall"):
            handler = cls._handle_deep_uninstall
            break
    assert handler is not None

    class _Owner:
        _scan_state = None
        _start_uninstaller = cls._start_uninstaller

    handler(_Owner(), {"name": "App", "path": "C:/x",
                       "uninstall_string": f'"{real_exe}"', "uninstall_scope": scope})
    assert calls == [elevated]
    if elevated:
        assert "administrator rights" in questions[0]
    else:
        assert "your Windows account only" in questions[0]
