"""A cleaned folder shows its new size again after Podbye was restarted.

Recycling takes the files out of a folder and leaves the folder. The saved scan
still had the old size, and the check whether a row is still on disk found the
folder there. Now the cleanup's own record is applied when the scan is opened.

Nothing is cleaned here: the files of these scans were never created, which on
disk looks the same.
"""
import json
import os
import time

import pytest

from app.models.finding import Finding
from app.models.smart_entity import SmartEntity
from app.services.cleanup_engine import CleanupResult, CleanupWorker
from app.state import scan_state as module
from app.state import session_store as store
from app.state.cleaned_since import cleaned_since
from app.state.scan_state import ScanState

MB = 1_000_000


@pytest.fixture(autouse=True)
def profile(tmp_path, monkeypatch, qapp):
    monkeypatch.setenv("APPDATA", str(tmp_path / "profile"))


@pytest.fixture
def scan(tmp_path):
    """A cache folder, another inside it with a row of its own, a bucket of
    loose files, a pair of copies and an untouched folder."""
    root = tmp_path / "scanned"
    files = {}

    def add(name, size):
        files[str(root / name)] = size
        return str(root / name)

    for n in range(4):
        add(f"cache/{n}.bin", 10 * MB)
        add(f"cache/inner/{n}.bin", MB)
        add(f"other/{n}.bin", 5 * MB)
    loose = [add(f"loose{n}.tmp", 2 * MB) for n in range(3)]
    copies = [add(f"copy{n}.iso", 100 * MB) for n in range(3)]
    for name in ("cache", "cache/inner", "other"):
        (root / name).mkdir(parents=True, exist_ok=True)

    def folder(name, size, count, **more):
        return SmartEntity(path=str(root / name), name=os.path.basename(name), risk="Safe",
                           entity_type="cache_folder",
                           size_bytes=size, file_count=count, **more)

    bucket = folder("loose", 6 * MB, 3)
    bucket.removable_file_paths = list(loose)
    group = SmartEntity(path=copies[0], name="copy · 3 copies", entity_type="duplicate_group",
                        size_bytes=300 * MB, file_count=3)
    group.duplicate_locations = [{"path": p, "size_bytes": 100 * MB} for p in copies]
    group.removable_duplicate_paths, group.dup_reclaimable = copies[1:], 200 * MB
    state = ScanState()
    state.clear()
    state._session_id = state._later.session_id = "scan-one"
    state.add_findings([Finding(path=p, name=os.path.basename(p), size_bytes=s,
                                is_dir=False, extension=os.path.splitext(p)[1], modified=0.0,
                                accessed=0.0, parent=os.path.dirname(p),
                                category="Cache & Temp", risk="Safe")
                        for p, s in files.items()])
    state._entities = [
        folder("cache", 40 * MB, 4, contained_paths=[str(root / "cache/inner")],
               contained_bytes=4 * MB, contained_files=4),
        folder("cache/inner", 4 * MB, 4), folder("other", 20 * MB, 4), bucket, group]
    state._set_phase("complete")
    state.root, state.sizes = root, files
    return state


def _save(state):
    assert state.save_session_final("completed")


def _clean(state, *names, record=True, session="scan-one"):
    """What the cleanup dialog does once these files have been recycled."""
    paths = [str(state.root / name) for name in names]
    sizes = {p: state.sizes[p] for p in paths}
    result = CleanupResult(succeeded=paths, bytes_by_path=sizes,
                           total_bytes_freed=sum(sizes.values()))
    state.remove_entities_by_path(set(paths), bytes_by_path=sizes)
    if record:
        assert store.save_cleanup_record(session, [], result, CleanupWorker.MODE_RECYCLE)


def _reopen(session_id="scan-one"):
    state = ScanState()
    state.restore_saved_results(store.load_session_by_id(session_id))
    return state


def _rows(state):
    return {os.path.basename(e.path): (e.size_bytes, e.file_count, e.contained_bytes,
                                       e.to_dict()["reclaimable_bytes"], e.dup_reclaimable, e.name,
                                       len(e.removable_file_paths),
                                       len(e.removable_duplicate_paths))
            for e in state.entities}


ALL = [f"cache/{n}.bin" for n in range(4)]
SOME = ["cache/0.bin", "cache/inner/1.bin", "loose1.tmp", "copy2.iso"]


@pytest.mark.parametrize("cleaned", [ALL, SOME, ["loose0.tmp", "loose1.tmp", "loose2.tmp"],
                                     ["copy1.iso", "copy2.iso"]])
