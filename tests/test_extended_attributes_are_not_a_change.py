"""A file with extended attributes, as many driver files have, is not "changed".

Windows reports 0x40000 for such a file when asked about the file itself, but
not when it lists the folder. There the bit means a cloud file instead. The scan
reads listings and cleanup reads files, so these files were refused every time.

Windows puts the bit on its own files only, so here it is added to what lstat and
stat say. The first test reads real system files and changes nothing.
"""
import ctypes
import os
from types import SimpleNamespace

import pytest

from app.services import cleanup_engine, duplicate_detector
from app.services.cleanup_identity import EXTENDED_ATTRIBUTES_BIT, file_stamp
from app.services.scanner import ScanWorker


def test_a_system_file_has_one_stamp_however_it_is_read():
    compared = 0
    with os.scandir(os.path.join(os.environ["SystemRoot"], "System32")) as listing:
        for entry in listing:
            if not entry.is_file(follow_symlinks=False):
                continue
            listed, itself = entry.stat(follow_symlinks=False), os.lstat(entry.path)
            if not itself.st_file_attributes & EXTENDED_ATTRIBUTES_BIT:
                continue
            assert not listed.st_file_attributes & EXTENDED_ATTRIBUTES_BIT
            assert file_stamp(listed, b"parent", 1, 7) == file_stamp(itself, b"parent", 1, 7)
            compared += 1
            if compared == 20:
                return
    if not compared:
        pytest.skip("no system file here carries the bit")


@pytest.fixture
def driver_files(tmp_path, monkeypatch):
    """A folder whose .sys files carry the bit when asked about themselves."""
    def with_bit(read):
        def call(path, *args, **kwargs):
            info = read(path, *args, **kwargs)
            if not str(path).endswith(".sys"):
                return info
            fields = {name: getattr(info, name) for name in dir(info) if name.startswith("st_")}
            fields["st_file_attributes"] |= EXTENDED_ATTRIBUTES_BIT
            return SimpleNamespace(**fields)
        return call

    monkeypatch.setattr(os, "lstat", with_bit(os.lstat))
    monkeypatch.setattr(os, "stat", with_bit(os.stat))
    folder = tmp_path / "drivers"
    folder.mkdir()
    for name in ("one.sys", "two.sys"):
        (folder / name).write_bytes(b"driver" * 100)
    return folder


def _scan(folder):
    found = []
    scan = ScanWorker(str(folder))
    scan.batch_ready.connect(found.extend)
    scan.run()
    return found


def test_cleanup_accepts_the_file_the_scan_saw(driver_files):
    path = str(driver_files / "one.sys")
    capture = cleanup_engine.capture_cleanup_scope([path], observations=_scan(driver_files))
    assert not capture.reasons
    assert capture.file_count == 1


@pytest.mark.parametrize("edit", ["contents", "attributes"])
def test_a_real_change_is_still_refused(driver_files, edit):
    path = driver_files / "one.sys"
    found = _scan(driver_files)
    if edit == "contents":
        path.write_bytes(b"DRIVER" * 100)
    else:
        ctypes.windll.kernel32.SetFileAttributesW(str(path), 2)     # hidden
    capture = cleanup_engine.capture_cleanup_scope([str(path)], observations=found)
    assert list(capture.reasons.values()) == ["changed"]


def test_the_files_still_take_part_in_the_duplicate_comparison(driver_files):
    results = []
    worker = duplicate_detector.DuplicateDetector(
        [f for f in _scan(driver_files) if not f.is_dir], threshold_mb=0, mode="all")
    worker.finished_with.connect(results.append)
    worker.run()
    assert [len(group.duplicate_locations) for group in results[0].groups] == [2]
