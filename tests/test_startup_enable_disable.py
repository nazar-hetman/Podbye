r"""Switching a user-level startup item off, and back on.

Every registry access here goes through a fake. Nothing reads or writes the
real HKCU\...\StartupApproved, and no shortcut or Run value on this machine is
touched - which matters more than usual, because the code under test exists to
modify exactly those.
"""
import pytest

from app.models.startup_entry import StartupEntry
from app.services import startup_control as sc


# ── a registry that lives in a dict ───────────────────────────────

class FakeError(FileNotFoundError):
    pass


class _Key:
    def __init__(self, store, path, writable):
        self.store = store
        self.path = path
        self.writable = writable

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakeRegistry:
    """Just enough winreg for startup_control, backed by a plain dict."""

    HKEY_CURRENT_USER = "HKCU"
    HKEY_LOCAL_MACHINE = "HKLM"
    KEY_READ = 1
    KEY_SET_VALUE = 2
    REG_BINARY = 3

    def __init__(self, values=None, keys=None, deny_write=False,
                 deny_create=False, swallow_writes=False):
        # {(hive, path): {name: bytes}}
        self.values = dict(values or {})
        self.existing_keys = set(keys or self.values.keys())
        self.deny_write = deny_write
        self.deny_create = deny_create
        self.swallow_writes = swallow_writes
        self.writes = []

    def OpenKey(self, hive, path, reserved=0, access=1):
        if (hive, path) not in self.existing_keys:
            raise FakeError("no such key: %s" % path)
        return _Key(self, (hive, path), bool(access & self.KEY_SET_VALUE))

    def CreateKeyEx(self, hive, path, reserved=0, access=1):
        if self.deny_create:
            raise PermissionError("access denied creating %s" % path)
        self.existing_keys.add((hive, path))
        self.values.setdefault((hive, path), {})
        return _Key(self, (hive, path), True)

    def QueryValueEx(self, key, name):
        bag = self.values.get(key.path, {})
        if name not in bag:
            raise FakeError("no such value: %s" % name)
        return bag[name], self.REG_BINARY

    def SetValueEx(self, key, name, reserved, vtype, data):
        if self.deny_write:
            raise PermissionError("access denied writing %s" % name)
        self.writes.append((key.path, name, bytes(data)))
        if self.swallow_writes:
            return                      # accepted, changed nothing
        self.values.setdefault(key.path, {})[name] = bytes(data)


APPROVED_RUN = ("HKCU", sc._APPROVED_ROOT + r"\Run")
APPROVED_FOLDER = ("HKCU", sc._APPROVED_ROOT + r"\StartupFolder")


def _entry(name="Grammarly", source="run_hkcu"):
    return StartupEntry(
        name=name, command="C:/g.exe", path="C:/g.exe", publisher="Acme",
        source=source, source_label="User startup registry", enabled=True,
        risk="Optional", risk_reason="r", impact="Creative helper")


@pytest.fixture
def reg(monkeypatch):
    fake = FakeRegistry()
    monkeypatch.setattr(sc, "_winreg", lambda: fake)
    return fake


# ── what may be changed at all ────────────────────────────────────

@pytest.mark.parametrize("source", ["run_hkcu", "startup_folder"])
def test_user_level_sources_are_supported(source):
    assert sc.is_supported(source) is True


@pytest.mark.parametrize("source", [
    "run_hklm", "run_hklm_wow", "startup_folder_common", "scheduled_task",
    "packaged_app", "service", "",
])
def test_everything_else_is_read_only(source):
    assert sc.is_supported(source) is False


def test_an_unsupported_source_is_never_written(reg):
    code, _ = sc.set_enabled(_entry(source="run_hklm"), False)
    assert code == sc.UNSUPPORTED
    assert reg.writes == [], "an elevation-requiring source was written to"


@pytest.mark.parametrize("source", [
    "run_hklm", "run_hklm_wow", "startup_folder_common", "scheduled_task",
    "packaged_app"])
def test_each_unsupported_source_explains_itself(source):
    assert sc.describe_unsupported(source).strip()


# ── disable / enable round trip ───────────────────────────────────

def test_disable_then_read_back_says_disabled(reg):
    e = _entry()
    assert sc.read_state(e) is True, "nothing written yet means enabled"
    assert sc.set_enabled(e, False) == (sc.OK, "Grammarly")
    assert sc.read_state(e) is False


def test_enable_then_read_back_says_enabled(reg):
    e = _entry()
    sc.set_enabled(e, False)
    assert sc.set_enabled(e, True)[0] == sc.OK
    assert sc.read_state(e) is True


