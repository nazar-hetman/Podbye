"""What is learned after a scan was saved is there when it is opened again.

Reading one more drive for duplicates can take an hour, and its result used to
be lost with the window, like every AI answer asked for after the scan. Both
are kept beside the scan now, and dropped once the files they are about have
another size or date.
"""
import json
import os
import time

import pytest
from PySide6.QtWidgets import QApplication

from app.config.settings_store import SettingsStore
from app.models.item_key import item_key
from app.models.smart_entity import SmartEntity
from app.services import ai_explainer as ax
from app.services import unchanged
from app.services.duplicate_detector import _File, build_group, without_copies
from app.state import session_store as store
from app.state.scan_state import ScanState


@pytest.fixture
def sessions(tmp_path, monkeypatch, qapp):
    monkeypatch.setenv("APPDATA", str(tmp_path / "profile"))
    return tmp_path / "profile" / "Podbye" / "sessions"


def _until(want, seconds=5):
    end = time.time() + seconds
    while time.time() < end and not want():
        QApplication.processEvents()
        time.sleep(0.01)
    return want()


def _settle(seconds=0.4):
    """Long enough for a check in the background to have said something."""
    _until(lambda: False, seconds)


def _file(path, content=b"same bytes", date=1_700_000_000):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    os.utime(path, (date, date))
    return path


def _group(*paths):
    return build_group([_File(str(p), p.stat().st_size, p.stat().st_mtime,
                              os.path.splitdrive(str(p))[0] + "\\", None, ()) for p in paths])


def _folder(path, **over):
    path.mkdir(parents=True, exist_ok=True)
    return SmartEntity(**{**dict(path=str(path), name=path.name, entity_type="cache_folder",
                                 size_bytes=1000, risk="Safe", file_count=3), **over})


def _finished(*entities, session_id="scan-one"):
    """A scan that is complete and saved, as Analyze leaves it."""
    state = ScanState()
    state.clear()
    state._session_id = state._later.session_id = session_id
    state._entities = list(entities)
    state._set_phase("complete")
    state.save_session_final("completed")
    return state


def _answer(state, item, text="Quick.", detailed=""):
    if text:
        item.ai_status, item.ai_explanation = "ready", text
        item.ai_model, item.ai_language, item.ai_advice = "m", "Ukrainian", "keep"
    if detailed:
        item.ai_detailed = {"status": "ready", "text": detailed, "language": "German"}
    state._on_ai_finding_updated(item)


def _reopened(session_id=""):
    data = store.load_session_by_id(session_id) if session_id else store.load_session()
    state = ScanState()
    state.restore_saved_results(data)
    return state


def _groups(state):
    return [e for e in state.entities if e.entity_type == "duplicate_group"]


# ── kept ──────────────────────────────────────────────────────────

@pytest.mark.parametrize("session_id", ["", "scan-one"], ids=["last run", "from History"])
def test_a_later_comparison_is_there_after_a_restart(sessions, tmp_path, session_id):
    a, b, c = (_file(tmp_path / n / "setup.zip") for n in "abc")
    old = _group(a, b)
    state = _finished(old, _folder(tmp_path / "cache"))
    state.set_duplicate_groups([_group(a, b, c)], {a.stat().st_size})
    assert state.wait_for_saves()

    again = _reopened(session_id)
    _settle()
    (group,) = _groups(again)
    assert {row["path"] for row in group.duplicate_locations} == {str(a), str(b), str(c)}
    assert len(again.entities) == 2, "in place of the old group, beside the rest"


def test_both_answers_are_there_after_a_restart(sessions, tmp_path):
    folder = _folder(tmp_path / "cache")
    _file(tmp_path / "cache" / "deep" / "x.bin")
    state = _finished(folder)
    _answer(state, folder, detailed="Long.")
    assert state.wait_for_saves()

    again = _reopened()
    _settle()
    (item,) = again.entities
    assert (item.ai_status, item.ai_explanation, item.ai_model, item.ai_language,
            item.ai_advice) == ("ready", "Quick.", "m", "Ukrainian", "keep")
    assert (item.ai_detailed["text"], item.ai_detailed["language"]) == ("Long.", "German")


