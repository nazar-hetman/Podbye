"""Drive / volume awareness — thin helpers over psutil with a stdlib fallback.

psutil is an optional dependency. When it is missing, capacity readouts still
work via the standard library (``shutil.disk_usage``) and the volume-isolation
check still works via ``os.stat().st_dev``; only the drive *type* label
(Fixed / Removable / Network / Optical) degrades to "Unknown".
"""
from __future__ import annotations

import os
import shutil
from dataclasses import dataclass

try:
    import psutil  # type: ignore
    HAVE_PSUTIL = True
except Exception:  # pragma: no cover - only when psutil is not installed
    psutil = None  # type: ignore
    HAVE_PSUTIL = False


@dataclass
class DriveInfo:
    """Capacity + type summary for one mounted volume."""

    mountpoint: str          # e.g. "C:\\"
    device: str              # e.g. "C:\\"
    fstype: str              # e.g. "NTFS"
    kind: str                # Fixed | Removable | Network | Optical | Unknown
    total: int               # bytes
    used: int                # bytes
    free: int                # bytes
    place: str = ""          # as slow_kind() says; only space_of() fills it in

    @property
    def percent_used(self) -> float:
        return (self.used / self.total * 100.0) if self.total else 0.0


def _classify(opts: str, fstype: str) -> str:
    """Map a psutil partition's opts/fstype to a human drive-type label."""
    o = (opts or "").lower()
    if "cdrom" in o or (fstype or "").lower() in {"cdfs", "udf"}:
        return "Optical"
    if "removable" in o:
        return "Removable"
    if "remote" in o or "network" in o:
        return "Network"
    if "fixed" in o:
        return "Fixed"
    return "Unknown"


def disk_usage(path: str) -> tuple[int, int, int]:
    """(total, used, free) bytes for the volume holding *path*. Stdlib-only."""
    try:
        u = shutil.disk_usage(path)
        return u.total, u.used, u.free
    except OSError:
        return 0, 0, 0


def same_volume(a: str, b: str) -> bool:
    """True if both paths live on the same volume (compares st_dev).

    Fail-open: on a stat error this returns True so callers never prune a
    branch just because one stat failed.
    """
    try:
        return os.stat(a).st_dev == os.stat(b).st_dev
    except OSError:
        return True


def _match_partition(path: str):
    """Return the psutil partition whose mountpoint best matches *path*."""
    if not HAVE_PSUTIL:
        return None
    try:
        target = os.path.abspath(path).lower()
        best, best_len = None, -1
        for part in psutil.disk_partitions(all=False):
            mp = part.mountpoint
            if target.startswith(mp.lower()) and len(mp) > best_len:
                best, best_len = part, len(mp)
        return best
    except Exception:
        return None


def drive_kind(path: str) -> str:
    """Best-effort drive type for the volume holding *path* ("Unknown" w/o psutil)."""
    part = _match_partition(path)
    return _classify(part.opts, part.fstype) if part is not None else "Unknown"


def summarize(path: str) -> DriveInfo | None:
    """Capacity + type summary for the volume holding *path*, or None if unknown."""
    total, used, free = disk_usage(path)
    if not total:
        return None
    part = _match_partition(path)
    if part is not None:
        mp, fstype, kind = part.mountpoint, part.fstype, _classify(part.opts, part.fstype)
    else:
        mp = (os.path.splitdrive(os.path.abspath(path))[0] + os.sep) or os.path.abspath(path)
        fstype, kind = "", "Unknown"
    return DriveInfo(mountpoint=mp, device=mp, fstype=fstype, kind=kind,
                     total=total, used=used, free=free)


def list_drives() -> list[DriveInfo]:
    """All mounted drives with type + capacity. Empty list when psutil is absent."""
    if not HAVE_PSUTIL:
        return []
    out: list[DriveInfo] = []
    try:
        for part in psutil.disk_partitions(all=False):
            total, used, free = disk_usage(part.mountpoint)
            if not total:
                continue
            out.append(DriveInfo(
                mountpoint=part.mountpoint, device=part.device,
                fstype=part.fstype, kind=_classify(part.opts, part.fstype),
                total=total, used=used, free=free,
            ))
    except Exception:
        pass
    return out


# ── drives that are only read in full when asked ──────────────────

_REMOVABLE, _FIXED, _REMOTE, _OPTICAL = 2, 3, 4, 5      # GetDriveTypeW
_KIND = {_REMOVABLE: "Removable", _FIXED: "Fixed", _REMOTE: "Network", 6: "RAM disk"}
_BUS_KIND = {4: "usb", 7: "usb", 9: "network", 12: "card", 13: "card"}