def test_the_round_trip_restores_the_original_state(reg):
    e = _entry()
    before = reg.values.get(APPROVED_RUN, {}).copy()
    sc.set_enabled(e, False)
    sc.set_enabled(e, True)
    assert sc.read_state(e) is True
    assert before != reg.values[APPROVED_RUN], "nothing was written at all"


def test_repeated_calls_are_stable(reg):
    e = _entry()
    for _ in range(3):
        assert sc.set_enabled(e, False)[0] == sc.OK
        assert sc.read_state(e) is False
    for _ in range(3):
        assert sc.set_enabled(e, True)[0] == sc.OK
        assert sc.read_state(e) is True


def test_the_written_byte_is_the_one_the_detector_reads(reg):
    """The two modules must agree, or Podbye disagrees with itself."""
    from app.services.startup_detector import _read_approved

    e = _entry()
    sc.set_enabled(e, False)
    blob = reg.values[APPROVED_RUN]["Grammarly"]
    assert blob[0] not in (0x00, 0x02, 0x06), "detector would call this enabled"

    sc.set_enabled(e, True)
    blob = reg.values[APPROVED_RUN]["Grammarly"]
    assert blob[0] in (0x00, 0x02, 0x06), "detector would call this disabled"


def test_nothing_but_the_first_byte_changes(reg):
    """Windows records when an item was disabled in the bytes after the flag.
    That is not ours to discard."""
    tail = bytes(range(1, 12))
    reg.values[APPROVED_RUN] = {"Grammarly": b"\x02" + tail}
    reg.existing_keys.add(APPROVED_RUN)
    sc.set_enabled(_entry(), False)
    written = reg.values[APPROVED_RUN]["Grammarly"]
    assert written[0] == 0x03
    assert written[1:] == tail, "the rest of the value was rewritten"


def test_a_fresh_machine_gets_a_full_length_value(reg):
    sc.set_enabled(_entry(), False)
    assert len(reg.values[APPROVED_RUN]["Grammarly"]) == sc._BLOB_LENGTH


# ── the blob shape Windows actually writes ────────────────────────
#
# Observed on a real machine across HKCU\Run, HKLM\Run, Run32 and
# StartupFolder: 29 values, every one exactly 12 bytes.
#
#   enabled    02 00 00 00 00 00 00 00 00 00 00 00
#   disabled   03 00 00 00 <8-byte FILETIME of when it was switched off>
#
# A one-byte value would satisfy Podbye's own reader, which only looks at byte
# 0 - and would be a shape Windows never produces. These pin the full length
# so that cannot drift into the code unnoticed.

WINDOWS_ENABLED = bytes.fromhex("02 00 00 00 00 00 00 00 00 00 00 00".replace(" ", ""))
WINDOWS_DISABLED = bytes.fromhex("03 00 00 00 fb b1 df 35 8a d4 da 01".replace(" ", ""))


def test_a_first_disable_writes_a_full_twelve_byte_value(reg):
    """No value existed. What gets created must be the shape Windows uses."""
    e = _entry()
    assert sc.read_state(e) is True
    assert sc.set_enabled(e, False)[0] == sc.OK

    blob = reg.values[APPROVED_RUN]["Grammarly"]
    assert len(blob) == 12, f"wrote {len(blob)} bytes, Windows writes 12"
    assert blob[0] == 0x03
    assert sc.read_state(e) is False


def test_a_first_enable_writes_exactly_what_windows_writes(reg):
    """The enabled shape has no timestamp, so it can be compared byte for
    byte with a real one."""
    e = _entry()
    assert sc.set_enabled(e, True)[0] == sc.OK
    assert reg.values[APPROVED_RUN]["Grammarly"] == WINDOWS_ENABLED
    assert sc.read_state(e) is True


def test_a_first_disable_in_the_startup_folder_is_also_twelve_bytes(reg):
    e = _entry(source="startup_folder")
    assert sc.set_enabled(e, False)[0] == sc.OK
    blob = reg.values[APPROVED_FOLDER]["Grammarly.lnk"]
    assert len(blob) == 12
    assert blob[0] == 0x03


def test_re_enabling_a_real_disabled_value_keeps_its_timestamp(reg):
    """Toggling must not discard the FILETIME Windows recorded."""
    reg.existing_keys.add(APPROVED_RUN)
    reg.values[APPROVED_RUN] = {"Grammarly": WINDOWS_DISABLED}
    e = _entry()
    assert sc.read_state(e) is False

    assert sc.set_enabled(e, True)[0] == sc.OK
    blob = reg.values[APPROVED_RUN]["Grammarly"]
    assert blob[0] == 0x02
    assert blob[1:] == WINDOWS_DISABLED[1:], "the timestamp was rewritten"
    assert len(blob) == 12


