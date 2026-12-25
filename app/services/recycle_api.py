"""Windows recycling with an explicit recycle-only request and result receipt."""
from __future__ import annotations

import os
import stat
import struct
from dataclasses import dataclass, field


class _CodedStr(str):
    """A string that also carries the numeric Windows HRESULT behind it.

    Keeping the code the Shell or an exception supplied, normalized to unsigned
    32-bit, means diagnostics no longer depend on re-parsing it out of
    localized text. The idea came from slawa19's PR #9.
    """
    code: int | None = None


class UnverifiedRecycle(_CodedStr):
    """Error after submission. The source and its recoverability are both uncertain."""


class RecycleMismatch(UnverifiedRecycle):
    """The receipt's identity belongs to a different file than the one approved.

    A subclass of UnverifiedRecycle on purpose: a different file reaching the
    bin is at least as serious as an unconfirmed one, so every existing
    isinstance(err, UnverifiedRecycle) check stops the run, voids retries and
    reports the item as unverified. Only callers that want the distinction
    test for RecycleMismatch first.

    Podbye's own determination, not a Windows HRESULT, so it carries no code:
    nothing on the platform told us the identity was wrong - we compared it
    against what the scan approved and refused to treat the item as cleaned.
    """


def _recycled_identity(item):
    """Injectable identity probe: (volume, file_id, size), or None if unreadable.

    The default asks the Shell item for its filesystem path and lstat()s that
    path; an item whose identity cannot be established reads as None, and None
    is never evidence of a match. Tests may replace this module attribute to
    drive the check with controlled identities.
    """
    try:
        from win32com.shell import shellcon
        path = item.GetDisplayName(shellcon.SIGDN_FILESYSPATH)
        info = os.lstat(path)
    except Exception:
        return None
    if not stat.S_ISREG(info.st_mode) or not info.st_ino:
        return None
    return info.st_dev, info.st_ino, info.st_size


def recycle_record(recycled_path):
    """``(original path, size)`` from the record Windows keeps beside a recycled
    file ("$I..." for "$R..."), or None when there is none or it does not parse.
    """
    folder, name = os.path.split(recycled_path)
    if not name[:2].upper() == "$R" or "$recycle.bin" not in folder.lower().split(os.sep):
        return None
    try:
        with open(os.path.join(folder, "$I" + name[2:]), "rb") as handle:
            data = handle.read(1 << 17)
        version, size, _when = struct.unpack_from("<qqq", data)
        if version != 2:                # Windows 10 and later
            return None
        length = struct.unpack_from("<i", data, 24)[0]
        text = data[28:28 + 2 * length]
        if length <= 0 or len(text) != 2 * length:
            return None
        return text.decode("utf-16-le", "surrogatepass").rstrip("\0"), size
    except (OSError, struct.error, UnicodeDecodeError):
        return None


@dataclass(frozen=True)
class RecordedMove:
    """What is known of a recycled file on a drive where file IDs do not survive."""
    volume: int
    size: int
    original: str
    recorded_size: int


def _recorded_identity(item):
    """RecordedMove for a receipt's Shell item, or None if anything is unreadable."""
    try:
        from win32com.shell import shellcon
        path = item.GetDisplayName(shellcon.SIGDN_FILESYSPATH)
        info = os.lstat(path)
    except Exception:
        return None
    record = recycle_record(path)
    if record is None or not stat.S_ISREG(info.st_mode):
        return None
    return RecordedMove(info.st_dev, info.st_size, *record)


def _record_verdict(want, path, move):
    """The same three answers as _identity_verdict, from Windows' own record."""
    if move is None:
        return "uncertain"
    if (move.volume != want[0] or os.path.normcase(move.original)
            != os.path.normcase(os.path.abspath(path))):
        return "mismatched"
    if move.size != want[2] or move.recorded_size != want[2] or os.path.lexists(path):
        return "uncertain"
    return "confirmed"


def expected_identity(path, volume, file_id, size):
    """What a receipt for *path* has to show; file ID None where it cannot."""
    from app.services.recycle_bin import file_id_survives
    return volume, file_id if file_id_survives(path) else None, size


def _identity_verdict(expected, path, identity):
    """Compare a receipt's identity against the scan-approved expectation.

    *expected* maps path -> (volume, file_id, size), with file_id None where
    the drive does not keep it and Windows' record decides. Returns "confirmed",
    "mismatched", or "uncertain": only a full identity match with a matching
    size counts as confirmed. A missing expectation, a zero expected file_id,
    an unreadable identity, or a differing size are all uncertain - never a
    silent success. Only a differing identity is a mismatch.
    """
    want = expected.get(path) if expected else None
    if want is not None and want[1] is None:
        return _record_verdict(want, path, identity)
    if want is None or want[1] == 0:
        return "uncertain"
    if identity is None:
        return "uncertain"
    if (identity[0], identity[1]) != (want[0], want[1]):
        return "mismatched"
    if identity[2] != want[2]:
        return "uncertain"
    return "confirmed"


