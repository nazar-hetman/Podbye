"""Results that cannot be cleaned from say so before anyone tries.

Saved results from classifier 1 or 2 cannot be migrated (their later rules read
folder contents) and the cleanup gate refuses them. That used to be learnt only
from the refusal itself; Home, History and Findings now say it up front.
Version 3 results receive a presentation migration, but still need a rescan.
"""
import json
import time

import pytest
from PySide6.QtWidgets import QLabel

from app.services.entity_detector import CLASSIFIER_VERSION
from app.state import session_store
from app.state.result_freshness import outdated_results_message
from app.state.scan_state import ScanState


def _snapshot(version, session_id="old00001"):
    data = session_store.build_snapshot(
        session_id=session_id, target="D:/", scan_mode="smart",
        status="completed", start_time=time.time(), scanned_count=1,
        total_size=1, category_totals={}, risk_totals={"Safe": 1},
        findings_dicts=[{"path": "D:/cache", "name": "cache", "is_dir": True,
                         "scan_token": "ab" * 32}], entities_dicts=[{
            "path": "D:/cache", "name": "cache", "entity_type": "cache_folder",
            "size_bytes": 1, "risk": "Safe", "risk_reason": "cache"}],
        classifier_version=version, source_classifier_version=version, scope_version=1)
    data["scan_error"] = ""
    data["saved_at"] = time.time()
    return data


def _notes(widget):
    return [l for l in widget.findChildren(QLabel) if l.objectName() == "RescanNotice"]


# ── the version can be read without parsing the session ──────────────

@pytest.mark.parametrize("version", [1, 2, 3, CLASSIFIER_VERSION])
def test_version_is_read_from_the_tail_of_a_session_file(version):
    data = _snapshot(version)
    if version == 1:
        data.pop("classifier_version")
    path = session_store._session_file_path("old00001")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")
    # A History record written before records carried the version.
    assert session_store._classifier_version_in_file(path) == (None if version == 1 else version)
    # An old summary lacks scan-scope metadata. A current classifier alone
    # must not clear its rescan notice.
    expected = version if version in (2, 3) else None
    assert session_store.saved_classifier_version({"session_id": "old00001"}) == expected


def test_new_history_records_carry_the_version():
    assert session_store._build_history_record(_snapshot(2))["classifier_version"] == 2


def test_unknown_session_has_no_version():
    assert session_store.saved_classifier_version({"session_id": "missing"}) is None


# ── History ─────────────────────────────────────────────────────────

@pytest.mark.parametrize("version,shown", [(2, True), (3, True), (4, True), (CLASSIFIER_VERSION, False)])
def test_history_detail_says_when_a_rescan_is_needed(qapp, version, shown):
    from app.screens.history import SessionDetail
    record = session_store._build_history_record(_snapshot(version))
    panel = SessionDetail(record, lambda *_: None, lambda *_: None)
    try:
        notes = _notes(panel)
        assert bool(notes) is shown
        if shown:
            assert notes[0].text() == outdated_results_message()
    finally:
        panel.deleteLater()
        qapp.processEvents()


# ── Home ────────────────────────────────────────────────────────────

@pytest.mark.parametrize("version,shown", [(1, True), (2, True), (3, True), (4, True)])
def test_home_says_when_the_last_analysis_needs_a_rescan(qapp, version, shown):
    from app.screens.home import HomeScreen
    data = _snapshot(version)
    if version == 1:
        data.pop("classifier_version")
    session_store.save_session(data)
    # A last-run summary written before summaries carried the version.
    summary = session_store.load_session_summary()
    summary.pop("classifier_version", None)
    session_store._save_last_run_summary(summary)

    home = HomeScreen()
    try:
        home._rebuild_dynamic()
        assert bool(_notes(home)) is shown
    finally:
        home.deleteLater()
        qapp.processEvents()


# ── Findings ────────────────────────────────────────────────────────

@pytest.mark.parametrize("version,shown", [(2, True), (3, True), (4, True), (CLASSIFIER_VERSION, False)])
def test_findings_says_when_results_cannot_be_cleaned_from(qapp, version, shown):
    import app.screens.findings_dashboard as fd
    state = ScanState()
    dash = fd.FindingsDashboard(scan_state=state)
    dash.resize(1400, 900)
    dash.show()
    try:
        state.restore_saved_results(_snapshot(version))
        for _ in range(6):
            qapp.processEvents()
        assert dash._current_view == "dashboard"
        assert dash._outdated_notice.isVisible() is shown
        if shown:
            assert dash._outdated_text.text() == outdated_results_message()
    finally:
        dash.deleteLater()
        qapp.processEvents()
