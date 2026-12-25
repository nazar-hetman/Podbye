"""Windows has a Recycle Bin on every local fixed drive, exFAT included.

Podbye refused all of them but NTFS, because it recognises a recycled file by
its file ID, and exFAT gives the file a new one when it moves. A 1 TB USB disk
was called "not supported" while Explorer recycled from it all day. There the
proof is Windows' own record of the move: the "$I" file that names the original
path and size. Without it, or with another path in it, nothing is a success.

The Shell is a fake that moves a fixture into a made-up bin folder.
"""
import os
import struct

import pytest

from app.services import cleanup_engine as engine
from app.services import recycle_api, recycle_bin
from app.services.cleanup_identity import ancestors, chain_stamp, parent_stamp
from app.services.recycle_bin import RecyclePolicy
from app.services.recycle_bin import drive_kind as real_drive_kind


def _record(path, size, version=2):
    text = (path + "\0").encode("utf-16-le")
    return struct.pack("<qqqi", version, size, 0, len(text) // 2) + text


@pytest.fixture
def exfat(tmp_path, monkeypatch):
    """An exFAT drive in miniature. ``record`` makes the bytes of the $I file;
    None writes no record at all."""
    import pythoncom
    from win32com.shell import shell

    bin_folder = tmp_path / "$RECYCLE.BIN"
    bin_folder.mkdir()
    made = {"record": _record, "moved": []}

    class Item:
        def __init__(self, path):
            self.path = path

        def GetDisplayName(self, _):
            return self.path

    class Operation:
        def __init__(self):
            self.items = []

        def SetOperationFlags(self, _flags):
            pass

        def DeleteItem(self, item, sink):
            self.items.append((item, sink))

        def PerformOperations(self):
            for n, (item, sink) in enumerate(self.items):
                sink.PreDeleteItem(0x282, item)
                size = os.path.getsize(item.path)
                there = bin_folder / f"$R{n}.bin"
                # A copy: the new file has a new ID, as on exFAT.
                there.write_bytes(open(item.path, "rb").read())
                os.remove(item.path)
                made["moved"].append(item.path)
                if made["record"] is not None:
                    (bin_folder / f"$I{n}.bin").write_bytes(made["record"](item.path, size))
                sink.PostDeleteItem(0x282, item, 0x270008, Item(str(there)))

        def GetAnyOperationsAborted(self):
            return False

    monkeypatch.setattr(pythoncom, "CoCreateInstance", lambda *_: Operation())
    monkeypatch.setattr(pythoncom, "WrapObject", lambda sink, *_: sink)
    monkeypatch.setattr(shell, "SHCreateItemFromParsingName", lambda path, *_: Item(path))
    monkeypatch.setattr(recycle_bin, "volume_filesystem", lambda _path: "exFAT")
    monkeypatch.setattr(recycle_bin, "recycle_bin_policy",
                        lambda _path: RecyclePolicy(False, 10**12))
    monkeypatch.setattr(engine, "_cloud_roots", lambda: {})
    return made


def _clean(path):
    results = []
    worker = engine.CleanupWorker(
        [str(path)], approved_scope=engine.capture_cleanup_scope([str(path)]))
    worker.finished.connect(results.append)
    worker.run()
    return results[0]


def test_a_file_on_an_exfat_disk_goes_to_its_bin(tmp_path, exfat):
    mine = tmp_path / "video.mkv"
    mine.write_bytes(b"x" * 500)
    result = _clean(mine)
    assert result.succeeded == [str(mine)] and result.total_bytes_freed == 500
    assert not result.unverified and not result.not_recycled
    assert not mine.exists()


def test_a_folder_on_an_exfat_disk_goes_file_by_file(tmp_path, exfat):
    root = tmp_path / "cache"
    root.mkdir()
    for name in "abc":
        (root / name).write_bytes(name.encode())
    result = _clean(root)
    assert sorted(result.succeeded) == [str(root / n) for n in "abc"]
    assert not result.failed


@pytest.mark.parametrize("record,mismatched", [
    (None, False),
    (lambda path, size: b"short", False),
    (lambda path, size: _record(path, size, version=1), False),
    (lambda path, size: _record(path, size + 1), False),
    (lambda path, size: _record(path + ".other", size), True),
], ids=["none", "cut off", "old format", "another size", "another file"])
def test_without_a_matching_record_it_is_not_a_success(tmp_path, exfat, record, mismatched):
    first, second = tmp_path / "a.bin", tmp_path / "b.bin"
    first.write_bytes(b"first")
    second.write_bytes(b"second")
    exfat["record"] = record
    results = []
    paths = [str(first), str(second)]
    worker = engine.CleanupWorker(paths, approved_scope=engine.capture_cleanup_scope(paths))
    worker.finished.connect(results.append)
    worker.run()
    [result] = results
    assert not result.succeeded and result.total_bytes_freed == 0
    assert result.unverified == [str(first)]
    assert result.mismatched == ([str(first)] if mismatched else [])
    assert second.read_bytes() == b"second"         # the run stops there


def test_ntfs_still_compares_the_file_id(tmp_path, exfat, monkeypatch):
    monkeypatch.setattr(recycle_bin, "volume_filesystem", lambda _path: "NTFS")
    mine = tmp_path / "a.bin"
    mine.write_bytes(b"mine")
    result = _clean(mine)       # the fake gives it a new ID
    assert result.mismatched == [str(mine)] and not result.succeeded


def test_a_record_is_read_only_beside_a_file_in_a_bin(tmp_path):
    (tmp_path / "$Rx").write_bytes(b"x")
    (tmp_path / "$Ix").write_bytes(_record("C:\\x", 1))
    assert recycle_api.recycle_record(str(tmp_path / "$Rx")) is None
    assert recycle_api.recycle_record(str(tmp_path / "plain")) is None


# ── files on such a drive can be checked at all ──────────────────

def test_the_root_of_a_drive_needs_no_file_id(tmp_path):
    """exFAT gives its root the ID 0, which made every file on it unverifiable."""
    chain = list(ancestors(str(tmp_path / "file")))
    root_path, root = chain[-1]
    chain[-1] = (root_path, (root[0], 0, *root[2:]))
    assert chain_stamp(tuple(chain))
    folder_path, folder = chain[0]
    chain[0] = (folder_path, (folder[0], 0, *folder[2:]))
    assert chain_stamp(tuple(chain)) == b""
    assert parent_stamp(str(tmp_path / "file"))


# ── drives where Windows has none ────────────────────────────────

@pytest.mark.parametrize("kind,refusal", [
    (3, ""), (6, ""), (2, "no_recycle_bin"), (4, "no_recycle_bin"), (5, "no_recycle_bin")])
@pytest.mark.parametrize("name", ["NTFS", "exFAT"])
def test_the_kind_of_drive_decides_not_only_the_file_system(monkeypatch, name, kind, refusal):
    monkeypatch.setattr(recycle_bin, "drive_kind", lambda _path: kind)
    monkeypatch.setattr(recycle_bin, "volume_filesystem", lambda _path: name)
    assert recycle_bin.filesystem_refusal("X:/fixture") == refusal


def test_the_real_lookup_knows_the_kind_of_the_fixture_drive(tmp_path, monkeypatch):
    monkeypatch.setattr(recycle_bin, "_KIND_BY_VOLUME", {})
    assert real_drive_kind(str(tmp_path)) in (2, 3, 4, 6)
    assert recycle_bin._KIND_BY_VOLUME


def test_the_panel_says_the_drive_has_none(monkeypatch):
    from app.models import detail_actions as da
    monkeypatch.setattr(recycle_bin, "drive_kind", lambda _path: 2)
    outlook = da.bin_outlook({"path": "X:/a.iso", "is_dir": False, "size_bytes": 5})
    assert outlook.fit == da.NO_BIN
    assert "no Recycle Bin" in da.refusal_text(outlook)
