"""S0 metadata contract, using a disposable NTFS tree and no Shell actions."""
import os
import stat
import time

import pytest

from app.services import file_stamp
from app.services.scanner import ScanWorker


pytestmark = pytest.mark.skipif(os.name != "nt", reason="Win32 metadata contract")


def _scan(root):
    worker = ScanWorker(str(root))
    findings, gaps = [], []
    worker.batch_ready.connect(findings.extend)
    worker.skipped.connect(gaps.extend)
    worker.run()
    assert not worker.error
    return {f.name: f for f in findings}, {entry["name"] for entry in gaps}


def test_scan_stamp_matches_live_handle_observation(tmp_path):
    data = tmp_path / "notes"
    data.mkdir()
    nested = data / "document.bin"
    nested.write_bytes(b"123")
    empty = tmp_path / "empty"
    empty.mkdir()
    rows, gaps = _scan(tmp_path)
    assert not gaps
    for item in (data, nested, empty):
        live = file_stamp.file_token(str(item))
        assert live is not None
        row = rows[item.name]
        assert row.scan_token == row.to_dict()["scan_token"] == live.hex()
    # Directory mtimes, add/remove events on unselected entries and Windows'
    # own folder metadata must not invalidate an individual sibling.
    (data / "desktop.ini").write_bytes(b"icon")
    os.utime(data, (10, 10))
    assert file_stamp.file_token(str(nested)).hex() == rows[nested.name].scan_token
    assert "desktop.ini" not in _scan(tmp_path)[0]


def test_same_size_rewrite_with_restored_write_time_invalidates_scan(tmp_path):
    item = tmp_path / "evidence"
    item.write_bytes(b"before")
    before = item.stat()
    token = file_stamp.file_token(str(item))
    assert token is not None
    time.sleep(.02)
    item.write_bytes(b"change")
    os.utime(item, ns=(before.st_atime_ns, before.st_mtime_ns))
    assert item.stat().st_mtime_ns == before.st_mtime_ns
    assert file_stamp.file_token(str(item)) != token


def test_stale_listing_does_not_authorize_replacement(tmp_path):
    item = tmp_path / "changed"
    item.write_bytes(b"old")
    listing = item.stat()
    item.write_bytes(b"other size")
    assert file_stamp.scan_stamp(str(item), listing) == ("", "unstable")


def test_unexamined_entries_carry_no_token(tmp_path):
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "config").write_bytes(b"fixture")
    (tmp_path / "$Recycle.Bin").mkdir()
    rows, gaps = _scan(tmp_path)
    assert not rows[".git"].scan_token
    assert rows[".git"].policy_code == "secret_or_vcs"
    assert "config" not in rows
    assert "$Recycle.Bin" in gaps


def test_os_metadata_exclusion_does_not_hide_a_directory(tmp_path):
    disguised = tmp_path / "desktop.ini"
    disguised.mkdir()
    (disguised / "notes.txt").write_bytes(b"keep")
    (tmp_path / "thumbs.db").write_bytes(b"not a cleanup target")
    rows, gaps = _scan(tmp_path)
    assert not gaps
    assert rows["desktop.ini"].is_dir
    assert rows["notes.txt"].scan_token
    assert "thumbs.db" not in rows


def test_unreadable_scan_root_leaves_other_roots_inspectable(tmp_path):
    missing = tmp_path / "missing"
    available = tmp_path / "present"
    available.mkdir()
    worker = ScanWorker("All drives", roots=[str(missing), str(available)])
    rows, skipped = [], []
    worker.batch_ready.connect(rows.extend)
    worker.skipped.connect(skipped.extend)
    worker.run()
    assert worker.error
    assert [f.path for f in rows] == [str(available)]
    assert [e["path"] for e in skipped] == [str(missing)]


def test_delete_probe_header_skips_busy_entries(tmp_path):
    item = tmp_path / "sample.tmp"
    contents = b"0123456789abcdefghijklmnop"
    item.write_bytes(contents)
    with item.open("rb"):
        assert file_stamp.temp_header(str(item)) == (b"", "busy")
    assert file_stamp.temp_header(str(item)) == (contents[:16], "")
    assert item.read_bytes() == contents


def test_named_streams_are_not_duplicates_of_plain_files(tmp_path):
    item = tmp_path / "doc"
    item.write_bytes(b"sample")
    assert not file_stamp.has_streams(str(item))
    with open(str(item) + ":Zone.Identifier", "wb") as stream:
        stream.write(b"[ZoneTransfer]\nZoneId=3")
    assert file_stamp.has_streams(str(item))
    with pytest.raises(OSError):
        file_stamp.has_streams(str(tmp_path / "missing"))


@pytest.mark.parametrize(("kind", "expected"), [
    ("case", "case_sensitive"), ("missing_id", "unreadable"),
    ("reparse", "link"), ("offline", "placeholder"),
])
def test_any_unverifiable_ancestor_blocks_a_file(tmp_path, monkeypatch, kind, expected):
    item = tmp_path / "target"
    item.write_bytes(b"sample")
    original = file_stamp._info

    def changed(handle, layout):
        if layout == file_stamp._CASE and kind == "case":
            return (1,)
        if layout == file_stamp._ID and kind == "missing_id":
            return 1, bytes(16)
        result = original(handle, layout)
        if layout == file_stamp._BASIC and kind in ("reparse", "offline"):
            flag = stat.FILE_ATTRIBUTE_REPARSE_POINT
            if kind == "offline":
                flag |= stat.FILE_ATTRIBUTE_OFFLINE
            return *result[:4], result[4] | flag
        return result

    monkeypatch.setattr(file_stamp, "_info", changed)
    assert file_stamp.path_issue(str(item)) == expected
    assert file_stamp.file_token(str(item)) is None


@pytest.mark.parametrize("path", ["relative", "C:relative", r"\\server\share\file",
                                  r"\\?\C:\folder", r"C:\file:stream", ""])
def test_non_local_or_ambiguous_paths_never_probe_a_volume(path, monkeypatch):
    monkeypatch.setattr(file_stamp.win32file, "GetDriveType",
                        lambda p: pytest.fail("unexpected volume probe"))
    assert file_stamp.path_issue(path) == "unsupported_volume"


def test_unknown_process_privilege_denies_cleanup(monkeypatch):
    def unknown(*args):
        raise OSError("query unavailable")

    monkeypatch.setattr(file_stamp.win32security, "OpenProcessToken", unknown)
    assert file_stamp.elevation_issue() == "disabled"


@pytest.mark.parametrize(("elevated", "full", "admin", "expected"), [
    (True, False, False, "elevated"),
    (False, True, False, "elevated"),
    (False, False, True, "elevated"),
    (False, False, False, ""),
])
def test_elevation_checks_include_uac_disabled(monkeypatch, elevated, full, admin, expected):
    security = file_stamp.win32security
    kind = security.TokenElevationTypeFull if full else security.TokenElevationTypeDefault
    monkeypatch.setattr(security, "GetTokenInformation",
                        lambda token, key: elevated if key == security.TokenElevation else kind)
    monkeypatch.setattr(security, "CheckTokenMembership", lambda token, group: admin)
    assert file_stamp.elevation_issue() == expected
