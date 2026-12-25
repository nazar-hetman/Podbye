"""What made the window stand still with millions of files in memory.

Counted, not timed: how often the slow step runs is what was wrong.
"""

import pytest

from app.models.finding import Finding
from app.models.item_key import item_key
from app.models.smart_entity import SmartEntity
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
