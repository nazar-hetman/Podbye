"""Cloud acknowledgment follows the actual cleanup scope in both directions."""
import pytest

from app.services import cleanup_engine as ce
from app.services.cloud_detector import is_cloud_path
from app.services.recycle_bin import RecyclePolicy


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
        tmp_path, monkeypatch, relation, acknowledged, recording_batch):
    root = tmp_path / "Work" / "Sync"
    nested = root / "docs"
    nested.mkdir(parents=True)
    (nested / "report.txt").write_text("must remain untouched", encoding="utf-8")
    unrelated = tmp_path / "Work" / "SyncOther"
    unrelated.mkdir()
    (unrelated / "other.txt").write_bytes(b"fixture")
    target = {"parent": root.parent, "root": root,
              "nested": nested, "unrelated": unrelated}[relation]
    monkeypatch.setattr(ce, "_cloud_roots",
                        lambda: {str(root).replace("\\", "/").lower(): "OneDrive"})
    monkeypatch.setattr("app.services.recycle_bin.recycle_bin_policy",
                        lambda path: RecyclePolicy(False, 10**15))
    recycled = []
    monkeypatch.setattr(ce, "_recycle_one", lambda path: recycled.append(path))
    results = []
    worker = ce.CleanupWorker([str(target)], allow_cloud=acknowledged,
                              approved_scope=ce.capture_cleanup_scope([str(target)]))
    worker.finished.connect(results.append)
    worker.run()

    blocked = relation != "unrelated" and not acknowledged
    assert sorted(recycled) == ([] if blocked else sorted(str(p) for p in target.rglob("*.txt")))
    assert results[0].skipped_cloud == ([str(target)] if blocked else [])
    assert (nested / "report.txt").read_text(encoding="utf-8") == "must remain untouched"


def test_excluded_cloud_subtree_does_not_block_unrelated_owned_files(tmp_path, monkeypatch):
    root = tmp_path / "Work"
    cloud = root / "Sync"
    cloud.mkdir(parents=True)
    (cloud / "report.txt").write_text("kept", encoding="utf-8")
    disposable = root / "cache.bin"
    disposable.write_bytes(b"fixture")
    monkeypatch.setattr(ce, "_cloud_roots",
                        lambda: {str(cloud).replace("\\", "/").lower(): "OneDrive"})
    monkeypatch.setattr("app.services.recycle_bin.recycle_bin_policy",
                        lambda path: RecyclePolicy(False, 10**15))
    recycled = []
    monkeypatch.setattr(ce, "_recycle_one", lambda path, *_: recycled.append(path))
    excluded = {str(root): [str(cloud)]}
    worker = ce.CleanupWorker([str(root)], exclude_by_path=excluded,
                              approved_scope=ce.capture_cleanup_scope([str(root)], excluded))
    worker.run()
    assert [p.replace("\\", "/") for p in recycled] == [str(disposable).replace("\\", "/")]
    assert (cloud / "report.txt").exists()
