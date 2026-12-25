"""Saved results that cannot be cleaned from say so before anything is selected.

Cleanup matches every file against the check the scan recorded for it. Results
saved by beta.7 or earlier, and large scans saved as totals (more than
_LARGE_SCAN_THRESHOLD files), hold no such checks: Findings opened them like
any other results, and the cleanup dialog was the first place to say that
nothing could be moved. Findings, Home and History now say it up front.

The results of the scan Podbye is holding are exempt: opening that session
keeps them in memory, with their checks, whatever the saved file holds.
"""
import json
import time

import pytest
from PySide6.QtWidgets import QLabel

from app.state import session_store
from app.state.result_freshness import (
    outdated_results_message, unchecked_results_message)
from app.state.scan_state import ScanState

STAMP = "ab" * 32
ENTITY = {"path": "D:/cache", "name": "cache", "entity_type": "cache_folder",
          "size_bytes": 2, "risk": "Safe", "risk_reason": "cache"}


def _finding(name="a.bin", stamp=STAMP):
    data = {"path": f"D:/cache/{name}", "name": name, "size_bytes": 1, "risk": "Safe"}
    if stamp is not None:
        data["scan_stamp"] = stamp
    return data


def _snapshot(findings, session_id="sess0001", version=None, omitted=False):
    data = session_store.build_snapshot(
        session_id=session_id, target="D:/", scan_mode="smart",
        status="completed", start_time=time.time(), scanned_count=2,
        total_size=2, category_totals={}, risk_totals={"Safe": 2},
        findings_dicts=findings, entities_dicts=[dict(ENTITY)],
        findings_omitted=omitted, classifier_version=version)
    data["scan_error"] = ""
    data["saved_at"] = time.time()
    return data