@pytest.mark.parametrize("large", [False, True], ids=["with its files", "saved as totals"])
def test_a_reopened_scan_shows_what_it_showed_after_the_cleanup(
        scan, monkeypatch, cleaned, large):
    if large:       # as with a whole drive, whose files are not saved
        monkeypatch.setattr(module, "_LARGE_SCAN_THRESHOLD", 3)
    before = _rows(scan)
    _save(scan)
    time.sleep(0.02)
    _clean(scan, *cleaned)
    assert _rows(scan) != before
    again = _reopen()
    assert bool(again.findings) is not large
    assert _rows(again) == _rows(scan)
    assert again.total_size == scan.total_size
    assert _rows(_reopen()) == _rows(scan)          # and every time it is opened


def test_the_emptied_folder_is_still_there_and_empty(scan):
    _save(scan)
    time.sleep(0.02)
    _clean(scan, *ALL)
    assert (scan.root / "cache").is_dir()
    assert _rows(_reopen())["cache"][:2] == (0, 0)


def test_the_last_run_opens_corrected_as_well(scan):
    """Resuming a stopped scan reads this one."""
    _save(scan)
    time.sleep(0.02)
    _clean(scan, *ALL)
    data = store.load_session()
    assert len(data["cleaned"]) == 4
    state = ScanState()
    state.restore_from_session(data)
    assert state._resume_baseline_count == len(scan.sizes) - 4
    assert _rows(state)["cache"][0] == 0


def test_the_saved_scan_stays_as_recorded(scan):
    _save(scan)
    path = store._session_file_path("scan-one")
    before = path.read_bytes()
    time.sleep(0.02)
    _clean(scan, *ALL)
    _reopen()
    assert path.read_bytes() == before
    assert "cleaned" not in json.loads(before)


@pytest.mark.parametrize("large", [False, True])
def test_a_cleanup_already_in_the_saved_scan_is_not_taken_out_twice(scan, monkeypatch, large):
    if large:
        monkeypatch.setattr(module, "_LARGE_SCAN_THRESHOLD", 3)
    _clean(scan, "cache/0.bin")
    time.sleep(0.02)
    _save(scan)                                     # the scan was saved after it
    assert _rows(_reopen())["cache"][0] == 30 * MB
    time.sleep(0.02)
    _clean(scan, "cache/1.bin")
    assert _rows(_reopen())["cache"][0] == 20 * MB


def test_another_scans_cleanup_changes_nothing(scan):
    _save(scan)
    before = _rows(scan)
    time.sleep(0.02)
    _clean(scan, *ALL, session="scan-two")
    assert _rows(_reopen()) == before


def test_a_restored_file_counts_again_and_a_new_one_does_not(scan):
    """Restoring keeps a file's dates. A cache that fills up again makes new ones."""
    _save(scan)
    restored, rewritten, resized = (scan.root / f"cache/{n}.bin" for n in range(3))
    for path in (restored, rewritten, resized):
        scan.sizes[str(path)] = 7
        path.write_bytes(b"restored")               # 8 bytes
    restored.write_bytes(b"7 bytes")
    rewritten.write_bytes(b"7 bytes")
    time.sleep(0.05)
    _clean(scan, *ALL)
    later = time.time() + 60
    os.utime(rewritten, (later, later))
    taken = cleaned_since("scan-one", 1.0)
    assert str(restored) not in taken
    assert {str(rewritten), str(resized), str(scan.root / "cache/3.bin")} == set(taken)


def test_a_record_without_its_details_or_with_odd_ones_is_harmless(scan):
    _save(scan)
    before = _rows(scan)
    time.sleep(0.02)
    _clean(scan, *ALL)
    details = next(store._cleanup_details_path("x").parent.glob("*.json"))
    details.write_text(json.dumps({"outcomes": {"succeeded": [None, 5, "Z:/not/in/this/scan"],
                                                "bytes_by_path": []}}))
    assert _rows(_reopen()) == before
    details.unlink()
    assert _rows(_reopen()) == before


def test_what_was_only_tried_is_not_taken_out(scan):
    _save(scan)
    before = _rows(scan)
    time.sleep(0.02)
    paths = [str(scan.root / name) for name in ALL]
    result = CleanupResult(failed=paths[:2], unattempted=paths[2:])
    assert store.save_cleanup_record("scan-one", [], result, CleanupWorker.MODE_RECYCLE)
    assert _rows(_reopen()) == before
