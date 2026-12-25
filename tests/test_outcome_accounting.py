"""T2 acceptance: every member of a run is accounted for exactly once.

Each test here drives the real batch adapter against a fake Shell (local
fakes only; nothing is ever actually deleted) and asserts the shared
accounting invariants from tests.outcome_helpers: every member lands in at
most one primary bucket, together the buckets cover every member,
``unverified`` is a subset of ``failed``, and while any item is unverified
no permanent-deletion offer survives.

Covered fates:
- R1-A limitation cases at folder level: a contradiction on the first
  member, and a late contradiction that keeps later members succeeded.
- The adversarial case the T2 fix exists for: an item whose sink started
  after the stop position must read as failed/unverified, never
  unattempted.
- R3 preparation failure at the third member, and inside the second
  32-item chunk of a larger folder.
- A clean folder run and a Podbye Keep veto.
- Permanent-offer clearing whenever the outcome is unverified, with a
  control run proving the offers would otherwise have been produced.
"""
from pathlib import Path

import pytest

# Import the real COM server modules while sys.modules is still clean; the
# same reason test_contradiction_after_confirmation.py does. Preparation-
# failure tests elsewhere replace pythoncom with a fake, and the real
# win32com.server.policy cannot import against that fake.
import win32com.server.policy  # noqa: F401
import win32com.server.exception  # noqa: F401

from app.services import cleanup_engine as engine
from app.services import recycle_api
from tests.outcome_helpers import assert_outcome_accounting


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


def patch_prep_failure(monkeypatch, raise_on):
    """Patch COM so item preparation raises on the raise_on-th call (1-based).

    Preparation before that call succeeds and a performed chunk confirms every
    item, so a raise_on beyond the first chunk lands inside a later chunk.
    Returns the log of prepared paths in call order, so a test can name the
    failing member without assuming an expansion order.
    """
    import pythoncom
    from win32com.shell import shell

    calls = []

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
            for item, sink in self.items:
                _ok(item, sink)

        def GetAnyOperationsAborted(self):
            return False

    class PrepError(Exception):
        pass

    def create(path, *_args):
        calls.append(path)
        if len(calls) == raise_on:
            raise PrepError("preparation failed", 0x80070020)
        return Item(path)

    monkeypatch.setattr(pythoncom, "CoCreateInstance", lambda *_: Operation())
    monkeypatch.setattr(pythoncom, "WrapObject", lambda sink, *_: sink)
    monkeypatch.setattr(shell, "SHCreateItemFromParsingName", create)
    return calls


def _call(callback, *args):
    """Deliver a callback the way the Shell does: a raised E_ABORT is the
    callback's answer, not the end of the operation."""
    try:
        callback(*args)
    except Exception:
        pass


def _ok(item, sink):
    _call(sink.PreDeleteItem, 0x80, item)
    # The receipt carries the item itself: its GetDisplayName is the real
    # path, so the batch's identity check can confirm it.
    _call(sink.PostDeleteItem, 0x80, item, 0x270008, item)


@pytest.fixture
def files(tmp_path):
    paths = []
    for name in ("a", "b", "c"):
        file = tmp_path / name
        file.write_bytes(b"data")
        paths.append(str(file))
    return paths


@pytest.fixture
def batch_env(monkeypatch):
    monkeypatch.setattr(engine, "_cloud_roots", lambda: {})
    monkeypatch.setattr(engine, "_refuses_to_recycle", lambda *_: "")
    # The worker submits each file through the single-file API, which is the
    # batch layer: route it there so the fake COM Operation drives the run.
    monkeypatch.setattr(engine, "_recycle_one", recycle_api.recycle_one)


@pytest.fixture
def folder(tmp_path):
    root = tmp_path / "fixture"
    (root / "child").mkdir(parents=True)
    (root / "a").write_bytes(b"a")
    (root / "child" / "b").write_bytes(b"bb")
    (root / "c").write_bytes(b"ccc")
    return [str(root)]


