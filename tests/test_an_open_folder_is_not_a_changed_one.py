"""A folder is refused as "changed" when something in it changed, and only then.

A real cleanup left seven cache folders in place although nothing in them had
changed. The check also compared what Windows says about the folder itself: the
size of its list of names, and an internal NTFS bit. Both can read differently
while some program has the folder open, or just after.

Windows is imitated for that, and nothing is moved: what would go to the Recycle
Bin is only noted down.
"""
import os
import stat
import time
from types import SimpleNamespace

import pytest

from app.services import cleanup_engine as engine
from app.services.recycle_api import BatchReceipt

INDEX = 0x10000000
KEEP_DATES = 1_700_000_000


@pytest.fixture
def cache(tmp_path, monkeypatch, qapp):
    """cache/{a.bin, b.bin, inner/{c.bin}, empty/}, and .moved: what was recycled."""
    monkeypatch.setenv("APPDATA", str(tmp_path / "profile"))
    root = tmp_path / "cache"
    for name in ("inner", "empty"):
        (root / name).mkdir(parents=True)
    for name in ("a.bin", "b.bin", "inner/c.bin"):
        (root / name).write_bytes(b"12345678")
    monkeypatch.setattr(engine, "_cloud_roots", lambda: {})
    monkeypatch.setattr(engine, "_refuses_to_recycle", lambda *_: "")
    monkeypatch.setattr(engine, "_delete_one", lambda *_: pytest.fail("a permanent deletion"))
    moved = []

    def recycle(paths, verify, _expected):
        for path in paths:
            if not verify(path):
                return BatchReceipt((), path, "refused", True)
            moved.append(path)
        return BatchReceipt(tuple(paths))
    monkeypatch.setattr(engine, "recycle_batch", recycle)
    return SimpleNamespace(root=root, moved=moved)


@pytest.fixture
def windows(monkeypatch):
    """Call it to have Windows describe some entries differently from now on."""
    real, told = os.lstat, {}

    def lstat(path, **more):
        info = real(path, **more)
        change = told.get(os.path.normcase(os.fspath(path)))
        if not change:
            return info
        fields = {k: getattr(info, k) for k in dir(info) if k.startswith("st_")}
        return SimpleNamespace(**{**fields, **change(info)})
    monkeypatch.setattr(os, "lstat", lstat)

    def tell(path, change):
        told[os.path.normcase(str(path))] = change
    return tell


def _confirm(cache):
    paths = [str(cache.root)]
    return engine.CleanupWorker(paths, approved_scope=engine.capture_cleanup_scope(paths))


def _clean(worker):
    results = []
    worker.finished.connect(results.append)
    worker.run()
    return results[0]


SIZE = {"st_size": 4096}
READS_DIFFERENTLY = {
    "its size": lambda info: SIZE,
    "the bit": lambda info: {"st_file_attributes": info.st_file_attributes ^ INDEX},
    "both": lambda info: {**SIZE, "st_file_attributes": info.st_file_attributes ^ INDEX},
}


@pytest.mark.parametrize("where", ["", "inner", "empty"])
@pytest.mark.parametrize("what", READS_DIFFERENTLY)
@pytest.mark.parametrize("when", ["at the confirmation", "at the cleanup"])
def test_a_folder_that_only_reads_differently_is_cleaned(cache, windows, where, what, when):
    folder = cache.root / where
    if when == "at the confirmation":
        windows(folder, READS_DIFFERENTLY[what])
        worker = _confirm(cache)
        windows(folder, None)
    else:
        worker = _confirm(cache)
        windows(folder, READS_DIFFERENTLY[what])
    result = _clean(worker)
    assert not result.failed and not result.errors_by_path
    assert len(result.succeeded) == len(cache.moved) == 3


