"""Cancel stops a permanent deletion inside a folder, not after it.

Measured on a disposable 60,000-file folder: Cancel pressed 3 s into the
deletion took 46 s to take effect, every one of the 59,061 files left at that
moment was deleted anyway, and the result did not say it had been cancelled.
The check ran only between listed items, and the folder was one item.
"""
import os

from app.services import cleanup_engine as engine


def run(worker):
    results = []
    worker.finished.connect(results.append)
    worker.run()
    return results[0]


def test_cancel_stops_between_files_of_one_folder(tmp_path, monkeypatch):
    target = tmp_path / "disposable"
    target.mkdir()
    for i in range(50):
        (target / f"{i:02}.bin").write_bytes(b"x" * 10)
    paths = [str(target)]
    monkeypatch.setattr(engine, "_refuses_to_recycle", lambda *_: "too_large")
    receipt = run(engine.CleanupWorker(paths, approved_scope=engine.capture_cleanup_scope(paths)))
    assert set(receipt.permanent_candidates) == set(paths)

    worker = engine.CleanupWorker.for_permanent_retry(receipt.permanent_candidates)
    remove, removed = engine.remove_verified, []

    def remove_then_cancel(path, *a, **k):
        remove(path, *a, **k)
        removed.append(path)
        if len(removed) == 10:
            worker.cancel()

    monkeypatch.setattr(engine, "remove_verified", remove_then_cancel)
    result = run(worker)

    assert len(removed) == 10
    assert len(os.listdir(target)) == 40, "files were deleted after Cancel"
    assert result.cancelled
    assert result.unattempted == paths
    assert result.errors_by_path[paths[0]] == engine.PERMANENT_STOPPED
    # What did go is on the receipt, file by file.
    assert len(result.succeeded) == 10 and result.total_bytes_freed == 100
    assert paths[0] not in result.succeeded and paths[0] not in result.failed


def test_an_uncancelled_folder_is_still_deleted_whole(tmp_path, monkeypatch):
    target = tmp_path / "disposable"
    (target / "sub").mkdir(parents=True)
    for i in range(5):
        (target / "sub" / f"{i}.bin").write_bytes(b"x")
    paths = [str(target)]
    monkeypatch.setattr(engine, "_refuses_to_recycle", lambda *_: "too_large")
    receipt = run(engine.CleanupWorker(paths, approved_scope=engine.capture_cleanup_scope(paths)))
    result = run(engine.CleanupWorker.for_permanent_retry(receipt.permanent_candidates))
    assert result.succeeded == paths and not result.cancelled
    assert not target.exists()
