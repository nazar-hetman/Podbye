"""A scan in History shows which folders grew since the scan before of the same place.

Folders are compared with everything in them, because which of the folders
inside have a row of their own changes from scan to scan. Growth is named once,
at the innermost folder that explains it.
"""
import json
import threading
import time

import pytest
from PySide6.QtWidgets import QApplication, QLabel, QPushButton

from app import i18n
from app.models.finding import _format_size
from app.models.smart_entity import SmartEntity
from app.screens.history import HistoryScreen
from app.services import scan_growth
from app.services.scan_growth import Grown, comparable, grown
from app.state import session_store as store
from app.state.scan_state import ScanState
from app.widgets import growth_card

MB = 1024 * 1024
_real_ask = growth_card.ask


def row(path, mb, inside=0, kind="cache_folder", name=""):
    return {"path": path, "name": name or path.rpartition("/")[2], "entity_type": kind,
            "size_bytes": mb * MB, "contained_bytes": inside * MB}


def said(earlier, later, **more):
    return [(g.path, g.bytes // MB, g.new) for g in grown(earlier, later, **more)]


# ── Comparing ────────────────────────────────────────────────────

def test_the_folders_that_grew_most_come_first():
    before = [row("C:/a", 100), row("C:/b", 100), row("C:/c", 900), row("C:/d", 10)]
    after = [row("C:/a", 200), row("C:/b", 700), row("C:/c", 100), row("C:/d", 59)]
    assert said(before, after) == [("C:/b", 600, False), ("C:/a", 100, False)]


def test_growth_is_said_at_the_folder_it_is_in():
    before = [row("C:/app", 100, inside=300), row("C:/app/cache", 300)]
    after = [row("C:/app", 100, inside=1300), row("C:/app/cache", 1300)]
    assert said(before, after) == [("C:/app/cache", 1000, False)]
    after[0]["size_bytes"] += 70 * MB
    assert said(before, after) == [("C:/app/cache", 1000, False), ("C:/app", 70, False)]


def test_many_small_growths_are_said_of_the_folder_around_them():
    before = [row("C:/app", 0, inside=40)] + [row(f"C:/app/{n}", 10) for n in range(4)]
    after = [row("C:/app", 0, inside=200)] + [row(f"C:/app/{n}", 50) for n in range(4)]
    assert said(before, after) == [("C:/app", 160, False)]


def test_a_folder_that_only_got_a_row_did_not_grow():
    before = [row("C:/app", 5000)]
    after = [row("C:/app", 1000, inside=4000), row("C:/app/models", 4000)]
    assert said(before, after) == []
    after[1]["size_bytes"] = after[0]["contained_bytes"] = 4200 * MB
    assert said(before, after) == [("C:/app/models", 200, True)]


def test_a_folder_that_lost_its_row_did_not_make_the_one_around_it_grow():
    before = [row("C:/app", 1000, inside=4000), row("C:/app/models", 4000)]
    assert said(before, [row("C:/app", 5000)]) == []


def test_a_new_folder_with_nothing_around_it_counts_in_full():
    assert said([row("D:/a", 1)], [row("D:/a", 1), row("D:/game", 3000)]) == [("D:/game", 3000, True)]


def test_a_new_folder_inside_a_new_folder_is_said_once():
    after = [row("D:/game", 100, inside=900), row("D:/game/shaders", 900)]
    assert said([], after) == [("D:/game/shaders", 900, True), ("D:/game", 100, True)]


def test_a_smaller_part_does_not_make_the_folder_around_it_grow():
    before = [row("C:/app", 100, inside=900), row("C:/app/cache", 900)]
    after = [row("C:/app", 160, inside=100), row("C:/app/cache", 100)]
    assert said(before, after) == []


def test_two_rows_of_one_path_count_together_and_copies_do_not_count():
    before = [row("C:/a", 100), row("C:/a", 100, kind="archive_group")]
    after = [row("c:\\A\\", 100), row("C:/a", 300, kind="archive_group"),
             row("C:/a/film.mkv", 9000, kind="duplicate_group")]
    assert [(g.bytes // MB, g.new) for g in grown(before, after)] == [(200, False)]


def scan(session_id="new", start=200.0, **more):
    return {"session_id": session_id, "status": "completed", "scan_mode": "smart",
            "target": "C:/", "scan_roots": ["C:/"], "start_time": start, **more}


def test_only_finished_scans_of_the_same_place_are_compared():
    old = scan("old", 100.0)
    assert comparable(old, scan()) == {"c:"}
    for change in ({"status": "stopped"}, {"scan_mode": "all_files"}, {"target": "D:/"},
                   {"start_time": 300.0}, {"session_id": "new"}, {"scan_roots": ["D:/"]}):
        assert not comparable({**old, **change}, scan())
    drives = {"target": "All drives", "scan_roots": ["C:\\", "D:\\"]}
    assert comparable({**old, **drives}, scan(**{**drives, "scan_roots": ["C:\\", "F:\\"]})) == {"c:"}


# ── Reading saved scans ──────────────────────────────────────────

@pytest.fixture
def saved(tmp_path, monkeypatch):
    """Save scans as the app does: saved(session_id, start, {path: MB}, ...)."""
    monkeypatch.setenv("APPDATA", str(tmp_path / "profile"))
    monkeypatch.setattr(growth_card, "_known", {})

    def save(session_id, start, sizes, status="completed", roots=("C:/",), target="C:/"):
        entities = [SmartEntity(path=p, name=p.rpartition("/")[2], entity_type="cache_folder",
                                risk="Safe", size_bytes=mb * MB, file_count=1).to_dict()
                    for p, mb in sizes.items()]
        data = store.build_snapshot(
            session_id=session_id, target=target, scan_mode="smart", status=status,
            start_time=start, scanned_count=1, total_size=1, category_totals={}, risk_totals={},
            findings_dicts=[{"path": "C:/a/one ], [ \" file", "size_bytes": 1}],
            entities_dicts=entities, scan_roots=list(roots))
        assert store.save_session(data)
        if status == "completed":
            assert store.append_to_history(data)
        return data
    return save


@pytest.mark.parametrize("layout", ["now", "beta.9", "empty"])
def test_the_rows_of_a_saved_scan_are_read_as_they_were_saved(saved, layout):
    saved("one", 1.0, {} if layout == "empty" else {"C:/a": 5, 'C:/Тека "x", ]': 7})
    path = store._session_file_path("one")
    if layout == "beta.9":
        path.write_text(json.dumps(json.loads(path.read_text("utf-8")), indent=2), "utf-8")
    whole, rows = json.loads(path.read_text("utf-8")), store.load_scan_rows("one")
    assert rows["entities"] == whole["entities"] and rows["findings"] == []
    assert {**rows, "findings": 0} == {**whole, "findings": 0}


def test_an_unreadable_scan_is_no_scan(saved):
    saved("one", 1.0, {"C:/a": 5})
    path = store._session_file_path("one")
    path.write_bytes(path.read_bytes()[:-40])
    assert store.load_scan_rows("one") is None
    assert store.load_scan_rows("two") is None and store.load_scan_rows("") is None


def test_the_newest_earlier_scan_of_the_place_is_used(saved):
    saved("a", 100.0, {"C:/x": 100})
    saved("b", 200.0, {"C:/x": 300})
    saved("other", 250.0, {"D:/x": 1}, roots=["D:/"], target="D:/")
    saved("c", 300.0, {"C:/x": 1000})
    saved("d", 400.0, {"C:/x": 5000})
    found = scan_growth.since_the_scan_before("c")
    assert (found.earlier, found.later) == (200.0, 300.0)
    assert [(f.path, f.bytes) for f in found.folders] == [("C:/x", 700 * MB)]
    assert scan_growth.since_the_scan_before("a") is None
    assert scan_growth.since_the_scan_before("other") is None
    # One that can't be read is passed over.
    store._session_file_path("b").write_text("{", "utf-8")
    assert scan_growth.since_the_scan_before("c").earlier == 100.0


def test_a_drive_only_one_scan_had_is_left_out(saved):
    saved("a", 1.0, {"C:/x": 100}, roots=["C:\\"], target="All drives")
    saved("b", 2.0, {"C:/x": 200, "F:/films": 9000}, roots=["C:\\", "F:\\"], target="All drives")
    assert [f.path for f in scan_growth.since_the_scan_before("b").folders] == ["C:/x"]


# ── In a scan's detail ─────────────────────────────────────────────────────

def _until(condition, seconds=5.0):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        QApplication.processEvents()
        if condition():
            return True
        time.sleep(0.005)
    return False


@pytest.fixture
def history(qapp, saved, monkeypatch):
    """history() opens the screen with the newest scan's detail shown."""
    monkeypatch.setattr(growth_card, "ask", _real_ask)
    screens = []

    def build(row=0, width=1400):
        screen = HistoryScreen()
        screen.resize(width, 900)
        screens.append(screen)
        screen.refresh()
        screen.show()
        screen._toggle_sess_detail(row)
        assert _until(lambda: not growth_card._reading)
        QApplication.processEvents()
        return screen
    yield build
    assert _until(lambda: not growth_card._reading)
    for screen in screens:
        screen.hide()
        screen.deleteLater()


def _growth(screen):
    return screen._sess_detail_widget.growth


def _texts(card):
    return [w.full_text() if hasattr(w, "full_text") else w.text()
            for w in card.findChildren(QLabel) if w.isVisible()]


def test_a_scans_detail_names_the_folders_and_opens_one(history, saved, monkeypatch):
    saved("a", 1000.0, {f"C:/f{n}": 100 for n in range(7)})
    saved("b", 2000.0, {**{f"C:/f{n}": 200 + 100 * n for n in range(7)}, "C:/fresh": 5000})
    screen = history()
    card = _growth(screen)
    texts = _texts(card)
    assert card.isVisible() and "GREW SINCE THE SCAN BEFORE" in texts
    assert [t for t in texts if t.startswith("+") and "more" not in t] == [
        f"+{_format_size(mb * MB)}" for mb in (5000, 700, 600, 500, 400)]
    assert "fresh" in texts and texts.count("new") == 1 and "+3 more" in texts
    asked = []
    screen.open_folder_requested.connect(lambda session, path: asked.append((session["session_id"], path)))
    screen.open_session_requested.connect(lambda _s: asked.append("the scan alone"))
    monkeypatch.setattr("app.widgets.progress.run_busy", lambda _w, _t, fn: fn())
    buttons = [b for b in card.findChildren(QPushButton) if b.isVisible()]
    assert len(buttons) == 5 and buttons[1].accessibleName() == f"Show: f6, +{_format_size(700 * MB)}"
    buttons[1].click()
    assert asked == [("b", "C:/f6")]


def test_every_scan_is_compared_with_the_one_before_it(history, saved):
    saved("a", 1000.0, {"C:/x": 100})
    saved("b", 2000.0, {"C:/x": 300})
    saved("c", 3000.0, {"C:/x": 1300})
    assert f"+{_format_size(1000 * MB)}" in _texts(_growth(history(0)))
    assert f"+{_format_size(200 * MB)}" in _texts(_growth(history(1)))
    assert not _growth(history(2)).isVisible(), "nothing before it"


def test_nothing_grew_is_said(history, saved):
    saved("a", 1000.0, {"C:/x": 100})
    saved("b", 2000.0, {"C:/x": 101})
    assert f"No folder grew by {_format_size(50 * MB)} or more." in _texts(_growth(history()))


def test_the_list_takes_its_room_and_hides_nothing(history, saved):
    """It arrives after the detail was laid out."""
    saved("a", 1000.0, {f"C:/f{n}": 100 for n in range(7)})
    saved("b", 2000.0, {f"C:/f{n}": 900 for n in range(7)})
    screen = history()
    detail = screen._sess_detail_widget
    assert _until(lambda: detail.height() >= detail.minimumSizeHint().height())
    shown = [b for b in detail.findChildren(QPushButton) if b.isVisible()]
    assert {"Show", "Open findings", "Re-run analysis"} == {b.text() for b in shown}
    for button in shown:
        bottom = button.mapTo(detail, button.rect().bottomLeft()).y()
        assert button.height() >= button.minimumSizeHint().height() and bottom < detail.height()


def test_the_scans_are_read_off_the_windows_thread_and_only_once(history, saved, monkeypatch):
    saved("a", 1000.0, {"C:/x": 100})
    saved("b", 2000.0, {"C:/x": 900})
    threads, real = [], scan_growth.since_the_scan_before
    monkeypatch.setattr(scan_growth, "since_the_scan_before",
                        lambda s: (threads.append(threading.current_thread()), real(s))[1])
    screen = history()
    for _ in range(4):                          # closed, opened, closed, opened
        screen._toggle_sess_detail(0)
    assert _growth(screen).isVisible()
    assert len(threads) == 1 and threads[0] is not threading.main_thread()


def test_a_late_answer_for_another_scan_is_not_shown(history, saved):
    saved("b", 2000.0, {"C:/x": 900})
    card = _growth(history())
    growth = scan_growth.Growth(1.0, 2.0, [Grown("C:/x", "x", 900 * MB, False)])
    growth_card._signaller.answered.emit("a", growth)
    assert not card.isVisible()
    growth_card._signaller.answered.emit("b", growth)
    assert card.isVisible()


def test_a_failing_comparison_only_costs_the_list(history, saved, monkeypatch):
    saved("a", 1000.0, {"C:/x": 100})
    monkeypatch.setattr(scan_growth, "since_the_scan_before", lambda s: 1 / 0)
    screen = history()
    assert not _growth(screen).isVisible() and screen._sess_detail_widget.isVisible()


@pytest.mark.parametrize("language", ["English", "Ukrainian", "German", "Spanish", "French", "Polish"])
def test_no_text_is_cut_off_in_a_narrow_panel(history, saved, language):
    before = i18n.get_language()
    i18n.set_language(language)
    try:
        saved("a", 1000.0, {"C:/x": 1})
        saved("b", 2000.0, {**{f"C:/{n}": 100 for n in range(6)},
                            "C:/x": 1200, "C:/A folder with a long name " + "y" * 90: 9000})
        card = _growth(history())
        assert (language == "English") == ("GREW SINCE THE SCAN BEFORE" in _texts(card))
        assert card.minimumSizeHint().width() <= 480
        for w in card.findChildren(QLabel) + card.findChildren(QPushButton):
            if w.isVisible() and not hasattr(w, "full_text"):
                assert w.width() >= w.minimumSizeHint().width(), w.text()
    finally:
        i18n.set_language(before)


# ── In Findings ──────────────────────────────────────────────────

def test_findings_opens_on_that_folder(qapp, saved, monkeypatch):
    from app.screens.findings_dashboard import FindingsDashboard
    saved("a", 1000.0, {"C:/x": 100, "C:/y": 900})
    state = ScanState()
    state.restore_saved_results(store.load_session_by_id("a"))
    real = state.display_items()
    screen = FindingsDashboard()
    screen.set_scan_state(state)
    try:
        assert screen.open_path("c:\\X\\")
        assert screen._current_view == "category"
        view = screen._category_view
        assert view._entity_by_key(view._inspected_key)["path"] == "C:/x"
        assert not screen.open_path("C:/gone")
        # A group of copies has the path of one of them; the file's own row is meant.
        copies = {**state.display_items()[0], "path": "C:/x", "entity_type": "duplicate_group"}
        monkeypatch.setattr(state, "display_items", lambda: [copies, *real])
        opened = []
        monkeypatch.setattr(screen, "_show_detail_for_entity", opened.append)
        assert screen.open_path("C:/x") and opened[0]["entity_type"] == "cache_folder"
    finally:
        screen.deleteLater()


def test_history_leads_there(qapp, saved, monkeypatch):
    from app.main import PodbyeWindow
    from app.screens.settings import SettingsScreen
    for name in ("_auto_test_connection", "_refresh_model_facts", "_test_connection"):
        monkeypatch.setattr(SettingsScreen, name, lambda self: None)
    saved("a", 1000.0, {"C:/x": 100, "C:/y": 900})
    window = PodbyeWindow()
    try:
        findings, opened = window._screens["Findings"], []
        monkeypatch.setattr(findings, "open_path", opened.append)
        window._screens["History"].open_folder_requested.emit(store.load_session_by_id("a"), "C:/x")
        assert opened == ["C:/x"] and window._stack.currentWidget() is findings
        # Whoever keeps the running work instead stays where they are.
        monkeypatch.setattr(window, "_confirm_interrupting_running_work", lambda: False)
        window._screens["History"].open_folder_requested.emit(store.load_session_by_id("a"), "C:/y")
        assert opened == ["C:/x"]
    finally:
        window._force_quit = True
        window.close()
        qapp.processEvents()
        window.deleteLater()