@dataclass(frozen=True)
class BatchReceipt:
    confirmed: tuple[str, ...]
    stopped_at: str = ""
    error: str = ""
    refused: bool = False
    code: int | None = None  # numeric HRESULT of the stopped item, if one is known
    uncertain: tuple[str, ...] = ()  # every started-but-not-confirmed item, path order
    codes: dict = field(default_factory=dict)  # failure HRESULT per uncertain item, when known
    mismatched: tuple[str, ...] = ()  # started items whose receipt identity differs from the approved one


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
            self.hr = None  # unsigned HRESULT reported by PostDeleteItem, if any
            self.started = False
            self.receipts = 0
            self.guard = None
            self.after = None
            self.by_record = False  # this drive does not keep file IDs

        def PreDeleteItem(self, flags, item):
            # TSF_DELETE_RECYCLE_IF_POSSIBLE. Raise a COM failure: merely
            # returning an HRESULT as a Python value does not cancel a callback.
            if not flags & 0x80 or self.started or (self.guard and not self.guard(item)):
                self.refused = True
                raise COMException("Permanent fallback refused", scode=-2147467260)  # E_ABORT
            self.started = True

        def PostDeleteItem(self, flags, item, result, recycled_item):
            self.receipts += 1
            if isinstance(result, int) and result & 0x80000000:
                # Keep failure HRESULTs only, normalized from signed form
                # (e.g. -2147024864 -> 0x80070020). Success codes such as
                # 0x270008 are not error codes, even without a receipt.
                self.hr = result & 0xFFFFFFFF
            # The Shell also reports COPYENGINE_S_DONT_PROCESS_CHILDREN
            # for a successful move to the bin on Windows.
            self.recycled = result in (0, 0x270008) and recycled_item is not None
            read = _recorded_identity if self.by_record else _recycled_identity
            identity = read(recycled_item) if self.recycled else None
            if self.after and not self.after(self.started and self.recycled
                                            and self.receipts == 1, identity):
                raise COMException("Windows did not confirm recycling", scode=-2147467260)

        def _noop(self, *args):
            pass

        StartOperations = FinishOperations = PreRenameItem = PostRenameItem = _noop
        PreMoveItem = PostMoveItem = PreCopyItem = PostCopyItem = _noop
        PreNewItem = PostNewItem = UpdateProgress = ResetTimer = PauseTimer = ResumeTimer = _noop

    return Sink()


