"""Exercise the cleanup boundary without invoking the Windows Shell."""
from app.services import cleanup_engine as engine
from app.services.cloud_detector import _norm
from tests.cleanup_plan import isolated_disk, run_cleanup, synthetic_temp, worker_for


def test_permanent_constructor_cannot_reuse_recycle_approval(tmp_path, monkeypatch):
    isolated_disk(monkeypatch)
    path = tmp_path / "file.tmp"
    path.write_bytes(b"test")
    synthetic_temp(monkeypatch, [path])
    worker = worker_for([path], temp=True, mode="permanent",
                        perm_delete_enabled=True, permanent_plan={str(path): object()})
    assert worker._capture.plans
    assert run_cleanup(worker).policy_codes_by_path[str(path)] == "invalid_plan"
    retry = engine.CleanupWorker.for_permanent_retry(
        {str(path): object()}, session_is_current=lambda: True)
    assert run_cleanup(retry).policy_codes_by_path[str(path)] == "invalid_plan"
    assert path.read_bytes() == b"test"


def test_only_one_writer_and_stale_approval_cannot_run(tmp_path, monkeypatch):
    isolated_disk(monkeypatch)
    path = tmp_path / "file.bin"
    path.write_bytes(b"test")
    first, second = worker_for([path]), worker_for([path])
    calls = []

    def recycle(target):
        calls.append(target)
        assert run_cleanup(worker_for([path])).policy_codes_by_path[target] == "busy"

    monkeypatch.setattr(engine, "_recycle_one", recycle)
    assert run_cleanup(first).succeeded
    assert run_cleanup(second).session_changed
    assert calls == [str(path)]


def test_capture_and_execution_fail_closed_on_exceptions(tmp_path, monkeypatch):
    isolated_disk(monkeypatch)
    path = tmp_path / "file.bin"
    path.write_bytes(b"test")
    worker = worker_for([path])

    def fail(*args, **kwargs):
        raise OSError("provider unavailable")

    monkeypatch.setattr(engine, "capture_cleanup_scope", fail)
    capture = engine.ScopeCaptureWorker([str(path)])
    results = []
    capture.captured.connect(results.append)
    capture.run()
    assert len(results) == 1 and not results[0].plans
    assert list(results[0].reasons.values()) == ["unreadable"]
    monkeypatch.setattr(worker, "_execute", fail)
    result = run_cleanup(worker)
    assert result.policy_codes_by_path == {str(path): "unreadable"}
    assert not result.succeeded and path.read_bytes() == b"test"
    assert not engine.cleanup_lock.locked()


def test_cloud_acknowledgment_is_bound_to_root_even_for_same_provider(tmp_path, monkeypatch):
    isolated_disk(monkeypatch)
    folder = tmp_path / "sync"
    folder.mkdir()
    path = folder / "file.bin"
    path.write_bytes(b"test")
    monkeypatch.setattr(engine, "_cloud_roots", lambda: {_norm(str(folder)): "Cloud"})
    worker = worker_for([path], allow_cloud=True)
    assert worker._capture.plans
    monkeypatch.setattr(engine, "_cloud_roots", lambda: {_norm(str(tmp_path)): "Cloud"})
    calls = []
    monkeypatch.setattr(engine, "_recycle_one", calls.append)
    assert run_cleanup(worker).skipped_cloud == [str(path)]
    assert not calls
