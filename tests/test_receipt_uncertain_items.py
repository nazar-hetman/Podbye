"""T1: BatchReceipt lists every uncertain item and its available codes.

uncertain holds every item whose sink started but was never confirmed, in
path order; codes carries each uncertain item's failure HRESULT when the
Shell reported one. Vetoed or unreached items are never uncertain, and a
preparation failure or a clean batch leaves both fields empty. The existing
receipt fields (confirmed, stopped_at, error, refused, code) keep their
meaning. Local fakes only; never submits a real Shell operation.
"""
import pytest

# Import the real COM server modules while sys.modules is still clean: the
# same reason test_file_recycling.py does. Preparation-failure tests elsewhere
# replace pythoncom with a fake, and the real win32com.server.policy cannot
# import against that fake. Caching the real classes keeps _make_sink working
# regardless of test order.
import win32com.server.policy  # noqa: F401
import win32com.server.exception  # noqa: F401

from app.services import recycle_api


def _call(callback, *args):
    """Deliver a callback the way the Shell does: a raised E_ABORT is the
    callback's answer, not the end of the operation."""
    try:
        callback(*args)
    except Exception:
        pass


def patch_com(monkeypatch, perform):
    """Patch the COM layer so recycle_batch runs against a fake Operation.

    perform(items) stands in for PerformOperations; items is the list of
    (item, sink) pairs the engine queued, in submission order.
    """
    import pythoncom
    from win32com.shell import shell

    class Item:
        def __init__(self, path):
            self.path = path

        def GetDisplayName(self, _):
            return self.path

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

    monkeypatch.setattr(pythoncom, "CoCreateInstance", lambda *_: Operation())
    monkeypatch.setattr(pythoncom, "WrapObject", lambda sink, *_: sink)
    monkeypatch.setattr(shell, "SHCreateItemFromParsingName",
                        lambda path, *_: Item(path))


@pytest.fixture
def files(tmp_path):
    paths = []
    for name in ("a", "b", "c"):
        file = tmp_path / name
        file.write_bytes(b"data")
        paths.append(str(file))
    return paths


def test_two_contradictions_appear_in_uncertain_with_both_codes(files, monkeypatch):
    # a and b each confirm, then each sink contradicts itself with a failure
    # HRESULT. Both withdrawn items are uncertain, each with its own code;
    # the unchanged fields still describe the stop at the first of them.
    def perform(items):
        item_a, sink_a = items[0]
        item_b, sink_b = items[1]
        _call(sink_a.PreDeleteItem, 0x80, item_a)
        _call(sink_a.PostDeleteItem, 0x80, item_a, 0x270008, object())
        _call(sink_b.PreDeleteItem, 0x80, item_b)  # guard passes: a decided
        _call(sink_b.PostDeleteItem, 0x80, item_b, 0x270008, object())
        _call(sink_a.PostDeleteItem, 0x80, item_a, -2147024864, None)
        _call(sink_b.PostDeleteItem, 0x80, item_b, -2147024864, None)

    patch_com(monkeypatch, perform)
    receipt = recycle_api.recycle_batch(tuple(files), lambda _: True)
    assert receipt.uncertain == (files[0], files[1])
    assert receipt.codes == {files[0]: 0x80070020, files[1]: 0x80070020}
    # Existing meanings preserved.
    assert receipt.confirmed == ()
    assert receipt.stopped_at == files[0]
    assert isinstance(receipt.error, recycle_api.UnverifiedRecycle)
    assert receipt.code == 0x80070020
    assert receipt.refused is False


