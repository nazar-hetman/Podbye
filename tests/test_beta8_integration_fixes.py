"""Second-round QA findings fixed in the beta.8 integration review.

1. History's TOP CLEANED credited a partially cleaned folder with its planned
   size: the headline said 4 KB, the breakdown 16 KB. Each item is now
   credited with the receipts recorded at or under its path.
2. Resetting settings applied the defaults live when they could not be saved:
   the UI switched to English while German stayed on disk, and the rebuild
   erased the error. A refused reset now changes nothing and says so.

(The zero-eligible dialog fixes are in tests/test_nothing_eligible.py.)

Isolated profile only (conftest redirects %APPDATA%); nothing is deleted.
"""
import time

import pytest

import app.screens.history as H


# ── 1. History credits receipts, not planned sizes ────────────────

@pytest.fixture
def breakdown(monkeypatch):
    """The rows handed to the TOP CLEANED block, as (label, count, size)."""
    seen = []
    real = H._breakdown_rows

    def capture(layout, rows, p, empty_text):
        if empty_text == "No cleaned categories recorded":
            seen.append(list(rows))
        return real(layout, rows, p, empty_text)

    monkeypatch.setattr(H, "_breakdown_rows", capture)
    return seen


def _record(items, succeeded, bytes_by_path=None, freed=0):
    outcomes = {"succeeded": succeeded, "failed": [], "in_use": [],
                "unattempted": [], "unverified": []}
    if bytes_by_path is not None:
        outcomes["bytes_by_path"] = bytes_by_path
    return {"timestamp": time.time(), "mode": "recycle_bin",
            "total_bytes_freed": freed, "items": items,
            "succeeded_count": len(succeeded), "in_use_count": 0, "failed_count": 0,
            "skipped_protected_count": 0, "session_id": "s1",
            "result_state": "partial", "outcomes": outcomes}


def _rows(qapp, record, breakdown):
    panel = H.CleanupRecordDetail(record)
    try:
        qapp.processEvents()
        assert len(breakdown) == 1
        return breakdown[0]
    finally:
        panel.deleteLater()
        qapp.processEvents()


def test_a_partial_folder_cleanup_credits_only_what_was_recycled(qapp, breakdown):
    # Sol's reproduction: a 16 KB folder, one 4 KB member recycled.
    record = _record(
        items=[{"path": "C:/Cache/Browser", "size_bytes": 16_384}],
        succeeded=["C:/Cache/Browser/a.dat"],
        bytes_by_path={"C:/Cache/Browser/a.dat": 4_096}, freed=4_096)
    rows = _rows(qapp, record, breakdown)
    assert [size for _label, _count, size in rows] == [4_096]
    assert sum(size for *_rest, size in rows) == record["total_bytes_freed"]


def test_nested_items_never_count_a_file_twice(qapp, breakdown):
    record = _record(
        items=[{"path": "C:/Cache", "size_bytes": 100_000},
               {"path": "C:/Cache/Browser", "size_bytes": 50_000}],
        succeeded=["C:/Cache/Browser/a.dat", "C:/Cache/loose.tmp"],
        bytes_by_path={"C:/Cache/Browser/a.dat": 1_000, "C:/Cache/loose.tmp": 2_000},
        freed=3_000)
    rows = _rows(qapp, record, breakdown)
    assert sorted(size for *_rest, size in rows) == [1_000, 2_000]


def test_receipt_spelling_does_not_matter(qapp, breakdown):
    record = _record(
        items=[{"path": "C:/Cache/Browser", "size_bytes": 16_384}],
        succeeded=["c:\\cache\\browser\\A.DAT"],
        bytes_by_path={"c:\\cache\\browser\\A.DAT": 4_096}, freed=4_096)
    assert [size for *_rest, size in _rows(qapp, record, breakdown)] == [4_096]


def test_a_record_without_receipt_bytes_keeps_its_item_sizes(qapp, breakdown):
    record = _record(
        items=[{"path": "C:/Cache/Browser", "size_bytes": 16_384}],
        succeeded=["C:/Cache/Browser/a.dat"])
    record["item_sizes"] = "measured"
    assert [size for *_rest, size in _rows(qapp, record, breakdown)] == [16_384]