def test_an_answer_added_to_a_reopened_scan_keeps_the_earlier_ones(sessions, tmp_path):
    one, two = _folder(tmp_path / "one"), _folder(tmp_path / "two")
    state = _finished(one, two)
    _answer(state, one)
    assert state.wait_for_saves()
    second = _reopened("scan-one")
    _answer(second, second.find_by_path(two.path), "Two.")
    assert second.wait_for_saves()
    assert [e.ai_explanation for e in _reopened("scan-one").entities] == ["Quick.", "Two."]


def test_the_scan_itself_and_history_are_not_written_again(sessions, tmp_path):
    a, b = (_file(tmp_path / n / "setup.zip") for n in "ab")
    folder = _folder(tmp_path / "cache")
    state = _finished(folder)
    before = {p.name: p.read_bytes() for p in sessions.glob("*.json")}
    folder.size_bytes = 0                       # as a cleanup leaves the row
    _answer(state, folder)
    state.set_duplicate_groups([_group(a, b)], {a.stat().st_size})
    assert state.wait_for_saves()
    after = {p.name: p.read_bytes() for p in sessions.glob("*.json")}
    assert set(after) - set(before) == {"later_scan-one.json"}
    # The summary Home reads says how many answers there are, and nothing else new.
    name = "last_run_summary.json"
    was, now = json.loads(before.pop(name)), json.loads(after[name])
    assert now == {**was, "ai_ready_count": 1, "ai_attempted_count": 1}
    assert {name: after[name] for name in before} == before


def test_it_belongs_to_its_own_scan(sessions, tmp_path):
    folder = _folder(tmp_path / "cache")
    first = _finished(folder)
    _answer(first, folder)
    first.clear()                               # a new scan starts at once
    first.wait_for_saves()
    _finished(_folder(tmp_path / "cache"), session_id="scan-two")
    assert _reopened().entities[0].ai_explanation == ""
    assert _reopened("scan-one").entities[0].ai_explanation == "Quick."


def test_groups_saved_with_the_scan_later_on_win(sessions, tmp_path):
    a, b, c = (_file(tmp_path / n / "setup.zip") for n in "abc")
    state = _finished()
    state.set_duplicate_groups([_group(a, b)], {a.stat().st_size})
    state.wait_for_saves()
    time.sleep(0.02)
    state._entities = [_group(a, b, c)]
    state.save_session_final("completed")
    (group,) = _groups(_reopened())
    assert group.file_count == 3


def test_a_long_ai_run_is_written_once_at_its_end(sessions, tmp_path):
    folder = _folder(tmp_path / "cache")
    state = _finished(folder)
    state._current_phase = "ai_classification"
    _answer(state, folder)
    state._save_later()
    assert _until(lambda: not state._save_threads)
    assert not (sessions / "later_scan-one.json").exists()
    assert state._later.answers[item_key(folder), "quick"]["stamp"], "stamped when it came"
    assert state.wait_for_saves(), "closing in the middle of the run"
    assert (sessions / "later_scan-one.json").exists()


@pytest.mark.parametrize("content", ["", "{", "[]", '{"session_id": "other", "groups": []}'])
def test_a_damaged_file_never_costs_the_scan(sessions, tmp_path, content):
    _finished(_folder(tmp_path / "cache"))
    (sessions / "later_scan-one.json").write_text(content, encoding="utf-8")
    assert len(_reopened().entities) == 1


# ── dropped when the files changed ────────────────────────────────

def _other_size(path):
    _file(path, b"something else entirely")


def _other_date(path):
    _file(path, date=1_710_000_000)


@pytest.mark.parametrize("change", [_other_size, _other_date])
def test_a_copy_that_changed_is_no_copy(sessions, tmp_path, change):
    a, b, c = (_file(tmp_path / n / "setup.zip") for n in "abc")
    state = _finished()
    state.set_duplicate_groups([_group(a, b, c)], {a.stat().st_size})
    state.wait_for_saves()
    change(c)
    again = _reopened()
    assert _until(lambda: _groups(again)[0].file_count == 2)
    (group,) = _groups(again)
    assert {row["path"] for row in group.duplicate_locations} == {str(a), str(b)}
    assert str(c) not in group.removable_duplicate_paths

    again.wait_for_saves()
    change(b)
    last = _reopened()
    assert _until(lambda: not _groups(last)), "one file is not a group"


def test_what_is_left_never_looks_safer(tmp_path):
    a, b, c = (_file(tmp_path / n / "setup.zip") for n in "abc")
    group = _group(a, b, c)
    group.risk, group.risk_reason = "Review", "inside an application"
    left = without_copies(group, {str(c)})
    assert (left.risk, left.risk_reason) == ("Review", "inside an application")


