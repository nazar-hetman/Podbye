"""File-level authority and Shell handoff. No real Shell operations."""
import os
from pathlib import Path

import pytest

# Import the real COM server modules while sys.modules is still clean: the
# preparation-failure tests below replace pythoncom with a fake, and the real
# win32com.server.policy cannot import against that fake. Caching the real
# classes here keeps _make_sink working regardless of test order.
import win32com.server.policy  # noqa: F401
import win32com.server.exception  # noqa: F401

from app.services import cleanup_engine as engine
from app.services import recycle_api


def run(worker):
    results = []
    worker.finished.connect(results.append)
    worker.run()
    return results[0]


@pytest.fixture
def group(tmp_path, monkeypatch, recording_batch):
    root = tmp_path / "fixture"
    child = root / "child"
    child.mkdir(parents=True)
    a, b = root / "a", child / "b"
    a.write_bytes(b"a")
    b.write_bytes(b"bb")
    monkeypatch.setattr(engine, "_cloud_roots", lambda: {})
    monkeypatch.setattr(engine, "_refuses_to_recycle", lambda *_: "")
    monkeypatch.setattr(engine, "_recycle_one", lambda *_: pytest.fail("unexpected submission"))
    return root, a, b


def test_native_recycle_success_code_requires_receipt():
    import pythoncom
    from win32com.shell import shell
    sink = recycle_api._make_sink(pythoncom, shell)
    sink.PreDeleteItem(0x282, None)
    sink.PostDeleteItem(0x282, None, 0x270008, object())
    assert sink.recycled
    for result, item in [(0x270008, None), (1, object()), (-1, object())]:
        other = recycle_api._make_sink(pythoncom, shell)
        other.PostDeleteItem(0x282, None, result, item)
        assert not other.recycled


def test_only_approved_files_are_submitted_even_when_the_tree_grows(group, monkeypatch):
    root, a, b = group
    sent = []
    def recycle(path):
        assert Path(path).is_file()
        sent.append(Path(path))
        if len(sent) == 1:
            (root / "late").write_bytes(b"outside")
    monkeypatch.setattr(engine, "_recycle_one", recycle)
    paths = [str(root)]
    result = run(engine.CleanupWorker(paths, approved_scope=engine.capture_cleanup_scope(paths)))
    assert sent == [a, b]
    assert result.succeeded == [str(a), str(b)] and result.total_bytes_freed == 3
    assert root.exists() and (root / "late").read_bytes() == b"outside"


@pytest.mark.parametrize("change", ["replace", "directory", "cancel", "keep"])
def test_second_file_must_still_be_approved_at_submission(group, monkeypatch, change):
    from app.services.keep_list import keep
    root, a, b = group
    paths = [str(root)]
    worker = engine.CleanupWorker(paths, approved_scope=engine.capture_cleanup_scope(paths))
    def recycle(path):
        assert Path(path) == a
        if change == "cancel":
            worker.cancel()
        elif change == "keep":
            assert keep(str(b))
        else:
            b.rename(root / "saved")
            if change == "replace":
                b.write_bytes(b"cc")
            else:
                b.mkdir()
                (b / "late").write_bytes(b"new")
    monkeypatch.setattr(engine, "_recycle_one", recycle)
    result = run(worker)
    assert result.succeeded == [str(a)] and result.total_bytes_freed == 1
    if change == "cancel":
        assert result.cancelled and result.unattempted == [str(b)]
    elif change == "keep":
        assert result.skipped_kept == [str(b)]
    else:
        assert result.failed == [str(b)]


def test_a_folder_too_large_for_the_bin_is_offered_whole(group, monkeypatch):
    """The folder is what was chosen, though each of its files would fit."""
    root, a, b = group
    paths = [str(root)]
    monkeypatch.setattr(engine, "_refuses_to_recycle", lambda p, size: "too_large" if size > 2 else "")
    result = run(engine.CleanupWorker(paths, approved_scope=engine.capture_cleanup_scope(paths)))
    assert list(result.permanent_candidates) == [str(root)]
    assert result.skipped_not_recyclable == {str(root): "too_large"}
    assert a.exists() and b.exists() and not result.succeeded


def test_cloud_permission_does_not_follow_a_new_sync_root(group, monkeypatch):
    root, a, b = group
    paths = [str(root)]
    roots = {root.as_posix().lower(): "OneDrive"}
    monkeypatch.setattr(engine, "_cloud_roots", lambda: dict(roots))
    scope = engine.capture_cleanup_scope(paths)
    def submit(path):
        assert path == str(a)
        roots[b.parent.as_posix().lower()] = "Box"
    monkeypatch.setattr(engine, "_recycle_one", submit)
    result = run(engine.CleanupWorker(paths, approved_scope=scope, allow_cloud=True))
    assert result.succeeded == [str(a)]
    assert result.skipped_cloud == [str(b)]


def test_missing_second_receipt_stops_the_queue(group, monkeypatch):
    root, a, b = group
    later = root / "z"
    later.write_bytes(b"pending")
    sent = []
    monkeypatch.setattr(engine, "_recycle_one", lambda path: sent.append(path))
    make = recycle_api._make_sink
    def drop_receipt(*args):
        sink = make(*args)
        post = sink.PostDeleteItem
        def after(*args):
            if len(sent) != 2:
                post(*args)
        sink.PostDeleteItem = after
        return sink
    monkeypatch.setattr(recycle_api, "_make_sink", drop_receipt)
    paths = [str(root)]
    result = run(engine.CleanupWorker(paths, approved_scope=engine.capture_cleanup_scope(paths)))
    assert sent == [str(a), str(b)]
    assert result.succeeded == [str(a)] and result.unverified == [str(b)]
    assert result.unattempted == [str(later)]