def test_a_folder_some_program_has_open_is_cleaned(cache):
    """Without imitation. Windows 11 shows the bit on "empty" only while it is closed."""
    import win32file
    worker = _confirm(cache)
    handles = [win32file.CreateFile(str(cache.root / name), 0x80, 7, None, 3, 0x02000000, None)
               for name in ("", "inner", "empty")]
    try:
        result = _clean(worker)
    finally:
        for handle in handles:
            handle.Close()
    assert not result.failed and len(cache.moved) == 3


def _write_with_old_dates(path, data):
    path.write_bytes(data)
    os.utime(path, (KEEP_DATES, KEEP_DATES))


def _replace_folder(cache):
    (cache.root / "empty").rmdir()
    (cache.root / "other").mkdir()
    (cache.root / "other").rename(cache.root / "empty")


REAL_CHANGES = {
    "a file added": lambda c: (c.root / "new.bin").write_bytes(b"new"),
    "a file added deeper": lambda c: (c.root / "inner/new.bin").write_bytes(b"new"),
    "a file added to an empty folder": lambda c: (c.root / "empty/new.bin").write_bytes(b""),
    "a file removed": lambda c: (c.root / "b.bin").unlink(),
    "a file removed deeper": lambda c: (c.root / "inner/c.bin").unlink(),
    "a file longer": lambda c: (c.root / "inner/c.bin").write_bytes(b"123456789"),
    "a file rewritten": lambda c: (c.root / "a.bin").write_bytes(b"87654321"),
    "a file rewritten, dates put back":
        lambda c: _write_with_old_dates(c.root / "a.bin", b"87654321"),
    "a file renamed": lambda c: (c.root / "a.bin").rename(c.root / "z.bin"),
    "a file made read-only": lambda c: os.chmod(c.root / "inner/c.bin", stat.S_IREAD),
    "a folder added": lambda c: (c.root / "inner/new").mkdir(),
    "a folder removed": lambda c: (c.root / "empty").rmdir(),
    "a folder replaced": _replace_folder,
}


@pytest.mark.parametrize("also", [None, "both"], ids=["alone", "and read differently"])
@pytest.mark.parametrize("change", REAL_CHANGES)
def test_a_real_change_still_stops_the_cleanup(cache, windows, change, also):
    for name in ("a.bin", "b.bin", "inner/c.bin"):
        os.utime(cache.root / name, (KEEP_DATES, KEEP_DATES))
    worker = _confirm(cache)
    time.sleep(0.05)        # Windows' clock moves in steps; a change within one has the same time
    REAL_CHANGES[change](cache)
    if also:
        windows(cache.root, READS_DIFFERENTLY[also])
        windows(cache.root / "inner", READS_DIFFERENTLY[also])
    try:
        result = _clean(worker)
        assert cache.moved == [] and result.succeeded == []
        assert result.failed == [str(cache.root)]
        assert result.errors_by_path == {str(cache.root): engine.SCOPE_REASONS["changed"]}
    finally:
        if (cache.root / "inner/c.bin").exists():
            os.chmod(cache.root / "inner/c.bin", stat.S_IREAD | stat.S_IWRITE)


@pytest.mark.parametrize("change", [{"st_size": 9}, {"st_file_attributes": 0x20 | INDEX}])
def test_for_a_file_both_still_count(cache, windows, change):
    before = engine.cleanup_scope_token(str(cache.root))
    windows(cache.root / "a.bin", lambda info: change)
    assert engine.cleanup_scope_token(str(cache.root)) != before


def test_a_folders_other_attributes_and_dates_still_count(cache, windows):
    before = engine.cleanup_scope_token(str(cache.root))
    hidden = {"st_file_attributes": stat.FILE_ATTRIBUTE_DIRECTORY | stat.FILE_ATTRIBUTE_HIDDEN}
    for change in (hidden, {"st_mtime_ns": 1}, {"st_ctime_ns": 1}, {"st_ino": 1}):
        windows(cache.root / "inner", lambda info, change=change: change)
        assert engine.cleanup_scope_token(str(cache.root)) != before
    windows(cache.root / "inner", None)
    assert engine.cleanup_scope_token(str(cache.root)) == before
