"""Numeric HRESULT preservation for recycling diagnostics.

The exact code the Shell callback or an exception carries must reach
CleanupResult.error_codes_by_path normalized to unsigned 32-bit, without any
change to error text, classification, or stop behavior. Local fakes only;
never submits a real Shell operation.
"""
import os

import pytest

# Import the real COM server modules while sys.modules is still clean, the
# same reason test_file_recycling.py does: preparation-failure tests below
# patch pythoncom, and the real win32com.server.policy cannot import against
# a fake. Caching the real classes keeps _make_sink working regardless of
# test order.
import win32com.server.policy  # noqa: F401
import win32com.server.exception  # noqa: F401

from app.services import cleanup_engine as engine


def run(worker):
    results = []
    worker.finished.connect(results.append)
    worker.run()
    return results[0]


def patch_com(monkeypatch, perform=None):
    """Patch the COM layer so recycle_batch runs against a fake Operation.

    perform(items) stands in for PerformOperations; items is the list of
    (item, sink) pairs the engine queued. The default performs successful
    0x270008 deletions with receipts.
    """
    import pythoncom
    from win32com.shell import shell

    class Item:
        def __init__(self, path):
            self.path = path

        def GetDisplayName(self, _):
            return self.path

    def default_perform(items):
        for item, sink in items:
            sink.PreDeleteItem(0x80, item)
            # The receipt carries the item itself, so the batch's identity
            # check can confirm it.
            sink.PostDeleteItem(0x80, item, 0x270008, item)

    perform = perform or default_perform

    class Operation:
        def __init__(self):
            self.items = []

        def SetOperationFlags(self, flags):
            pass

        def DeleteItem(self, item, sink):
            self.items.append((item, sink))

        def PerformOperations(self):
            return perform(self.items)

        def GetAnyOperationsAborted(self):
            return False

    monkeypatch.setattr(pythoncom, "CoInitialize", lambda: None)
    monkeypatch.setattr(pythoncom, "CoUninitialize", lambda: None)
    monkeypatch.setattr(pythoncom, "CoCreateInstance", lambda *_: Operation())
    monkeypatch.setattr(pythoncom, "WrapObject", lambda sink, *_: sink)
    monkeypatch.setattr(shell, "SHCreateItemFromParsingName",
                        lambda path, *_: Item(path))


@pytest.fixture(autouse=True)
def _an_ordinary_place(tmp_path, monkeypatch):
    """Judge the fixtures as if they lay in C:/podbye-tests.

    Under a sandbox the temp folder is inside AppData/Local/Packages, which
    Podbye protects: the files were skipped before the code under test ran.
    Only the folder pytest chose is stood in for. What lies beneath it, and
    every other path, meets the real rule.
    """
    from app.services import entity_detector
    real = entity_detector._is_protected_path
    bases = {spelled.replace("\\", "/").lower()
             for spelled in (str(tmp_path), os.path.realpath(tmp_path))}

    def judged(path):
        for base in bases:
            if path == base or path.startswith(base + "/"):
                return real("c:/podbye-tests" + path[len(base):])
        return real(path)
    monkeypatch.setattr(entity_detector, "_is_protected_path", judged)


@pytest.fixture
def files(tmp_path):
    paths = []
    for name in ("first", "second", "third"):
        file = tmp_path / name
        file.write_bytes(b"data")
        paths.append(str(file))
    return paths


@pytest.fixture
def batch_env(files, monkeypatch):
    from app.services import recycle_api

    monkeypatch.setattr(engine, "_cloud_roots", lambda: {})
    monkeypatch.setattr(engine, "_refuses_to_recycle", lambda *_: "")
    # The worker submits each file through the single-file API, which is the
    # batch layer: route it there so the fake COM Operation drives the run.
    monkeypatch.setattr(engine, "_recycle_one", recycle_api.recycle_one)


@pytest.mark.parametrize("reported,expected",
                         [(-2147024864, 0x80070020), (0x80270027, 0x80270027)])
def test_failed_post_delete_code_is_recorded_and_stops_run(
        files, batch_env, monkeypatch, reported, expected):
    # ERROR_SHARING_VIOLATION as the Shell reports it, signed or unsigned:
    # the code is normalized, the item stays unverified, the run stops, and
    # the error text is exactly what it was before codes were preserved.
    def perform(items):
        item, sink = items[0]
        sink.PreDeleteItem(0x80, item)
        sink.PostDeleteItem(0x80, item, reported, None)  # failure, no receipt

    patch_com(monkeypatch, perform)
    result = run(engine.CleanupWorker(files,
                                       approved_scope=engine.capture_cleanup_scope(files)))
    assert result.error_codes_by_path == {files[0]: expected}
    assert result.failed == [files[0]]
    assert result.unverified == [files[0]]
    assert result.errors_by_path[files[0]] == "Windows did not confirm an item in the Recycle Bin"
    assert result.unattempted == files[1:]
    assert not result.succeeded


