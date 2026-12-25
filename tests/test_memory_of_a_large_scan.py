"""What a scan keeps for every file, when a scan of whole drives has millions.

Texts many files share are held once, and the list of paths used to leave out
a file that arrives twice is held only while files arrive.
"""
import json
import time

from app.state import scan_state
from app.state.scan_state import ScanState
from tests.treebuild import mkdir, mkfile

TEXTS = ("category", "risk", "source_rule", "risk_reason", "semantic_label",
         "size", "age")


def _files():
    return [mkfile(f"C:/Program Files/App/{name}.dll", 150_000) for name in "ab"]


def _state(findings) -> ScanState:
    state = ScanState()
    state.set_scan_mode("all")
    state.set_running(True, "C:/")
    state.add_findings(findings)
    return state


def _shares_its_texts(first, second):
    for field in TEXTS:
        assert getattr(first, field) == getattr(second, field)
        assert getattr(first, field) is getattr(second, field), field


def test_files_share_the_texts_that_are_the_same():
    _shares_its_texts(*_files())


def test_files_of_a_saved_scan_share_them_too():
    saved = json.loads(json.dumps(_state(_files())._build_snapshot("stopped")))
    state = ScanState()
    state.restore_from_session(saved)
    _shares_its_texts(*state.findings)


def test_the_paths_are_not_kept_twice_once_the_walk_is_over():
    state = _state(_files())
    assert state._known_paths
    state.set_running(False)
    assert state._known_paths is None


def test_a_large_list_is_let_go_of_piece_by_piece(monkeypatch):
    monkeypatch.setattr(scan_state, "_LARGE_SCAN_THRESHOLD", 1)
    state = _state(_files())
    paths = state._known_paths
    state._forget_known_paths()
    assert state._known_paths is None
    deadline = time.monotonic() + 5
    while paths and time.monotonic() < deadline:
        time.sleep(0.01)
    assert not paths
    assert len(state.known_paths) == 2, "built again from the results when asked for"


def test_a_file_that_arrives_again_is_still_left_out():
    first, second = _files()
    state = _state([first])
    state.set_running(False)
    state.add_findings([mkfile("c:/program files/app/A.dll", 150_000), second])
    assert state.findings == [first, second]


def test_a_continued_scan_skips_what_the_saved_one_holds():
    saved = json.loads(json.dumps(_state(_files())._build_snapshot("stopped")))
    state = ScanState()
    state.restore_from_session(saved)
    assert state._known_paths is None, "opening a saved scan only to look at it"
    assert state.known_paths == {"c:/program files/app/a.dll", "c:/program files/app/b.dll"}
    state.add_findings(_files() + [mkdir("C:/New")])
    assert [f.path for f in state.findings][2:] == ["C:/New"]


def test_a_new_scan_starts_with_no_known_paths():
    state = _state(_files())
    state.clear()
    assert state.known_paths == set()
