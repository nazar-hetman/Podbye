"""S1 reads only the selected part of the original scan in its worker."""
import os
import threading

import pytest

from app.services import cleanup_engine as engine
from tests.cleanup_plan import isolated_disk
from tests.scan_fixture import completed_scan


def _file(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"same contents")
    return str(path)


def _row(path, **fields):
    return dict(path=str(path), risk="Review", **fields)


def test_borrowing_a_scan_does_not_walk_it_on_the_gui_thread(tmp_path, monkeypatch, qapp):
    isolated_disk(monkeypatch)
    files = [_file(tmp_path / p / "test.bin") for p in ("a", "b", "unrelated")]
    state = completed_scan(tmp_path)
    threads = []

    class Findings(list):
        def __iter__(self):
            threads.append(threading.get_ident())
            return super().__iter__()

    state._findings = Findings(state._findings)
    paths = [os.path.dirname(p) for p in files[:2]]
    worker = engine.ScopeCaptureWorker(paths, scan_scope=state.cleanup_scope_source(),
                                       selection_scopes=[_row(p) for p in paths])
    assert not threads
    captures = []
    worker.captured.connect(captures.append)
    worker.start()
    assert worker.wait(5000)
    qapp.processEvents()
    assert len(threads) == 1 and threads[0] != threading.get_ident()
    assert {item.path for plan in captures[0].plans.values() for item in plan} == set(files[:2])


def test_partition_includes_skips_overlapping_trees_and_keeper_only(tmp_path):
    outer = tmp_path / "a"
    inner = outer / "b"
    nested = _file(inner / "nested.bin")
    peer = _file(outer / "peer.bin")
    keeper = _file(tmp_path / "keeper.bin")
    duplicate = _file(tmp_path / "duplicate.bin")
    selected = _file(tmp_path / "selected.bin")
    other = _file(tmp_path / "ab" / "unrelated.bin")
    state = completed_scan(tmp_path)
    state.add_skipped_entries([{"path": nested}])
    rows = {str(outer): _row(outer), str(inner): _row(inner),
            duplicate: _row(keeper, entity_type="duplicate_group",
                            removable_duplicate_paths=[duplicate]),
            selected: _row(tmp_path, removable_file_paths=[selected, other])}
    observed, trees = engine._selected_observations(state.cleanup_scope_source(), rows, lambda: False)
    assert set(observed) == {str(outer), str(inner), duplicate, keeper, selected}
    assert set(trees[str(outer)]) == {str(inner), nested, peer}
    assert trees[str(inner)] == {nested: None}
    assert trees[str(outer)][nested] is None
    assert observed[keeper] == state.cleanup_scan_scope()[keeper]


def test_a_matching_keeper_still_requires_its_original_stamp(tmp_path, monkeypatch):
    isolated_disk(monkeypatch)
    keeper = _file(tmp_path / "keeper.bin")
    duplicate = _file(tmp_path / "duplicate.bin")
    state = completed_scan(keeper, duplicate)
    rows = [_row(keeper, entity_type="duplicate_group", removable_duplicate_paths=[duplicate])]
    source = state.cleanup_scope_source()
    capture = engine.capture_cleanup_scope([duplicate], scan_scope=source, selection_scopes=rows)
    assert capture.plans[duplicate][0].keeper == keeper
    os.utime(keeper, (1234567890, 1234567890))
    capture = engine.capture_cleanup_scope([duplicate], scan_scope=source, selection_scopes=rows)
    assert not capture.plans and capture.reasons == {duplicate: "keeper_mismatch"}


def test_skipped_path_vetoes_only_its_owner_and_honors_exclusions(tmp_path, monkeypatch):
    isolated_disk(monkeypatch)
    outer = tmp_path / "outer"
    blocked = _file(outer / "unreadable.bin")
    peer = _file(outer / "peer.bin")
    independent = _file(tmp_path / "independent.bin")
    state = completed_scan(tmp_path)
    state.add_skipped_entries([{"path": blocked}])
    roots = [str(outer), independent]
    rows = [_row(outer), _row(independent, is_dir=False)]
    source = state.cleanup_scope_source()
    capture = engine.capture_cleanup_scope(roots, scan_scope=source, selection_scopes=rows)
    assert capture.reasons == {str(outer): "incomplete_scope"}
    assert set(capture.plans) == {independent}
    rows[0]["contained_paths"] = [blocked]
    capture = engine.capture_cleanup_scope(roots, scan_scope=source, selection_scopes=rows)
    assert not capture.reasons
    assert [item.path for item in capture.plans[str(outer)]] == [peer]


@pytest.mark.parametrize("when", ["before", "during"])
def test_cancel_during_selection_never_probes_the_disk(tmp_path, monkeypatch, when):
    path = _file(tmp_path / "file.bin")
    state = completed_scan(path)
    visited = []

    class Findings(list):
        def __iter__(self):
            for i in range(4096):
                visited.append(i)
                if i == 12:
                    worker.cancel()
                yield self[0]

    state._findings = Findings(state._findings)
    monkeypatch.setattr(engine, "_cloud_roots", lambda: pytest.fail("late cancellation"))
    worker = engine.ScopeCaptureWorker([path], scan_scope=state.cleanup_scope_source(),
                                       selection_scopes=[_row(path)])
    captures = []
    worker.captured.connect(captures.append)
    if when == "before":
        worker.cancel()
    worker.run()
    assert captures[0].cancelled and not captures[0].plans
    if when == "before":
        assert not visited
    else:
        assert 12 < len(visited) < 256


@pytest.mark.parametrize("when", ["before", "during", "publish"])
def test_source_revision_must_still_match_when_publishing(tmp_path, monkeypatch, when):
    isolated_disk(monkeypatch)
    path = _file(tmp_path / "file.bin")
    state = completed_scan(path)

    class Findings(list):
        def __iter__(self):
            yield from super().__iter__()
            if when == "during":
                state.clear()

    state._findings = Findings(state._findings)
    source = state.cleanup_scope_source()
    if when == "before":
        state.clear()
    progress = (lambda _: state.clear()) if when == "publish" else None
    capture = engine.capture_cleanup_scope(
        [path], scan_scope=source, selection_scopes=[_row(path)], progress=progress)
    assert not capture.plans
    assert capture.reasons == {path: "session_changed"}
