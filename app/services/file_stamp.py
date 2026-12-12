"""Read the identity of one filesystem entry, never its descendants.

The directory digest is also the prefix of each child's digest. A scanner can
reuse a parent's observation while enumerating it. Confirmation and execution
start from the volume root again, so a replaced ancestor invalidates the file
even if its own ID still matches. These checks do not lock a path until Shell
uses it and must not be described as atomic.
"""
from __future__ import annotations

import ctypes
import hashlib
import os
import stat
import struct
from contextlib import ExitStack
from ctypes import wintypes

if os.name == "nt":
    import win32api
    import win32con
    import win32file
    import win32security

    _query = ctypes.WinDLL("kernel32", use_last_error=True).GetFileInformationByHandleEx
    _query.argtypes = (wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD)
    _query.restype = wintypes.BOOL
    _set_info = ctypes.WinDLL("kernel32", use_last_error=True).SetFileInformationByHandle
    _set_info.argtypes = _query.argtypes
    _set_info.restype = wintypes.BOOL
    _ERRORS = (OSError, ValueError, win32file.error)
else:
    _ERRORS = (OSError, ValueError)

# FILE_INFO_BY_HANDLE_CLASS and corresponding Win32 structures. The API
# reports time in 100 ns ticks since 1601. Keep that precision in the hash.
_BASIC = (0, struct.Struct("<qqqqI4x"))
_STANDARD = (1, struct.Struct("<qqIBB2x"))
_ID = (18, struct.Struct("<Q16s"))
_CASE = (23, struct.Struct("<I"))
_DISPOSITION = 4  # FileDispositionInfo, one BOOLEAN DeleteFile
_READ_ATTRIBUTES = 0x80
_OPEN_NO_RECALL = 0x00100000
_PLACEHOLDER = 0x1000 | 0x40000 | 0x400000
_ROOT = hashlib.sha256(b"Podbye NTFS observation v1").digest()


def local_ntfs(path: str) -> bool:
    """Only absolute, local drive paths. No UNC, device or stream syntax."""
    if os.name != "nt" or not path:
        return False
    drive, tail = os.path.splitdrive(path)
    if (len(drive) != 2 or not drive[0].isalpha() or not tail.startswith(("\\", "/"))
            or ":" in tail or "\0" in tail):
        return False
    try:
        root = drive + "\\"
        return (win32file.GetDriveType(root) == win32file.DRIVE_FIXED
                and win32api.GetVolumeInformation(root)[4].upper() == "NTFS")
    except _ERRORS:
        return False


def elevation_issue() -> str:
    if os.name != "nt":
        return "disabled"
    try:
        token = win32security.OpenProcessToken(win32api.GetCurrentProcess(), win32con.TOKEN_QUERY)
        try:
            elevated = win32security.GetTokenInformation(token, win32security.TokenElevation)
            kind = win32security.GetTokenInformation(token, win32security.TokenElevationType)
            admins = win32security.CreateWellKnownSid(win32security.WinBuiltinAdministratorsSid)
            if (elevated or kind == win32security.TokenElevationTypeFull
                    or win32security.CheckTokenMembership(None, admins)):
                return "elevated"
            return ""
        finally:
            token.Close()
    except _ERRORS:
        return "disabled"


def _info(handle, layout):
    kind, fields = layout
    buf = ctypes.create_string_buffer(fields.size)
    if not _query(int(handle), kind, buf, fields.size):
        raise ctypes.WinError(ctypes.get_last_error())
    return fields.unpack(buf.raw)


def _open(path: str, access: int, share: int):
    flags = (win32con.FILE_FLAG_BACKUP_SEMANTICS
             | win32file.FILE_FLAG_OPEN_REPARSE_POINT | _OPEN_NO_RECALL)
    return win32file.CreateFile(path, access, share, None, win32con.OPEN_EXISTING, flags, None)


def _attribute_issue(attrs: int) -> str:
    if attrs & _PLACEHOLDER:
        return "placeholder"
    if attrs & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        return "link"
    return ""


def _observe(path: str, parent: bytes, expected=None) -> tuple[bytes | None, str]:
    """Capture one entry. Directory timestamps must not bind its siblings."""
    share = win32con.FILE_SHARE_READ | win32con.FILE_SHARE_WRITE | win32con.FILE_SHARE_DELETE
    handle = _open(path, _READ_ATTRIBUTES, share)
    try:
        return _observe_handle(handle, path, parent, expected)
    finally:
        handle.Close()


def _observe_handle(handle, path, parent, expected=None, *, require_directory=None):
    created, _, written, changed, attrs = _info(handle, _BASIC)
    issue = _attribute_issue(attrs)
    if issue:
        return None, issue
    volume, identity = _info(handle, _ID)
    _, size, links, pending, directory = _info(handle, _STANDARD)
    if (pending or size < 0 or not volume or not any(identity)
            or bool(directory) != bool(attrs & stat.FILE_ATTRIBUTE_DIRECTORY)):
        return None, "unreadable"
    if require_directory is not None and bool(directory) != require_directory:
        return None, "changed"
    if require_directory is False and links != 1:
        return None, "link"
    if directory and _info(handle, _CASE)[0]:
        return None, "case_sensitive"
    # The attributes and identity come from one open object, but the
    # separate queries still need to describe a stable observation.
    created2, _, written2, changed2, attrs2 = _info(handle, _BASIC)
    if attrs != attrs2 or created != created2 or (
            not directory and (written != written2 or changed != changed2)):
        return None, "unstable"
    if not directory and min(created, written, changed) <= 0:
        return None, "unreadable"
    if expected is not None:
        # A directory listing can lag behind an open file. Reject the
        # discrepancy instead of hashing stale display data from scandir.
        if bool(directory) != stat.S_ISDIR(expected.st_mode):
            return None, "unstable"
        if not directory and (size != expected.st_size
                              or (written - 116444736000000000) * 100 != expected.st_mtime_ns):
            return None, "unstable"
    name = os.path.basename(path) or os.path.splitdrive(path)[0].upper()
    encoded = name.encode("utf-16-le", "surrogatepass")
    data = struct.pack("<Q16sII", volume, identity, attrs, len(encoded)) + encoded
    if not directory:
        data += struct.pack("<qqqq", size, created, written, changed)
    return hashlib.sha256(parent + data).digest(), ""


