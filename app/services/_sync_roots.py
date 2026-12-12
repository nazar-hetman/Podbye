"""Read registered Windows sync folders through the standard WinRT ABI.

Only the desktop interfaces in windows.storage.provider.h and windows.storage.h
are needed. Keep COM ownership here; no WinRT object crosses thread boundaries.
"""
from __future__ import annotations

import ctypes as ct
from contextlib import ExitStack
from uuid import UUID

_MANAGER = "Windows.Storage.Provider.StorageProviderSyncRootManager"
_STATICS = UUID("3e99fbbf-8fe3-4b40-abc7-f6fc3d74c98e").bytes_le
_ITEM = UUID("4207a996-ca2f-42f7-bde8-8b10457a7f30").bytes_le
_PTR = ct.c_void_p


def _check(hr):
    if hr < 0:
        raise OSError(f"Windows sync-root query failed (0x{hr & 0xffffffff:08x})")


def _method(obj, slot, *types):
    vtable = ct.cast(obj, ct.POINTER(ct.POINTER(_PTR)))[0]
    return ct.WINFUNCTYPE(ct.c_long, _PTR, *types)(vtable[slot])


def _interface(stack, call, *args):
    obj = _PTR()
    _check(call(*args, ct.byref(obj)))
    if not obj:
        raise OSError("Windows returned an incomplete sync-root registration")
    stack.callback(_method(obj, 2), obj)  # IUnknown.Release
    return obj


def registered_folders() -> list[str]:
    api = ct.WinDLL("combase")
    get_string = api.WindowsGetStringRawBuffer
    get_string.restype = _PTR
    api.RoUninitialize.restype = None
    paths = []
    with ExitStack() as stack:
        hr = api.RoInitialize(1)  # worker MTA, or reuse the UI's STA
        if hr == -2147417850:  # RPC_E_CHANGED_MODE
            hr = api.RoInitialize(0)
        _check(hr)
        stack.callback(api.RoUninitialize)
        name = _PTR()
        _check(api.WindowsCreateString(_MANAGER, len(_MANAGER), ct.byref(name)))
        stack.callback(api.WindowsDeleteString, name)
        manager = _interface(stack, api.RoGetActivationFactory, name, _STATICS)
        # IStorageProviderSyncRootManagerStatics.GetCurrentSyncRoots
        view = _interface(stack, _method(manager, 10, _PTR), manager)
        size = ct.c_uint32()
        _check(_method(view, 7, _PTR)(view, ct.byref(size)))  # IVectorView.Size
        for index in range(size.value):
            with ExitStack() as row:
                info = _interface(row, _method(view, 6, ct.c_uint32, _PTR), view, index)
                # IStorageProviderSyncRootInfo.Path is an IStorageFolder.
                folder = _interface(row, _method(info, 10, _PTR), info)
                item = _interface(row, _method(folder, 0, ct.c_char_p, _PTR), folder, _ITEM)
                value = _PTR()
                _check(_method(item, 12, _PTR)(item, ct.byref(value)))  # IStorageItem.Path
                row.callback(api.WindowsDeleteString, value)
                length = ct.c_uint32()
                buf = get_string(value, ct.byref(length))
                if not buf or not length.value:
                    raise OSError("Missing registered sync-folder path")
                paths.append(ct.wstring_at(buf, length.value))
    return paths
