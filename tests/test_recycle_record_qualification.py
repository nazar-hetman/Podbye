"""Simulate Windows receipts without a Shell operation, renaming or deleting files."""
import os
import struct

import pytest

from app.services import recycle_api as api, recycle_bin as bins


@pytest.mark.parametrize("filesystem", ["exFAT", "FAT", "FAT32", "ReFS"])
@pytest.mark.parametrize("scenario, verdict", [
    ("valid", "confirmed"), ("wrong_path", "mismatched"), ("wrong_volume", "mismatched"),
    ("wrong_size", "uncertain"), ("wrong_record_size", "uncertain"),
    ("missing", "uncertain"), ("source_exists", "uncertain"), ("truncated", "uncertain"),
])
def test_record_receipt(tmp_path, monkeypatch, filesystem, scenario, verdict):
    monkeypatch.setattr(bins, "volume_filesystem", lambda _: filesystem)
    original = tmp_path / "фото 🎞.jpg"
    if scenario == "source_exists":
        original.write_bytes(b"abc")
    folder = tmp_path / "$Recycle.Bin"
    folder.mkdir()
    received = folder / "$R012.jpg"
    received.write_bytes(b"abcd" if scenario == "wrong_size" else b"abc")
    source = str(original) + (".wrong" if scenario == "wrong_path" else "")
    name = (source + "\0").encode("utf-16-le")
    size = 4 if scenario == "wrong_record_size" else 3
    record = struct.pack("<qqqi", 2, size, 0, len(name) // 2) + name
    if scenario != "missing":
        (folder / "$I012.jpg").write_bytes(record[:-1] if scenario == "truncated" else record)

    class Item:
        def GetDisplayName(self, _):
            return str(received)

    volume = received.stat().st_dev + int(scenario == "wrong_volume")
    expected = api.expected_identity(str(original), volume, 123, 3)
    assert bins.filesystem_refusal(str(original)) == ""
    assert api._identity_verdict({str(original): expected}, str(original),
                                 api._recorded_identity(Item())) == verdict


def test_ntfs_does_not_accept_a_different_file_of_the_same_size():
    path = os.path.abspath("example.txt")
    expected = api.expected_identity(path, 42, 1, 3)
    assert api._identity_verdict({path: expected}, path, (42, 2, 3)) == "mismatched"