def test_a_longer_value_keeps_its_length(reg):
    """If a future Windows writes more, the tail is still not ours to trim."""
    long_blob = bytes([0x02]) + bytes(range(1, 24))   # 24 bytes
    reg.existing_keys.add(APPROVED_RUN)
    reg.values[APPROVED_RUN] = {"Grammarly": long_blob}
    sc.set_enabled(_entry(), False)
    written = reg.values[APPROVED_RUN]["Grammarly"]
    assert len(written) == len(long_blob)
    assert written[1:] == long_blob[1:]


def test_the_written_value_is_reg_binary(reg):
    """Not a DWORD, not a string - the reader only accepts bytes."""
    sc.set_enabled(_entry(), False)
    assert isinstance(reg.values[APPROVED_RUN]["Grammarly"], bytes)


# ── the startup folder keys by filename ───────────────────────────

def test_a_shortcut_is_keyed_by_its_filename(reg):
    """StartupApproved\\StartupFolder uses "Grammarly.lnk", not "Grammarly"."""
    e = _entry(source="startup_folder")
    assert sc.set_enabled(e, False)[0] == sc.OK
    assert "Grammarly.lnk" in reg.values[APPROVED_FOLDER]
    assert "Grammarly" not in reg.values[APPROVED_FOLDER]


def test_a_name_that_already_ends_in_lnk_is_not_doubled(reg):
    e = _entry(name="Grammarly.lnk", source="startup_folder")
    sc.set_enabled(e, False)
    assert "Grammarly.lnk" in reg.values[APPROVED_FOLDER]
    assert "Grammarly.lnk.lnk" not in reg.values[APPROVED_FOLDER]


def test_the_two_sources_use_different_keys(reg):
    sc.set_enabled(_entry(source="run_hkcu"), False)
    sc.set_enabled(_entry(source="startup_folder"), False)
    assert set(reg.values[APPROVED_RUN]) == {"Grammarly"}
    assert set(reg.values[APPROVED_FOLDER]) == {"Grammarly.lnk"}


# ── missing state ─────────────────────────────────────────────────

def test_a_missing_key_reads_as_enabled(reg):
    assert sc.read_state(_entry()) is True


def test_a_missing_value_reads_as_enabled(reg):
    reg.existing_keys.add(APPROVED_RUN)
    reg.values[APPROVED_RUN] = {"SomethingElse": b"\x03" + b"\x00" * 11}
    assert sc.read_state(_entry()) is True


def test_an_empty_value_is_unknown(reg):
    reg.existing_keys.add(APPROVED_RUN)
    reg.values[APPROVED_RUN] = {"Grammarly": b""}
    assert sc.read_state(_entry()) is None


def test_read_state_on_an_unsupported_source_is_unknown():
    assert sc.read_state(_entry(source="run_hklm")) is None


# ── failure, and failing closed ───────────────────────────────────

def test_a_refused_write_is_reported_not_swallowed(monkeypatch):
    fake = FakeRegistry(deny_write=True)
    monkeypatch.setattr(sc, "_winreg", lambda: fake)
    code, detail = sc.set_enabled(_entry(), False)
    assert code == sc.DENIED
    assert "denied" in detail.lower()


def test_a_refused_key_creation_is_reported(monkeypatch):
    fake = FakeRegistry(deny_create=True)
    monkeypatch.setattr(sc, "_winreg", lambda: fake)
    assert sc.set_enabled(_entry(), False)[0] == sc.DENIED


def test_a_write_that_changes_nothing_fails_closed(monkeypatch):
    """The one outcome that must never be reported as done: the call returns
    success and the state is unchanged."""
    fake = FakeRegistry(swallow_writes=True)
    monkeypatch.setattr(sc, "_winreg", lambda: fake)
    code, detail = sc.set_enabled(_entry(), False)
    assert code == sc.FAILED
    assert "could not be verified" in detail


def test_a_failed_disable_leaves_the_state_alone(monkeypatch):
    fake = FakeRegistry(deny_write=True)
    monkeypatch.setattr(sc, "_winreg", lambda: fake)
    e = _entry()
    sc.set_enabled(e, False)
    assert sc.read_state(e) is True, "state moved despite the write failing"


# ── the command itself is never touched ───────────────────────────

def test_disabling_does_not_write_to_the_run_key_itself(reg):
    """Reversibility rests on this: the command stays where it is."""
    sc.set_enabled(_entry(), False)
    touched = {path for path, _n, _d in reg.writes}
    assert touched == {APPROVED_RUN}
    assert all("StartupApproved" in path for _h, path in touched)
