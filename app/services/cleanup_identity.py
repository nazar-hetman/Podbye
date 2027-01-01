"""Windows identity checks shared by preparation and permanent cleanup."""
from __future__ import annotations

import hashlib
import os
import stat
from contextlib import contextmanager


def identity(info):
    # Directory mtimes change as approved children are removed.
    return (info.st_dev, info.st_ino, stat.S_IFMT(info.st_mode),
            getattr(info, "st_birthtime_ns", info.st_ctime_ns))


def ancestors(path):
    current = os.path.dirname(os.path.abspath(path))
    while True:
        info = os.lstat(current)
        if not stat.S_ISDIR(info.st_mode) or getattr(info, "st_reparse_tag", 0) & 0x20000000:
            raise OSError("Cleanup ancestor changed")
        yield current, identity(info)
        parent = os.path.dirname(current)
        if parent == current:
            return
        current = parent


def parent_stamp(path):
    """Bind a file to its complete chain of containing directories."""
    return chain_stamp(tuple(ancestors(path)))


def chain_stamp(chain):
    """parent_stamp of an ancestor chain: (path, identity) pairs, nearest first."""
    # The root of an exFAT or FAT32 drive has no file ID. Its volume names it,
    # and no other folder can take its place; every folder below needs one.
    if any(not item[1] and os.path.dirname(path) != path for path, item in chain):
        return b""
    return hashlib.sha256(repr(chain).encode("utf-8", "surrogatepass")).digest()


def directory_chain(directory, info, parent_chain=None):
    """The chain parent_stamp() reads for a file in *directory*, or None.

    *info* is the directory's own lstat. Given the chain its parent folder
    had when the scan reached it, the scan extends that chain by this one
    folder instead of re-reading every ancestor: one lstat per folder instead
    of one per level, which was most of the scanner's added cost on deep
    trees. The value is the same tuple ancestors() yields.

    An ancestor read earlier can only make the stamp stricter: if a folder
    above was replaced in between, the stamp records the folder the scan
    actually walked, and the cleanup-time check, which re-reads the whole live
    chain, refuses the file.
    """
    head = os.path.dirname(os.path.abspath(os.path.join(directory, "_")))
    if parent_chain and info is not None and head != parent_chain[0][0] \
            and os.path.dirname(head) == parent_chain[0][0]:
        if not stat.S_ISDIR(info.st_mode) or getattr(info, "st_reparse_tag", 0) & 0x20000000:
            return None
        return ((head, identity(info)),) + parent_chain
    try:
        return tuple(ancestors(os.path.join(directory, "_")))
    except OSError:
        return None


# One bit, two meanings. Listing a folder, Windows sets it for a cloud file that
# is fetched when opened (FILE_ATTRIBUTE_RECALL_ON_OPEN). Asked about the file
# itself, it sets it for some files with extended attributes (FILE_ATTRIBUTE_EA):
# over half of the files in System32, and drivers. The scan reads listings and
# cleanup reads files, so a stamp that included the bit never matched there.
EXTENDED_ATTRIBUTES_BIT = 0x40000


def file_stamp(info, parent, change, file_id=None):
    file_id = info.st_ino if file_id is None else file_id
    if not parent or not file_id or not stat.S_ISREG(info.st_mode):
        return b""
    fields = (file_id, getattr(info, "st_birthtime_ns", info.st_ctime_ns),
              change, info.st_size, info.st_mtime_ns,
              getattr(info, "st_file_attributes", 0) & ~EXTENDED_ATTRIBUTES_BIT)
    return hashlib.sha256(parent + repr(fields).encode("ascii")).digest()


def _check_handle(fd, expected):
    live = os.fstat(fd)
    if (not live.st_ino or identity(live) != identity(expected)
            or live.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise OSError("Cleanup scope changed. Scan again.")
    if stat.S_ISREG(expected.st_mode) and (
            live.st_size, live.st_mtime_ns, live.st_nlink) != (
            expected.st_size, expected.st_mtime_ns, expected.st_nlink):
        raise OSError("Cleanup scope changed. Scan again.")


def _named_data(handle, path):
    import pywintypes
    import win32api
    import win32file

    try:
        streams = win32file.GetFileInformationByHandleEx(handle, win32file.FileStreamInfo)
    except pywintypes.error:
        volume = win32file.GetVolumePathName(path)
        if win32api.GetVolumeInformation(volume)[3] & 0x40000:  # FILE_NAMED_STREAMS
            raise
        return False
    return any(stream["StreamName"] != "::$DATA" for stream in streams)


@contextmanager
def checked_handle(path, expected, *, deleting=False, check_streams=False):
    """Deny conflicting writes or renames while a verified file is in use."""
    import msvcrt
    import pywintypes
    import win32con
    import win32file

    try:
        # An attributes-only open does not prevent another process writing
        # the keeper. Request data access to participate in share checks.
        access = win32con.DELETE if deleting else win32con.GENERIC_READ
        handle = win32file.CreateFile(
            path, access | 0x80,  # FILE_READ_ATTRIBUTES
            0 if deleting else win32con.FILE_SHARE_READ, None, win32con.OPEN_EXISTING,
            win32file.FILE_FLAG_OPEN_REPARSE_POINT | win32con.FILE_FLAG_BACKUP_SEMANTICS, None)
        # fstat preserves the full file ID, volume serial and sub-millisecond
        # timestamps on the same scale as Python's scan-time lstat.
        raw = handle.Detach()
        try:
            fd = msvcrt.open_osfhandle(raw, os.O_RDONLY | os.O_BINARY)
        except BaseException:
            win32file.CloseHandle(raw)
            raise
        try:
            _check_handle(fd, expected)
            if check_streams and _named_data(raw, path):
                raise NamedDataError("Unreviewed named stream")
            yield raw, fd
        finally:
            os.close(fd)  # the descriptor owns raw
    except pywintypes.error as exc:
        raise OSError(None, exc.strerror, path, exc.winerror) from exc


class NamedDataError(OSError):
    pass


def remove_verified(path, expected, authorize, *, check_streams=False, change=None):
    """Verify and mark the same object for deletion, with no path-based fallback."""
    import win32file

    if stat.S_ISDIR(expected.st_mode):
        # scandir needs a separate read handle, incompatible with the
        # exclusive disposition handle. Windows checks emptiness again
        # atomically at disposition. Never recurse or retry by name.
        with os.scandir(path) as children:
            if next(children, None) is not None:
                raise OSError("A directory still contains unremoved items. Scan again.")
    with checked_handle(path, expected, deleting=True) as (raw, fd):
        authorize()
        _check_handle(fd, expected)
        if check_streams and _named_data(raw, path):
            raise NamedDataError("Unreviewed named stream")
        if change is not None:
            from app.services.windows_file_metadata import handle_change_time
            if handle_change_time(raw) != change:
                raise OSError("Cleanup scope changed. Scan again.")
        win32file.SetFileInformationByHandle(raw, win32file.FileDispositionInfo, True)
