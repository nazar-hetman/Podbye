"""What the two cleanup questions say about the drive, and the check on test disks."""
import importlib.util
import os
import pathlib
import types

import pytest
from PySide6.QtWidgets import QLabel

from app.screens.permanent_cleanup import PermanentCleanupDialog
from app.services import cleanup_engine as engine
from app.services import recycle_bin


def _text(dialog):
    return "\n".join(label.text() for label in dialog.findChildren(QLabel))


@pytest.mark.parametrize("filesystem,warned", [
    ("exFAT", True), ("FAT32", True), ("FAT", True), ("NTFS", False), ("ReFS", False), ("", False)])
def test_drives_without_a_time_of_last_change_are_named_once(monkeypatch, filesystem, warned):
    monkeypatch.setattr(recycle_bin, "volume_filesystem", lambda _path: filesystem)
    note = recycle_bin.quiet_edit_note(["F:\\a", "F:\\b\\c"])
    assert note.count("F: uses") == (1 if warned else 0)
    assert bool(note) is warned


def test_the_permanent_question_says_both(qapp, monkeypatch):
    monkeypatch.setattr(recycle_bin, "volume_filesystem", lambda _path: "exFAT")
    dialog = PermanentCleanupDialog(
        {"F:\\x\\big.bin": engine.PermanentCandidate(b"", 0, False, "", "no_recycle_bin", 1, 1)},
        session_id="s")
    text = _text(dialog)
    assert "F: has no Recycle Bin." in text
    assert "can't be undone" in text
    assert "F: uses exFAT" in text
    assert "1 of these files also exist under another name" in text
    dialog.deleteLater()


def test_a_file_with_a_second_name_is_recognised(tmp_path):
    alone, one, two = (tmp_path / name for name in ("alone", "one", "two"))
    alone.write_bytes(b"12345")
    one.write_bytes(b"123")
    os.link(one, two)
    members = [types.SimpleNamespace(path=str(p), size=p.stat().st_size) for p in (alone, one)]
    members.append(types.SimpleNamespace(path=str(tmp_path / "gone"), size=9))
    assert engine._with_other_names(members) == (1, 3)


# ── tools/qualify_volume.py deletes for real, so it may only touch its own disks ──

@pytest.fixture
def qualify(monkeypatch):
    path = pathlib.Path(__file__).resolve().parents[1] / "tools" / "qualify_volume.py"
    spec = importlib.util.spec_from_file_location("qualify_volume", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "volume", lambda _root: ("PODBYETEST", "NTFS", 0))
    monkeypatch.setattr(module.shutil, "disk_usage",
                        lambda _root: types.SimpleNamespace(total=4 * 1024 ** 3))
    return module


def test_the_test_disk_is_accepted(qualify):
    qualify.refuse_other_disks("Q:\\", "NTFS")


@pytest.mark.parametrize("label,filesystem,size,root", [
    ("Data", "NTFS", 4, "Q:\\"), ("", "NTFS", 4, "Q:\\"),
    ("PODBYETEST", "exFAT", 4, "Q:\\"), ("PODBYETEST", "NTFS", 500, "Q:\\"),
    ("PODBYETEST", "NTFS", 4, os.environ.get("SystemDrive", "C:") + "\\"),
])
def test_any_other_disk_is_refused(qualify, monkeypatch, label, filesystem, size, root):
    monkeypatch.setattr(qualify, "volume", lambda _root: (label, filesystem.upper(), 0))
    monkeypatch.setattr(qualify.shutil, "disk_usage",
                        lambda _root: types.SimpleNamespace(total=size * 1024 ** 3))
    with pytest.raises(SystemExit):
        qualify.refuse_other_disks(root, "NTFS")
