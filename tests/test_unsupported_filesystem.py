"""T0: in beta.8, cleanup recycles only on qualified file systems (NTFS).

Podbye confirms each recycle by the recycled item's file ID. FAT32 and exFAT
derive that ID from the directory entry's position, so the move into
$Recycle.Bin changes it and every recycle would be reported as a different
file. ReFS has not been qualified yet. Anything but NTFS, including a file
system that cannot be read, is therefore refused before Windows is asked to
do anything, and the refusal never offers permanent deletion instead.

Nothing here reaches the Shell or deletes anything: the single-file recycler
and the batch recycler are spies, and permanent deletion fails the test if it
is ever reached. Only the real-lookup tests read volume information.
"""
import os
import string

import pytest

from app.services import cleanup_engine as engine
from app.services import recycle_bin
from app.services.recycle_api import BatchReceipt
# Captured at import, before conftest pins the lookup to NTFS for each test.
from app.services.recycle_bin import volume_filesystem as real_volume_filesystem
from app.services.recycle_bin import RecyclePolicy
from tests.outcome_helpers import assert_outcome_accounting

UNQUALIFIED = ["exFAT", "FAT32", "FAT", "ReFS", ""]


def run(worker):
    results = []
    worker.finished.connect(results.append)
    worker.run()
    return results[0]


@pytest.fixture
def drives(monkeypatch):
    """Assign file systems to folders; record every recycle request.

    Returns (filesystems, recycled): filesystems maps a folder to the name
    its volume reports (anything not listed reads as NTFS), recycled collects
    every path handed to either recycler.
    """
    filesystems = {}

    def volume_filesystem(path):
        path = os.path.abspath(path)
        for folder, name in filesystems.items():
            if path == folder or path.startswith(folder + os.sep):
                return name
        return "NTFS"

    recycled = []

    def recycle_one(path, *_args, **_kwargs):
        recycled.append(path)

    def recycle_batch(paths, *_args, **_kwargs):
        recycled.extend(paths)
        return BatchReceipt(confirmed=tuple(paths))

    monkeypatch.setattr(recycle_bin, "volume_filesystem", volume_filesystem)
    monkeypatch.setattr(recycle_bin, "recycle_bin_policy",
                        lambda _path: RecyclePolicy(False, 10**15))
    monkeypatch.setattr(engine, "_cloud_roots", lambda: {})
    monkeypatch.setattr(engine, "_recycle_one", recycle_one)
    monkeypatch.setattr(engine, "recycle_batch", recycle_batch)
    monkeypatch.setattr(engine, "_delete_one",
                        lambda *_: pytest.fail("permanent deletion was reached"))
    return filesystems, recycled


def _drive(tmp_path, name):
    folder = tmp_path / name
    folder.mkdir()
    return folder


# ── the qualification rule ───────────────────────────────────────

@pytest.mark.parametrize("name,refused", [
    ("NTFS", False), ("ntfs", False),
    ("exFAT", True), ("FAT32", True), ("FAT", True), ("ReFS", True), ("", True),
])
def test_only_ntfs_is_qualified(monkeypatch, name, refused):
    monkeypatch.setattr(recycle_bin, "volume_filesystem", lambda _path: name)
    assert recycle_bin.filesystem_refusal("X:/fixture") == (
        "filesystem_unsupported" if refused else "")


def test_the_real_lookup_reads_the_fixture_volume(tmp_path):
    assert real_volume_filesystem(str(tmp_path))


def test_the_file_system_is_remembered_for_its_volume(tmp_path, monkeypatch):
    # Asked for every file Windows is about to recycle; the volume lookup
    # behind it cost ~2 ms a file. The name is kept per volume (st_dev).
    monkeypatch.setattr(recycle_bin, "_FILESYSTEM_BY_VOLUME", {})
    name = real_volume_filesystem(str(tmp_path))
    assert name
    assert recycle_bin._FILESYSTEM_BY_VOLUME == {os.lstat(tmp_path).st_dev: name}
    assert real_volume_filesystem(str(tmp_path)) == name