def recycle_batch(paths, verify, expected=None) -> BatchReceipt:
    """One sink per item. Never start another delete with a receipt outstanding.

    *expected* maps approved path -> (volume, file_id, size). When provided,
    each clean receipt's identity is compared against it: a differing identity
    is a mismatch (the batch stops there and lists it in receipt.mismatched);
    a missing expectation, a zero expected file_id, an unreadable identity, or
    a differing size is uncertain (the batch stops, no success claimed). With
    expected=None no identity check runs, as before.
    """
    paths = tuple(paths)
    if not paths:
        return BatchReceipt(())
    confirmed = []
    sinks = []
    blocked = False
    initialized = False
    submitted = False
    error = ""
    prep_failed = -1  # index of the item whose preparation raised, if any
    exc_code = None  # unsigned HRESULT from an exception argument, if any
    contradicted = None  # index of a confirmed item a later signal contradicted
    mismatched = []  # items whose receipt identity differs from the approved one

    def decided():
        # Items with a final outcome, in order: confirmed ones plus a
        # contradicted one, which stays decided (as unverified) once removed.
        return len(confirmed) + (contradicted is not None)

    try:
        import pythoncom
        from win32com.shell import shell, shellcon
        pythoncom.CoInitialize()
        initialized = True
        operation = pythoncom.CoCreateInstance(shell.CLSID_FileOperation, None,
            pythoncom.CLSCTX_INPROC_SERVER, shell.IID_IFileOperation)
        # SILENT, NOCONFIRMATION, NOERRORUI, NO_CONNECTED_ELEMENTS,
        # RECYCLEONDELETE, EARLYFAILURE, ADDUNDORECORD. Never request elevation.
        operation.SetOperationFlags(0x4 | 0x10 | 0x400 | 0x2000 | 0x80000 | 0x100000 | 0x20000000)
        def guard(item, path):
            nonlocal blocked
            if blocked or decided() >= len(paths) or paths[decided()] != path:
                blocked = True
                return False
            try:
                actual = item.GetDisplayName(shellcon.SIGDN_FILESYSPATH)
                info = os.lstat(path)
                blocked = (os.path.abspath(actual) != os.path.abspath(path)
                           or not stat.S_ISREG(info.st_mode)
                           or info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT
                           or not verify(path))
            except Exception:
                blocked = True
            return not blocked

        def after(ok, path, identity):
            nonlocal blocked, contradicted
            if not ok and path in confirmed:
                # Contradiction after confirmation: a later signal reports
                # failure for an item this batch already accepted, possibly
                # after other items confirmed or something else blocked the
                # batch. Withdraw only that item, so the batch stops at it as
                # unverified; later items keep their own clean receipts.
                confirmed.remove(path)
                index = paths.index(path)
                contradicted = index if contradicted is None else min(contradicted, index)
                blocked = True
                return False
            if expected is not None:
                # Identity rule: only a receipt whose identity fully matches
                # the scan-approved expectation confirms the item. A differing
                # identity is a mismatch; a missing expectation, a zero
                # expected file_id, an unreadable identity, or a differing
                # size is uncertain. Neither counts as success.
                verdict = _identity_verdict(expected, path, identity)
                if verdict == "mismatched":
                    mismatched.append(path)
                if verdict != "confirmed":
                    blocked = True
                    return False
            # A clean first receipt for an item that passed its own guard is
            # still evidence of its move when only a contradiction blocked
            # the batch in the meantime.
            in_flight = blocked and contradicted is not None and ok
            if (blocked and not in_flight) or not ok or decided() >= len(paths) \
                    or paths[decided()] != path:
                blocked = True
                return False
            confirmed.append(path)
            return True

        for path in paths:
            sink = _make_sink(pythoncom, shell)
            want = expected.get(path) if expected else None
            sink.by_record = want is not None and want[1] is None
            sink.guard = lambda item, p=path: guard(item, p)
            sink.after = lambda ok, ident, p=path: after(ok, p, ident)
            wrapped = pythoncom.WrapObject(sink, shell.IID_IFileOperationProgressSink,
                                           pythoncom.IID_IUnknown)
            item = shell.SHCreateItemFromParsingName(os.path.abspath(path), None, shell.IID_IShellItem)
            operation.DeleteItem(item, wrapped)
            sinks.append((sink, wrapped))
        submitted = True
        result = operation.PerformOperations()
        if result or operation.GetAnyOperationsAborted():
            error = "Recycling refused or aborted by Windows"
        elif blocked or len(confirmed) != len(paths):
            error = "Windows did not confirm an item in the Recycle Bin"
    except Exception as exc:
        error = str(exc) or type(exc).__name__
        for arg in exc.args:
            if isinstance(arg, int):
                exc_code = arg & 0xFFFFFFFF  # e.g. pywin32 com_error's HRESULT
                break
        if blocked and exc_code == 0x80004004:
            exc_code = None  # E_ABORT raised by Podbye's own callback, not by Windows
        if submitted and blocked:
            error = "Windows did not confirm an item in the Recycle Bin"
        elif not submitted:
            prep_failed = len(sinks)  # preparation raised while preparing this item
    finally:
        if initialized:
            pythoncom.CoUninitialize()
    if not error:
        return BatchReceipt(tuple(confirmed))
    if len(confirmed) == len(paths):
        confirmed.pop()  # conflicting completion signals
    if prep_failed >= 0:
        index = prep_failed
    elif contradicted is not None:
        index = contradicted  # confirmed need not be a prefix after this
    else:
        index = len(confirmed)
    refused = (submitted and sinks[index][0].refused and not sinks[index][0].started)
    # Prefer the HRESULT the Shell callback reported for the stopped item;
    # fall back to an integer carried by the exception.
    hr_code = sinks[index][0].hr if index < len(sinks) else None
    code = hr_code if hr_code is not None else exc_code
    if refused:
        code = None  # Podbye's own veto (E_ABORT), not a Windows error about the file
    if submitted and not refused:
        if index < len(paths) and paths[index] in mismatched:
            error = RecycleMismatch(error)
        else:
            error = UnverifiedRecycle(error)
    if code is not None:
        if not isinstance(error, _CodedStr):
            error = _CodedStr(error)
        error.code = code
    # Every item whose sink started but was never confirmed, in path order:
    # contradicted items included, vetoed or unreached ones excluded (their
    # sink never started). codes carries each one's failure HRESULT when the
    # Shell reported it; Podbye's own E_ABORT never lands in a sink's hr.
    uncertain = tuple(path for (sink, _), path in zip(sinks, paths)
                      if sink.started and path not in confirmed)
    codes = {path: sink.hr for (sink, _), path in zip(sinks, paths)
             if sink.started and path not in confirmed and sink.hr is not None}
    return BatchReceipt(tuple(confirmed), paths[index], error, refused, code,
                        uncertain, codes, tuple(mismatched))


def recycle_one(path: str, verify, expected=None) -> str | None:
    return recycle_batch((path,), verify, expected).error or None
