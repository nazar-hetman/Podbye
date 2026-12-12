"""Windows recycling with an explicit recycle-only request and result receipt."""
from __future__ import annotations

import os


def _make_sink(pythoncom, shell):
    from win32com.server.policy import DesignatedWrapPolicy
    from win32com.server.exception import COMException

    class Sink(DesignatedWrapPolicy):
        _com_interfaces_ = [shell.IID_IFileOperationProgressSink]
        _public_methods_ = [
            "StartOperations", "FinishOperations", "PreRenameItem", "PostRenameItem",
            "PreMoveItem", "PostMoveItem", "PreCopyItem", "PostCopyItem",
            "PreDeleteItem", "PostDeleteItem", "PreNewItem", "PostNewItem",
            "UpdateProgress", "ResetTimer", "PauseTimer", "ResumeTimer",
        ]

        def __init__(self):
            self._wrap_(self)
            self.recycled = False
            self.refused = False
            self.hr = None

        def PreDeleteItem(self, flags, item):
            # TSF_DELETE_RECYCLE_IF_POSSIBLE. Raise a COM failure: merely
            # returning an HRESULT as a Python value does not cancel a callback.
            if not flags & 0x80:
                self.refused = True
                raise COMException("Permanent fallback refused", scode=-2147467260)  # E_ABORT

        def PostDeleteItem(self, flags, item, result, recycled_item):
            self.hr = result & 0xFFFFFFFF
            self.recycled = self.hr < 0x80000000 and recycled_item is not None

        def _noop(self, *args):
            pass

        StartOperations = FinishOperations = PreRenameItem = PostRenameItem = _noop
        PreMoveItem = PostMoveItem = PreCopyItem = PostCopyItem = _noop
        PreNewItem = PostNewItem = UpdateProgress = ResetTimer = PauseTimer = ResumeTimer = _noop

    return Sink()


def recycle_one(path: str) -> str | None:
    """No legacy fallback if COM is missing, denied, aborted or unverifiable."""
    initialized = False
    try:
        import pythoncom
        from win32com.shell import shell
        pythoncom.CoInitialize()
        initialized = True
        operation = pythoncom.CoCreateInstance(shell.CLSID_FileOperation, None,
            pythoncom.CLSCTX_INPROC_SERVER, shell.IID_IFileOperation)
        # SILENT, NOCONFIRMATION, NOERRORUI, NO_CONNECTED_ELEMENTS,
        # RECYCLEONDELETE, EARLYFAILURE, ADDUNDORECORD. Never request elevation.
        operation.SetOperationFlags(0x4 | 0x10 | 0x400 | 0x2000 | 0x80000 | 0x100000 | 0x20000000)
        sink = _make_sink(pythoncom, shell)
        wrapped = pythoncom.WrapObject(sink, shell.IID_IFileOperationProgressSink,
                                      pythoncom.IID_IUnknown)
        item = shell.SHCreateItemFromParsingName(os.path.abspath(path), None, shell.IID_IShellItem)
        operation.DeleteItem(item, wrapped)
        result = operation.PerformOperations()
        if sink.hr is not None and sink.hr >= 0x80000000:
            return f"Recycling failed (error 0x{sink.hr:08x})"
        if result or operation.GetAnyOperationsAborted() or sink.refused:
            return "Recycling refused or aborted by Windows"
        if not sink.recycled:
            return "Windows did not confirm an item in the Recycle Bin; recovery is unverified"
        return None
    except Exception as exc:
        if exc.args and isinstance(exc.args[0], int):
            return f"Recycling failed (error 0x{exc.args[0] & 0xFFFFFFFF:08x}): {exc}"
        return str(exc) or "Recycling failed"
    finally:
        if initialized:
            pythoncom.CoUninitialize()