def test_a_lookup_that_does_not_match_the_volume_is_not_remembered(tmp_path, monkeypatch):
    # Remembered only when the volume Windows reports is the one the file
    # is on: a mismatch (a mount point, a remapped drive) is looked up anew.
    from types import SimpleNamespace
    monkeypatch.setattr(recycle_bin, "_FILESYSTEM_BY_VOLUME", {})
    other = os.lstat(tmp_path).st_dev ^ 1
    monkeypatch.setattr(os, "lstat", lambda *_a, **_k: SimpleNamespace(st_dev=other))
    assert real_volume_filesystem(str(tmp_path))
    assert recycle_bin._FILESYSTEM_BY_VOLUME == {}


def test_a_volume_that_cannot_be_read_is_refused(monkeypatch):
    unused = next((f"{d}:\\" for d in reversed(string.ascii_uppercase)
                   if not os.path.exists(f"{d}:\\")), None)
    if unused is None:
        pytest.skip("every drive letter is in use")
    assert real_volume_filesystem(unused + "fixture") == ""
    monkeypatch.setattr(recycle_bin, "volume_filesystem", real_volume_filesystem)
    assert recycle_bin.filesystem_refusal(unused + "fixture") == "filesystem_unsupported"


def test_the_engine_refuses_before_reading_the_bin_policy(monkeypatch):
    monkeypatch.setattr(recycle_bin, "volume_filesystem", lambda _path: "exFAT")
    monkeypatch.setattr(recycle_bin, "recycle_bin_policy",
                        lambda _path: pytest.fail("policy read for a refused volume"))
    assert engine._refuses_to_recycle("F:/fixture", 1) == "filesystem_unsupported"


# ── the cleanup paths ────────────────────────────────────────────

@pytest.mark.parametrize("name", UNQUALIFIED)
def test_a_single_file_is_kept_and_the_run_continues(tmp_path, drives, name):
    filesystems, recycled = drives
    other = _drive(tmp_path, "other")
    filesystems[str(other)] = name
    refused = other / "fixture.bin"
    refused.write_bytes(b"fixture")
    kept_going = tmp_path / "ntfs.bin"
    kept_going.write_bytes(b"ntfs")
    paths = [str(refused), str(kept_going)]

    result = run(engine.CleanupWorker(paths,
                                       approved_scope=engine.capture_cleanup_scope(paths)))

    assert result.skipped_not_recyclable == {str(refused): "filesystem_unsupported"}
    assert recycled == [str(kept_going)]
    assert result.succeeded == [str(kept_going)]
    assert not result.failed and not result.unverified and not result.unattempted
    assert not result.permanent_candidates
    assert refused.read_bytes() == b"fixture"
    assert_outcome_accounting(result, paths)


def test_a_folder_is_kept_whole_and_none_of_its_files_is_submitted(tmp_path, drives):
    filesystems, recycled = drives
    other = _drive(tmp_path, "other")
    filesystems[str(other)] = "exFAT"
    root = other / "cache"
    root.mkdir()
    for name in ("a", "b"):
        (root / name).write_bytes(name.encode())

    result = run(engine.CleanupWorker([str(root)],
                                       approved_scope=engine.capture_cleanup_scope([str(root)])))

    assert result.skipped_not_recyclable == {str(root): "filesystem_unsupported"}
    assert recycled == []
    assert not result.succeeded and not result.failed and not result.unattempted
    assert not result.permanent_candidates
    assert sorted(os.listdir(root)) == ["a", "b"]


def test_an_empty_folder_is_reported_with_the_file_system_reason(tmp_path, drives):
    # An empty folder has no members, which used to send every refusal to
    # "batch_capacity" ("select fewer files"), advice that is wrong here.
    filesystems, recycled = drives
    other = _drive(tmp_path, "other")
    filesystems[str(other)] = "exFAT"
    root = other / "empty"
    root.mkdir()

    result = run(engine.CleanupWorker([str(root)],
                                       approved_scope=engine.capture_cleanup_scope([str(root)])))

    assert result.skipped_not_recyclable == {str(root): "filesystem_unsupported"}
    assert recycled == []
    assert not result.permanent_candidates
    assert root.is_dir()


