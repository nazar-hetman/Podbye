"""Manual qualification on a disposable Windows VM. Never auto-discovered.

Use a new test account and an empty Recycle Bin. See docs/native-qualification.md.
The normal suite uses simulated filesystem and Shell responses.
"""
import os

import pytest

from app.services import cleanup_engine, recycle_bin
from app.services.recycle_bin import drive_kind, volume_filesystem
from app.services.scanner import ScanWorker


@pytest.mark.destructive
def test_native_recycle_volume(tmp_path, monkeypatch):
    requested = os.environ.get("PODBYE_NATIVE_RECYCLE_FS", "").upper()
    if (os.name != "nt" or os.environ.get("PODBYE_DISPOSABLE_TESTS") != "1"
            or requested not in recycle_bin.QUALIFIED_FILESYSTEMS):
        pytest.skip("Requires an explicitly selected disposable Windows volume")

    # Restore the original lookups captured at import, before the autouse
    # fixture simulated NTFS. Never substitute a policy or a receipt.
    monkeypatch.setattr(recycle_bin, "drive_kind", drive_kind)
    monkeypatch.setattr(recycle_bin, "volume_filesystem", volume_filesystem)
    root = str(tmp_path)
    assert drive_kind(root) == 3
    assert volume_filesystem(root).upper() == requested
    assert not recycle_bin.filesystem_refusal(root)
    assert not recycle_bin.recycle_bin_policy(root).refuses(1024)
    assert recycle_bin.recycle_bin_status(tmp_path.anchor) == (0, 0)

    folder = tmp_path / "Podbye — тест"
    folder.mkdir()
    chosen = folder / "фото.txt"
    sibling = folder / "untouched.txt"
    chosen.write_bytes(b"Podbye native recycle fixture")
    sibling.write_bytes(b"keep")
    observations = []
    scan = ScanWorker(str(folder))
    scan.batch_ready.connect(observations.extend)
    scan.run()
    path = str(chosen)
    capture = cleanup_engine.capture_cleanup_scope([path], observations=observations)
    assert capture.file_count == 1
    results = []
    worker = cleanup_engine.CleanupWorker(
        [path], approved_scope=capture,
        selection_scopes=[dict(path=str(folder), risk="Review",
                               _folder_members={path: chosen.stat().st_size},
                               cleanup_selected_paths=[path])])
    worker.finished.connect(results.append)
    worker.run()
    result, = results
    assert result.succeeded == [path], result.errors_by_path
    assert not result.unverified and not result.permanent_candidates
    assert result.total_bytes_freed == len(b"Podbye native recycle fixture")
    assert not chosen.exists() and sibling.read_bytes() == b"keep"
    print(requested, "confirmed native receipt for", path)
