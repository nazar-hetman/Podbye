"""Execution regressions from cleanup review. No Shell operations."""
from pathlib import Path

import pytest

from app.services import cleanup_engine as engine
from tests.cleanup_plan import isolated_disk, run_cleanup, worker_for


@pytest.fixture
def recycled(monkeypatch):
    isolated_disk(monkeypatch)
    calls = []
    monkeypatch.setattr(engine, "_recycle_one", calls.append)
    return calls


def _put(path):
    path.parent.mkdir(exist_ok=True)
    path.write_bytes(b"fixture")
    return str(path)


def test_keeper_changed_during_cloud_lookup(tmp_path, monkeypatch, recycled):
    keeper = _put(tmp_path / "primary.bin")
    extra = _put(tmp_path / "copy.bin")
    rows = [{"path": keeper, "entity_type": "duplicate_group", "risk": "Review",
             "removable_duplicate_paths": [extra]}]
    worker = worker_for([extra], selection_scopes=rows)
    assert worker._capture.plans[extra]

    def cloud_lookup():
        Path(keeper).write_bytes(b"different")
        return {}

    monkeypatch.setattr(engine, "_cloud_roots", cloud_lookup)
    result = run_cleanup(worker)
    assert not recycled and result.policy_codes_by_path[extra] == "keeper_mismatch"


def test_cancel_before_start_accounts_for_every_file(tmp_path, recycled):
    paths = [_put(tmp_path / name) for name in ("a.bin", "b.bin")]
    worker = worker_for(paths)
    worker.cancel()
    result = run_cleanup(worker)
    assert result.cancelled and not recycled
    assert set(result.unattempted) == set(paths)
    assert result.policy_codes_by_path == dict.fromkeys(paths, "cancelled")


def test_changed_member_stops_its_tree_only(tmp_path, monkeypatch, recycled):
    folder = tmp_path / "collection"
    for name in ("a.bin", "b.bin", "c.bin"):
        _put(folder / name)
    other = _put(tmp_path / "other.bin")
    worker = worker_for([folder, other])
    first, middle, last = [item.path for item in worker._capture.plans[str(folder)]]

    def recycle(path):
        if path == first:
            Path(middle).write_bytes(b"changed after approval")
        recycled.append(path)

    monkeypatch.setattr(engine, "_recycle_one", recycle)
    result = run_cleanup(worker)
    assert recycled == result.succeeded == [first, other]
    assert result.policy_codes_by_path[middle] == "changed"
    assert last in result.policy_codes_by_path


def test_overlapping_selections_are_order_independent(tmp_path, recycled):
    parent = str(tmp_path / "collection")
    member = _put(Path(parent) / "member.bin")
    rows = [{"path": parent, "risk": "Optional"},
            {"path": parent, "risk": "Review", "removable_file_paths": [member]}]
    for paths in ([parent, member], [member, parent]):
        recycled.clear()
        result = run_cleanup(worker_for(paths, selection_scopes=rows))
        assert recycled == result.succeeded == [member]
        assert result.policy_codes_by_path == {member: "recycled"}


def test_missing_risk_refuses_cleanup(tmp_path, recycled):
    path = _put(tmp_path / "example.docx")
    result = run_cleanup(worker_for([path], selection_scopes=[{"path": path}]))
    assert not recycled and result.policy_codes_by_path[path] == "invalid_plan"


def test_followup_keeps_unattempted_files_and_session_change():
    original = engine.CleanupResult(unattempted=["first.tmp"])
    retry = engine.CleanupResult(unattempted=["second.tmp"], session_changed=True,
                                 policy_codes_by_path={"second.tmp": "session_changed"})
    merged = engine.merge_permanent_followup(original, retry)
    assert merged.session_changed and merged.unattempted == ["first.tmp", "second.tmp"]
    assert merged.policy_codes_by_path["second.tmp"] == "session_changed"
    assert original.unattempted == ["first.tmp"] and not original.session_changed


@pytest.mark.parametrize("duplicate_first", [True, False])
def test_file_list_cannot_override_duplicate_keeper(tmp_path, recycled, duplicate_first):
    keeper = _put(tmp_path / "first.txt")
    extra = _put(tmp_path / "second.txt")
    paths = [keeper, extra]
    rows = [{"entity_type": "duplicate_group", "risk": "Review", "path": keeper,
             "removable_duplicate_paths": [extra]},
            {"path": str(tmp_path), "removable_file_paths": paths, "risk": "Review"}]
    if not duplicate_first:
        rows.reverse()
    result = run_cleanup(worker_for(paths, selection_scopes=rows))
    assert not recycled and not result.succeeded
    assert result.policy_codes_by_path == dict.fromkeys(paths, "keeper_conflict")
