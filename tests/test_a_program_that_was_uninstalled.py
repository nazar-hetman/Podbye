"""After an uninstall: the space on record, the row gone, what is left listed.

Windows' list is made up, the folders are small and temporary, and "the
uninstaller" is the test deleting its own files.
"""
import os
import shutil
import threading
import time

import pytest
from PySide6.QtWidgets import QApplication

from app.models import finding_case as fc
from app.models.finding import _format_size
from app.models.smart_entity import SmartEntity
from app.services import own_uninstaller as own, program_check, uninstall_lookup as ul
from app.services.program_check import Left, Program
from app.state import program_watch, session_store as store
from app.state.program_watch import ProgramWatch
from app.state.scan_state import ScanState

KB = 1024
_real_look = ProgramWatch.look


@pytest.fixture
def pc(monkeypatch, tmp_path):
    """A program folder, and the list of programs Windows would give."""
    folder = tmp_path / "Acme"
    (folder / "data").mkdir(parents=True)
    (folder / "acme.exe").write_bytes(b"x" * 90 * KB)
    (folder / "unins.exe").write_bytes(b"x" * KB)
    (folder / "data" / "settings.ini").write_bytes(b"x" * 9 * KB)

    class PC:
        path = str(folder)
        entry = ul._make("Acme Studio 1", f'"{folder / "unins.exe"}"', "machine", str(folder))
        other = ul._make("Other", '"D:/o/unins.exe"', "machine", "D:/o")
        listed = [entry, other]

        @staticmethod
        def uninstall(keep=("settings.ini",)):
            PC.listed = [PC.other]
            for root, _dirs, files in os.walk(folder):
                for name in files:
                    if name not in keep:
                        os.remove(os.path.join(root, name))
            if not keep:
                shutil.rmtree(folder)
    monkeypatch.setattr(ul, "_read_registry", lambda: list(PC.listed))
    monkeypatch.setattr(ul, "_ENTRIES", None)
    monkeypatch.setattr(fc, "_known_to_windows", lambda _path: False)
    monkeypatch.setattr(ProgramWatch, "look", _real_look)
    monkeypatch.setattr(program_watch, "AGAIN_MS", 20)
    monkeypatch.setattr(program_watch, "NOT_SOONER_S", 0.0)
    yield PC
    ul.reset_cache()


def _entity(path, size=100 * KB, **over):
    return SmartEntity(path=path, name="Acme", entity_type="application", risk="Review",
                       size_bytes=size, file_count=3, folder_count=1, **over)


def _state(*entities, session="s1"):
    state = ScanState()
    state._session_id = session
    state._entities = list(entities)
    state._total_size = sum(e.size_bytes for e in entities)
    for e in entities:
        state._cat_sizes[e.category] = state._cat_sizes.get(e.category, 0) + e.size_bytes
        state._cat_counts[e.category] = state._cat_counts.get(e.category, 0) + 1
    return state


def _run(watch, until=lambda: False, seconds=3.0):
    """Look, and let the looks it asks for itself happen too."""
    watch.look(waited=True)
    end = time.monotonic() + seconds
    while time.monotonic() < end and not until():
        QApplication.processEvents()
        time.sleep(.005)
    return until()


@pytest.fixture
def watched(qapp, pc):
    command = pc.entry.command
    neighbour = SmartEntity(path="D:/none/cache", name="c", entity_type="cache_folder",
                            risk="Safe", size_bytes=50 * KB, file_count=1)
    state = _state(_entity(pc.path, uninstall_string=command), neighbour)
    watch = ProgramWatch(state)
    watch.rows = []
    watch.removed.connect(watch.rows.append)
    yield state, watch
    # What the last look found starts the timer again. Without this the watch
    # would look once more during the next test and save a record there.
    watch.look = lambda **_: None
    end = time.monotonic() + 3
    while time.monotonic() < end and any(
            t.name == "program-watch" for t in threading.enumerate()):
        QApplication.processEvents()
        time.sleep(.005)
    QApplication.processEvents()
    watch._timer.stop()


def test_an_uninstalled_program_is_recorded_and_its_rest_is_listed(pc, watched):
    state, watch = watched
    pc.uninstall()
    assert _run(watch, lambda: watch.rows)
    row, = watch.rows
    assert (row["freed"], row["left"].size, row["left"].files) == (91 * KB, 9 * KB, 1)
    rest = next(e for e in state.entities if e.path == pc.path)
    assert rest.uninstalled_at and (rest.size_bytes, rest.file_count) == (9 * KB, 1)
    assert state._total_size == 59 * KB
    shown = fc.prepare(rest.to_dict())
    assert fc.is_leftover(shown) and shown["risk"] == "Review"
    assert shown["entity_type_label"] == "Program Leftovers" and fc.can_tick(shown, False)
    assert "uninstalled" in fc.describe(shown)[0]
    totals = store.cleanup_totals()
    assert (totals["program_bytes"], totals["programs"], totals["cleaned_bytes"],
            totals["cleanups"]) == (91 * KB, 1, 91 * KB, 0)
    _run(watch, seconds=.3)
    assert len(watch.rows) == 1 and len(store.load_cleanup_records()) == 1, "once"


