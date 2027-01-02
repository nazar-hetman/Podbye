"""Query and empty the Windows Recycle Bin.

Podbye sends cleanup to the Recycle Bin by default. Moving a file to the
Recycle Bin on the same volume is a rename: **not one byte of disk space is
freed until the bin is emptied.** Emptying the bin is irreversible.

The Recycle Bin state must be visible: otherwise users can repeat Quick Cleanup
without realizing that the space is still sitting in `$Recycle.Bin`.

Emptying stays the user's own explicit decision, which is why this module only
reports by default.
"""
from __future__ import annotations

import ctypes


class _SHQUERYRBINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", ctypes.c_ulong),
        ("i64Size", ctypes.c_longlong),
        ("i64NumItems", ctypes.c_longlong),
    ]


# SHEmptyRecycleBin flags: no confirmation dialog, no progress UI, no sound.
# Podbye asks for confirmation itself, in its own language and styling.
SHERB_NOCONFIRMATION = 0x01
SHERB_NOPROGRESSUI = 0x02
SHERB_NOSOUND = 0x04


def recycle_bin_status(drive: str | None = None) -> tuple[int, int]:
    """``(bytes, item_count)`` currently held in the Recycle Bin.

    *drive* limits the query to one volume (e.g. ``"C:\\"``); None covers all.
    Returns ``(0, 0)`` when the API is unavailable — a missing number must
    never be reported as "you have space to reclaim".
    """
    info = _SHQUERYRBINFO()
    info.cbSize = ctypes.sizeof(info)
    try:
        result = ctypes.windll.shell32.SHQueryRecycleBinW(drive, ctypes.byref(info))
    except (AttributeError, OSError):
        return 0, 0
    if result != 0:                      # S_OK is 0
        return 0, 0
    return int(info.i64Size), int(info.i64NumItems)


def empty_recycle_bin(drive: str | None = None) -> tuple[bool, str]:
    """Empty the bin. Returns ``(ok, message)``.

    The caller must first confirm that the entire bin will be permanently emptied.
    """
    from app.i18n import tr

    flags = SHERB_NOCONFIRMATION | SHERB_NOPROGRESSUI | SHERB_NOSOUND
    try:
        result = ctypes.windll.shell32.SHEmptyRecycleBinW(None, drive, flags)
    except (AttributeError, OSError) as exc:
        return False, tr("Could not empty the Recycle Bin: {error}", error=str(exc))
    # S_OK, or "already empty" — both mean there is nothing left to do.
    if result in (0, 0x8003_0000 - 0x100000000):
        return True, tr("Recycle Bin emptied.")
    if result == 0:
        return True, tr("Recycle Bin emptied.")
    return False, tr("Windows could not empty the Recycle Bin (error {code}).",
                     code=result)


# ── Will this item actually reach the bin? ────────────────────────
#
# The modern operation requests recycling and refuses permanent-delete
# callbacks. This preflight additionally avoids asking Windows to perform an
# operation when the per-volume policy is disabled, too small or unknown.

_BITBUCKET = r"Software\Microsoft\Windows\CurrentVersion\Explorer\BitBucket\Volume"


class RecyclePolicy:
    """What the Recycle Bin will do with an item on one volume.

    ``max_bytes`` and ``nuke_on_delete`` are None when the policy could not be
    read. Unknown is not the same as unlimited, and callers are expected to
    say so rather than assume the item is safe.
    """

    __slots__ = ("nuke_on_delete", "max_bytes")

    def __init__(self, nuke_on_delete=None, max_bytes=None):
        self.nuke_on_delete = nuke_on_delete
        self.max_bytes = max_bytes

    @property
    def known(self) -> bool:
        return self.nuke_on_delete is not None and self.max_bytes is not None

    def refuses(self, size_bytes: int) -> str:
        """Why an item of *size_bytes* would not reach the bin, or ""."""
        if self.nuke_on_delete:
            return "bin_disabled"
        if self.max_bytes is not None and size_bytes > self.max_bytes:
            return "too_large"
        if not self.known:
            return "policy_unknown"
        return ""


# ── Which drives have a Recycle Bin Podbye can check ──────────────
#
# Windows keeps a bin on every local fixed drive, whatever its file system:
# a USB disk formatted exFAT has one. Memory sticks and network drives have
# none, and there Windows deletes for good.
#
# Podbye confirms each recycle. On NTFS the file ID it checked survives the
# move into $Recycle.Bin. exFAT and FAT32 derive that ID from where the
# directory entry sits, so it changes; there the confirmation is the record
# Windows writes beside the recycled file, which names the original path and
# size. ReFS is confirmed the same way, because whether its IDs survive has
# not been checked on real hardware. A file system that is not on the list, or
# cannot be read, is refused: unknown is not the same as supported.
FILE_ID_SURVIVES = frozenset({"NTFS"})
QUALIFIED_FILESYSTEMS = FILE_ID_SURVIVES | {"EXFAT", "FAT32", "FAT", "REFS"}

# Windows keeps two dates for a file: the one programs see and can set, and the
# time of the last change, which they cannot. exFAT and FAT have only the first.
# There a file edited after the scan looks untouched if the edit kept its size
# and put its date back (encrypted containers do that), so the confirmation
# says it. tools/qualify_volume.py checks this on real disks.
NO_CHANGE_TIME = frozenset({"EXFAT", "FAT32", "FAT"})