def drive_roots() -> list[str]:
    """The root of every drive letter in use. Asks none of the drives anything,
    so it cannot be held up by one."""
    try:
        import ctypes
        letters = ctypes.windll.kernel32.GetLogicalDrives()
    except (AttributeError, OSError):
        return []
    return [f"{chr(65 + i)}:\\" for i in range(26) if letters >> i & 1]


def _drive_type(root: str) -> int:
    import ctypes
    return ctypes.windll.kernel32.GetDriveTypeW(ctypes.c_wchar_p(root))


def _no_message_boxes() -> None:
    """Windows may answer a question about an empty card reader with "There is
    no disk in the drive", in a box of its own. On this thread it gets an error."""
    import ctypes
    ctypes.windll.kernel32.SetThreadErrorMode(0x8001, None)


def space_of(root: str) -> DriveInfo | None:
    """Free and used space of the drive at *root*. Can take as long as the drive
    does, and for a network drive that is gone up to a minute: not for the UI thread.

    None when there is nothing to tell: no card in the reader, a drive that
    BitLocker keeps locked, a network drive out of reach, a disc (always full).
    """
    try:
        _no_message_boxes()
        kind = _KIND.get(_drive_type(root))
    except (AttributeError, OSError):
        return None
    if kind is None or (kind == "Removable" and root[:1].upper() in "AB"):
        return None                                     # A: and B: are floppy drives
    total, _used, free = disk_usage(root)
    if not total:
        return None
    # With a quota the total is this user's and the free space everybody's.
    free = min(free, total)
    # A USB disk calls itself a fixed one, so the kind alone would hide it.
    return DriveInfo(mountpoint=root, device=root, fstype="", kind=kind,
                     total=total, used=total - free, free=free, place=slow_kind(root))


def confirmed_volume(path: str) -> str:
    """The root of the volume holding *path* as Windows gives it, or "" when it
    does not say: the drive is not there, or the path names none."""
    try:
        import ctypes
        buffer = ctypes.create_unicode_buffer(1024)
        if ctypes.windll.kernel32.GetVolumePathNameW(path, buffer, len(buffer)):
            return buffer.value
    except (AttributeError, OSError, ValueError):
        pass
    return ""


def volume_root(path: str) -> str:
    """The root of the volume holding *path*: "F:\\", a share, or the folder a
    drive is mounted in."""
    return (confirmed_volume(path)
            or os.path.splitdrive(os.path.abspath(path))[0] + os.sep)


def _bus_type(root: str) -> int | None:
    """How the disk under *root* is connected (STORAGE_BUS_TYPE), or None.

    Windows calls a USB disk "Fixed" as soon as it is not a memory stick, so
    the drive type alone let a 1 TB USB disk pass for an internal one. The
    question needs no rights and reads nothing from the disk.
    """
    import ctypes
    from ctypes import wintypes
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    name = ctypes.create_unicode_buffer(64)
    if not kernel.GetVolumeNameForVolumeMountPointW(
            ctypes.c_wchar_p(root), name, len(name)):
        return None
    kernel.CreateFileW.restype = wintypes.HANDLE
    kernel.CreateFileW.argtypes = [
        wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
        wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    kernel.DeviceIoControl.argtypes = [
        wintypes.HANDLE, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD,
        wintypes.LPVOID, wintypes.DWORD, wintypes.LPVOID, wintypes.LPVOID]
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel.CreateFileW(name.value.rstrip("\\"), 0, 3, None, 3, 0, None)
    if handle in (None, wintypes.HANDLE(-1).value):
        return None
    try:
        query = (wintypes.DWORD * 3)(0, 0, 0)       # StorageDeviceProperty
        answer = ctypes.create_string_buffer(1024)
        got = wintypes.DWORD()
        if not kernel.DeviceIoControl(handle, 0x2D1400, query, ctypes.sizeof(query),
                                      answer, len(answer), ctypes.byref(got), None):
            return None
        return int.from_bytes(answer.raw[28:32], "little") if got.value >= 32 else None
    finally:
        kernel.CloseHandle(handle)


def slow_kind(root: str) -> str:
    """Why the drive at *root* should not be read in full unasked, or "".

    "usb", "card", "removable", "network", "optical", or "unknown" for a drive
    Windows would not describe: asking costs a click, guessing wrong costs hours.
    """
    if os.name != "nt":
        return ""
    if root.startswith("\\\\") or root.startswith("//"):
        return "network"
    try:
        import ctypes
        kind = ctypes.windll.kernel32.GetDriveTypeW(ctypes.c_wchar_p(root))
        if kind == _REMOTE:
            return "network"
        if kind == _OPTICAL:
            return "optical"
        bus = _bus_type(root)
    except (AttributeError, OSError, ValueError):
        return "unknown"
    if bus in _BUS_KIND:
        return _BUS_KIND[bus]
    if kind == _REMOVABLE:
        return "removable"
    return "" if bus is not None and kind in (_FIXED, 6) else "unknown"