def test_nothing_left_means_no_row(pc, watched):
    state, watch = watched
    pc.uninstall(keep=())
    assert _run(watch, lambda: watch.rows)
    assert watch.rows[0]["freed"] == 100 * KB and watch.rows[0]["rest"] is None
    assert [e.path for e in state.entities] == ["D:/none/cache"]
    assert state._total_size == 50 * KB


@pytest.mark.parametrize("what", [
    "cancelled", "list unreadable", "still at work", "updated", "only the entry", "scanning"])
def test_what_is_not_an_uninstall_changes_nothing(pc, watched, what, monkeypatch):
    state, watch = watched
    if what == "list unreadable":
        pc.uninstall()
        pc.listed = []
    elif what == "still at work":
        pc.uninstall()
        sizes = iter(range(9 * KB, 0, -1))
        monkeypatch.setattr(program_check, "measure",
                            lambda _f: Left(next(sizes), 1, 1, True))
    elif what == "updated":                     # the next version, somewhere else
        pc.uninstall()
        pc.listed = [pc.other, ul._make("Acme Studio 2", '"D:/new/u.exe"', "machine", "D:/new")]
        watch._listed[program_watch._norm(pc.path)] = (pc.entry.command, pc.entry.name)
    elif what == "only the entry":              # a registry cleaner
        pc.listed = [pc.other]
    elif what == "scanning":
        pc.uninstall()
        state._is_running = True
    _run(watch, seconds=.4)
    assert not watch.rows and not store.load_cleanup_records()
    assert state.entities[0].size_bytes == 100 * KB


def test_one_podbye_started_itself(pc, watched):
    """Not in Windows' list: its uninstaller going is what tells."""
    state, watch = watched
    pc.listed = [pc.other]
    state._entities[0].uninstall_string = ""
    exe = os.path.join(pc.path, "unins.exe")
    watch.expect({**state._entities[0].to_dict(), "own_uninstaller": exe,
                  "own_command": f'"{exe}"'})
    _run(watch, seconds=.2)
    assert not watch.rows, "it is still there, so it was cancelled or is not done"
    os.remove(exe)
    os.remove(os.path.join(pc.path, "acme.exe"))
    assert _run(watch, lambda: watch.rows)
    assert watch.rows[0]["freed"] == 91 * KB
    item = store.load_cleanup_records()[0]["items"][0]
    assert item["own_uninstaller"] == exe


def test_a_program_listed_by_name_only_counts_when_settings_were_opened(pc):
    program = Program(pc.path, 100 * KB, was_listed=True)
    entries = [pc.other]
    shutil.rmtree(pc.path)
    assert program_check.uninstalled(program, entries) is None
    asked = Program(pc.path, 100 * KB, asked=True, was_listed=True)
    assert program_check.uninstalled(asked, entries) == Left()
    by_name = ul._make("Acme", "MsiExec.exe /X{1}", "machine", "")
    assert program_check.uninstalled(asked, [*entries, by_name]) is None


def test_a_drive_that_is_away_says_nothing(monkeypatch):
    monkeypatch.setattr(program_check, "look", lambda _p: program_check.OFFLINE)
    gone = Program("X:/Acme", 5, "X:/Acme/u.exe", asked=True)
    assert program_check.uninstalled(gone, [ul._make("o", "D:/o/u.exe", "user", "D:/o")]) is None
    assert program_check.measure("X:/Acme") is None


def test_findings_inside_the_folder_go_with_it_and_count_once(qapp, pc):
    inside = SmartEntity(path=pc.path + "\\data", name="data", entity_type="cache_folder",
                         risk="Safe", size_bytes=30 * KB, file_count=1)
    program = _entity(pc.path, 70 * KB, contained_bytes=30 * KB, contained_files=1,
                      contained_paths=[inside.path])
    around = SmartEntity(path=os.path.dirname(pc.path), name="t", entity_type="dev_workspace",
                         risk="Review", size_bytes=KB, file_count=1, contained_bytes=100 * KB,
                         contained_files=4, contained_paths=[program.path, inside.path])
    state = _state(around, program, inside)
    row = state.program_removed(program.path, Left(9 * KB, 1, 1, True), 5.0)
    assert row["size"] == 100 * KB
    assert sorted(e.path for e in state.entities) == sorted([around.path, program.path])
    assert around.contained_bytes == 9 * KB and around.contained_paths == [program.path]
    assert state._total_size == 10 * KB


