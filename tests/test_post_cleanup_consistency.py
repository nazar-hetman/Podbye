"""Synthetic scan snapshots and temporary survivor files; no cleanup calls."""
from app.models.finding import Finding, _format_size
from app.models.smart_entity import SmartEntity
from app.state.scan_state import ScanState


def finding(path, size=0, directory=False):
    return Finding(path=path, name=path.replace("\\", "/").rsplit("/", 1)[-1],
                   is_dir=directory, size_bytes=size, extension=".bin", modified=0,
                   accessed=0, parent=path.rsplit("/", 1)[0])


def test_partial_bucket_refreshes_display_sizes_and_summary(tmp_path):
    gone, kept = tmp_path / "gone.bin", tmp_path / "kept.bin"
    kept.write_bytes(b"x" * 2048)
    entity = SmartEntity(str(tmp_path), "fixture", "cache_folder", size_bytes=8192,
                         file_count=2, removable_file_paths=[str(gone), str(kept)])
    state = ScanState()
    state._entities = [entity]
    state.remove_entities_by_path({str(gone)})
    row = entity.to_dict()
    assert row["size"] == _format_size(2048)
    assert "1 files" in row["summary"] and _format_size(2048) in row["summary"]


def test_folder_removal_purges_descendants_and_rebuilds_aggregates():
    state = ScanState()
    removed = [finding("T:/root/folder", directory=True),
               finding("T:/root/folder/nested/a.bin", 11)]
    survivor = finding("T:/root/folder-other/kept.bin", 7)
    state.add_findings(removed + [survivor])
    state.remove_entities_by_path({"t:\\ROOT\\folder\\"})
    assert state.findings == [survivor]
    assert state.total_count == 1 and state.total_size == 7
    assert sum(row["count"] for row in state.category_summary().values()) == 1
    assert sum(state.risk_summary().values()) == 1
    assert state.known_paths == {survivor.path.lower()}


def test_partial_folder_cleanup_keeps_excluded_files_and_updates_both_views(monkeypatch):
    from app.services.keep_list import keep, is_kept
    state = ScanState()
    gone, kept = finding("T:/root/gone.bin", 11), finding("T:/root/kept.bin", 7)
    state.add_findings([gone, kept])
    entity = SmartEntity("T:/root", "root", "cache_folder", size_bytes=18,
                         file_count=2, children_sample=[gone.path, kept.path])
    state._entities = [entity]
    assert keep(kept.path)
    state.remove_entities_by_path({gone.path})
    assert is_kept(kept.path)
    assert state.findings == [kept]
    assert state.total_size == entity.size_bytes == 7
    assert entity.file_count == 1 and entity.children_sample == [kept.path]
    state._scan_mode = "smart"
    assert sum(row["size_bytes"] for row in state.category_summary().values()) == 7
    state._scan_mode = "all"
    assert sum(row["size_bytes"] for row in state.category_summary().values()) == 7


def test_partial_bucket_handles_a_removed_subfolder_without_losing_sibling():
    state = ScanState()
    gone = finding("T:/bucket/removed/a.bin", 9)
    survivor = finding("T:/bucket/kept/b.bin", 3)
    state.add_findings([gone, survivor])
    entity = SmartEntity("T:/bucket", "bucket", "loose_files", size_bytes=12,
                         file_count=2, removable_file_paths=[gone.path, survivor.path])
    state._entities = [entity]
    state.remove_entities_by_path({"T:/bucket/removed"})
    assert entity.removable_file_paths == [survivor.path]
    assert entity.file_count == 1 and entity.size_bytes == 3
    assert state.findings == [survivor] and state.total_size == 3


def test_nested_entity_bytes_are_not_subtracted_from_exclusive_parent_twice():
    state = ScanState()
    own, nested = finding("T:/root/own.bin", 5), finding("T:/root/child/a.bin", 9)
    state.add_findings([own, nested])
    parent = SmartEntity("T:/root", "root", "application", size_bytes=5, file_count=1,
                         contained_paths=["T:/root/child"], contained_bytes=9, contained_files=1)
    child = SmartEntity("T:/root/child", "child", "cache_folder", size_bytes=9, file_count=1)
    state._entities = [parent, child]
    state.remove_entities_by_path({"T:/root/child"})
    assert state.entities == [parent]
    assert parent.size_bytes == 5 and parent.file_count == 1
    assert parent.contained_bytes == parent.contained_files == 0
    assert parent.contained_paths == []
    assert state.total_size == 5


