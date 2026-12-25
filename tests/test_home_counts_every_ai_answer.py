"""Home's AI card counts what was asked by hand, not only the automatic pass.

The card read the summary written when the scan ended. An answer from Ask AI
comes after that, so "—, not analyzed" stood on Home however many there were.
"""
import time

import pytest
from PySide6.QtWidgets import QApplication, QLabel

from app.i18n import tr
from app.models.ai_answers import counts_of
from app.models.finding import Finding
from app.models.smart_entity import SmartEntity
from app.screens.home import HomeScreen
from app.state import session_store as store
from app.state.scan_state import ScanState


@pytest.fixture
def profile(tmp_path, monkeypatch, qapp):
    monkeypatch.setenv("APPDATA", str(tmp_path / "profile"))
    return tmp_path


def folder(path, **over):
    path.mkdir(parents=True, exist_ok=True)
    return SmartEntity(**{**dict(path=str(path), name=path.name, entity_type="cache_folder",
                                 size_bytes=1000, risk="Safe", file_count=3), **over})


@pytest.fixture
def scan(profile):
    state = ScanState()
    state.clear()
    state._session_id = state._later.session_id = "scan-one"
    state._entities = [folder(profile / name) for name in "abc"]
    state._set_phase("complete")
    state.save_session_final("completed")
    return state


def ask(state, item, status="ready", text="An answer."):
    item.ai_status, item.ai_explanation = status, text if status == "ready" else ""
    state._on_ai_finding_updated(item)


def saved_counts():
    summary = store.load_session_summary()
    return tuple(summary[name] for name in store._AI_FIELDS)


@pytest.fixture
def home(qapp):
    made = []

    def make(state=None):
        made.append(HomeScreen())
        if state is not None:
            made[-1].set_scan_state(state)
        made[-1].refresh()
        return made[-1]
    yield make
    for screen in made:
        screen.close()
        screen.deleteLater()


def card(screen):
    """The figure on the AI card and the words under it, in what is not going away."""
    texts = [label.text() for label in screen.findChildren(QLabel) if label.isVisibleTo(screen)]
    if tr("AI PROCESSING") not in texts:
        return "", ""              # rebuilt, and shown with the next event
    at = texts.index(tr("AI PROCESSING"))
    return tuple(texts[at + 1:at + 3])


def until(want, seconds=4):
    end = time.time() + seconds
    while time.time() < end and not want():
        QApplication.processEvents()
        time.sleep(0.01)
    return want()


def test_a_manual_answer_is_on_the_card_at_once(scan, home):
    screen = home(scan)
    assert card(screen) == ("—", tr("not analyzed"))
    ask(scan, scan._entities[0])
    screen.refresh()
    assert card(screen) == ("1 / 1", tr("explanations ready"))
    ask(scan, scan._entities[1], "failed")
    screen.refresh()
    assert card(screen) == ("1 / 2", tr("explanations ready"))


def test_it_is_still_there_after_a_restart(scan, home):
    ask(scan, scan._entities[0])
    assert scan.wait_for_saves()
    assert saved_counts() == (1, 1, 0)
    assert card(home()) == ("1 / 1", tr("explanations ready"))
    again = ScanState()
    again.restore_saved_results(store.load_session())
    assert card(home(again)) == ("1 / 1", tr("explanations ready"))


def test_a_manual_answer_adds_to_the_automatic_ones(profile):
    state = ScanState()
    state.clear()
    state._session_id = state._later.session_id = "scan-two"
    state._entities = [folder(profile / "a", ai_status="ready", ai_explanation="By itself."),
                       folder(profile / "b")]
    state._set_phase("complete")
    state.save_session_final("completed")
    assert saved_counts() == (1, 1, 0)
    ask(state, state._entities[1])
    assert state.wait_for_saves()
    assert saved_counts() == (2, 2, 0)


def test_asking_again_or_for_more_detail_counts_the_item_once(scan):
    item = scan._entities[0]
    ask(scan, item)
    ask(scan, item, text="Another answer.")
    item.ai_detailed = {"status": "ready", "text": "Long."}
    scan._on_ai_finding_updated(item)
    assert scan.ai_counts() == (1, 1, 0)


def test_only_a_detailed_answer_counts_as_well(scan):
    scan._entities[0].ai_detailed = {"status": "ready", "text": "Long."}
    scan._on_ai_finding_updated(scan._entities[0])
    assert scan.ai_counts() == (1, 1, 0)
    assert counts_of([scan._entities[0].to_dict()]) == (1, 1, 0)


def test_a_file_inside_a_folder_counts_too(scan, profile):
    file = Finding(path=str(profile / "a" / "one.bin"), name="one.bin", size_bytes=5,
                   is_dir=False, extension=".bin", modified=0.0, accessed=0.0, parent="a")
    ask(scan, file)
    assert scan.ai_counts() == (1, 1, 0)
    assert scan.wait_for_saves()
    assert saved_counts() == (1, 1, 0)
    scan.save_session_final("completed")
    assert saved_counts() == (1, 1, 0), "saving the scan again must not forget it"


def test_a_question_still_open_is_not_saved_as_running(scan):
    scan._entities[1].ai_status = "analyzing"
    ask(scan, scan._entities[0])
    assert scan.ai_counts() == (1, 2, 1)
    assert scan.wait_for_saves()
    assert saved_counts() == (1, 1, 0)


def test_another_scan_s_summary_is_left_alone(scan, home):
    other = {**store.load_session_summary(), "session_id": "scan-two"}
    store._save_last_run_summary(other)
    ask(scan, scan._entities[0])
    assert scan.wait_for_saves()
    assert store.load_session_summary() == other
    assert card(home(scan)) == ("—", tr("not analyzed"))


def test_an_answer_that_comes_while_home_is_open_shows_up(scan, home):
    screen = home(scan)
    screen.show()
    ask(scan, scan._entities[0])
    assert until(lambda: card(screen)[0] == "1 / 1")