# ── 2. A refused reset changes nothing ────────────────────────────

@pytest.fixture
def store():
    from app.config.settings_store import SettingsStore
    s = SettingsStore()
    assert s.set_and_save("ui_language", "German")
    return s


def test_a_refused_reset_keeps_the_previous_values(store, monkeypatch):
    before = store.all()
    monkeypatch.setattr(store, "save", lambda: False)
    assert store.reset() is False
    assert store.all() == before
    assert store.get("ui_language") == "German"


def test_a_successful_reset_still_resets_and_keeps_kept_paths(store):
    store.set("kept_paths", ["C:/Keep"])
    assert store.reset() is True
    assert store.get("ui_language") != "German"
    assert store.get("kept_paths") == ["C:/Keep"]


@pytest.fixture
def screen(qapp, store, monkeypatch):
    from PySide6.QtWidgets import QMessageBox
    from app.screens.settings import SettingsScreen
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.Yes)
    # No live AI probe: a local model server answering it saves the endpoint
    # and emits settings_saved, which these tests count.
    monkeypatch.setattr(SettingsScreen, "_auto_test_connection", lambda self: None)
    themes = []
    s = SettingsScreen(settings_store=store, theme_callback=themes.append)
    s.resize(1200, 900)
    s.show()
    qapp.processEvents()
    s.themes = themes
    yield s
    s.deleteLater()
    qapp.processEvents()


def test_the_screen_applies_nothing_when_the_reset_is_refused(screen, store, monkeypatch):
    emitted = []
    screen.settings_saved.connect(lambda: emitted.append(1))
    monkeypatch.setattr(store, "save", lambda: False)

    screen._reset_all_settings()

    assert store.get("ui_language") == "German"
    assert emitted == [], "a refused reset must not trigger the language rebuild"
    assert screen.themes == [], "a refused reset must not apply the default theme"
    assert "could not be saved" in screen._persistence_error_lbl.text()


def test_the_screen_applies_a_successful_reset(screen, store):
    emitted = []
    screen.settings_saved.connect(lambda: emitted.append(1))

    screen._reset_all_settings()

    assert store.get("ui_language") != "German"
    assert emitted == [1]
    assert screen.themes == [store.get("theme", "forest")]


# ── 3. The Recycle Bin worker is joined, not just observed ────────
#
# Static analysis of the excluded-module crash: in Qt 6, isRunning() is False
# while a QThread is still in its exit path, and bin_emptier.wait() returned
# on that alone. reset_for_tests() (and start(), replacing a finished worker)
# then dropped the only reference to a parentless QThread. These pin the join;
# they cannot reproduce the native race itself.

class _ExitingWorker:
    """A worker whose run() is over but whose thread has not fully exited."""

    def __init__(self):
        self.joined = []

    def isRunning(self):
        return False

    def wait(self, *timeout):
        self.joined.append(timeout)
        return True


def test_wait_joins_a_worker_that_no_longer_reports_running(monkeypatch):
    from app.services import bin_emptier
    worker = _ExitingWorker()
    monkeypatch.setattr(bin_emptier, "_worker", worker)
    assert bin_emptier.wait() is True
    assert worker.joined == [()]


def test_reset_joins_before_dropping_the_reference(monkeypatch):
    from app.services import bin_emptier
    worker = _ExitingWorker()
    monkeypatch.setattr(bin_emptier, "_worker", worker)
    bin_emptier.reset_for_tests()
    assert worker.joined and bin_emptier._worker is None


def test_starting_again_joins_the_previous_worker(monkeypatch):
    from app.services import bin_emptier
    previous = _ExitingWorker()
    monkeypatch.setattr(bin_emptier, "_worker", previous)
    started = []
    monkeypatch.setattr(bin_emptier._EmptyWorker, "start", lambda self: started.append(self))
    try:
        assert bin_emptier.start() is True
        assert previous.joined, "the previous worker was replaced without a join"
        assert started and bin_emptier._worker is started[0]
    finally:
        monkeypatch.setattr(bin_emptier, "_worker", None)
