"""Cleanup records: a small summary for Home and History, per-file details apart.

File-by-file recycling turns one folder into as many outcomes as it has
files. Home and History read every record on every visit, and with five
100,000-file cleanups each visit spent about 0.9 s on the UI thread parsing
lists it then only counted. A record is now cleanup_<id>.json (counts, totals,
the selected items with the bytes credited to each) plus
cleanup_details/<id>.json (the per-file lists), read only by
load_cleanup_detail().

These tests hold the split to "same answers as the complete record": totals,
status, explanation, uncertain counts and the TOP CLEANED breakdown. Isolated
profile only (conftest redirects %APPDATA%); nothing is deleted.
"""
import json
import random

import pytest

import app.screens.history as H
from app.services.cleanup_engine import SCOPE_REASONS, CleanupResult
from app.state import session_store as ss
from tests.test_beta8_integration_fixes import breakdown, _rows  # noqa: F401


def _previous_credit(items, succeeded, bytes_by_path):
    """History's crediting before the split, verbatim but for the return value:
    (item index, credited bytes) for each item it kept."""
    key = ss._path_key
    succeeded = {key(p) for p in succeeded}
    ancestors = set()
    for k in succeeded:
        while "/" in k:
            k = k.rsplit("/", 1)[0]
            ancestors.add(k)
    kept = [(n, item) for n, item in enumerate(items)
            if key(item.get("path", "")) in succeeded or key(item.get("path", "")) in ancestors]
    index = {key(item.get("path", "")): m for m, (_n, item) in enumerate(kept)}
    credited = [0] * len(kept)
    for path, size in bytes_by_path.items():
        k = key(path)
        if k not in succeeded or not isinstance(size, (int, float)):
            continue
        while k not in index and "/" in k:
            k = k.rsplit("/", 1)[0]
        if k in index:
            credited[index[k]] += int(size)
    return [(n, credited[m]) for m, (n, _item) in enumerate(kept)]


def _spell(rng, parts):
    sep = rng.choice(["\\", "/"])
    text = sep.join(parts)
    if rng.random() < 0.2:
        text = text.upper() if rng.random() < 0.5 else text.lower()
    if rng.random() < 0.05:
        text = text.replace(sep, sep + sep, 1)
    return text


@pytest.mark.parametrize("seed", range(40))
def test_credit_matches_the_previous_history_logic(seed):
    rng = random.Random(seed)
    names = ["Cache", "cache", "Temp", "Ünï", "a b", "x.y", "Σίσυφος", "deep"]
    paths = []
    for _ in range(rng.randint(5, 60)):
        parts = ["C:"] + [rng.choice(names) for _ in range(rng.randint(1, 5))]
        paths.append(parts + [f"f{rng.randint(0, 9)}.tmp"])
    items = []
    for _ in range(rng.randint(0, 6)):
        parts = rng.choice(paths)
        cut = rng.randint(1, len(parts))
        spelled = _spell(rng, parts[:cut])
        if rng.random() < 0.1:
            spelled += "/"
        items.append({"path": spelled, "size": rng.randint(0, 100)})
    if items and rng.random() < 0.3:
        items.append(dict(rng.choice(items)))            # a duplicate item
    succeeded = [_spell(rng, p) for p in paths if rng.random() < 0.7]
    bytes_by_path = {p: rng.randint(1, 5000) for p in succeeded}
    bytes_by_path[_spell(rng, rng.choice(paths))] = 7     # maybe not succeeded
    if succeeded:
        bytes_by_path[succeeded[0]] = "n/a"               # not a number

    new = ss.credit_cleaned_items(items, succeeded, bytes_by_path)
    assert [(n, size) for n, (cleaned, size) in enumerate(new) if cleaned] == \
        _previous_credit(items, succeeded, bytes_by_path)


def _mixed_result():
    folder = "T:\\Cache\\Browser"
    files = [f"{folder}\\f{i:04d}.dat" for i in range(2000)]
    result = CleanupResult(succeeded=files[:1990], retained_folders=[folder])
    result.bytes_by_path = {p: 100 for p in result.succeeded}
    result.total_bytes_freed = sum(result.bytes_by_path.values())
    result.failed = files[1990:1994]
    result.unverified = files[1992:1994]
    result.mismatched = files[1993:1994]
    result.unattempted = files[1994:]
    result.errors_by_path = {files[1990]: SCOPE_REASONS["changed"],
                             files[1991]: "Access is denied",
                             files[1992]: "Windows did not confirm an item in the Recycle Bin",
                             files[1993]: "Windows did not confirm an item in the Recycle Bin"}
    result.error_codes_by_path = {files[1991]: 5}
    result.skipped_kept = ["T:/kept"]
    items = [{"path": folder, "name": "Browser", "size": 300_000, "category": "Browser Data"},
             {"path": "T:/kept", "name": "kept", "size": 9, "category": "Documents"}]
    return items, result