def test_unaffected_entities_and_display_text_remain_untouched():
    state = ScanState()
    untouched = SmartEntity("T:/untouched", "app", "application", size_bytes=42,
                            summary="Installed application · fixture")
    state._entities = [untouched]
    before = untouched.to_dict()
    state.remove_entities_by_path({"T:/other"})
    assert untouched.to_dict() == before


def test_repeated_removal_is_idempotent_and_snapshot_uses_remaining_totals():
    state = ScanState()
    state._scan_mode = "all"
    state.add_findings([finding("T:/gone/a.bin", 11), finding("T:/kept.bin", 7)])
    state.remove_entities_by_path({"T:/gone"})
    state.remove_entities_by_path({"T:/gone"})
    snapshot = state._build_snapshot("completed")
    assert state.total_count == 1 and state.total_size == 7
    assert snapshot["total_size"] == 7


def test_partial_duplicate_cleanup_updates_survivor_metrics():
    state = ScanState()
    files = [finding(f"T:/copy{index}.bin", 10) for index in range(3)]
    state.add_findings(files)
    group = SmartEntity(files[0].path, "fixture · 3 copies", "duplicate_group",
                        size_bytes=30, file_count=3, dup_reclaimable=20,
                        removable_duplicate_paths=[f.path for f in files[1:]],
                        duplicate_locations=[dict(path=f.path, volume="T:\\", size_bytes=10)
                                             for f in files])
    state._entities = [group]
    state.remove_entities_by_path({files[1].path})
    assert group.file_count == 2 and group.size_bytes == 20
    assert group.dup_reclaimable == 10
    assert group.removable_duplicate_paths == [files[2].path]
    assert {row["path"] for row in group.duplicate_locations} == {files[0].path, files[2].path}


def test_completed_duplicate_cleanup_preserves_the_keeper_raw_finding(qapp):
    from app.screens.cleanup_dialog import CleanupConfirmDialog
    from app.services.cleanup_engine import CleanupResult
    state = ScanState()
    keeper, extra = finding("T:/keeper.bin", 10), finding("T:/extra.bin", 10)
    state.add_findings([keeper, extra])
    group = SmartEntity(keeper.path, "fixture · 2 copies", "duplicate_group",
                        size_bytes=20, file_count=2, dup_reclaimable=10,
                        duplicate_locations=[dict(path=f.path, volume="T:\\", size_bytes=10)
                                             for f in (keeper, extra)],
                        removable_duplicate_paths=[extra.path])
    state._entities = [group]
    dialog = CleanupConfirmDialog([group.to_dict()], scan_state=state)
    dialog._armed = [dict(path=extra.path, cleanup_source_type="duplicate_group",
                          cleanup_source_path=keeper.path)]
    try:
        dialog._on_finished(CleanupResult(succeeded=[extra.path], bytes_by_path={extra.path: 10}))
        assert state.findings == [keeper]
        assert state.total_size == 10
        assert state.entities == []
    finally:
        dialog.close()
        dialog.deleteLater()


def test_large_partial_bucket_uses_scan_sizes_without_filesystem_rescan(monkeypatch):
    state = ScanState()
    files = [finding(f"T:/fixture/f{index}.bin", 2) for index in range(5002)]
    state.add_findings(files)
    entity = SmartEntity("T:/fixture", "fixture", "cache_folder", size_bytes=10004,
                         file_count=5002, removable_file_paths=[f.path for f in files])
    state._entities = [entity]
    def forbidden(*args, **kwargs):
        raise AssertionError("cleanup metrics should use the scan snapshot")
    monkeypatch.setattr("app.state.scan_state._measure_paths", forbidden)
    state.remove_entities_by_path({files[0].path})
    assert entity.file_count == 5001 and entity.size_bytes == 10002
    assert state.total_count == 5001 and state.total_size == 10002


def test_large_restored_bucket_can_use_confirmed_cleanup_bytes_without_raw_findings():
    state = ScanState()
    paths = [f"T:/fixture/f{index}.bin" for index in range(5002)]
    entity = SmartEntity("T:/fixture", "fixture", "cache_folder", size_bytes=10004,
                         file_count=5002, removable_file_paths=paths)
    state.restore_from_session(dict(session_id="restored", scan_mode="smart", scanned_count=5002,
                                    total_size=10004, findings=[], entities=[entity.to_dict()]))
    entity = state.entities[0]
    state.remove_entities_by_path({paths[0]}, bytes_by_path={paths[0]: 2})
    assert entity.file_count == 5001 and entity.size_bytes == 10002
    assert entity.size == _format_size(10002)
    assert state.total_size == 10002
    state._scan_mode = "all"
    assert sum(row["size_bytes"] for row in state.category_summary().values()) == 10002