# ── after a restart ───────────────────────────────────────────────

def _saved(pc, session="s1"):
    at = time.time() - 60
    data = store.build_snapshot(
        session_id=session, target="C:/", scan_mode="smart", status="completed",
        start_time=at, scanned_count=3, total_size=100 * KB, category_totals={},
        risk_totals={}, findings_dicts=[], findings_omitted=True, entities_dicts=[
            _entity(pc.path, uninstall_string=pc.entry.command).to_dict()])
    data["results_at"] = at
    assert store.save_session(data) and store.append_to_history(data)


@pytest.mark.parametrize("session", ["s1", "older"])
def test_it_stays_uninstalled_after_a_restart_and_in_older_results(qapp, pc, watched, session):
    _saved(pc, session)
    _state_now, watch = watched
    pc.uninstall()
    assert _run(watch, lambda: watch.rows)
    again = ScanState()
    again.restore_from_session(store.load_session_by_id(session))
    rest, = again.entities
    assert rest.uninstalled_at and rest.size_bytes == 9 * KB
    second = ProgramWatch(again)
    _run(second, seconds=.2)
    second._timer.stop()
    assert len(store.load_cleanup_records()) == 1, "not counted a second time"


def test_installed_again_it_is_a_program_again(qapp, pc, watched):
    _saved(pc)
    _state_now, watch = watched
    pc.uninstall()
    assert _run(watch, lambda: watch.rows)
    (open(os.path.join(pc.path, "unins.exe"), "wb")).close()
    pc.listed = [pc.entry, pc.other]
    again = ScanState()
    again.restore_from_session(store.load_session_by_id("s1"))
    assert again.entities[0].size_bytes == 100 * KB and not again.entities[0].uninstalled_at


def test_what_is_cleaned_from_the_rest_later_is_taken_off_once(qapp, pc, watched):
    _saved(pc)
    _state_now, watch = watched
    (open(os.path.join(pc.path, "data", "log.txt"), "wb")).write(b"x" * 4 * KB)
    pc.uninstall(keep=("settings.ini", "log.txt"))
    assert _run(watch, lambda: watch.rows)
    from app.services.cleanup_engine import CleanupResult
    log = os.path.join(pc.path, "data", "log.txt")
    os.remove(log)
    store.save_cleanup_record("s1", [{"path": log, "size": 4 * KB}], CleanupResult(
        succeeded=[log], bytes_by_path={log: 4 * KB}, total_bytes_freed=4 * KB), "recycle_bin")
    data = store.load_session_by_id("s1")
    assert data["cleaned"] == {} and data["uninstalled"][0]["left"].size == 9 * KB


# ── what Home and History say ─────────────────────────────────────

def test_home_and_history_say_program_removed(qapp, pc):
    from PySide6.QtWidgets import QLabel
    from app.screens.history import CleanupRecordDetail, HistoryScreen
    from app.screens.home import HomeScreen
    store.save_uninstall_record("s1", pc.path, "Acme", 91 * KB, (9 * KB, 1, 1, True),
                                category="Applications", risk="Review", at=time.time())
    record, = store.load_cleanup_records()
    detail = CleanupRecordDetail(record)
    home, history = HomeScreen(), HistoryScreen()
    try:
        home.refresh()
        history.refresh()

        def said(widget):
            return " | ".join(label.text() for label in widget.findChildren(QLabel))
        freed, left = _format_size(91 * KB), _format_size(9 * KB)
        assert f"{freed} with removed programs" in said(home)
        assert f"{freed} with removed programs" in said(history)
        assert "Program removed" in history._cleanup_table.item(0, 0).text()
        text = said(detail)
        assert "Program removed · Acme" in text and f"{left} was left in" in text
        assert "FREED" in text and "Recycle Bin" not in text and "RECYCLED" not in text
    finally:
        for widget in (detail, home, history):
            widget.deleteLater()


def test_still_installed_is_asked_of_windows_for_a_package(tmp_path):
    kept = tmp_path / "a.msi"
    kept.write_bytes(b"x")
    nobody = '"C:\\Windows\\System32\\msiexec.exe" /x {00000000-0000-4000-8000-000000000001}'
    assert not own.still_installed(str(kept), nobody)
    assert own.still_installed(str(kept), f'"{kept}"')
    assert not own.still_installed(str(tmp_path / "gone.exe"), '"gone.exe"')
