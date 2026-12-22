"""The scan asks Windows about whole folders, on exFAT too.

exFAT does not answer the query the scan uses on NTFS, so every photo on a USB
SSD cost two lookups of its own: more than half of the scan there. An older query
gives the same facts. What it returns must equal, value for value, what cleanup
reads from the file later, or nothing scanned that way could be cleaned.
"""
import ctypes
import os
from types import SimpleNamespace

import pytest

from app.services import windows_file_metadata as wm
from app.services.scanner import ScanWorker


@pytest.fixture
def folder(tmp_path):
    for name in ("a.jpg", "довга назва файлу.txt", "b"):
        (tmp_path / name).write_bytes(name.encode())
    (tmp_path / "sub").mkdir()
    return tmp_path


def _one_by_one(folder, change=None):
    facts = {}
    for entry in os.scandir(folder):
        if entry.is_file():
            st = os.lstat(entry.path)
            facts[entry.name] = (
                st.st_ino, getattr(st, "st_birthtime_ns", st.st_ctime_ns), st.st_mtime_ns,
                st.st_size, st.st_file_attributes,
                wm.file_change_time(entry.path) if change is None else change)
    return facts


@pytest.fixture
def like_exfat(monkeypatch):
    """This NTFS folder, answering only what exFAT answers."""
    real, asked = wm._query, []

    def query(handle, kind, data, size):
        asked.append(kind)
        if kind == 19:
            ctypes.set_last_error(87)
            return 0
        return real(handle, kind, data, size)

    monkeypatch.setattr(wm, "_query", query)
    return asked


@pytest.mark.parametrize("query", [19, 10])
def test_a_listing_says_what_each_file_says(folder, query):
    assert wm._read_directory(str(folder), lambda: False, query) == _one_by_one(folder)


def test_exfat_uses_the_older_query_with_the_change_time_a_file_reports(
        folder, like_exfat, monkeypatch):
    opened = []
    monkeypatch.setattr(wm, "file_change_time", lambda path: opened.append(path) or 0)
    assert wm.directory_metadata(str(folder), lambda: False) == _one_by_one(folder, change=0)
    assert len(opened) == 1, "one file per folder is enough"
    assert like_exfat[0] == 19 and 10 in like_exfat


def test_a_volume_that_does_keep_change_times_is_read_file_by_file(folder, like_exfat):
    assert wm.directory_metadata(str(folder), lambda: False) == {}


def test_a_folder_that_answers_neither_query_is_read_file_by_file(folder, monkeypatch):
    monkeypatch.setattr(wm, "_query", lambda *_: 0)
    assert wm.directory_metadata(str(folder), lambda: False) == {}


def _entry(tag):
    return SimpleNamespace(stat=lambda follow_symlinks: SimpleNamespace(st_reparse_tag=tag))


def test_only_a_tagged_folder_is_asked_which_volume_it_is_on():
    assert not ScanWorker._may_cross(_entry(0))
    assert ScanWorker._may_cross(_entry(0x9000001A))       # a cloud folder

    def unreadable(follow_symlinks):
        raise OSError

    assert ScanWorker._may_cross(SimpleNamespace(stat=unreadable))


def test_a_plain_scan_never_asks(folder, monkeypatch, qapp):
    monkeypatch.setattr(ScanWorker, "_crosses_volume",
                        lambda *_: pytest.fail("asked about an ordinary folder"))
    worker, found = ScanWorker(str(folder)), []
    worker.batch_ready.connect(found.extend)
    worker.run()
    assert not worker.error
    assert {f.name for f in found if f.path != str(folder)} == {
        "a.jpg", "довга назва файлу.txt", "b", "sub"}
