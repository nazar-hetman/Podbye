"""Contradictory completion signals for an already confirmed item.

When a later signal reports failure for an item this batch already accepted,
the batch must stop at that item: it is unverified, not succeeded, and its
bytes are not freed. Only that item is withdrawn: items with their own clean
receipts stay confirmed even when they come after it, so the confirmed list
need not be a prefix, and the caller must never call them unattempted.
Local fakes only; never submits a real Shell operation.
"""
from pathlib import Path

import pytest

# Import the real COM server modules while sys.modules is still clean: the
# same reason test_file_recycling.py does. Preparation-failure tests elsewhere
# replace pythoncom with a fake, and the real win32com.server.policy cannot
# import against that fake. Caching the real classes keeps _make_sink working
# regardless of test order.
import win32com.server.policy  # noqa: F401
import win32com.server.exception  # noqa: F401

from app.services import cleanup_engine as engine
from app.services import recycle_api


def run(worker):
    results = []
    worker.finished.connect(results.append)
    worker.run()
    return results[0]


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


@pytest.fixture
def batch_env(files, monkeypatch):
    monkeypatch.setattr(engine, "_cloud_roots", lambda: {})
    monkeypatch.setattr(engine, "_refuses_to_recycle", lambda *_: "")
    # The worker submits each file through the single-file API, which is the
    # batch layer: route it there so the fake COM Operation drives the run.
    monkeypatch.setattr(engine, "_recycle_one", recycle_api.recycle_one)


# The contradiction as the Shell can report it: a failure HRESULT in signed or
# unsigned form, with or without a recycled item alongside. All four reach
# after() as ok=False for the already confirmed path.
PROBES = [
    pytest.param(-2147024864, None, id="signed-failure-no-receipt"),
    pytest.param(-2147024864, object(), id="signed-failure-with-receipt"),
    pytest.param(0x80070020, None, id="unsigned-failure-no-receipt"),
    pytest.param(0x80070020, object(), id="unsigned-failure-with-receipt"),
]


@pytest.mark.parametrize("reported,receipt_item", PROBES)
def test_batch_cuts_confirmed_back_when_the_first_item_contradicts(
        files, monkeypatch, reported, receipt_item):
    # A confirms, then the same sink reports failure for a. The batch must
    # stop at a: nothing confirmed, a named as the stopped item, the exact
    # failure code preserved, and the error classified as unverified.
    def perform(items):
        item, sink = items[0]
        sink.PreDeleteItem(0x80, item)
        sink.PostDeleteItem(0x80, item, 0x270008, object())  # confirms a
        sink.PostDeleteItem(0x80, item, reported, receipt_item)  # contradicts a

    patch_com(monkeypatch, perform)
    receipt = recycle_api.recycle_batch(tuple(files), lambda _: True)
    assert receipt.confirmed == ()
    assert receipt.stopped_at == files[0]
    assert isinstance(receipt.error, recycle_api.UnverifiedRecycle)
    assert receipt.refused is False
    assert receipt.code == 0x80070020


def test_batch_keeps_the_prefix_before_a_later_contradiction(files, monkeypatch):
    # a confirms, b confirms, then b's sink contradicts itself. The confirmed
    # prefix is cut back to before b only: a stays confirmed, the batch stops
    # at b, and b's failure code is preserved.
    def perform(items):
        for index in (0, 1):
            item, sink = items[index]
            sink.PreDeleteItem(0x80, item)
            sink.PostDeleteItem(0x80, item, 0x270008, object())
        item, sink = items[1]
        sink.PostDeleteItem(0x80, item, -2147024864, None)  # contradicts b

    patch_com(monkeypatch, perform)
    receipt = recycle_api.recycle_batch(tuple(files), lambda _: True)
    assert receipt.confirmed == (files[0],)
    assert receipt.stopped_at == files[1]
    assert isinstance(receipt.error, recycle_api.UnverifiedRecycle)
    assert receipt.code == 0x80070020


@pytest.fixture
def folder(tmp_path):
    root = tmp_path / "fixture"
    (root / "child").mkdir(parents=True)
    (root / "a").write_bytes(b"a")
    (root / "child" / "b").write_bytes(b"bb")
    (root / "c").write_bytes(b"ccc")
    return [str(root)]


def test_folder_level_contradiction_stops_at_the_contradicted_member(folder, batch_env, monkeypatch):
    # The caller must not credit the contradicted member: no success, no freed
    # bytes, it is unverified with the exact code, and every other member is
    # unattempted. Each member is accounted for exactly once.
    seen = []

    def perform(items):
        item, sink = items[0]
        seen.append(item.path)
        sink.PreDeleteItem(0x80, item)
        sink.PostDeleteItem(0x80, item, 0x270008, item)  # confirms
        sink.PostDeleteItem(0x80, item, -2147024864, None)  # contradicts

    patch_com(monkeypatch, perform)
    result = run(engine.CleanupWorker(folder,
                                       approved_scope=engine.capture_cleanup_scope(folder)))
    stopped = seen[0]
    members = {str(Path(folder[0]) / "a"),
               str(Path(folder[0]) / "child" / "b"),
               str(Path(folder[0]) / "c")}
    assert result.unverified == [stopped]
    assert stopped in result.failed
    assert result.error_codes_by_path == {stopped: 0x80070020}
    assert not result.succeeded
    assert result.total_bytes_freed == 0
    assert not result.bytes_by_path
    # Every member accounted once: the contradicted one is failed/unverified,
    # the rest are unattempted, and none appears in two buckets.
    assert set(result.unattempted) == members - {stopped}
    assert stopped not in result.unattempted
    assert len(result.unattempted) == 2
    assert not result.permanent_candidates


