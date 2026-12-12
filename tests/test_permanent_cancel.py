"""Cancel stops a permanent deletion inside a folder, not after it.

Measured on a disposable 60,000-file folder: Cancel pressed 3 s into the
deletion took 46 s to take effect, every one of the 59,061 files left at that
moment was deleted anyway, and the result did not say it had been cancelled.
The check ran only between listed items, and the folder was one item.
"""
import os

from app.services import cleanup_engine as engine
from tests.cleanup_plan import isolated_disk, run_cleanup as run, synthetic_temp, worker_for


def test_cancel_stops_between_files_of_one_folder(tmp_path, monkeypatch):
    target = tmp_path / "disposable"
    target.mkdir()
    for i in range(50):
        (target / f"{i:02}.tmp").write_bytes(b"x" * 10)
    paths = [str(p) for p in sorted(target.rglob("*.tmp"))]
    isolated_disk(monkeypatch)
    synthetic_temp(monkeypatch, paths)
    monkeypatch.setattr(engine, "_refuses_to_recycle", lambda *_: "too_large")
    receipt = run(worker_for(paths, temp=True))
    assert set(receipt.permanent_candidates) == set(paths)

    worker = engine.CleanupWorker.for_permanent_retry(receipt.permanent_candidates,
                                                      session_is_current=lambda: True)
    mark = engine.file_stamp._mark_for_deletion
    removed = []

    def delete(handle):
        path = engine.file_stamp.win32file.GetFinalPathNameByHandle(handle, 0).removeprefix("\\\\?\\")
        assert path == paths[len(removed)]
        mark(handle)
        removed.append(path)
        if len(removed) == 10:
            worker.cancel()

    monkeypatch.setattr(engine.file_stamp, "_mark_for_deletion", delete)
    result = run(worker)

    assert len(removed) == 10
    assert len(os.listdir(target)) == 40, "files were deleted after Cancel"
    assert result.cancelled
    assert result.unattempted == paths[10:]
    # What did go is on the receipt, file by file.
    assert len(result.succeeded) == 10 and result.total_bytes_freed == 100
    assert result.succeeded == paths[:10] and not result.failed


def test_an_uncancelled_batch_leaves_the_empty_directories(tmp_path, monkeypatch):
    target = tmp_path / "disposable"
    (target / "sub").mkdir(parents=True)
    for i in range(5):
        (target / "sub" / f"{i}.tmp").write_bytes(b"x")
    paths = [str(p) for p in sorted(target.rglob("*.tmp"))]
    isolated_disk(monkeypatch)
    synthetic_temp(monkeypatch, paths)
    monkeypatch.setattr(engine, "_refuses_to_recycle", lambda *_: "too_large")
    receipt = run(worker_for(paths, temp=True))
    result = run(engine.CleanupWorker.for_permanent_retry(
        receipt.permanent_candidates, session_is_current=lambda: True))
    assert result.succeeded == paths and not result.cancelled
    assert (target / "sub").is_dir() and not list((target / "sub").iterdir())
