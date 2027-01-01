"""Which uninstaller, if any, belongs to a folder.

Detection attaches an uninstall command only where the registry entry names an
InstallLocation it walked past. On a real machine that left 97 of 127 program
folders without one, among them Ollama, VS Code and qBittorrent, whose
uninstaller sits in the very folder on screen. The panel then said "remove it
through its own uninstaller" and offered the Recycle Bin.

This answers for the one folder being looked at. Reads the registry; changes
nothing.
"""
from __future__ import annotations

import os
from dataclasses import dataclass

from app.services.uninstaller import split_uninstall_command, uninstaller_is_runnable


@dataclass(frozen=True)
class Entry:
    """One program in Windows' list of installed apps."""

    name: str
    command: str
    scope: str           # "user" | "machine"
    location: str = ""   # normalised InstallLocation, or ""
    exe_dir: str = ""    # normalised folder of the uninstaller
    plain: str = ""      # the name's letters and digits, compared 5,000 times


@dataclass(frozen=True)
class Match:
    """What Windows' list says about a folder.

    *entry* is set only when one uninstaller can be tied to the folder itself.
    *inside* counts the programs registered anywhere under it, so a vendor
    folder holding six of them can say so. *listed* is weaker: something in the
    list is called like the folder. An MSI package such as Tailscale's names no
    location, so its name is the only link there is.
    """

    entry: Entry | None = None
    inside: int = 0
    listed: bool = False


_ENTRIES: list[Entry] | None = None


def _norm(path: str) -> str:
    text = os.path.expandvars((path or "").strip().strip('"')).strip()
    if not text:
        return ""
    return os.path.normpath(text).replace("\\", "/").rstrip("/").lower()


def _plain(name: str) -> str:
    return "".join(ch for ch in name.lower() if ch.isalnum())


def _make(name: str, command: str, scope: str, location: str) -> Entry:
    executable, _args = split_uninstall_command(command)
    # msiexec lives in System32 whatever it removes, so it says nothing about
    # where the program is.
    msi = os.path.basename(executable).lower().startswith("msiexec")
    exe = "" if msi or not os.path.dirname(executable) else _norm(executable)
    # "steam.exe steam://uninstall/322330": the program that runs is a launcher
    # and what goes is something else, so its folder proves nothing.
    link = "://" in command
    return Entry(name, command, scope, _norm(location),
                 exe.rpartition("/")[0] if exe and not link else "",
                 _plain(name))


def _read_registry() -> list[Entry]:
    try:
        import winreg
    except ImportError:
        return []
    key_path = r"Microsoft\Windows\CurrentVersion\Uninstall"
    roots = ((winreg.HKEY_LOCAL_MACHINE, "SOFTWARE\\" + key_path, "machine"),
             (winreg.HKEY_LOCAL_MACHINE, "SOFTWARE\\WOW6432Node\\" + key_path, "machine"),
             (winreg.HKEY_CURRENT_USER, "SOFTWARE\\" + key_path, "user"))
    found = []
    for hive, path, scope in roots:
        try:
            with winreg.OpenKey(hive, path) as key:
                for index in range(winreg.QueryInfoKey(key)[0]):
                    try:
                        with winreg.OpenKey(key, winreg.EnumKey(key, index)) as sub:
                            def value(name):
                                try:
                                    return winreg.QueryValueEx(sub, name)[0]
                                except OSError:
                                    return ""
                            # Hidden pieces of another product, and updates to
                            # one: Windows does not list either as a program.
                            if value("SystemComponent") == 1 or value("ParentKeyName"):
                                continue
                            name = str(value("DisplayName") or "")
                            command = str(value("UninstallString") or "")
                            if name and command:
                                found.append(_make(name, command, scope,
                                                   str(value("InstallLocation") or "")))
                    except OSError:
                        continue
        except OSError:
            continue
    return found


def installed_entries() -> list[Entry]:
    global _ENTRIES
    if _ENTRIES is None:
        _ENTRIES = _read_registry()
    return _ENTRIES


def read_now() -> list[Entry]:
    """Windows' list as it is now, without touching the snapshot others use."""
    return _read_registry()


def reset_cache() -> None:
    """Forget the registry snapshot, e.g. after an uninstaller has run."""
    global _ENTRIES
    _ENTRIES = None


def find_uninstaller(path: str, stored_command: str = "",
                     entries: list[Entry] | None = None) -> Match:
    """The uninstaller that belongs to the folder at *path*.

    Strict on purpose. An uninstaller deeper inside removes something smaller
    than the folder: "Common Files" holds Office's, and offering it there would
    uninstall Office. A command that lives in the folder but whose entry names
    a different location is not this folder's either; that is how every Steam
    game registers steam.exe, and one of them names no location at all.

    *stored_command* is what the scan recorded. It only chooses between several
    entries for this very folder. Taken on its own it would run what Windows no
    longer lists, or lists for another place.
    """
    folder = _norm(path)
    if folder.count("/") < 1:
        return Match()
    entries = installed_entries() if entries is None else entries

    def under(place: str) -> bool:
        return place == folder or place.startswith(folder + "/")

    inside = [e for e in entries if under(e.location) or (not e.location and under(e.exe_dir))]
    exact = [e for e in inside if uninstaller_is_runnable(e.command)
             and (e.location or e.exe_dir) == folder]
    count = len({e.name for e in inside})
    leaf = _plain(folder.rpartition("/")[2])
    # Only entries that name no place: one that does is known to be elsewhere.
    listed = bool(count) or len(leaf) >= 3 and any(
        leaf in e.plain for e in entries if not e.location and not e.exe_dir)
    stored = next((e for e in exact if e.command == stored_command), None)
    if stored or len(exact) == 1:
        return Match(stored or exact[0], count, True)
    return Match(None, count, listed)