def test_a_saved_record_is_a_summary_whatever_the_number_of_files():
    items, result = _mixed_result()
    assert ss.save_cleanup_record("s1", items, result, "recycle_bin")
    [path] = ss.sessions_dir().glob("cleanup_*.json")     # what any version lists
    summary = json.loads(path.read_text(encoding="utf-8"))
    assert "outcomes" not in summary and "errors_by_path" not in summary
    assert path.stat().st_size < 4096, "a summary must not grow with the file count"
    assert summary["schema"] == ss.CLEANUP_RECORD_SCHEMA
    assert summary["outcome_counts"]["succeeded"] == 1990
    assert [item["cleaned_bytes"] for item in summary["items"]] == [199_000, 0]
    assert [item["cleaned"] for item in summary["items"]] == [True, False]


def test_the_per_file_outcomes_round_trip_through_the_details():
    items, result = _mixed_result()
    assert ss.save_cleanup_record("s1", items, result, "recycle_bin")
    record = ss.load_cleanup_detail(ss.load_cleanup_records()[0])
    for name in ("succeeded", "failed", "unverified", "mismatched", "unattempted",
                 "skipped_kept", "retained_folders", "bytes_by_path", "errors_by_path",
                 "error_codes_by_path"):
        assert record["outcomes"][name] == getattr(result, name), name
    assert record["errors_by_path"] == result.errors_by_path


def _complete_record():
    """The one-file record save_cleanup_record wrote before the split."""
    items, result = _mixed_result()
    assert ss.save_cleanup_record("s1", items, result, "recycle_bin")
    summary = ss.load_cleanup_records()[0]
    full = ss.load_cleanup_detail(summary)
    for key in ("schema", "outcome_counts", "split"):
        full.pop(key)
    full["items"] = [{k: v for k, v in item.items() if k not in ("cleaned", "cleaned_bytes")}
                     for item in full["items"]]
    return summary, full


def test_summary_and_complete_record_give_the_same_totals_and_verdict():
    summary, full = _complete_record()
    assert ss.cleanup_totals([summary]) == ss.cleanup_totals([full])
    assert H._cleanup_status(summary) == H._cleanup_status(full)
    a, b = H._cleanup_assessment_for_history(summary), H._cleanup_assessment_for_history(full)
    assert (a.state, a.explanation_text) == (b.state, b.explanation_text)
    assert ss.cleanup_outcome_counts(summary) == ss.cleanup_outcome_counts(full)
    assert H._verification_failures(summary) == H._verification_failures(full) == 1


def test_summary_and_complete_record_show_the_same_detail(qapp, breakdown):
    summary, full = _complete_record()
    panels = [H.CleanupRecordDetail(summary), H.CleanupRecordDetail(full)]
    try:
        qapp.processEvents()
        assert len(breakdown) == 2 and breakdown[0] == breakdown[1]
        assert sum(size for *_rest, size in breakdown[0]) == summary["total_bytes_freed"]
        texts = [sorted(label.text() for label in panel.findChildren(H.QLabel))
                 for panel in panels]
        assert texts[0] == texts[1]
    finally:
        for panel in panels:
            panel.deleteLater()
        qapp.processEvents()


@pytest.mark.parametrize("items,succeeded,bytes_by_path,expected", [
    # The integration-review scenarios, now saved and read back.
    ([{"path": "C:/Cache/Browser", "size": 16_384}], ["C:/Cache/Browser/a.dat"],
     {"C:/Cache/Browser/a.dat": 4_096}, [4_096]),
    ([{"path": "C:/Cache", "size": 100_000}, {"path": "C:/Cache/Browser", "size": 50_000}],
     ["C:/Cache/Browser/a.dat", "C:/Cache/loose.tmp"],
     {"C:/Cache/Browser/a.dat": 1_000, "C:/Cache/loose.tmp": 2_000}, [1_000, 2_000]),
    ([{"path": "C:/Cache/Browser", "size": 16_384}], ["c:\\cache\\browser\\A.DAT"],
     {"c:\\cache\\browser\\A.DAT": 4_096}, [4_096]),
])
def test_history_credits_receipts_from_a_saved_record(qapp, breakdown, items, succeeded,
                                                     bytes_by_path, expected):
    result = CleanupResult(succeeded=list(succeeded), bytes_by_path=dict(bytes_by_path),
                           total_bytes_freed=sum(bytes_by_path.values()))
    assert ss.save_cleanup_record("s1", items, result, "recycle_bin")
    rows = _rows(qapp, ss.load_cleanup_records()[0], breakdown)
    assert sorted(size for *_rest, size in rows) == expected