def test_contradiction_plus_an_in_flight_failure_lists_both(files, monkeypatch):
    # a is contradicted while b's sink has started but its receipt is the
    # failure: both are started-but-not-confirmed, so both are uncertain
    # with their codes. The in-flight item is not confirmed.
    def perform(items):
        item_a, sink_a = items[0]
        item_b, sink_b = items[1]
        _call(sink_a.PreDeleteItem, 0x80, item_a)
        _call(sink_a.PostDeleteItem, 0x80, item_a, 0x270008, object())
        _call(sink_b.PreDeleteItem, 0x80, item_b)  # accepted before blocking
        _call(sink_a.PostDeleteItem, 0x80, item_a, -2147024864, None)
        _call(sink_b.PostDeleteItem, 0x80, item_b, -2147024864, None)

    patch_com(monkeypatch, perform)
    receipt = recycle_api.recycle_batch(tuple(files), lambda _: True)
    assert receipt.uncertain == (files[0], files[1])
    assert receipt.codes == {files[0]: 0x80070020, files[1]: 0x80070020}
    assert receipt.confirmed == ()
    assert receipt.stopped_at == files[0]
    assert receipt.code == 0x80070020


def test_vetoed_and_unreached_items_are_never_uncertain(files, monkeypatch):
    # a confirms and is then contradicted; b is vetoed by the caller's own
    # check and c is unreached behind the block. Only a is uncertain.
    def perform(items):
        item_a, sink_a = items[0]
        _call(sink_a.PreDeleteItem, 0x80, item_a)
        _call(sink_a.PostDeleteItem, 0x80, item_a, 0x270008, object())
        _call(items[1][1].PreDeleteItem, 0x80, items[1][0])  # vetoed
        _call(items[2][1].PreDeleteItem, 0x80, items[2][0])  # unreached
        _call(sink_a.PostDeleteItem, 0x80, item_a, -2147024864, None)

    patch_com(monkeypatch, perform)
    receipt = recycle_api.recycle_batch(tuple(files),
                                        lambda path: path != files[1])
    assert receipt.uncertain == (files[0],)
    assert receipt.codes == {files[0]: 0x80070020}
    assert receipt.confirmed == ()
    assert receipt.stopped_at == files[0]


def test_preparation_failure_leaves_uncertain_empty(files, monkeypatch):
    # R3: preparation raises before submission, so the Shell never sees the
    # item. No sink started, hence nothing uncertain and no per-item codes.
    import pythoncom
    from win32com.shell import shell

    class Item:
        def __init__(self, path):
            self.path = path

        def GetDisplayName(self, _):
            return self.path

    class Operation:
        def __init__(self):
            self.items = []

        def SetOperationFlags(self, flags):
            pass

        def DeleteItem(self, item, sink):
            self.items.append((item, sink))

        def PerformOperations(self):
            raise AssertionError("must not run: preparation failed")

        def GetAnyOperationsAborted(self):
            return False

    def create(path, *_args):
        if str(path) == str(files[1]):
            raise Exception(-2147024864, "file busy")
        return Item(path)

    monkeypatch.setattr(pythoncom, "CoCreateInstance", lambda *_: Operation())
    monkeypatch.setattr(pythoncom, "WrapObject", lambda sink, *_: sink)
    monkeypatch.setattr(shell, "SHCreateItemFromParsingName", create)
    receipt = recycle_api.recycle_batch(tuple(files), lambda _: True)
    assert receipt.uncertain == ()
    assert receipt.codes == {}
    # The R3 outcome itself is unchanged: a plain failure, not unverified.
    assert receipt.stopped_at == files[1]
    assert not isinstance(receipt.error, recycle_api.UnverifiedRecycle)
    assert receipt.code == 0x80070020


def test_clean_batch_has_empty_uncertain_fields(files, monkeypatch):
    def perform(items):
        for item, sink in items:
            _call(sink.PreDeleteItem, 0x80, item)
            _call(sink.PostDeleteItem, 0x80, item, 0x270008, object())

    patch_com(monkeypatch, perform)
    receipt = recycle_api.recycle_batch(tuple(files), lambda _: True)
    assert receipt.confirmed == tuple(files)
    assert receipt.uncertain == ()
    assert receipt.codes == {}
    assert receipt.stopped_at == ""
    assert not receipt.error
    assert receipt.code is None
    assert receipt.refused is False
