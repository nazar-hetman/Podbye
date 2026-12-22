"""Quick Cleanup spent 25 of 27 seconds proving that busy Temp folders are busy.

Measured on a real Temp folder: 311,755 entries, each asked about four times,
to turn down 2,695 of 2,715 items. The first recent file is proof enough. An
item that looks old must still be checked as strictly as before.
"""
import os
import time

import pytest

from app.services import quick_cleanup_detector as qc

DAY = 86400


@pytest.fixture
def cutoff():
    return time.time() - 7 * DAY


def _tree(root, *names, age_days=30):
    """Files and their folders, all *age_days* old."""
    when = time.time() - age_days * DAY
    for name in names:
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x")
        os.utime(path, (when, when))
    for folder, _dirs, _files in os.walk(root, topdown=False):
        os.utime(folder, (when, when))
    return root


def test_a_recent_file_settles_it_without_the_full_check(tmp_path, cutoff, monkeypatch):
    root = _tree(tmp_path / "busy", "a/b/old.bin", "a/new.bin")
    now = time.time()
    os.utime(root / "a" / "new.bin", (now, now))
    monkeypatch.setattr(qc, "_newest_mtime", lambda _p: pytest.fail("checked everything"))
    assert qc._changed_since(str(root), cutoff)


def test_an_old_item_gets_the_full_check_before_it_counts(tmp_path, cutoff, monkeypatch):
    root = _tree(tmp_path / "old", "a/b/old.bin", "c.bin")
    assert not qc._changed_since(str(root), cutoff)
    # What a folder listing had not caught up with yet.
    monkeypatch.setattr(qc, "_newest_mtime", lambda _p: time.time())
    assert qc._changed_since(str(root), cutoff)


def test_both_ways_agree_on_files_and_folders(tmp_path, cutoff):
    cases = [_tree(tmp_path / "x", "deep/er/one"), _tree(tmp_path / "y", "one", age_days=2),
             _tree(tmp_path / "z", "f") / "f", tmp_path / "missing"]
    empty = tmp_path / "empty"
    empty.mkdir()
    for path in map(str, [*cases, empty]):
        assert qc._changed_since(path, cutoff) == (qc._newest_mtime(path) > cutoff), path


def test_unreadable_means_recent(tmp_path, cutoff, monkeypatch):
    root = _tree(tmp_path / "locked", "a/b")

    def _denied(_path):
        raise PermissionError("no")

    monkeypatch.setattr(qc.os, "scandir", _denied)
    assert qc._changed_since(str(root), cutoff)


def test_a_link_inside_means_not_offered(tmp_path, cutoff, monkeypatch):
    root = _tree(tmp_path / "linked", "a/target")
    monkeypatch.setattr(qc, "is_link_or_junction",
                        lambda path, entry=None: path.endswith("target"))
    assert qc._changed_since(str(root), cutoff)


def test_cancelling_is_seen_inside_the_quick_look(tmp_path, cutoff, monkeypatch):
    root = _tree(tmp_path / "big", "a/b", "c/d")
    monkeypatch.setattr(qc._run_state, "should_cancel", lambda: True, raising=False)
    with pytest.raises(qc._Cancelled):
        qc._changed_since(str(root), cutoff)