def _members(root):
    return {str(Path(root) / "a"), str(Path(root) / "child" / "b"),
            str(Path(root) / "c")}


# ── R1-A limitation cases at folder level ─────────────────────────────


def test_first_member_contradiction_accounts_every_member(folder, batch_env, monkeypatch):
    # The first member confirms, then contradicts itself. It is failed and
    # unverified with the exact code; every other member is unattempted.
    def perform(items):
        item, sink = items[0]
        _call(sink.PreDeleteItem, 0x80, item)
        _call(sink.PostDeleteItem, 0x80, item, 0x270008, item)  # confirms
        _call(sink.PostDeleteItem, 0x80, item, -2147024864, None)   # contradicts

    patch_com(monkeypatch, perform)
    result = run(engine.CleanupWorker(folder,
                                       approved_scope=engine.capture_cleanup_scope(folder)))
    members = _members(folder[0])
    stopped = str(Path(folder[0]) / "a")
    assert result.unverified == [stopped]
    assert stopped in result.failed
    assert result.error_codes_by_path == {stopped: 0x80070020}
    assert not result.succeeded
    assert set(result.unattempted) == members - {stopped}
    assert_outcome_accounting(result, members)


def test_late_contradiction_keeps_later_members_succeeded(folder, batch_env, monkeypatch):
    # Every member confirms, then the first is contradicted. The others were
    # recycled with clean receipts: succeeded, never unattempted.
    def perform(items):
        for item, sink in items:
            _ok(item, sink)
        item, sink = items[0]
        _call(sink.PostDeleteItem, 0x80, item, -2147024864, None)

    patch_com(monkeypatch, perform)
    result = run(engine.CleanupWorker(folder,
                                       approved_scope=engine.capture_cleanup_scope(folder)))
    members = _members(folder[0])
    stopped = str(Path(folder[0]) / "a")
    assert result.unverified == [stopped]
    assert stopped in result.failed
    assert result.error_codes_by_path == {stopped: 0x80070020}
    assert set(result.succeeded) == members - {stopped}
    assert not result.unattempted
    assert_outcome_accounting(result, members)


def test_uncertain_item_after_the_stop_is_failed_not_unattempted(folder, batch_env, monkeypatch):
    # The adversarial case: the first member confirms then contradicts (the
    # stop), while the second member's sink started but never received its
    # receipt. The batch receipt names both as uncertain; the engine must
    # record the started-but-unconfirmed one as failed and unverified —
    # never as an untouched file.
    order = []

    def perform(items):
        order.extend(item.path for item, _ in items)
        _ok(*items[0])                       # first member confirms
        _call(items[1][1].PreDeleteItem, 0x80, items[1][0])  # starts, no receipt
        _call(items[0][1].PostDeleteItem, 0x80, items[0][0], -2147024864, None)

    patch_com(monkeypatch, perform)
    result = run(engine.CleanupWorker(folder,
                                       approved_scope=engine.capture_cleanup_scope(folder)))
    members = _members(folder[0])
    stopped, started, untouched = order
    assert set(result.unverified) == {stopped, started}
    assert set(result.failed) == {stopped, started}
    # Only the contradicted member carries a Windows failure code; the
    # started-but-never-receipted one has none to report.
    assert result.error_codes_by_path == {stopped: 0x80070020}
    assert not result.succeeded
    # The untouched member is the only unattempted one. The started member
    # must not read as untouched — that is what this fix guarantees.
    assert list(result.unattempted) == [untouched]
    assert_outcome_accounting(result, members)


def test_two_contradictions_are_both_unverified_with_their_codes(folder, batch_env, monkeypatch):
    # The first two members each confirm and are then contradicted. Both are
    # uncertain: failed and unverified with their own codes, not unattempted.
    order = []

    def perform(items):
        order.extend(item.path for item, _ in items)
        _ok(*items[0])
        _ok(*items[1])
        _call(items[0][1].PostDeleteItem, 0x80, items[0][0], -2147024864, None)
        _call(items[1][1].PostDeleteItem, 0x80, items[1][0], -2147024863, None)

    patch_com(monkeypatch, perform)
    result = run(engine.CleanupWorker(folder,
                                       approved_scope=engine.capture_cleanup_scope(folder)))
    first, second, untouched = order
    assert set(result.unverified) == {first, second}
    assert result.error_codes_by_path == {first: 0x80070020, second: 0x80070021}
    assert not result.succeeded
    assert list(result.unattempted) == [untouched]
    assert_outcome_accounting(result, _members(folder[0]))


