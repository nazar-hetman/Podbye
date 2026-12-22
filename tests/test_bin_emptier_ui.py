"""What the screens do while the Recycle Bin is being emptied.

The operation cannot be cancelled, so the app's job is to say it is happening,
refuse the things that would race it, and wait for it at shutdown rather than
tearing down around it.
"""
import threading
import time
from types import SimpleNamespace

import pytest
from PySide6.QtWidgets import QMessageBox

import app.services.bin_emptier as be
import app.services.recycle_bin as rb
from app.screens.quick_cleanup import (
    QuickCleanupScreen, _CLEANING, _READY, _VERIFYING)
from app.services.quick_cleanup_detector import QuickCleanupCategory


@pytest.fixture(autouse=True)
def _clean_emptier(qapp):
    be.wait()
    be.reset_for_tests()
    yield
    be.wait()
    be.reset_for_tests()


@pytest.fixture
def slow_shell(monkeypatch):
    def _empty(drive=None):
        time.sleep(0.3)
        return True, "Recycle Bin emptied."

    monkeypatch.setattr(rb, "empty_recycle_bin", _empty)
    monkeypatch.setattr(rb, "recycle_bin_status", lambda drive=None: (5 * 10 ** 9, 800))


@pytest.fixture
def screen(qapp, slow_shell):
    s = QuickCleanupScreen()
    s.resize(1400, 860)
    # Not idle when shown, so the screen does not start a real scan of this
    # machine's temp and cache folders: these categories are the only ones.
    # A real scan raced them, and outlived the test it was started in.
    s._state = _READY
    s.show()
    for key in ("temp", "browser"):
        s._on_category_found(QuickCleanupCategory(
            key=key, label=key.title(), subtitle="C:/" + key, paths=["C:/" + key],
            size_bytes=10 ** 8, file_count=100))
    s._on_scan_done()
    qapp.processEvents()
    yield s
    be.wait()
    # As the window does before deleting a screen: nothing may outlive it.
    assert s.stop_background_work()
    s.deleteLater()
    qapp.processEvents()


# -- the screen says it is happening ------------------------------

def test_the_bin_readout_becomes_a_state(screen, qapp):
    """Querying mid-empty returns a number that is already wrong, and a
    falling count invites a second click on a button already doing the job."""
    before = screen._bin_lbl.text()
    be.start()
    screen.refresh_recycle_bin()
    assert "Emptying" in screen._bin_lbl.text()
    assert screen._bin_lbl.text() != before


def test_the_empty_button_is_disabled_while_it_runs(screen, qapp):
    be.start()
    screen.refresh_recycle_bin()
    assert not screen._btn_empty_bin.isEnabled()


def test_the_readout_returns_when_it_finishes(screen, qapp):
    be.start()
    screen.refresh_recycle_bin()
    be.wait()
    for _ in range(5):
        qapp.processEvents()
    assert "Emptying" not in screen._bin_lbl.text()


# -- asking how full it is never holds the window ----------------

def _measured(qapp):
    assert be.wait_until_measured()
    qapp.processEvents()


def test_a_slow_answer_does_not_hold_the_window(screen, qapp, monkeypatch):
    """With 6,000 fresh entries Windows took 40 seconds to answer, on the UI
    thread. Nothing here waits for it, and the button waits instead."""
    _measured(qapp)
    let_go, threads = threading.Event(), []

    def _slow(drive=None):
        threads.append(threading.current_thread())
        assert let_go.wait(10)
        return 7, 3

    asked = []
    monkeypatch.setattr(rb, "recycle_bin_status", _slow)
    monkeypatch.setattr(QMessageBox, "question",
                        lambda *a, **k: asked.append(a[2]) or QMessageBox.No)
    screen._btn_empty_bin.click()       # returns although no answer came yet
    assert not asked and not screen._btn_empty_bin.isEnabled()
    assert "Checking" in screen._bin_lbl.text()
    let_go.set()
    _measured(qapp)
    assert len(asked) == 1 and "all 3 items" in asked[0], "asked with an old number"
    assert threading.main_thread() not in threads
    assert screen._btn_empty_bin.isEnabled() and not be.is_emptying()


def test_two_requests_during_one_query_ask_windows_once_more(qapp, monkeypatch):
    assert be.wait_until_measured()
    let_go, calls = threading.Event(), []

    def _slow(drive=None):
        calls.append(1)
        assert let_go.wait(10)
        return len(calls), 1

    monkeypatch.setattr(rb, "recycle_bin_status", _slow)
    answers = []
    be.signaller().measured.connect(answers.append)
    try:
        be.measure()
        while not calls:
            time.sleep(0.001)
        be.measure()
        be.measure()
        let_go.set()
        _measured(qapp)
    finally:
        be.signaller().measured.disconnect(answers.append)
    assert len(calls) == 2 and answers == [(2, 1)]


