"""Discover sync locations. A failed check must not look like an empty list."""
from __future__ import annotations

import ntpath
import os
import sys

from app.config.settings_store import _absolute_path
from app.services._sync_roots import registered_folders
from app.services.keep_list import sync_roots

# ── Provider patterns ──────────────────────────────────────────────

_CLOUD_PATTERNS: list[tuple[str, str]] = [
    ("OneDrive",       "OneDrive"),
    ("Dropbox",        "Dropbox"),
    ("Google Drive",   "Google Drive"),
    ("GoogleDrive",    "Google Drive"),
    ("iCloudDrive",    "iCloud"),
    ("Box",            "Box"),
    ("pCloud Drive",   "pCloud"),
    ("Mega",           "MEGA"),
]

_ONEDRIVE_BUSINESS_PREFIX = "OneDrive - "   # OneDrive for Business

# Windows FILE_ATTRIBUTE_REPARSE_POINT
_FILE_ATTR_REPARSE_POINT = 0x400


# ── Detection API ──────────────────────────────────────────────────

def _current_sid():
    import win32api
    import win32security
    token = win32security.OpenProcessToken(win32api.GetCurrentProcess(), 0x0008)
    try:
        sid, _ = win32security.GetTokenInformation(token, win32security.TokenUser)
        return win32security.ConvertSidToStringSid(sid)
    finally:
        token.Close()


def _registry_locations(hive, branch, subkey, value):
    """Absent optional registrations are normal. Access failures propagate."""
    import winreg
    try:
        key = winreg.OpenKey(hive, branch)
    except FileNotFoundError:
        return
    with key:
        for index in range(winreg.QueryInfoKey(key)[0]):
            name = winreg.EnumKey(key, index)
            try:
                with winreg.OpenKey(key, name + subkey) as reg:
                    location, kind = winreg.QueryValueEx(reg, value)
            except FileNotFoundError:
                continue  # e.g. another user's SID or an unconfigured account
            if kind == winreg.REG_EXPAND_SZ:
                location = winreg.ExpandEnvironmentStrings(location)
            yield location


def _registry_roots():
    import winreg
    for path in _registry_locations(winreg.HKEY_CURRENT_USER,
                                    r"Software\Microsoft\OneDrive\Accounts", "", "UserFolder"):
        yield path, "OneDrive"
    branch = r"Software\Microsoft\Windows\CurrentVersion\Explorer\SyncRootManager"
    for path in _registry_locations(winreg.HKEY_LOCAL_MACHINE, branch,
                                    r"\UserSyncRoots", _current_sid()):
        yield path, "Cloud"


def _profile_roots():
    profile = os.environ.get("USERPROFILE")
    if not _absolute_path(profile):
        raise OSError("Windows user profile is unavailable")
    for entry in os.listdir(profile):
        provider = _match_provider(entry)
        if provider:
            # Avoid isdir() silently returning False after an access error.
            yield os.path.join(profile, entry), provider


def detect_cloud_roots() -> dict[str, str]:
    """Return a complete map, or raise OSError if any source is uncertain."""
    roots: dict[str, str] = {}

    def add(path, provider):
        if not _absolute_path(path):
            raise OSError("Invalid sync-root location")
        roots.setdefault(_norm(path), provider)

    if sys.platform == "win32":
        for variable in ("OneDrive", "OneDriveConsumer", "OneDriveCommercial"):
            location = os.environ.get(variable)
            if location:
                add(location, "OneDrive")
        for path, provider in _profile_roots():
            add(path, provider)
        try:
            for path, provider in _registry_roots():
                add(path, provider)
            for path in registered_folders():
                add(path, "Cloud")
        except Exception as exc:
            # pywin32 and WinRT can raise different exception types.
            raise OSError("Cloud-sync locations could not be verified.") from exc
    for path in sync_roots():
        add(path, "Cloud")

    return roots


def cloud_matches(path: str, cloud_roots: dict[str, str]) -> tuple[tuple[str, str], ...]:
    """Bind consent to the actual sync locations, even for two identical providers."""
    if not cloud_roots or not path:
        return ()
    n = _norm(path)
    return tuple(sorted((root, provider) for root, provider in cloud_roots.items()
                        if root and (n == root or n.startswith(root + "/")
                                     or root.startswith(n + "/"))))


def is_cloud_path(path: str, cloud_roots: dict[str, str]) -> str | None:
    """Return a provider whose sync root overlaps the target in either direction.

    Recycling a parent removes the sync root too, so it needs the same
    acknowledgment as recycling the root itself or anything inside it.
    """
    matches = cloud_matches(path, cloud_roots)
    return matches[0][1] if matches else None


def is_cloud_placeholder(path: str) -> bool:
    """True if the file/dir has the reparse-point attribute set (cloud placeholder).

    Fails safe — returns False on any error.
    """
    if sys.platform != "win32":
        return False
    try:
        import ctypes
        attrs = ctypes.windll.kernel32.GetFileAttributesW(path)
        if attrs == 0xFFFFFFFF:
            return False
        return bool(attrs & _FILE_ATTR_REPARSE_POINT)
    except Exception:
        return False


# ── Internal helpers ───────────────────────────────────────────────

def _norm(path: str) -> str:
    if not path:
        return ""
    path = ntpath.normpath(path).replace("\\", "/").lower()
    if path.startswith("//?/unc/"):
        path = "//" + path[8:]
    return path.removeprefix("//?/").rstrip("/")


def _match_provider(entry: str) -> str | None:
    lower = entry.lower()
    for pattern, provider in _CLOUD_PATTERNS:
        if lower == pattern.lower():
            return provider
    if lower.startswith(_ONEDRIVE_BUSINESS_PREFIX.lower()):
        return "OneDrive"
    return None
