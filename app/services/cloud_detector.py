"""Cloud-sync path detection.

Pass 1 — Path-based: expand known provider root patterns under %USERPROFILE%.
Pass 2 — Attribute-based: flag any path with FILE_ATTRIBUTE_REPARSE_POINT as a
          cloud placeholder (Files-On-Demand, etc.). Fails safe on any error.

Usage:
    roots = detect_cloud_roots()          # {norm_path: provider_name}
    provider = is_cloud_path(path, roots) # str or None
"""
from __future__ import annotations

import os
import sys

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

def detect_cloud_roots(*, strict=False) -> dict[str, str]:
    """Return {normalized_path: provider_name} for all cloud-sync roots found.

    Cleanup requests strict reads. A missing optional provider is normal.
    """
    if sys.platform != "win32":
        return {}

    roots: dict[str, str] = {}
    for variable in ("OneDrive", "OneDriveConsumer", "OneDriveCommercial"):
        location = os.environ.get(variable, "")
        if location:
            roots[_norm(location)] = "OneDrive"
    # OneDrive account roots may be outside USERPROFILE and differ from the
    # process environment after account setup/change.
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\OneDrive\Accounts") as accounts:
            index = 0
            while True:
                try:
                    name = winreg.EnumKey(accounts, index)
                except OSError as exc:
                    if strict and getattr(exc, "winerror", None) != 259:  # ERROR_NO_MORE_ITEMS
                        raise
                    break
                index += 1
                try:
                    with winreg.OpenKey(accounts, name) as account:
                        location, _ = winreg.QueryValueEx(account, "UserFolder")
                        if isinstance(location, str) and location:
                            roots[_norm(location)] = "OneDrive"
                except FileNotFoundError:
                    continue
                except OSError:
                    if strict:
                        raise
    except FileNotFoundError:
        pass
    except OSError:
        if strict:
            raise
    user_profile = os.environ.get("USERPROFILE", "")
    if not user_profile:
        return roots

    try:
        entries = os.listdir(user_profile)
    except OSError:
        if strict:
            raise
        return roots
    for entry in entries:
        provider = _match_provider(entry)
        if provider:
            full = os.path.join(user_profile, entry)
            if not strict and not os.path.isdir(full):
                continue
            norm = _norm(full)
            roots[norm] = provider

    return roots


def is_cloud_path(path: str, cloud_roots: dict[str, str]) -> str | None:
    """Return a provider whose sync root overlaps the target in either direction.

    Recycling a parent removes the sync root too, so it needs the same
    acknowledgment as recycling the root itself or anything inside it.
    """
    if not cloud_roots:
        return None
    n = _norm(path)
    if not n:
        return None
    for root, provider in cloud_roots.items():
        if root and (n == root or n.startswith(root + "/")
                     or root.startswith(n + "/")):
            return provider
    return None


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
    return os.path.normpath(path).replace("\\", "/").lower().rstrip("/") if path else ""


def _match_provider(entry: str) -> str | None:
    lower = entry.lower()
    for pattern, provider in _CLOUD_PATTERNS:
        if lower == pattern.lower():
            return provider
    if entry.startswith(_ONEDRIVE_BUSINESS_PREFIX):
        return "OneDrive"
    return None
