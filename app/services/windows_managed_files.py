"""Files Windows keeps at a volume's root and holds open while it runs.

pagefile.sys, swapfile.sys and hiberfil.sys are Windows' paging, swap and
hibernation files. A cleanup cannot remove them while Windows runs, and the
way to shrink them is Windows' own settings, so listing one as a 25 GB thing
to review offered a decision that could only fail.

Only the files this Windows is actually using count, not every file with one
of these names: a pagefile.sys at the root of a disk taken from another
computer is that computer's leftover, and removable. So the paging files
come from the registry's list of the ones in use, and the swap and
hibernation files from the system drive, where Windows always puts them.
"""
from __future__ import annotations

import functools
import os

_MEMORY_MANAGEMENT_KEY = (
    r"SYSTEM\CurrentControlSet\Control\Session Manager\Memory Management")

_NAMES = frozenset({"pagefile.sys", "swapfile.sys", "hiberfil.sys"})

# The label for each, as categorize() reports it.
LABELS = {
    "pagefile.sys": "Windows Paging File",
    "swapfile.sys": "Windows Swap File",
    "hiberfil.sys": "Windows Hibernation File",
}


def _norm(path: str) -> str:
    return path.replace("\\", "/").strip().lower().rstrip("/")


def _paging_files_in_use() -> list[str] | None:
    """The paging files Windows is using, or None when that cannot be read."""
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, _MEMORY_MANAGEMENT_KEY) as key:
            value, _kind = winreg.QueryValueEx(key, "ExistingPageFiles")
    except (ImportError, OSError):
        return None
    found = []
    for entry in value if isinstance(value, list) else []:
        path = str(entry).strip()
        if path.startswith("\\??\\"):
            path = path[4:]
        found.append(_norm(path))
    return found


@functools.lru_cache(maxsize=1)
def managed_files() -> frozenset[str]:
    """Normalized paths (lower case, forward slashes) of the files in use."""
    if os.name != "nt":
        return frozenset()
    system_drive = _norm(os.environ.get("SystemDrive") or "C:")
    paths = {f"{system_drive}/swapfile.sys", f"{system_drive}/hiberfil.sys"}
    paging = _paging_files_in_use()
    if paging is None:
        # Unreadable registry: Windows' default, the system drive.
        paging = [f"{system_drive}/pagefile.sys"]
    paths.update(p for p in paging if p.count("/") == 1
                 and p.rsplit("/", 1)[-1] in _NAMES)
    return frozenset(paths)


def is_windows_managed_file(path: str) -> bool:
    """True for a paging, swap or hibernation file this Windows is using.

    Cheap for every other path: only a file at a volume's root with one of
    the three names gets as far as the set lookup.
    """
    norm = _norm(path)
    if not norm.endswith(".sys") or norm.count("/") != 1:
        return False
    return norm.rsplit("/", 1)[-1] in _NAMES and norm in managed_files()
