import os
from pathlib import Path

from app.services import cleanup_engine as engine
from app.services.scanner import ScanWorker
from app.state.scan_state import _finding_from_dict


def scan(root):
    rows = []
    worker = ScanWorker(str(root))
    worker.batch_ready.connect(rows.extend)
    worker.run()
    assert not worker.error
    return rows


def test_scan_identity_survives_serialization_and_rejects_same_size_replacement(tmp_path):
    f = tmp_path / "one.txt"
    f.write_bytes(b"abc")
    found = next(row for row in scan(tmp_path) if not row.is_dir)
    restored = _finding_from_dict(found.to_dict())
    assert found.scan_stamp and restored.scan_stamp == found.scan_stamp
    original = f.stat()
    f.rename(tmp_path / "saved")
    f.write_bytes(b"new")
    os.utime(f, ns=(original.st_atime_ns, original.st_mtime_ns))
    root = [str(tmp_path)]
    scope = engine.capture_cleanup_scope(root, observations=[restored])
    assert scope.reasons[str(f)] == "changed"
    assert scope.reasons[str(tmp_path / "saved")] == "not_checked"


def test_late_file_does_not_authorize_new_work_or_hide_valid_siblings(tmp_path, monkeypatch, recording_batch):
    old = tmp_path / "approved"
    old.write_bytes(b"old")
    observed = scan(tmp_path)
    new = tmp_path / "new"
    new.write_bytes(b"outside")
    paths = [str(tmp_path)]
    approved = engine.capture_cleanup_scope(paths, observations=observed)
    sent, results = [], []
    monkeypatch.setattr(engine, "_recycle_one", lambda path, *args: sent.append(path))
    monkeypatch.setattr(engine, "_refuses_to_recycle", lambda *_: "")
    monkeypatch.setattr(engine, "_cloud_roots", lambda: {})
    worker = engine.CleanupWorker(paths, approved_scope=approved)
    worker.finished.connect(results.append)
    worker.run()
    assert sent == [str(old)]
    assert results[0].failed == [str(new)]
    assert results[0].total_bytes_freed == 3


def test_resume_parent_and_queued_child_only_visit_a_file_once(tmp_path):
    child = tmp_path / "child"
    child.mkdir()
    (child / "one.txt").write_bytes(b"1")
    rows = []
    worker = ScanWorker(str(tmp_path), resume_stack=[str(child), str(tmp_path)])
    worker.batch_ready.connect(rows.extend)
    worker.run()
    assert [Path(row.path).name for row in rows if not row.is_dir] == ["one.txt"]


def test_browser_cache_observations_exclude_later_files(tmp_path, monkeypatch):
    from app.services import quick_cleanup_detector as detector
    cache = tmp_path / "Profile" / "Cache"
    cache.mkdir(parents=True)
    first = cache / "old"
    first.write_bytes(b"old")
    monkeypatch.setattr(detector, "_BROWSER_CACHE_SPECS", [(str(tmp_path), "Cache")])
    category = detector._scan_browser_cache()
    (cache / "late").write_bytes(b"new")
    scope = engine.capture_cleanup_scope(category.paths, observations=category.scan_files)
    assert [f.path for f in scope.files[str(cache)]] == [str(first)]
    assert scope.omitted[str(cache)] == (str(cache / "late"),)


def test_same_file_in_place_edit_with_restored_write_time_is_stale(tmp_path):
    import time
    path = tmp_path / "data"
    path.write_bytes(b"old")
    rows = scan(tmp_path)
    before = path.stat()
    time.sleep(.02)
    path.write_bytes(b"new")
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
    assert os.path.samestat(before, path.stat())
    scope = engine.capture_cleanup_scope([str(path)], observations=rows)
    assert scope.reasons[str(path)] == "changed"


# The scanner extends its parent folder's ancestor chain by one folder
# instead of re-reading every level for each folder (most of its added cost
# on deep trees). The cleanup check still reads the whole live chain.

def _deep_tree(root, depth=7):
    folder, files = root, []
    for level in range(depth):
        folder = folder / f"level{level}"
        folder.mkdir()
        target = folder / f"file{level}.bin"
        target.write_bytes(b"x" * level)
        files.append(str(target))
    return files


def test_a_deep_scan_is_accepted_by_the_cleanup_check_at_every_level(tmp_path):
    files = _deep_tree(tmp_path)
    rows = scan(tmp_path)
    scope = engine.capture_cleanup_scope([str(tmp_path)], observations=rows)
    assert scope.reasons == {}
    assert sorted(f.path for group in scope.files.values() for f in group) == sorted(files)


def test_the_extended_chain_is_the_full_ancestor_walk(tmp_path):
    from app.services.cleanup_identity import ancestors, directory_chain
    _deep_tree(tmp_path)
    chain = directory_chain(str(tmp_path), os.lstat(tmp_path))
    assert chain == tuple(ancestors(os.path.join(tmp_path, "_")))
    folder = tmp_path
    while (folder := next(folder.glob("level*"), None)) is not None:
        chain = directory_chain(str(folder), os.lstat(folder), chain)
        assert chain == tuple(ancestors(os.path.join(folder, "_")))
    # A chain that is not this folder's parent's is not extended.
    unrelated = directory_chain(str(tmp_path / "level0"), os.lstat(tmp_path / "level0"),
                                chain)
    assert unrelated == tuple(ancestors(os.path.join(tmp_path / "level0", "_")))


def test_a_folder_replaced_above_a_file_after_the_scan_is_refused(tmp_path):
    files = _deep_tree(tmp_path)
    rows = scan(tmp_path)
    middle = tmp_path / "level0" / "level1" / "level2"
    moved = middle.with_name("swapped")
    middle.rename(moved)
    moved.rename(middle.with_name("away"))
    # Same names, sizes and times below a different level2 folder.
    replica = middle
    replica.mkdir()
    for path in files[3:]:
        relative = Path(path).relative_to(middle)
        source = middle.with_name("away") / relative
        (replica / relative).parent.mkdir(parents=True, exist_ok=True)
        (replica / relative).write_bytes(source.read_bytes())
        info = source.stat()
        os.utime(replica / relative, ns=(info.st_atime_ns, info.st_mtime_ns))
    scope = engine.capture_cleanup_scope([str(replica)], observations=rows)
    assert {scope.reasons.get(path) for path in files[3:]} == {"changed"}