def test_a_summary_without_its_details_still_reads(qapp, breakdown):
    """Details lost or not yet written: counts and totals stand on their own."""
    items, result = _mixed_result()
    record = ss._summary_record({
        "type": "cleanup", "record_id": "lost", "timestamp": 1, "created_at_ns": 1,
        "session_id": "s1", "mode": "recycle_bin", "follow_up_of": "",
        "total_bytes_freed": result.total_bytes_freed, "succeeded_count": 1990,
        "in_use_count": 0, "failed_count": 4, "skipped_kept_count": 1,
        "skipped_protected_count": 0, "skipped_cloud_count": 0,
        "skipped_not_recyclable_count": 0, "skipped_count": 1, "result_state": "partial",
        "items": items, "item_sizes": "measured", "errors_by_path": result.errors_by_path,
        "outcomes": {name: getattr(result, name) for name in ss._OUTCOME_LISTS + (
            "bytes_by_path", "errors_by_path", "error_codes_by_path")},
    })
    assert ss.load_cleanup_detail(record) is record
    assert [size for *_rest, size in _rows(qapp, record, breakdown)] == [199_000]


def test_details_are_not_listed_and_survive_the_sweep():
    items, result = _mixed_result()
    assert ss.save_cleanup_record("s1", items, result, "recycle_bin")
    details = list((ss.sessions_dir() / "cleanup_details").iterdir())
    assert len(details) == 1
    assert len(ss.load_cleanup_records()) == 1
    assert ss.sweep_orphaned_files(now=10**12) == (0, 0)
    assert details[0].exists()


def test_older_complete_records_read_exactly_as_before():
    legacy = {"type": "cleanup", "record_id": "old", "timestamp": 5, "mode": "recycle_bin",
              "succeeded_count": 1, "total_bytes_freed": 10, "items": [],
              "outcomes": {"succeeded": ["T:/a"], "bytes_by_path": {"T:/a": 10}}}
    path = ss._cleanup_record_path("5_old")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(legacy), encoding="utf-8")
    [record] = ss.load_cleanup_records()
    assert record == legacy and ss.load_cleanup_detail(record) is record
    assert ss.cleanup_totals()["recycled_bytes"] == 10


def test_a_permanent_cleanup_records_its_targets_not_every_file(qapp):
    # Permanent deletion now removes a folder file by file, and its record
    # listed every deleted file as a History item. It lists the targets the
    # user confirmed, as beta.7 did, each credited with what was deleted under
    # it. No worker runs here: the dialog is handed a finished result.
    from types import SimpleNamespace
    from app.screens.permanent_cleanup import PermanentCleanupDialog
    from app.services.cleanup_engine import PermanentCandidate
    folder = "T:\\Big\\Cache"
    files = [f"{folder}\\f{i:03d}.bin" for i in range(300)]
    result = CleanupResult(succeeded=files[:-1], bytes_by_path={p: 10 for p in files[:-1]},
                           total_bytes_freed=2_990, failed=files[-1:])
    targets = {folder: PermanentCandidate(b"", 3_000, False, files=300),
               "T:\\Other.tmp": PermanentCandidate(b"", 5, False)}
    dialog = PermanentCleanupDialog(targets, session_id="s1")
    dialog._worker = SimpleNamespace(wait=lambda: True)
    try:
        dialog._finished(result)
        assert dialog.history_saved
        [record] = ss.load_cleanup_records()
        assert [(i["path"], i["cleaned"], i["cleaned_bytes"]) for i in record["items"]] == [
            (folder, True, 2_990), ("T:\\Other.tmp", False, 0)]
        assert ss.cleanup_totals()["permanent_bytes"] == 2_990
    finally:
        dialog.deleteLater()
        qapp.processEvents()
