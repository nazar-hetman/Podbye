r"""Turn a user-level startup item off and on again.

The mechanism is the one Windows and Task Manager use, and the one
``startup_detector`` already reads: a REG_BINARY value under

    HKCU\SOFTWARE\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\

whose first byte says whether the item runs at login. Nothing else is touched.
The Run value keeps its command, the shortcut keeps its target and stays where
it is, and re-enabling is the same write with a different first byte. That is
the whole reason this mechanism was chosen over deleting and restoring the
entry: there is nothing to lose if Podbye is uninstalled halfway through.

An app package (Store or MSIX) has no such value. Windows keeps the state of its
startup task in the package's own key, and Settings > Apps > Startup changes it
there. Podbye writes what Settings was seen to write, see _write_task.

Deliberately user-level only. HKLM Run, the shared Startup folder, scheduled
tasks and services all need elevation, and a cleanup tool that quietly asks for
administrator rights to switch off a tray icon has overreached. Those sources
stay read-only and this module says so rather than trying.

Kept apart from startup_detector so that module has no write API at all - a
test asserts exactly that, and it stays true.
"""
from __future__ import annotations

import time

from app.services.packaged_startup import TASK_ON, task_key

# What the first byte means. The detector reads these; writes have to agree
# with it or Podbye would disagree with itself about what it just did.
_ENABLED_BYTE = 0x02
_DISABLED_BYTE = 0x03
_ENABLED_VALUES = (0x00, 0x02, 0x06)

# Windows writes twelve bytes: the flag, then a FILETIME recording when the
# item was switched off. Counted rather than assumed - every value under
# StartupApproved on a real machine was exactly this length, 29 of them across
# HKCU\Run, HKLM\Run, Run32 and StartupFolder:
#
#     enabled    02 00 00 00 00 00 00 00 00 00 00 00
#     disabled   03 00 00 00 fb b1 df 35 8a d4 da 01
#
# A one-byte value would satisfy Podbye's own reader, which looks only at byte
# 0, and would be a shape Windows never produces - so the length matters even
# though nothing here reads past the flag.
#
# Only used when no value exists yet; an existing one keeps its own shape and
# its own timestamp, see _blob_for. A first disable therefore carries a zero
# FILETIME, which is well-formed - it is the same tail every enabled value
# has - and Windows reads the flag, not the time.
_BLOB_LENGTH = 12

_APPROVED_ROOT = (r"SOFTWARE\Microsoft\Windows\CurrentVersion\Explorer"
                  r"\StartupApproved")

# source -> (approved subkey, whether the value name carries ".lnk")
#
# Run values are keyed by the registry value name. StartupFolder values are
# keyed by the shortcut FILENAME, so "Grammarly" there is "Grammarly.lnk".
_SUPPORTED = {
    "run_hkcu": ("Run", False),
    "startup_folder": ("StartupFolder", True),
}

PACKAGED = "packaged_app"

# Windows.ApplicationModel.StartupTaskState
_OFF_BY_USER, _ON_BY_USER = 1, 2
_BY_POLICY = (3, 4)

OK = "ok"
UNSUPPORTED = "unsupported"     # not a user-level source; never attempted
DENIED = "denied"               # Windows refused the write
FAILED = "failed"               # written, but the read-back disagreed
BY_POLICY = "by_policy"         # an administrator decided; never overridden


def _winreg():
    """Imported through a function so tests can substitute a fake registry."""
    import winreg
    return winreg


def is_supported(source: str) -> bool:
    """True for the sources this module may change - user-level, no elevation."""
    return source in _SUPPORTED or source == PACKAGED


def _value_name(entry) -> str:
    subkey, needs_lnk = _SUPPORTED[entry.source]
    name = entry.name or ""
    if not needs_lnk:
        return name
    return name if name.lower().endswith(".lnk") else name + ".lnk"


def _approved_path(entry) -> str:
    subkey, _ = _SUPPORTED[entry.source]
    return _APPROVED_ROOT + "\\" + subkey


def _blob_for(existing, enabled: bool) -> bytes:
    """The value to write, keeping whatever shape Windows already used.

    Only the first byte carries the decision. Rewriting the whole blob would
    throw away the timestamp Windows put there, which is harmless to us and
    not ours to discard.
    """
    flag = _ENABLED_BYTE if enabled else _DISABLED_BYTE
    if isinstance(existing, (bytes, bytearray)) and len(existing) >= 1:
        return bytes([flag]) + bytes(existing[1:])
    return bytes([flag]) + b"\x00" * (_BLOB_LENGTH - 1)


