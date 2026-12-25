"""What made the window stand still with millions of files in memory.

Counted, not timed: how often the slow step runs is what was wrong.
"""
import gc
import random

import pytest
from PySide6.QtCore import Qt

from app.models.finding import Finding
from app.models.findings_table_model import COL_NAME, FindingsFilterProxy, FindingsTableModel
from app.models.item_key import item_key
from app.models.smart_entity import SmartEntity
from app.services import keep_list
from app.state.scan_state import ScanState


def _finding(path):
    return Finding(path=path, name=path.rsplit("/", 1)[-1], is_dir=False, size_bytes=1,
                   extension=".bin", modified=0, accessed=0, parent=path.rpartition("/")[0])


class Counted(list):
    walks = 0

    def __iter__(self):
        Counted.walks += 1
        return super().__iter__()


@pytest.fixture
def state(qapp):
    state = ScanState()
    state._findings = Counted([_finding(f"T:/a/f{i}") for i in range(5)] + [_finding("T:/a")])
    state._entities = [SmartEntity("T:/a", "a", "cache_folder"),
                       SmartEntity("T:/b", "b", "log_folder")]
    Counted.walks = 0
    yield state
    state.deleteLater()


def test_finding_an_item_does_not_walk_the_files(state):
    a, b = state._entities
    assert state.find_by_key(item_key(a)) is a and state.find_by_key(item_key(b)) is b
    assert state.find_by_path("t:\\A") is a
    assert state.find_by_key("t:/gone|cache_folder") is None
    assert Counted.walks == 0


def test_a_file_without_a_row_is_still_found(state):
    one = state._findings[2]
    assert state.find_by_key(item_key(one)) is one
    assert state.find_by_path("T:/a/F2") is one
    # The folder's own file entry, though a row stands for the same path.
    assert state.find_by_key("t:/a|") is state._findings[5]
    state._invalidate_path_index()
    state._findings = Counted()
    assert state.find_by_key(item_key(one)) is None and state.find_by_path(one.path) is None


# ── the Keep list, asked about every row ──────────────────────────

def test_an_empty_keep_list_is_answered_without_the_disk(monkeypatch, tmp_path):
    asked = []
    with monkeypatch.context() as m:
        m.setattr(keep_list, "_resolve", lambda p: asked.append(p) or p)
        assert not keep_list.is_kept(str(tmp_path / "folder"))
    assert asked == []


def test_a_list_on_screen_resolves_a_path_once(monkeypatch, tmp_path):
    asked = []
    real = keep_list.os.path.realpath
    path, resolved = str(tmp_path / "folder"), {}
    assert keep_list.keep(str(tmp_path / "other"))
    monkeypatch.setattr(keep_list.os.path, "realpath",
                        lambda p: (asked.append(p) if p == path else None) or real(p))
    for _ in range(3):
        with keep_list.remember(resolved):
            assert not keep_list.is_kept(path)
    assert len(asked) == 1
    # Outside, as in a cleanup, every question goes to the disk.
    keep_list.is_kept(path)
    keep_list.is_kept(path)
    assert len(asked) == 3


def test_a_mark_made_meanwhile_counts_at_once(tmp_path):
    path = tmp_path / "project"
    (path / "inside").mkdir(parents=True)
    with keep_list.remember({}):
        assert not keep_list.is_kept(str(path / "inside"))
        assert keep_list.keep(str(path))
        assert keep_list.is_kept(str(path / "inside"))
        assert keep_list.unkeep(str(path))
        assert not keep_list.is_kept(str(path / "inside"))


def test_nothing_is_remembered_after_an_error():
    with pytest.raises(ValueError):
        with keep_list.remember({}):
            raise ValueError
    assert getattr(keep_list._remembered, "paths", None) is None


# ── sorting ───────────────────────────────────────────────────────

def test_every_sort_gives_the_order_its_rule_says(qapp, monkeypatch):
    pick = random.Random(4)
    rows = [{"name": f"n{i}", "path": f"T:/n{i}", "size_bytes": pick.randint(0, 50),
             "reclaimable_bytes": pick.randint(0, 50), "accessed": pick.choice([0, 5, 9]),
             "modified": pick.choice([0, 3, 7]), "risk": pick.choice(["Safe", "Review"]),
             "ai_status": pick.choice(["none", "ready"])} for i in range(60)]
    model, proxy = FindingsTableModel(), FindingsFilterProxy()
    model.set_entities(rows)
    proxy.setSourceModel(model)
    asked = []
    monkeypatch.setattr(model, "data", lambda *a: asked.append(a))
    for key, _label in FindingsFilterProxy.SORT_KEYS:
        proxy.set_sort_key(key)
        proxy.sort(COL_NAME, Qt.AscendingOrder)
        order = [proxy.mapToSource(proxy.index(i, COL_NAME)) for i in range(proxy.rowCount())]
        assert len(order) == len(rows)
        assert not any(proxy.lessThan(b, a) for a, b in zip(order, order[1:])), key
    assert not asked, "went through data() for every comparison"


# ── garbage collection during a scan ──────────────────────────────

@pytest.fixture
def usual():
    from app.services import gc_pause
    gc_pause.scan_ended(False)
    before = gc.get_threshold()
    yield before
    gc_pause.scan_ended(False)
    gc.unfreeze()
    assert gc.get_threshold() == before


@pytest.mark.parametrize("end", ["complete", "stopped", "error"])
def test_no_full_collection_while_a_scan_runs(state, usual, end):
    state.set_running(True, "T:/")
    state.set_running(True, "T:/")          # a second start must not lose the usual values
    assert gc.get_threshold()[:2] == usual[:2] and gc.get_threshold()[2] > 10_000
    state._throttle.stop()
    state._autosave.stop()
    state._set_phase("duplicates")
    assert gc.get_threshold() != usual
    state._set_phase(end)
    assert gc.get_threshold() == usual


def test_only_large_results_are_set_aside_and_a_new_scan_lets_them_go(state, usual, monkeypatch):
    from app.state import scan_state
    gc.unfreeze()
    state.set_running(True, "T:/")
    state._throttle.stop()
    state._autosave.stop()
    state._set_phase("complete")
    assert gc.get_freeze_count() == 0
    monkeypatch.setattr(scan_state, "_LARGE_SCAN_THRESHOLD", 3)
    state.set_running(True, "T:/")
    state._throttle.stop()
    state._autosave.stop()
    state._set_phase("complete")
    assert gc.get_freeze_count() > 0
    state.clear()
    assert gc.get_freeze_count() == 0
