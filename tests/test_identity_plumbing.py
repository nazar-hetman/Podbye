"""T3 identity plumbing: every engine recycle call site passes expected IDs.

ApprovedFile now carries volume (st_dev) and file_id (st_ino) taken from the
same lstat that produced its stamp, and each of the three engine call sites
must forward a path -> (volume, file_id, size) mapping to the recycle API.
This test proves the plumbing exists end to end against real fixture files;
what the API does with it (validation) belongs to a later task.
"""
import os

import pytest

from app.services import cleanup_engine as engine
from app.services import recycle_api


def _lstat_ids(path):
    info = os.lstat(path)
    return (info.st_dev, info.st_ino, os.path.getsize(path))


def _assert_expected(expected, *paths):
    """expected maps each real fixture path to its non-zero identity."""
    assert expected is not None
    assert set(expected) == set(paths)
    for path in paths:
        volume, file_id, size = expected[path]
        assert (volume, file_id, size) == _lstat_ids(path)
        assert volume, f"{path}: volume (st_dev) must be non-zero"
        assert file_id, f"{path}: file_id (st_ino) must be non-zero"


# The recycler looks the identity up by the path it was given, so the mapping
# must be keyed by that exact spelling, not by its absolute form.
SPELLINGS = [pytest.param(str, id="native"),
             pytest.param(lambda p: p.replace("\\", "/"), id="forward-slashes")]


@pytest.mark.parametrize("spell", SPELLINGS)
def test_move_to_recycle_bin_passes_expected_identity(tmp_path, monkeypatch, spell):
    target = tmp_path / "file.bin"
    target.write_bytes(b"1234")
    path = spell(str(target))
    seen = []
    monkeypatch.setattr(engine, "_recycle_one",
                        lambda p, verify, expected=None: seen.append((p, expected)) or None)
    monkeypatch.setattr(engine, "_cloud_roots", lambda: {})
    monkeypatch.setattr(engine, "_refuses_to_recycle", lambda *_: "")

    result = engine.move_to_recycle_bin([path])

    assert result.succeeded == [path]
    assert len(seen) == 1
    submitted, expected = seen[0]
    assert submitted == path
    _assert_expected(expected, submitted)


@pytest.mark.parametrize("spell", SPELLINGS)
def test_run_single_file_passes_expected_identity(tmp_path, monkeypatch, spell):
    target = tmp_path / "file.bin"
    target.write_bytes(b"1234")
    path = spell(str(target))
    seen = []
    monkeypatch.setattr(engine, "_recycle_one",
                        lambda p, verify, expected=None: seen.append((p, expected)) or None)
    monkeypatch.setattr(engine, "_cloud_roots", lambda: {})
    monkeypatch.setattr(engine, "_refuses_to_recycle", lambda *_: "")

    worker = engine.CleanupWorker([path],
                                  approved_scope=engine.capture_cleanup_scope([path]))
    results = []
    worker.finished.connect(results.append)
    worker.run()

    assert results[0].succeeded == [path]
    assert len(seen) == 1
    submitted, expected = seen[0]
    assert submitted == path
    _assert_expected(expected, submitted)


def test_recycle_members_passes_expected_identity(tmp_path, monkeypatch):
    folder = tmp_path / "fixture"
    folder.mkdir()
    for name in ("a", "b"):
        (folder / name).write_bytes(b"fixture")
    scope = engine.capture_cleanup_scope([str(folder)])
    members = list(scope.files[engine._scope_key(str(folder))])
    assert len(members) == 2

    seen = []

    def fake_batch(paths, verify, expected=None):
        seen.append(expected)
        return recycle_api.BatchReceipt(tuple(paths))

    monkeypatch.setattr(engine, "recycle_batch", fake_batch)
    result = engine.CleanupResult()
    engine.CleanupWorker([])._recycle_members(result, str(folder), members)

    assert result.succeeded == [m.path for m in members]
    assert len(seen) == 1
    _assert_expected(seen[0], *(m.path for m in members))