def test_in_flight_failure_after_a_contradiction_keeps_its_own_code(folder, batch_env, monkeypatch):
    # The first member is contradicted while the second is in flight; the
    # second then reports its own failure. Each uncertain member carries the
    # code Windows reported for it, not the stop item's.
    order = []

    def perform(items):
        order.extend(item.path for item, _ in items)
        _ok(*items[0])
        _call(items[1][1].PreDeleteItem, 0x80, items[1][0])
        _call(items[0][1].PostDeleteItem, 0x80, items[0][0], -2147024864, None)
        _call(items[1][1].PostDeleteItem, 0x80, items[1][0], -2147024863, None)

    patch_com(monkeypatch, perform)
    result = run(engine.CleanupWorker(folder,
                                       approved_scope=engine.capture_cleanup_scope(folder)))
    first, second, untouched = order
    assert set(result.unverified) == {first, second}
    assert result.error_codes_by_path == {first: 0x80070020, second: 0x80070021}
    assert list(result.unattempted) == [untouched]
    assert not result.permanent_candidates
    assert_outcome_accounting(result, _members(folder[0]))


# ── R3 preparation failures ────────────────────────────────────────────


def test_prep_failure_on_the_third_member_accounts_every_member(folder, batch_env, monkeypatch):
    # Preparation raises for the third member of the batch: it is failed
    # with the exception's HRESULT, the two members before it are
    # unattempted, and nothing else is counted.
    calls = patch_prep_failure(monkeypatch, 3)
    result = run(engine.CleanupWorker(folder,
                                       approved_scope=engine.capture_cleanup_scope(folder)))
    members = _members(folder[0])
    failed = calls[2]
    assert failed in members
    assert list(result.failed) == [failed]
    assert result.error_codes_by_path == {failed: 0x80070020}
    assert not result.succeeded
    assert set(result.unattempted) == members - {failed}
    assert_outcome_accounting(result, members)


def test_prep_failure_in_the_second_chunk_accounts_every_member(tmp_path, batch_env, monkeypatch):
    # A 40-member folder crosses the 32-item chunk boundary. The first chunk
    # confirms fully; preparation raises for the third member of the second
    # chunk. The two members before the stop within that chunk and the five
    # after it are unattempted; the 32 confirmed members are succeeded.
    # A preparation failure is a known fate — the file was never submitted to
    # a sink — so the failed member is failed, not unverified.
    root = tmp_path / "big"
    root.mkdir()
    for index in range(40):
        (root / f"f{index:02d}").write_bytes(b"x")
    calls = patch_prep_failure(monkeypatch, 35)
    result = run(engine.CleanupWorker([str(root)],
                                       approved_scope=engine.capture_cleanup_scope([str(root)])))
    members = {str(root / f"f{index:02d}") for index in range(40)}
    failed = calls[34]
    assert failed in members
    assert len(result.succeeded) == 32
    assert list(result.failed) == [failed]
    assert result.error_codes_by_path == {failed: 0x80070020}
    assert not result.unverified
    assert set(result.unattempted) == members - set(result.succeeded) - {failed}
    assert len(result.unattempted) == 7
    assert_outcome_accounting(result, members)


# ── Clean run and veto ─────────────────────────────────────────────────


def test_clean_folder_run_accounts_every_member(folder, batch_env, monkeypatch):
    def perform(items):
        for item, sink in items:
            _ok(item, sink)

    patch_com(monkeypatch, perform)
    result = run(engine.CleanupWorker(folder,
                                       approved_scope=engine.capture_cleanup_scope(folder)))
    members = _members(folder[0])
    assert set(result.succeeded) == members
    assert not result.failed
    assert not result.unverified
    assert not result.unattempted
    assert not result.permanent_candidates
    assert result.total_bytes_freed == 1 + 2 + 3
    assert_outcome_accounting(result, members)