def _loose(folder):
    files = [_file(folder / name) for name in ("a.log", "b.log")]
    return _folder(folder, entity_type="loose_files",
                   removable_file_paths=[str(p) for p in files])


@pytest.mark.parametrize("make", [_folder, _loose], ids=["a folder", "a list of files"])
def test_an_answer_about_files_that_changed_is_dropped(sessions, tmp_path, make):
    changed, same = make(tmp_path / "changed"), make(tmp_path / "same")
    for name in ("changed", "same"):
        _file(tmp_path / name / "a.log")
        _file(tmp_path / name / "deep" / "er" / "x.bin")
    state = _finished(changed, same)
    for item in (changed, same):
        _answer(state, item, detailed="Long.")
    state.wait_for_saves()
    _other_size(tmp_path / "changed" / ("a.log" if make is _loose else "deep/er/x.bin"))

    again = _reopened()
    explainer = ax.AIExplainer(SettingsStore())
    again._ai_explainer = explainer
    gone, kept = again.entities
    assert _until(lambda: not gone.ai_explanation)
    assert (gone.ai_status, gone.ai_detailed) == ("none", {})
    assert (kept.ai_explanation, kept.ai_detailed["text"]) == ("Quick.", "Long.")
    assert explainer.outdated == {item_key(gone), item_key(gone) + "|detailed"}
    again.wait_for_saves()
    assert [e.ai_explanation for e in _reopened().entities] == ["", "Quick."]


def test_an_unplugged_drive_changes_nothing(sessions, tmp_path, monkeypatch):
    a, b = (_file(tmp_path / n / "setup.zip") for n in "ab")
    folder = _folder(tmp_path / "cache")
    state = _finished(folder)
    state.set_duplicate_groups([_group(a, b)], {a.stat().st_size})
    _answer(state, folder)
    state.wait_for_saves()

    class Unplugged:
        path = os.path

        def stat(*_a, **_k):
            raise FileNotFoundError("no such drive")
    monkeypatch.setattr(unchanged, "os", Unplugged)
    monkeypatch.setattr(unchanged, "look", lambda *_a: unchanged.OFFLINE)
    monkeypatch.setattr(ScanState, "look_for_missing", lambda *_a: None)
    again = _reopened()
    _settle()
    assert len(_groups(again)) == 1
    assert [e.ai_explanation for e in again.entities if e.entity_type == "cache_folder"] == ["Quick."]


def test_asking_again_about_changed_files_does_not_return_the_cached_answer(
        tmp_path, monkeypatch, qapp):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    settings = SettingsStore()
    settings.set("ai_model", "fixture")
    monkeypatch.setattr(ax, "generate", lambda **_kw: (True, "New."))
    monkeypatch.setattr(ax, "_load_entity_cached", lambda *_a: "Old.")
    service = ax.AIExplainer(settings)
    item = _folder(tmp_path / "cache")
    service.explain_item(item)
    assert _until(lambda: item.ai_status == "ready") and item.ai_explanation == "Old."
    service.outdated.add(item_key(item))
    service.explain_item(item)
    assert _until(lambda: item.ai_status == "ready" and item.ai_explanation == "New.")
    assert not service.outdated, "the cache holds the new answer now"
    assert service.wait()


# ── not kept for ever ─────────────────────────────────────────────

def test_it_goes_when_its_scan_leaves_history(sessions, tmp_path):
    folder = _folder(tmp_path / "cache")
    state = _finished(folder)
    _answer(state, folder)
    state.wait_for_saves()
    for n in range(store.MAX_ANALYZE_HISTORY):
        assert (sessions / "later_scan-one.json").exists()
        store.append_to_history({"session_id": f"n{n}", "entities": [], "findings": []})
    assert not (sessions / "later_scan-one.json").exists()


def test_the_sweep_takes_only_what_no_scan_can_reach(sessions):
    sessions.mkdir(parents=True)
    (sessions / "history.json").write_text(json.dumps([{"session_id": "listed"}]))
    (sessions / "last_run_summary.json").write_text(json.dumps({"session_id": "last"}))
    for name in ("listed", "last", "nobody"):
        path = sessions / f"later_{name}.json"
        path.write_text("{}")
        os.utime(path, (1, 1))
    store.sweep_orphaned_files()
    assert {p.name for p in sessions.glob("later_*")} == {"later_listed.json", "later_last.json"}
