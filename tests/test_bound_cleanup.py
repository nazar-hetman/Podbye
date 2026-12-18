"""Windows integration tests. All files live under the per-test directory."""
import os
from pathlib import Path

import pytest

from app.services import cleanup_engine as engine


pytestmark = pytest.mark.skipif(os.name != "nt", reason="Windows file disposition")


def run(worker):
    results = []
    worker.finished.connect(results.append)
    worker.run()
    return results[0]


@pytest.fixture
def retry(tmp_path, monkeypatch):
    root = tmp_path / "disposable"
    root.mkdir()
    for name in ("a", "b"):
        (root / name).write_bytes(b"abc")
    monkeypatch.setattr(engine, "_cloud_roots", lambda: {})
    monkeypatch.setattr(engine, "_recycle_one", lambda *_: pytest.fail("unexpected recycle"))
    monkeypatch.setattr(engine, "_refuses_to_recycle", lambda *_: "too_large")
    paths = [str(root)]
    refusal = run(engine.CleanupWorker(paths, approved_scope=engine.capture_cleanup_scope(paths)))
    assert list(refusal.permanent_candidates) == paths
    return root, refusal.permanent_candidates


def test_disposition_is_bound_to_checked_handle(retry, monkeypatch):
    import win32file
    root, plan = retry
    dispose = win32file.SetFileInformationByHandle
    observed = []

    def inspect(handle, kind, value):
        if kind == win32file.FileDispositionInfo:
            path = Path(win32file.GetFinalPathNameByHandle(handle, 0))
            assert path.name in {"a", "b", root.name}
            with pytest.raises(PermissionError):
                path.rename(path.with_name("replacement"))
            observed.append(path.name)
        return dispose(handle, kind, value)

    monkeypatch.setattr(win32file, "SetFileInformationByHandle", inspect)
    result = run(engine.CleanupWorker.for_permanent_retry(plan))
    assert observed == ["a", "b", root.name]
    assert result.succeeded == [str(root)] and result.total_bytes_freed == 6
    assert not root.exists()


def test_replacement_between_path_check_and_open_survives(retry, monkeypatch):
    import win32file
    root, plan = retry
    original = root / "a"
    moved = root / "saved"
    create = win32file.CreateFile

    def replace(path, access, *args):
        if Path(path) == original and not moved.exists():
            original.rename(moved)
            original.write_bytes(b"new")
        return create(path, access, *args)

    monkeypatch.setattr(win32file, "CreateFile", replace)
    result = run(engine.CleanupWorker.for_permanent_retry(plan))
    assert result.failed == [str(root)] and not result.succeeded
    assert original.read_bytes() == b"new" and moved.read_bytes() == b"abc"
    assert (root / "b").exists()


def test_session_loss_between_members_stops_with_partial_receipt(retry, monkeypatch):
    import win32file
    root, plan = retry
    dispose = win32file.SetFileInformationByHandle
    current = True

    def change_session(*args):
        nonlocal current
        result = dispose(*args)
        current = False
        return result

    monkeypatch.setattr(win32file, "SetFileInformationByHandle", change_session)
    result = run(engine.CleanupWorker.for_permanent_retry(plan, session_is_current=lambda: current))
    assert result.session_changed and not result.cancelled
    assert result.succeeded == [str(root / "a")] and result.total_bytes_freed == 3
    assert (root / "b").read_bytes() == b"abc"


def test_replacing_ancestor_preserving_selected_file_invalidates_approval(tmp_path):
    folder = tmp_path / "parent"
    folder.mkdir()
    selected = folder / "data"
    selected.write_bytes(b"abc")
    token = engine.cleanup_scope_token(str(selected))
    old = tmp_path / "old"
    folder.rename(old)
    folder.mkdir()
    (old / "data").rename(selected)
    assert token and engine.cleanup_scope_token(str(selected)) != token


@pytest.mark.parametrize("kind", ["duplicate", "temp"])
def test_unreviewed_named_data_cannot_be_offered_for_permanent_deletion(tmp_path, monkeypatch, kind):
    import time
    file = tmp_path / "cache.tmp"
    file.write_bytes(b"same")
    extra = str(file)
    with open(extra + ":private", "wb") as stream:
        stream.write(b"unique")
    old = time.time() - 9 * 86400
    os.utime(file, (old, old))
    keeper = tmp_path / "keeper"
    keeper.write_bytes(b"same")
    monkeypatch.setattr(engine, "_cloud_roots", lambda: {})
    monkeypatch.setattr(engine, "_refuses_to_recycle", lambda *_: "too_large")
    options = (dict(temp_paths=[extra]) if kind == "temp" else dict(selection_scopes=[
        dict(entity_type="duplicate_group", risk="Review", path=str(keeper),
             removable_duplicate_paths=[extra])]))
    result = run(engine.CleanupWorker([extra], approved_scope=engine.capture_cleanup_scope([extra]),
                                      **options))
    assert not result.permanent_candidates and result.failed == [extra]
    with open(extra + ":private", "rb") as stream:
        assert stream.read() == b"unique"


def test_keeper_remains_locked_until_shell_returns(tmp_path, monkeypatch):
    keeper, extra = tmp_path / "keeper", tmp_path / "extra"
    for file in (keeper, extra):
        file.write_bytes(b"same")
    paths = [str(extra)]
    scope = dict(entity_type="duplicate_group", path=str(keeper), risk="Review",
                 removable_duplicate_paths=paths)

    def shell(*_):
        with pytest.raises(PermissionError):
            keeper.write_bytes(b"changed")
        with pytest.raises(PermissionError):
            keeper.rename(tmp_path / "renamed")

    monkeypatch.setattr(engine, "_recycle_one", shell)
    monkeypatch.setattr(engine, "_cloud_roots", lambda: {})
    monkeypatch.setattr(engine, "_refuses_to_recycle", lambda *_: "")
    result = run(engine.CleanupWorker(paths, selection_scopes=[scope],
                                      approved_scope=engine.capture_cleanup_scope(paths)))
    assert result.succeeded == paths
    keeper.rename(tmp_path / "released")


def test_new_arrival_at_directory_disposition_is_preserved(retry, monkeypatch):
    import win32file
    root, plan = retry
    dispose = win32file.SetFileInformationByHandle
    late = root / "late"

    def insert(handle, kind, value):
        if Path(win32file.GetFinalPathNameByHandle(handle, 0)).name == root.name:
            late.write_bytes(b"unapproved")
        return dispose(handle, kind, value)

    monkeypatch.setattr(win32file, "SetFileInformationByHandle", insert)
    result = run(engine.CleanupWorker.for_permanent_retry(plan))
    assert late.read_bytes() == b"unapproved"
    assert result.failed == [str(root)] and result.total_bytes_freed == 6
    assert set(result.succeeded) == {str(root / "a"), str(root / "b")}