def test_vetoed_member_is_skipped_kept_and_the_run_continues(folder, batch_env, monkeypatch):
    # The Keep mark vetoes one member at the layer where the deleting
    # happens. That member is skipped_kept — not failed, not unattempted —
    # and the other members are still recycled.
    vetoed = str(Path(folder[0]) / "child" / "b")
    monkeypatch.setattr(engine, "is_kept", lambda path: path == vetoed)

    def perform(items):
        for item, sink in items:
            if item.path == vetoed:
                _call(sink.PreDeleteItem, 0x80, item)  # guard refuses with E_ABORT
                continue
            _ok(item, sink)

    patch_com(monkeypatch, perform)
    result = run(engine.CleanupWorker(folder,
                                       approved_scope=engine.capture_cleanup_scope(folder)))
    members = _members(folder[0])
    assert list(result.skipped_kept) == [vetoed]
    assert set(result.succeeded) == members - {vetoed}
    assert not result.failed
    assert not result.unverified
    assert not result.unattempted
    assert_outcome_accounting(result, members)


# ── Permanent offers clear whenever an outcome is unverified ───────────


def _too_large_env(folder_root, members, monkeypatch):
    """Refuse recycling with a capacity reason for the folder root and its
    members only; anything else (e.g. the lone single file) is accepted."""
    refused = {str(folder_root)} | set(members)
    monkeypatch.setattr(engine, "_refuses_to_recycle",
                        lambda path, _size: "too_large" if path in refused else "")


def test_unverified_outcome_clears_permanent_offers(tmp_path, batch_env, monkeypatch):
    # The folder root is refused as too large, which produces a permanent-
    # deletion offer. The run then stops unverified on the single file, so
    # the offer must not survive the run.
    root = tmp_path / "disposable"
    root.mkdir()
    (root / "payload").write_bytes(b"data")
    single = tmp_path / "lonely"
    single.write_bytes(b"data")
    members = [str(root), str(single)]
    _too_large_env(root, [str(root / "payload")], monkeypatch)

    def perform(items):
        (item, sink), = items
        _call(sink.PreDeleteItem, 0x80, item)
        _call(sink.PostDeleteItem, 0x80, item, 0x270008, item)  # confirms
        _call(sink.PostDeleteItem, 0x80, item, -2147024864, None)   # contradicts

    patch_com(monkeypatch, perform)
    result = run(engine.CleanupWorker(members,
                                       approved_scope=engine.capture_cleanup_scope(members)))
    assert list(result.skipped_not_recyclable) == [str(root)]
    assert result.unverified == [str(single)]
    assert result.failed == [str(single)]
    assert not result.permanent_candidates
    assert_outcome_accounting(result, members)


def test_control_run_keeps_the_permanent_offer(tmp_path, batch_env, monkeypatch):
    # The same refusal setup, but the run ends verified: the permanent offer
    # survives, proving the clearing in the test above was caused by the
    # unverified outcome and not by the refusal producing nothing.
    root = tmp_path / "disposable"
    root.mkdir()
    (root / "payload").write_bytes(b"data")
    single = tmp_path / "lonely"
    single.write_bytes(b"data")
    members = [str(root), str(single)]
    _too_large_env(root, [str(root / "payload")], monkeypatch)

    def perform(items):
        for item, sink in items:
            _ok(item, sink)

    patch_com(monkeypatch, perform)
    result = run(engine.CleanupWorker(members,
                                       approved_scope=engine.capture_cleanup_scope(members)))
    assert list(result.skipped_not_recyclable) == [str(root)]
    assert list(result.succeeded) == [str(single)]
    assert not result.unverified
    assert set(result.permanent_candidates) == {str(root)}
    assert_outcome_accounting(result, members)