def _beta7_file(findings, session_id="sess0001"):
    """A session file as beta.7 wrote it: no file_checks, no scan_stamp keys."""
    data = _snapshot([_finding(f["name"], None) for f in findings], session_id)
    data.pop("file_checks")
    path = session_store._session_file_path(session_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")
    return data


def _notes(widget):
    return [l for l in widget.findChildren(QLabel) if l.objectName() == "RescanNotice"]


# ── what the restored results hold ─────────────────────────────────

@pytest.mark.parametrize("findings,omitted,unchecked", [
    ([_finding()], False, False),                      # saved by this version
    ([_finding("a.bin", ""), _finding("b.bin")], False, False),  # some checked
    ([_finding("a.bin", None)], False, True),           # saved by beta.7
    ([], True, True),                                   # large scan, totals only
])
def test_restored_results_know_whether_they_can_be_cleaned_from(findings, omitted, unchecked):
    state = ScanState()
    state.restore_saved_results(_snapshot(findings, omitted=omitted))
    assert state.restored_without_file_checks() is unchecked


def test_a_new_scan_or_a_clear_ends_the_notice():
    state = ScanState()
    state.restore_saved_results(_snapshot([], omitted=True))
    assert state.restored_without_file_checks()
    state.set_running(True, "D:/")
    try:
        assert not state.restored_without_file_checks()
    finally:
        state.set_running(False)
    state.restore_saved_results(_snapshot([], session_id="sess0002", omitted=True))
    state.clear()
    assert not state.restored_without_file_checks()


def test_a_held_session_is_checked_only_with_its_checks():
    state = ScanState()
    state.restore_saved_results(_snapshot([_finding()], session_id="live0001"))
    assert state.holds_checked_session("live0001")
    assert not state.holds_checked_session("other001")
    assert not state.holds_checked_session("")
    state.restore_saved_results(_snapshot([], session_id="live0002", omitted=True))
    assert not state.holds_checked_session("live0002")


# ── what a saved session says about itself ─────────────────────────

def test_snapshots_record_file_checks_ahead_of_the_findings():
    data = _snapshot([_finding()])
    keys = list(data)
    assert data["file_checks"] is True
    assert keys.index("file_checks") < keys.index("findings")
    assert _snapshot([], omitted=True)["file_checks"] is False
    assert _snapshot([_finding("a.bin", "")])["file_checks"] is False
    record = session_store._build_history_record(_snapshot([_finding()]))
    assert record["file_checks"] is True


@pytest.mark.parametrize("findings,expected", [
    ([_finding()], True),
    ([], False),
])
def test_files_from_this_version_are_answered_from_their_header(findings, expected):
    data = _snapshot(findings, omitted=not findings)
    session_store.save_session(data)               # written as the last run
    record = {"session_id": data["session_id"]}   # a record without the field
    assert session_store.saved_results_have_file_checks(record, last_run=True) is expected


def test_a_beta7_file_has_no_checks():
    _beta7_file([_finding()])
    assert session_store.saved_results_have_file_checks({"session_id": "sess0001"}) is False


def test_a_compact_file_without_the_field_has_no_checks():
    data = _snapshot([], omitted=True)
    data.pop("file_checks")
    path = session_store._session_file_path("sess0001")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")
    assert session_store.saved_results_have_file_checks({"session_id": "sess0001"}) is False


def test_a_record_that_says_wins_and_a_missing_file_is_unknown():
    assert session_store.saved_results_have_file_checks({"file_checks": True}) is True
    assert session_store.saved_results_have_file_checks({"session_id": "missing"}) is None


# ── Findings ───────────────────────────────────────────────────────

@pytest.mark.parametrize("findings,omitted,message", [
    ([_finding()], False, None),
    ([_finding("a.bin", None)], False, "unchecked"),
    ([], True, "unchecked"),
])
def test_findings_says_so_before_anything_is_selected(qapp, findings, omitted, message):
    import app.screens.findings_dashboard as fd
    state = ScanState()
    dash = fd.FindingsDashboard(scan_state=state)
    dash.resize(1400, 900)
    dash.show()
    try:
        state.restore_saved_results(_snapshot(findings, omitted=omitted))
        for _ in range(6):
            qapp.processEvents()
        assert dash._current_view == "dashboard"
        assert dash._outdated_notice.isVisible() is bool(message)
        if message:
            assert dash._outdated_text.text() == unchecked_results_message()
    finally:
        dash.deleteLater()
        qapp.processEvents()


def test_findings_names_outdated_rules_first(qapp):
    import app.screens.findings_dashboard as fd
    state = ScanState()
    dash = fd.FindingsDashboard(scan_state=state)
    dash.resize(1400, 900)
    dash.show()
    try:
        state.restore_saved_results(_snapshot([], omitted=True, version=2))
        for _ in range(6):
            qapp.processEvents()
        assert dash._outdated_notice.isVisible()
        assert dash._outdated_text.text() == outdated_results_message()
    finally:
        dash.deleteLater()
        qapp.processEvents()


# ── Home ───────────────────────────────────────────────────────────

def _home(qapp, scan_state=None):
    from app.screens.home import HomeScreen
    home = HomeScreen()
    if scan_state is not None:
        home.set_scan_state(scan_state)
    home._rebuild_dynamic()
    # The constructor's own build is only scheduled for deletion.
    from PySide6.QtCore import QCoreApplication, QEvent
    QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
    return home


@pytest.mark.parametrize("findings,shown", [([_finding()], False), ([], True)])
def test_home_says_so_for_the_last_analysis(qapp, findings, shown):
    session_store.save_session(_snapshot(findings, omitted=not findings))
    home = _home(qapp)
    try:
        notes = _notes(home)
        assert bool(notes) is shown
        if shown:
            assert notes[0].text() == unchecked_results_message()
    finally:
        home.deleteLater()
        qapp.processEvents()


def test_home_is_silent_about_the_scan_it_is_holding(qapp):
    # A large scan just finished: its file was saved as totals, but the
    # results in memory still carry their checks and can be cleaned from.
    state = ScanState()
    state.restore_saved_results(_snapshot([_finding()], session_id="live0001"))
    session_store.save_session(_snapshot([], session_id="live0001", omitted=True))
    home = _home(qapp, state)
    try:
        assert _notes(home) == []
    finally:
        home.deleteLater()
        qapp.processEvents()


# ── History ────────────────────────────────────────────────────────

@pytest.mark.parametrize("live_checked,shown", [(False, True), (True, False)])
def test_history_detail_says_so_unless_the_results_are_held(qapp, live_checked, shown):
    from app.screens.history import SessionDetail
    record = session_store._build_history_record(_snapshot([], omitted=True))
    panel = SessionDetail(record, lambda *_: None, lambda *_: None,
                          live_checked=live_checked)
    try:
        notes = _notes(panel)
        assert bool(notes) is shown
        if shown:
            assert notes[0].text() == unchecked_results_message()
    finally:
        panel.deleteLater()
        qapp.processEvents()


@pytest.mark.parametrize("held,shown", [(False, True), (True, False)])
def test_history_screen_passes_on_what_it_holds(qapp, held, shown):
    from app.screens.history import HistoryScreen
    session_store.append_to_history(_snapshot([], session_id="live0001", omitted=True))
    state = ScanState()
    if held:
        state.restore_saved_results(_snapshot([_finding()], session_id="live0001"))
    screen = HistoryScreen()
    screen.set_scan_state(state)
    screen.resize(1200, 800)
    try:
        screen.refresh()
        assert screen._sessions and screen._sessions[0]["session_id"] == "live0001"
        screen._toggle_sess_detail(0)
        qapp.processEvents()
        assert bool(_notes(screen)) is shown
    finally:
        screen.deleteLater()
        qapp.processEvents()