def test_only_bin_refusals_offer_permanent_deletion(tmp_path, drives, monkeypatch):
    # Control in the same run: a file too large for the bin on NTFS still
    # gets its separately-confirmed permanent offer; the exFAT file never does.
    filesystems, recycled = drives
    other = _drive(tmp_path, "other")
    filesystems[str(other)] = "exFAT"
    unsupported = other / "fixture.bin"
    unsupported.write_bytes(b"fixture")
    big = tmp_path / "big.bin"
    big.write_bytes(b"too large")
    monkeypatch.setattr(recycle_bin, "recycle_bin_policy",
                        lambda path: RecyclePolicy(False, 1 if path == str(big)
                                                   else 10**15))
    paths = [str(unsupported), str(big)]

    result = run(engine.CleanupWorker(paths,
                                       approved_scope=engine.capture_cleanup_scope(paths)))

    assert result.skipped_not_recyclable == {str(unsupported): "filesystem_unsupported",
                                             str(big): "too_large"}
    assert list(result.permanent_candidates) == [str(big)]
    assert recycled == []


def test_the_legacy_recycle_path_refuses_too(tmp_path, drives):
    filesystems, recycled = drives
    other = _drive(tmp_path, "other")
    filesystems[str(other)] = "FAT32"
    refused = other / "fixture.bin"
    refused.write_bytes(b"fixture")

    result = engine.move_to_recycle_bin([str(refused)])

    assert result.skipped_not_recyclable == {str(refused): "filesystem_unsupported"}
    assert recycled == []
    assert not result.permanent_candidates
    assert refused.exists()


# ── what the user is told ────────────────────────────────────────

HEADLINE = ("This drive's file system is not supported for cleanup in this "
            "version. Nothing was deleted.")
DETAIL = ("In this beta, Podbye recycles only from NTFS drives, where it can "
          "confirm which file Windows moved. This is a temporary limitation, "
          "and scanning this drive still works. You can delete these files "
          "yourself in File Explorer.")
BREAKDOWN = "file system not supported"
ITEM_REASON = ("This drive's file system is not supported for cleanup in this "
               "version. Nothing was removed.")


def test_the_result_names_the_file_system_and_that_it_is_temporary():
    from app.services.cleanup_result_classifier import assess_cleanup_counts

    nothing = assess_cleanup_counts(succeeded_count=0, in_use_count=0, failed_count=0,
                                    not_recyclable_count=2,
                                    not_recyclable_reason="filesystem_unsupported")
    assert nothing.state == "not_recyclable"
    assert nothing.explanation_text == HEADLINE + "\n\n" + DETAIL
    assert nothing.breakdown_label == BREAKDOWN

    partly = assess_cleanup_counts(succeeded_count=3, in_use_count=0, failed_count=0,
                                   not_recyclable_count=1,
                                   not_recyclable_reason="filesystem_unsupported")
    assert partly.state == "partial"
    assert HEADLINE in partly.explanation_text and DETAIL in partly.explanation_text


def test_the_dialog_lists_the_item_with_its_reason(qapp):
    from app.screens.cleanup_dialog import CleanupConfirmDialog
    from app.services.cleanup_engine import CleanupResult

    item = {"path": "F:/cache", "name": "cache", "category": "Cache & Temp",
            "risk": "Review", "size_bytes": 1024, "reclaimable_bytes": 1024,
            "entity_type": "cache_folder", "actionability": "recycle"}
    dlg = CleanupConfirmDialog([item])
    dlg.show()
    qapp.processEvents()
    try:
        dlg._armed = dlg._armed_targets()
        dlg._on_finished(CleanupResult(
            skipped_not_recyclable={"F:/cache": "filesystem_unsupported"}))
        qapp.processEvents()
        assert ("Kept on disk", "F:/cache", ITEM_REASON) in dlg._issues
    finally:
        dlg.close()
        dlg.deleteLater()
        qapp.processEvents()


@pytest.mark.parametrize("key", [HEADLINE, DETAIL, BREAKDOWN, ITEM_REASON],
                         ids=["headline", "detail", "breakdown", "item"])
@pytest.mark.parametrize("code", ["de", "es", "fr", "pl", "uk"])
def test_every_line_is_translated(code, key):
    import json
    from pathlib import Path

    path = Path(__file__).resolve().parent.parent / "app" / "locales" / f"{code}.json"
    value = json.loads(path.read_text(encoding="utf-8")).get(key)
    assert value and value != key
    if key == DETAIL:
        assert "NTFS" in value
