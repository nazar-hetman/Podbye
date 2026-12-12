"""Cloud acknowledgment follows the actual cleanup scope in both directions."""
import pytest

from app.services import cleanup_engine as ce
from app.services.cloud_detector import is_cloud_path
from tests.cleanup_plan import isolated_disk, run_cleanup, worker_for


@pytest.mark.parametrize("path,provider", [
    ("T:/Work", "OneDrive"),
    ("T:/Work/Sync", "OneDrive"),
    ("T:/Work/Sync/docs/report.txt", "OneDrive"),
    ("t:\\work\\SYNC\\", "OneDrive"),
    ("T:/Work/SyncOther", None),
    ("T:/WorkOther", None),
    ("T:/Other", None),
    ("", None),
])
def test_cloud_overlap_respects_path_boundaries(path, provider):
    assert is_cloud_path(path, {"t:/work/sync": "OneDrive"}) == provider


@pytest.mark.parametrize("relation", ["parent", "root", "nested", "unrelated"])
@pytest.mark.parametrize("acknowledged", [False, True])
def test_worker_requires_acknowledgment_for_every_overlap(
        tmp_path, monkeypatch, relation, acknowledged):
    root = tmp_path / "Work" / "Sync"
    nested = root / "docs"
    nested.mkdir(parents=True)
    (nested / "report.txt").write_text("must remain untouched", encoding="utf-8")
    unrelated = tmp_path / "Work" / "SyncOther"
    unrelated.mkdir()
    if relation == "unrelated":
        (unrelated / "local.txt").write_bytes(b"ordinary")
    target = {"parent": root.parent, "root": root,
              "nested": nested, "unrelated": unrelated}[relation]
    item = unrelated / "local.txt" if relation == "unrelated" else nested / "report.txt"
    isolated_disk(monkeypatch)
    monkeypatch.setattr(ce, "_cloud_roots",
                        lambda: {str(root).replace("\\", "/").lower(): "OneDrive"})
    recycled = []
    monkeypatch.setattr(ce, "_recycle_one", lambda path: recycled.append(path))
    results = []
    worker = worker_for([target], allow_cloud=acknowledged)
    worker.finished.connect(results.append)
    worker.run()

    blocked = relation != "unrelated" and not acknowledged
    assert recycled == ([] if blocked else [str(item)])
    assert results[0].skipped_cloud == ([str(item)] if blocked else [])
    assert (nested / "report.txt").read_text(encoding="utf-8") == "must remain untouched"


def test_excluded_cloud_subtree_does_not_block_unrelated_owned_files(tmp_path, monkeypatch):
    root = tmp_path / "Work"
    cloud = root / "Sync"
    cloud.mkdir(parents=True)
    (cloud / "report.txt").write_text("kept", encoding="utf-8")
    disposable = root / "cache.bin"
    disposable.write_bytes(b"fixture")
    isolated_disk(monkeypatch)
    monkeypatch.setattr(ce, "_cloud_roots",
                        lambda: {str(cloud).replace("\\", "/").lower(): "OneDrive"})
    recycled = []
    monkeypatch.setattr(ce, "_recycle_one", lambda path: recycled.append(path))
    worker = worker_for([root], exclude_by_path={str(root): [str(cloud)]})
    worker.run()
    assert [p.replace("\\", "/") for p in recycled] == [str(disposable).replace("\\", "/")]
    assert (cloud / "report.txt").exists()


@pytest.mark.parametrize("stage", ["confirmation", "execution"])
def test_cloud_detection_failure_blocks_even_acknowledged_cleanup(tmp_path, monkeypatch, stage):
    isolated_disk(monkeypatch)
    target = tmp_path / "data.bin"
    target.write_bytes(b"keep")
    calls = []
    monkeypatch.setattr(ce, "_recycle_one", calls.append)
    if stage == "confirmation":
        monkeypatch.setattr(ce, "_cloud_roots", lambda: None)
    worker = worker_for([target], allow_cloud=True)
    monkeypatch.setattr(ce, "_cloud_roots", lambda: None if stage == "execution" else {})
    result = run_cleanup(worker)
    assert result.policy_codes_by_path[str(target)] == "sync_unknown"
    assert not calls and not result.succeeded and not result.permanent_candidates


def test_new_sync_root_after_confirmation_requires_fresh_consent(tmp_path, monkeypatch):
    isolated_disk(monkeypatch)
    target = tmp_path / "data.bin"
    target.write_bytes(b"keep")
    calls = []
    monkeypatch.setattr(ce, "_recycle_one", calls.append)
    worker = worker_for([target], allow_cloud=True)
    monkeypatch.setattr(ce, "_cloud_roots", lambda: {tmp_path.as_posix().lower(): "OneDrive"})
    result = run_cleanup(worker)
    assert result.skipped_cloud == [str(target)] and not calls
    assert result.policy_codes_by_path[str(target)] == "sync_confirm"