def _fake_shell_modules(monkeypatch, fail_at, seen, simulate_success=False):
    """Inject fake pythoncom/win32com.shell modules; preparation fails at index fail_at.

    With simulate_success, PerformOperations drives each prepared sink's
    PostDeleteItem as a confirmed recycle, so the real receipt/confirmation
    closures run without any Shell or file on disk.
    """
    import sys
    import types

    class FakeOperation:
        def __init__(self):
            self.submitted = []

        def SetOperationFlags(self, flags):
            pass

        def DeleteItem(self, item, sink):
            self.submitted.append((item, sink))

        def PerformOperations(self):
            if not simulate_success:
                raise AssertionError("must not execute after preparation fails")
            for item, sink in self.submitted:
                sink.started = True
                # The receipt carries the item itself: its GetDisplayName is
                # the real path, so the batch's identity check can confirm it.
                sink.PostDeleteItem(0x282, item, 0x270008, item)
            return 0

        def GetAnyOperationsAborted(self):
            return False

    class FakeItem:
        """A Shell item whose display name is the real path it was created from."""

        def __init__(self, name):
            self.name = name

        def GetDisplayName(self, _):
            return self.name

    def parsing_name(name, binder, iid):
        seen.append(name)
        if len(seen) == fail_at + 1:
            raise OSError("simulated preparation failure")
        return FakeItem(name)

    pythoncom = types.ModuleType("pythoncom")
    pythoncom.CoInitialize = lambda: None
    pythoncom.CoUninitialize = lambda: None
    pythoncom.CLSCTX_INPROC_SERVER = 0
    pythoncom.IID_IFileOperation = "iid-op"
    pythoncom.IID_IUnknown = "iid-unknown"
    pythoncom.CoCreateInstance = lambda *args, **kwargs: FakeOperation()
    pythoncom.WrapObject = lambda obj, *args, **kwargs: obj

    shell = types.ModuleType("shell")
    shell.CLSID_FileOperation = "clsid-file-operation"
    shell.IID_IFileOperation = "iid-op"
    shell.IID_IShellItem = "iid-item"
    shell.IID_IFileOperationProgressSink = "iid-sink"
    shell.SHCreateItemFromParsingName = parsing_name

    shellcon = types.ModuleType("shellcon")
    shellcon.SIGDN_FILESYSPATH = 0x80030

    win32com_shell = types.ModuleType("win32com.shell")
    win32com_shell.shell = shell
    win32com_shell.shellcon = shellcon

    monkeypatch.setitem(sys.modules, "pythoncom", pythoncom)
    monkeypatch.setitem(sys.modules, "win32com.shell", win32com_shell)


@pytest.mark.parametrize("fail_at", [0, 2])
def test_preparation_failure_is_attributed_to_failing_item(monkeypatch, tmp_path, fail_at):
    """A preparation failure names the failing item, never the first item."""
    seen = []
    _fake_shell_modules(monkeypatch, fail_at, seen)
    paths = [str(tmp_path / name) for name in ("one", "two", "three", "four")]
    for path in paths:
        Path(path).write_bytes(b"data")
    receipt = recycle_api.recycle_batch(tuple(paths), lambda _path: True)
    assert receipt.confirmed == ()
    assert receipt.stopped_at == paths[fail_at]
    assert receipt.error
    assert not receipt.refused
    assert not isinstance(receipt.error, recycle_api.UnverifiedRecycle)
    assert len(seen) == fail_at + 1


def _members(tmp_path, count):
    """Member stubs with real on-disk identities.

    The identity check compares each receipt against the scan-approved
    expectation, so these must name files that actually exist, with the
    volume/file_id/size os.lstat() reports for them.
    """
    from types import SimpleNamespace
    members = []
    for i in range(count):
        file = tmp_path / f"m{i}"
        file.write_bytes(b"x")
        info = os.lstat(file)
        members.append(SimpleNamespace(path=str(file), size=info.st_size,
                                       volume=info.st_dev, file_id=info.st_ino))
    return members


def _assert_accounted_once(members, result):
    accounted = list(result.succeeded) + list(result.failed) + list(result.unattempted)
    assert len(accounted) == len(set(accounted))
    assert set(accounted) == {m.path for m in members}


def test_caller_counts_prep_failure_at_k_exactly_once(monkeypatch, tmp_path):
    """Prep failure at item k>0: k fails, everything else is unattempted."""
    seen = []
    _fake_shell_modules(monkeypatch, 2, seen)
    members = _members(tmp_path, 6)
    result = engine.CleanupResult()
    engine.CleanupWorker([])._recycle_members(result, str(tmp_path), members)
    paths = [m.path for m in members]
    assert result.succeeded == []
    assert result.failed == [paths[2]]
    assert result.unattempted == [paths[0], paths[1], paths[3], paths[4], paths[5]]
    _assert_accounted_once(members, result)
    assert len(seen) == 3


def test_second_batch_prep_failure_counts_every_member(monkeypatch, tmp_path):
    """40 members cross the 32-item chunk boundary; the first batch fully
    confirms and the second batch's prep failure is accounted exactly once."""
    seen = []
    _fake_shell_modules(monkeypatch, 37, seen, simulate_success=True)
    members = _members(tmp_path, 40)
    result = engine.CleanupResult()
    engine.CleanupWorker([])._recycle_members(result, str(tmp_path), members)
    paths = [m.path for m in members]
    assert result.succeeded == paths[:32]
    assert result.failed == [paths[37]]
    assert result.unattempted == paths[32:37] + paths[38:]
    assert result.total_bytes_freed == 32
    _assert_accounted_once(members, result)
    assert len(seen) == 38