@pytest.mark.parametrize("work", ["checking", "cleaning", "analysis", "comparing"])
def test_the_bin_cannot_be_emptied_while_other_work_runs(screen, qapp, monkeypatch, work):
    _measured(qapp)
    assert screen._btn_empty_bin.isEnabled()
    monkeypatch.setattr(QMessageBox, "question",
                        lambda *a, **k: pytest.fail("asked during other work"))
    state = SimpleNamespace(is_analysis_active=work == "analysis",
                            current_phase="duplicates" if work == "comparing" else "complete")
    screen.set_scan_state(state)
    screen._state = {"checking": _VERIFYING, "cleaning": _CLEANING}.get(work, _READY)
    screen._update_bin_button()
    assert not screen._btn_empty_bin.isEnabled()
    assert "is finished" in screen._bin_note.text()
    screen._on_empty_recycle_bin()
    _measured(qapp)
    assert not be.is_emptying()

    # It ends elsewhere, with no signal to this screen.
    state.is_analysis_active, screen._state = False, _READY
    state.current_phase = "complete"
    assert screen._bin_timer.isActive()
    screen._bin_timer.timeout.emit()
    assert screen._btn_empty_bin.isEnabled() and not screen._bin_timer.isActive()


# -- nothing may add to the bin meanwhile -------------------------

def test_the_clean_button_greys_out(screen, qapp):
    be.start()
    screen._update_summary()
    assert not screen._btn_clean.isEnabled()
    assert "Emptying" in screen._btn_clean.text()


def test_clicking_clean_starts_nothing(screen, qapp):
    """Filling and emptying the bin at once leaves two screens disagreeing
    about what is in there."""
    be.start()
    screen._on_clean_clicked()
    assert screen._worker is None


def test_the_clean_button_comes_back_afterwards(screen, qapp):
    be.start()
    screen._update_summary()
    be.wait()
    for _ in range(5):
        qapp.processEvents()
    screen._update_summary()
    assert screen._btn_clean.isEnabled()


def test_findings_refuses_to_recycle_meanwhile(qapp, slow_shell, monkeypatch):
    import app.screens.findings_dashboard as fd
    from PySide6.QtWidgets import QMessageBox

    monkeypatch.setattr(QMessageBox, "information",
                        staticmethod(lambda *a, **k: QMessageBox.Ok))
    view = fd.CategoryDetailView()
    try:
        view._scan_state = object()
        be.start()
        assert view._run_cleanup([{"path": "C:/x"}]) is False
    finally:
        be.wait()
        view.deleteLater()
        qapp.processEvents()


# -- teardown waits, it does not cut it loose ---------------------

def test_busy_reason_reports_it(screen, qapp):
    be.start()
    assert "Recycle Bin" in screen.busy_reason()


def test_stop_background_work_waits_for_it(screen, qapp):
    """The 3s cancellable-worker timeout is the wrong instrument: there is
    nothing to cancel, and orphaning the thread is the crash rather than the
    escape from it."""
    be.start()
    began = time.time()
    screen.stop_background_work()
    assert time.time() - began >= 0.25
    assert not be.is_emptying()


def test_the_app_reports_it_as_busy(qapp, slow_shell, monkeypatch):
    """It is service-owned, so the app asks the service rather than a screen -
    closing the screen that started it must not end it."""
    import app.main as m

    be.start()
    try:
        assert be.busy_reason() in m.PodbyeWindow._busy_reason(_FakeWindow())
    finally:
        be.wait()


class _FakeWindow:
    """Just enough of the window for _busy_reason: no screens of its own."""
    _screens: dict = {}


def test_it_is_not_offered_as_something_the_user_can_stop(qapp, slow_shell):
    """_is_busy drives prompts that say "Continuing will stop it and discard
    the results it has collected so far". There is no honest way to say that
    about a shell call with no cancel handle, and the prompts it guards -
    opening a History session, re-running a scan - do not touch the bin.
    Closing still waits for it; a shell rebuild is still blocked by
    _busy_reason. It simply is not a thing to offer to interrupt.
    """
    import app.main as m

    be.start()
    try:
        assert m.PodbyeWindow._is_busy(_IdleWindow()) is False
    finally:
        be.wait()


class _IdleWindow:
    """Nothing of its own is running - only the emptier."""

    class _State:
        is_running = False
        is_analysis_active = False

    _scan_state = _State()
    _ai_explainer = None

    def findChildren(self, _kind):
        return []