# File system by volume, keyed by the st_dev of a file on it. Cleanup asks for
# every file it recycles, and finding the volume of a path
# (GetVolumePathNameW) cost 2.3 ms each time, a third of the per-file check.
# A volume's file system cannot change without reformatting, which gives the
# volume a new serial number, so a verified entry never goes stale.
_FILESYSTEM_BY_VOLUME: dict[int, str] = {}


def volume_filesystem(path: str) -> str:
    """File system name (e.g. ``"NTFS"``) of the volume holding *path*, or ""."""
    import os

    try:
        target = os.path.abspath(path)
        try:
            volume = os.lstat(target).st_dev
        except OSError:
            volume = 0
        if volume and volume in _FILESYSTEM_BY_VOLUME:
            return _FILESYSTEM_BY_VOLUME[volume]
        root = ctypes.create_unicode_buffer(max(len(target) + 2, 261))
        if not ctypes.windll.kernel32.GetVolumePathNameW(
                ctypes.c_wchar_p(target), root, len(root)):
            return ""
        name = ctypes.create_unicode_buffer(64)
        serial = ctypes.c_uint32()
        if not ctypes.windll.kernel32.GetVolumeInformationW(
                ctypes.c_wchar_p(root.value), None, 0, ctypes.byref(serial), None, None,
                name, len(name)):
            return ""
    except Exception:
        return ""
    # Remembered only when the volume queried is the one the file is on.
    if name.value and volume and serial.value == volume & 0xFFFFFFFF:
        _FILESYSTEM_BY_VOLUME[volume] = name.value
    return name.value or ""


# GetDriveTypeW: removable, network and optical drives have no Recycle Bin.
_WITHOUT_A_BIN = frozenset({2, 4, 5})
_KIND_BY_VOLUME: dict[int, int] = {}


def drive_kind(path: str) -> int:
    """GetDriveTypeW for the drive holding *path*; 0 when it cannot be read."""
    import os

    target = os.path.abspath(path)
    try:
        volume = os.lstat(target).st_dev
    except OSError:
        volume = 0
    if volume in _KIND_BY_VOLUME:
        return _KIND_BY_VOLUME[volume]
    try:
        from app.services.drives import volume_root
        kind = int(ctypes.windll.kernel32.GetDriveTypeW(ctypes.c_wchar_p(volume_root(target))))
    except Exception:
        return 0
    if volume:
        _KIND_BY_VOLUME[volume] = kind
    return kind


def filesystem_refusal(path: str) -> str:
    """Why the drive holding *path* cannot recycle at all, or "".

    "no_recycle_bin" where Windows has none, "filesystem_unsupported" where
    Podbye could not confirm what Windows did.
    """
    if drive_kind(path) in _WITHOUT_A_BIN:
        return "no_recycle_bin"
    if volume_filesystem(path).upper() in QUALIFIED_FILESYSTEMS:
        return ""
    return "filesystem_unsupported"


def quiet_edit_note(paths) -> str:
    """What the confirmation says about drives without a time of last change, or ""."""
    import os
    from app.i18n import tr
    one_each = {os.path.splitdrive(os.path.abspath(path))[0].upper(): path for path in paths}
    return "\n".join(
        tr("{drive} uses {filesystem}. There Podbye can't notice a file edited after the scan "
           "if its size and date stayed the same, as with some encrypted containers.",
           drive=drive, filesystem=filesystem)
        for drive, path in sorted(one_each.items())
        if (filesystem := volume_filesystem(path)).upper() in NO_CHANGE_TIME)


def file_id_survives(path: str) -> bool:
    """True where a recycled file keeps the ID it had before the move."""
    return volume_filesystem(path).upper() in FILE_ID_SURVIVES


def _volume_guid(path: str) -> str:
    """``{guid}`` of the volume holding *path*, or ""."""
    import os

    drive = os.path.splitdrive(os.path.abspath(path))[0]
    if not drive:
        return ""
    buf = ctypes.create_unicode_buffer(64)
    try:
        ok = ctypes.windll.kernel32.GetVolumeNameForVolumeMountPointW(
            ctypes.c_wchar_p(drive + "\\"), buf, len(buf))
    except Exception:
        return ""
    if not ok:
        return ""
    name = buf.value or ""          # \?\Volume{guid}\
    start, end = name.find("{"), name.find("}")
    return name[start:end + 1] if start != -1 and end != -1 else ""


def recycle_bin_policy(path: str) -> RecyclePolicy:
    """Read the Recycle Bin settings for the volume holding *path*.

    Returns an all-unknown policy rather than raising. The cleanup boundary
    refuses unknown policies and explains how to configure a verifiable quota.
    """
    guid = _volume_guid(path)
    if not guid:
        return RecyclePolicy()
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _BITBUCKET + "\\" + guid) as key:
            nuke = max_mb = None
            try:
                value, kind = winreg.QueryValueEx(key, "NukeOnDelete")
                if kind == winreg.REG_DWORD and value in (0, 1):
                    nuke = bool(value)
            except OSError:
                pass
            try:
                value, kind = winreg.QueryValueEx(key, "MaxCapacity")
                # winreg exposes the managed (-1) sentinel as an unsigned DWORD.
                if kind == winreg.REG_DWORD and isinstance(value, int) and 0 <= value < 0xffffffff:
                    max_mb = value
            except OSError:
                pass
    except OSError:
        return RecyclePolicy()
    max_bytes = max_mb * 1024 * 1024 if max_mb is not None else None
    return RecyclePolicy(nuke_on_delete=nuke, max_bytes=max_bytes)
