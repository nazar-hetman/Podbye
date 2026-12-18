"""Raw Windows file metadata. No file contents or cloud data are read."""
from __future__ import annotations

import ctypes
import os
import struct
import threading

import pywintypes
import win32con
import win32file

_query = ctypes.WinDLL("kernel32", use_last_error=True).GetFileInformationByHandleEx
_query.argtypes = (ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32)
_query.restype = ctypes.c_int
# FILE_ID_EXTD_DIR_INFO, up to the variable-length UTF-16 file name.
_HEADER = struct.Struct("<II6q4I16s")
_FLAGS = win32file.FILE_FLAG_OPEN_REPARSE_POINT | win32file.FILE_FLAG_BACKUP_SEMANTICS
_EPOCH = 116444736000000000


_buffers = threading.local()


def directory_metadata(directory, cancelled):
    """Optional serial scan accelerator. Bound memory even for very wide trees.

    Return name -> (file ID, creation ns, write ns, size, attributes, change ticks).
    An unsupported query or cache miss uses the individual file path instead.
    """
    result = {}
    try:
        handle = win32file.CreateFile(directory, 1, 7, None, win32con.OPEN_EXISTING, _FLAGS, None)
        try:
            # One buffer per thread, read in place: a fresh zeroed 64 KB
            # buffer and a full copy of it for every folder cost more than
            # parsing the few entries most folders hold.
            data = getattr(_buffers, "data", None)
            if data is None:
                data = _buffers.data = ctypes.create_string_buffer(65536)
            block = memoryview(data).cast("B")
            while len(result) < 32768 and not cancelled():
                if not _query(int(handle), 19, data, len(data)):  # FileIdExtdDirectoryInfo
                    break
                offset = 0
                while True:
                    (step, _, birth, _, write, change, size, _, attrs, length,
                     _, _, file_id) = _HEADER.unpack_from(block, offset)
                    start = offset + _HEADER.size
                    end = start + length
                    if not length or length % 2 or end > len(block):
                        return {}
                    if not attrs & win32con.FILE_ATTRIBUTE_DIRECTORY:
                        name = bytes(block[start:end]).decode("utf-16-le", "surrogatepass")
                        result[name] = (int.from_bytes(file_id, "little"),
                                        (birth - _EPOCH) * 100, (write - _EPOCH) * 100,
                                        size, attrs, change)
                    if not step:
                        break
                    if offset + step < end:
                        return {}
                    offset += step
        finally:
            handle.Close()
    except (pywintypes.error, OSError, struct.error):
        return {}
    return result


def handle_change_time(handle):
    # FILE_BASIC_INFO contains four 64-bit times. Python st_ctime on Windows
    # historically means creation, not ChangeTime. Preserve 100 ns precision.
    data = ctypes.create_string_buffer(40)
    if not _query(int(handle), 0, data, len(data)):
        raise ctypes.WinError(ctypes.get_last_error())
    return struct.unpack_from("<q", data, 24)[0]


def file_change_time(path):
    try:
        handle = win32file.CreateFile(os.fspath(path), 0x80, 7, None, win32con.OPEN_EXISTING,
                                     _FLAGS, None)
        try:
            return handle_change_time(handle)
        finally:
            handle.Close()
    except pywintypes.error as exc:
        raise OSError(None, exc.strerror, path, exc.winerror) from exc