def test_single_file_contradiction_is_still_an_unverified_stop(folder, batch_env, monkeypatch):
    # Single-file behavior is unchanged by the fix: the contradiction stops
    # the run at that one file, unverified, with the exact code, nothing left
    # unattempted.
    single = [str(Path(folder[0]) / "a")]

    def perform(items):
        item, sink = items[0]
        sink.PreDeleteItem(0x80, item)
        sink.PostDeleteItem(0x80, item, 0x270008, item)  # confirms
        sink.PostDeleteItem(0x80, item, -2147024864, None)  # contradicts

    patch_com(monkeypatch, perform)
    result = run(engine.CleanupWorker(single,
                                       approved_scope=engine.capture_cleanup_scope(single)))
    assert result.unverified == single
    assert result.failed == single
    assert result.error_codes_by_path == {single[0]: 0x80070020}
    assert not result.succeeded
    assert not result.unattempted
    assert result.total_bytes_freed == 0


def _call(callback, *args):
    """Deliver a callback the way the Shell does: a raised E_ABORT is the
    callback's answer, not the end of the operation."""
    try:
        callback(*args)
    except Exception:
        pass


def _ok(item, sink):
    _call(sink.PreDeleteItem, 0x80, item)
    # The receipt carries the item itself, so the batch's identity check can
    # confirm it when the engine drives the run with a real expectation.
    _call(sink.PostDeleteItem, 0x80, item, 0x270008, item)


def test_contradiction_after_later_confirmations_withdraws_only_that_item(files, monkeypatch):
    # a, b and c confirm; then a late failure arrives for a. b and c keep
    # their own clean receipts.
    def perform(items):
        for item, sink in items:
            _ok(item, sink)
        item, sink = items[0]
        _call(sink.PostDeleteItem, 0x80, item, -2147024864, None)

    patch_com(monkeypatch, perform)
    receipt = recycle_api.recycle_batch(tuple(files), lambda _: True)
    assert receipt.confirmed == (files[1], files[2])
    assert receipt.stopped_at == files[0]
    assert isinstance(receipt.error, recycle_api.UnverifiedRecycle)
    assert receipt.code == 0x80070020


def test_no_new_item_starts_after_a_contradiction(files, monkeypatch):
    # a and b confirm, a is contradicted, then the Shell offers c: c is
    # vetoed before any move.
    def perform(items):
        _ok(*items[0])
        _ok(*items[1])
        _call(items[0][1].PostDeleteItem, 0x80, items[0][0], -2147024864, None)
        _ok(*items[2])

    patch_com(monkeypatch, perform)
    receipt = recycle_api.recycle_batch(tuple(files), lambda _: True)
    assert receipt.confirmed == (files[1],)
    assert receipt.stopped_at == files[0]
    assert isinstance(receipt.error, recycle_api.UnverifiedRecycle)


def test_contradiction_after_a_veto_is_still_unverified(files, monkeypatch):
    # a confirms, Podbye vetoes b, then a is contradicted. The stop must be
    # the uncertain a, not a refusal of b, and a must not count as freed.
    def perform(items):
        _ok(*items[0])
        _ok(*items[1])
        _call(items[0][1].PostDeleteItem, 0x80, items[0][0], -2147024864, None)

    patch_com(monkeypatch, perform)
    receipt = recycle_api.recycle_batch(tuple(files), lambda path: path != files[1])
    assert receipt.confirmed == ()
    assert receipt.stopped_at == files[0]
    assert receipt.refused is False
    assert isinstance(receipt.error, recycle_api.UnverifiedRecycle)
    assert receipt.code == 0x80070020


def test_receipt_for_an_item_in_flight_during_a_contradiction_is_kept(files, monkeypatch):
    # b passed its own guard before a was contradicted; its clean receipt
    # still proves its move.
    def perform(items):
        _ok(*items[0])
        item_b, sink_b = items[1]
        _call(sink_b.PreDeleteItem, 0x80, item_b)
        _call(items[0][1].PostDeleteItem, 0x80, items[0][0], -2147024864, None)
        _call(sink_b.PostDeleteItem, 0x80, item_b, 0x270008, object())

    patch_com(monkeypatch, perform)
    receipt = recycle_api.recycle_batch(tuple(files), lambda _: True)
    assert receipt.confirmed == (files[1],)
    assert receipt.stopped_at == files[0]
    assert isinstance(receipt.error, recycle_api.UnverifiedRecycle)


def test_folder_late_contradiction_keeps_later_members_succeeded(folder, batch_env, monkeypatch):
    # Every member confirms, then the first is contradicted. The others were
    # recycled with clean receipts: succeeded, bytes credited, never
    # unattempted. The run still stops as uncertain and offers no retry.
    seen = []

    def perform(items):
        for item, sink in items:
            seen.append(item.path)
            _ok(item, sink)
        item, sink = items[0]
        _call(sink.PostDeleteItem, 0x80, item, -2147024864, None)

    patch_com(monkeypatch, perform)
    result = run(engine.CleanupWorker(folder,
                                       approved_scope=engine.capture_cleanup_scope(folder)))
    stopped, *others = seen
    assert result.unverified == [stopped]
    assert stopped in result.failed
    assert sorted(result.succeeded) == sorted(others)
    assert not result.unattempted
    assert result.error_codes_by_path == {stopped: 0x80070020}
    assert result.total_bytes_freed == sum(Path(p).stat().st_size for p in others)
    assert stopped not in result.bytes_by_path
    assert not result.permanent_candidates