def test_exception_hresult_from_perform_operations_stays_unverified_with_code(
        files, batch_env, monkeypatch):
    # An exception carrying the HRESULT as an integer argument: still an
    # unverified post-submission outcome, now with the exact code recorded.
    def perform(items):
        raise Exception(-2147024864, "Файл занят")

    patch_com(monkeypatch, perform)
    result = run(engine.CleanupWorker(files,
                                       approved_scope=engine.capture_cleanup_scope(files)))
    assert result.error_codes_by_path == {files[0]: 0x80070020}
    assert result.unverified == [files[0]]
    assert result.failed == [files[0]]


def test_preparation_failure_records_code_without_marking_unverified(
        files, batch_env, monkeypatch):
    # The Shell never sees the item: preparation raised before submission.
    # The code from the exception is recorded, but the outcome is a plain
    # failure, not an unverified recycle.
    from win32com.shell import shell

    def boom(*_args):
        raise Exception(-2147024864, "file busy")

    patch_com(monkeypatch, lambda _items: pytest.fail("submitted to the Shell"))
    monkeypatch.setattr(shell, "SHCreateItemFromParsingName", boom)
    result = run(engine.CleanupWorker(files,
                                       approved_scope=engine.capture_cleanup_scope(files)))
    # Each file is submitted on its own; every one fails preparation with the
    # same code, which is recorded — but nothing becomes unverified, because
    # the Shell never saw the items.
    assert result.error_codes_by_path == {p: 0x80070020 for p in files}
    assert not result.unverified
    assert sorted(result.failed) == sorted(files)
    assert not result.succeeded


def test_success_hresult_with_receipt_still_succeeds(files, batch_env, monkeypatch):
    # COPYENGINE_S_DONT_PROCESS_CHILDREN on a successful move to the bin:
    # unchanged success, and no error code invented for it.
    def perform(items):
        for item, sink in items:
            sink.PreDeleteItem(0x80, item)
            sink.PostDeleteItem(0x80, item, 0x270008, item)

    patch_com(monkeypatch, perform)
    result = run(engine.CleanupWorker(files,
                                       approved_scope=engine.capture_cleanup_scope(files)))
    assert result.succeeded == files
    assert result.error_codes_by_path == {}
    assert not result.failed and not result.unverified


@pytest.mark.parametrize("reported", [0, 0x270008])
def test_success_code_without_receipt_records_no_error_code(
        files, batch_env, monkeypatch, reported):
    # A success HRESULT with no recycled item is still unverified, but it is
    # not an error code, and Podbye's own E_ABORT from the post-callback is
    # not one either.
    def perform(items):
        item, sink = items[0]
        sink.PreDeleteItem(0x80, item)
        sink.PostDeleteItem(0x80, item, reported, None)

    patch_com(monkeypatch, perform)
    result = run(engine.CleanupWorker(files,
                                       approved_scope=engine.capture_cleanup_scope(files)))
    assert result.unverified == [files[0]]
    assert result.error_codes_by_path == {}


@pytest.fixture
def folder(tmp_path):
    root = tmp_path / "fixture"
    (root / "child").mkdir(parents=True)
    (root / "a").write_bytes(b"a")
    (root / "child" / "b").write_bytes(b"bb")
    return [str(root)]


def test_folder_member_failure_code_is_recorded(folder, batch_env, monkeypatch):
    # Folder selections go through the batch caller, not the single-file API.
    seen = []

    def perform(items):
        item, sink = items[0]
        seen.append(item.path)
        sink.PreDeleteItem(0x80, item)
        sink.PostDeleteItem(0x80, item, -2147024864, None)

    patch_com(monkeypatch, perform)
    result = run(engine.CleanupWorker(folder,
                                       approved_scope=engine.capture_cleanup_scope(folder)))
    assert result.error_codes_by_path == {seen[0]: 0x80070020}
    assert result.unverified == [seen[0]]


def test_cancelled_folder_member_records_no_code(folder, batch_env, monkeypatch):
    # Cancelling vetoes the item in PreDeleteItem with Podbye's own E_ABORT;
    # the item stays unattempted and gets no Windows error code.
    worker = engine.CleanupWorker(folder, approved_scope=engine.capture_cleanup_scope(folder))

    def perform(items):
        item, sink = items[0]
        worker.cancel()
        sink.PreDeleteItem(0x80, item)

    patch_com(monkeypatch, perform)
    result = run(worker)
    assert result.error_codes_by_path == {}
    assert not result.failed and not result.unverified
    assert result.unattempted


def test_coded_errors_keep_str_semantics():
    from app.services.recycle_api import UnverifiedRecycle

    err = UnverifiedRecycle("Windows did not confirm an item in the Recycle Bin")
    assert isinstance(err, str) and err == "Windows did not confirm an item in the Recycle Bin"
    assert isinstance(err, UnverifiedRecycle)  # classification unchanged
    assert getattr(err, "code", None) is None  # no code invented by default
    assert not isinstance("plain string", UnverifiedRecycle)