def read_state(entry):
    """True/False as Windows currently has it, or None if it cannot be read.

    Read straight from the registry rather than from anything Podbye is
    holding, so a refresh reflects what is actually persisted - including a
    change someone made in Task Manager while Podbye was open.
    """
    if not is_supported(entry.source):
        return None
    winreg = _winreg()
    if entry.source == PACKAGED:
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _task_path(entry),
                                0, winreg.KEY_READ) as key:
                return TASK_ON.get(winreg.QueryValueEx(key, "State")[0])
        except OSError:
            return None
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _approved_path(entry),
                            0, winreg.KEY_READ) as key:
            data, _ = winreg.QueryValueEx(key, _value_name(entry))
    except FileNotFoundError:
        # No key or no value. Windows only writes one once the item has been
        # toggled, so its absence means nobody has turned this off.
        return True
    except OSError:
        return None
    if isinstance(data, (bytes, bytearray)) and len(data) >= 1:
        return data[0] in _ENABLED_VALUES
    return None


def _task_path(entry) -> str:
    family, _, task_id = (entry.registration or "").partition("!")
    if not family or not task_id:
        raise FileNotFoundError(entry.registration)
    return task_key(family, task_id)


def _write_task(winreg, path: str, enabled: bool) -> str:
    """Write what Settings > Apps > Startup writes. Returns a result code.

    Watched on Windows 11: on is State 2 and UserEnabledStartupOnce 1, off is
    State 1 and the time in LastDisabledTime. The key is opened, not created:
    Windows makes it with the package, so one that is missing is no task.
    """
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path, 0,
                        winreg.KEY_READ | winreg.KEY_SET_VALUE) as key:
        state = winreg.QueryValueEx(key, "State")[0]
        if state in _BY_POLICY:
            return BY_POLICY
        if state not in TASK_ON:
            return FAILED               # a state this version does not know
        if TASK_ON[state] == enabled:
            return OK
        if enabled:
            winreg.SetValueEx(key, "UserEnabledStartupOnce", 0, winreg.REG_DWORD, 1)
        else:
            winreg.SetValueEx(key, "LastDisabledTime", 0, winreg.REG_QWORD, int(time.time()))
        winreg.SetValueEx(key, "State", 0, winreg.REG_DWORD,
                          _ON_BY_USER if enabled else _OFF_BY_USER)
    return OK


def set_enabled(entry, enabled: bool) -> tuple[str, str]:
    """Switch *entry* on or off. Returns (result code, detail).

    Fails closed: the value is read back after writing and compared, and
    anything short of agreement is reported as a failure rather than assumed
    to have worked.
    """
    if not is_supported(entry.source):
        return UNSUPPORTED, entry.source

    winreg = _winreg()
    if entry.source == PACKAGED:
        name = entry.registration
        try:
            code = _write_task(winreg, _task_path(entry), enabled)
        except PermissionError as exc:
            return DENIED, str(exc)
        except OSError as exc:
            return FAILED, str(exc)
        return (code, name) if code != OK else _confirmed(entry, enabled, name)

    path = _approved_path(entry)
    name = _value_name(entry)
    try:
        # CreateKeyEx, not OpenKey: on a machine where nothing has ever been
        # disabled the StartupApproved subkey does not exist yet. It opens the
        # key when it is already there.
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, path, 0,
                                winreg.KEY_READ | winreg.KEY_SET_VALUE) as key:
            try:
                existing, _ = winreg.QueryValueEx(key, name)
            except FileNotFoundError:
                existing = None
            winreg.SetValueEx(key, name, 0, winreg.REG_BINARY,
                              _blob_for(existing, enabled))
    except PermissionError as exc:
        return DENIED, str(exc)
    except OSError as exc:
        return FAILED, str(exc)
    return _confirmed(entry, enabled, name)


def _confirmed(entry, enabled: bool, name: str) -> tuple[str, str]:
    # Read back through the same path the detector uses. A write that reports
    # success and leaves the old state is the one outcome the UI must never
    # present as done.
    confirmed = read_state(entry)
    if confirmed is None or confirmed != enabled:
        return FAILED, "the change could not be verified; refresh or check Task Manager"
    return OK, name


def describe_unsupported(source: str) -> str:
    """Why this item cannot be switched from here. English source strings;
    the UI translates them."""
    if source in ("run_hklm", "run_hklm_wow"):
        return "This is a system-wide entry — changing it needs administrator rights."
    if source == "startup_folder_common":
        return "This is in the shared Startup folder — changing it needs administrator rights."
    if source == "scheduled_task":
        return "This is a scheduled task — Podbye does not change those."
    return "Podbye cannot change this kind of startup entry."