def _ancestors(path: str):
    current = os.path.normpath(path)
    chain = [current]
    while (ancestor := os.path.dirname(current)) != current:
        chain.append(ancestor)
        current = ancestor
    return chain


def _chain(path: str, expected=None) -> tuple[bytes | None, str]:
    if not local_ntfs(path):
        return None, "unsupported_volume"
    chain = _ancestors(path)
    parent = _ROOT
    try:
        for entry in reversed(chain):
            parent, issue = _observe(entry, parent, expected if entry == chain[0] else None)
            if issue:
                return None, issue
    except _ERRORS:
        return None, "unreadable"
    return parent, ""


def path_issue(path: str) -> str:
    return _chain(path)[1]


def file_token(path: str) -> bytes | None:
    return _chain(path)[0]


def _mark_for_deletion(handle):
    delete = ctypes.c_ubyte(1)
    if not _set_info(int(handle), _DISPOSITION, ctypes.byref(delete), ctypes.sizeof(delete)):
        raise ctypes.WinError(ctypes.get_last_error())


def delete_verified(path: str, token: bytes, *, check) -> str:
    """Mark the verified object for deletion only if check() still returns ""."""
    if (not callable(check) or not isinstance(token, bytes) or len(token) != len(_ROOT)
            or not isinstance(path, str) or not path.lower().endswith(".tmp")):
        return "invalid_plan"
    if not local_ntfs(path):
        return "unsupported_volume"
    chain = _ancestors(path)
    if len(chain) < 2:
        return "invalid_plan"
    marked = False
    try:
        with ExitStack() as handles:
            parent = _ROOT
            # Keep each directory open without write/delete sharing through
            # disposition. Reject redirects before descending past them.
            for entry in reversed(chain[1:]):
                directory = _open(entry, _READ_ATTRIBUTES, win32con.FILE_SHARE_READ)
                handles.callback(directory.Close)
                parent, issue = _observe_handle(directory, entry, parent, require_directory=True)
                if issue:
                    return issue
            handle = _open(chain[0], _READ_ATTRIBUTES | win32con.DELETE, 0)
            handles.callback(handle.Close)
            actual, issue = _observe_handle(handle, chain[0], parent, require_directory=False)
            if issue or actual != token:
                return issue or "changed"
            decision = check()
            if not isinstance(decision, str):
                return "invalid_plan"
            if decision:
                return decision
            try:
                _mark_for_deletion(handle)
            except OSError as exc:
                # Keep the native failure distinct from a metadata refusal.
                return str(exc) or "failed"
            marked = True
    except _ERRORS as exc:
        if marked:
            return "unverified"
        return "busy" if getattr(exc, "winerror", None) in (32, 33) else "unreadable"
    return ""


def scan_stamp(path: str, expected, parent: bytes | None = None) -> tuple[str, str]:
    """Hex for JSON. An empty prefix means the parent could not be verified."""
    if parent is None:
        token, issue = _chain(path, expected)
    elif not parent:
        return "", "incomplete_scope"
    else:
        try:
            token, issue = _observe(path, parent, expected)
        except _ERRORS:
            return "", "unreadable"
    return token.hex() if token else "", issue


def has_streams(path: str) -> bool:
    """Additional NTFS data streams disqualify duplicate cleanup."""
    if path_issue(path):
        raise OSError("Cannot verify stream ownership")
    return _extra_streams(path)


def _extra_streams(path):
    try:
        streams = win32file.FindStreams(path)
    except _ERRORS as exc:
        raise OSError("Cannot enumerate NTFS data streams") from exc
    if not streams:
        raise OSError("Missing unnamed data stream")
    return any(name != "::$DATA" for _, name in streams)


def temp_header(path: str) -> tuple[bytes, str]:
    """Check delete access without requesting deletion. Never read a link."""
    if os.name != "nt":
        return b"", "unreadable"
    try:
        handle = _open(path, win32con.GENERIC_READ | win32con.DELETE, 0)
        try:
            attrs = _info(handle, _BASIC)[4]
            if _attribute_issue(attrs) or attrs & stat.FILE_ATTRIBUTE_DIRECTORY:
                return b"", "unreadable"
            _, data = win32file.ReadFile(handle, 16)
            return data, ""
        finally:
            handle.Close()
    except _ERRORS as exc:
        return b"", "busy" if getattr(exc, "winerror", None) == 32 else "unreadable"


def cache_header(path: str):
    """Read a single-link cache file without allowing a concurrent writer."""
    parent = file_token(os.path.dirname(path))
    if not parent:
        raise OSError("Unverified parent")
    try:
        handle = _open(path, win32con.GENERIC_READ | win32con.DELETE, win32con.FILE_SHARE_READ)
        try:
            token, issue = _observe_handle(handle, path, parent, require_directory=False)
            if issue or not token:
                raise ValueError(issue or "unreadable")
            size = _info(handle, _STANDARD)[1]
            if _extra_streams(path):
                raise ValueError("streams")
            _, data = win32file.ReadFile(handle, 32)
            return token, data, size
        finally:
            handle.Close()
    except _ERRORS as exc:
        raise ValueError("busy" if getattr(exc, "winerror", None) == 32 else "unreadable") from exc
