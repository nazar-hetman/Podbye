"""Home, History and Findings agree on a migrated version-3 session's counts.

Findings re-judges a version-3 session when it is opened (see
test_saved_scan_migration). Home and History read the totals saved with it,
which the old rules produced, so the three screens disagreed until the session
was saved again. They now show the counts Findings shows, worked out from the
same saved rows, and nothing on disk changes.
"""
import hashlib
import time

import pytest
from PySide6.QtWidgets import QLabel

from app.models.finding import _format_size
from app.models.risk import normalized_risk_totals
from app.services.entity_detector import CLASSIFIER_VERSION
from app.state import session_store
from tests.test_saved_scan_migration import _classify, _restored, _saved


def _findings_view(data):
    """The counts Findings shows once *data* is opened."""
    state = _restored(data)
    return (state.risk_summary(),
            sum(e.to_dict()["reclaimable_bytes"] for e in state._entities))


def _store(data):
    data["saved_at"] = time.time()
    assert session_store.append_to_history(data)
    assert session_store.save_session(data)


def _digests():
    folder = session_store._sessions_dir()
    return {p.name: hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(folder.iterdir()) if p.is_file()}


@pytest.fixture
def v3(monkeypatch):
    f3, e3 = _classify(monkeypatch, version=3)
    f4, e4 = _classify(monkeypatch, version=4)
    data = _saved(f3, e3, 3)
    current = _saved(f4, e4, CLASSIFIER_VERSION)
    _store(data)
    return data, current


def test_history_record_and_last_run_summary_match_findings(v3):
    data, current = v3
    risk, reclaimable = _findings_view(data)
    saved = session_store.load_history()[0]
    assert saved["risk_totals"] != risk, "the fixture must change the counts"

    for record, last_run in ((saved, False), (session_store.load_session_summary(), True)):
        shown = session_store.with_current_classification(record, last_run=last_run)
        assert shown["risk_totals"] == risk
        assert shown["total_reclaimable_bytes"] == reclaimable
        # The same numbers a current scan of the same tree saves.
        assert shown["risk_totals"] == current["risk_totals"]
        assert shown["total_reclaimable_bytes"] == current["total_reclaimable_bytes"]
        # Everything else is the record as saved.
        assert {k: v for k, v in shown.items()
                if k not in ("risk_totals", "total_reclaimable_bytes")} == {
            k: v for k, v in record.items()
            if k not in ("risk_totals", "total_reclaimable_bytes")}


def test_nothing_on_disk_changes(v3):
    before = _digests()
    record = session_store.load_history()[0]
    original = dict(record)
    session_store.with_current_classification(record)
    session_store.with_current_classification(
        session_store.load_session_summary(), last_run=True)
    assert record == original
    assert _digests() == before


@pytest.mark.parametrize("version", [2, CLASSIFIER_VERSION])
def test_other_versions_come_back_as_saved_without_reading_the_session(
        monkeypatch, version):
    f3, e3 = _classify(monkeypatch, version=3)
    _store(_saved(f3, e3, version))
    record = session_store.load_history()[0]
    monkeypatch.setattr(session_store, "_load_session_file",
                        lambda *_: pytest.fail("session read for a record that needs no change"))
    assert session_store.with_current_classification(record) is record


def test_a_last_run_from_another_session_is_not_used(v3):
    summary = dict(session_store.load_session_summary(), session_id="someone-else")
    assert session_store.with_current_classification(summary, last_run=True) is summary


# ── the screens ─────────────────────────────────────────────────────

def test_history_detail_shows_the_findings_counts(qapp, v3):
    from app.screens.history import HistoryScreen
    data, _ = v3
    risk, reclaimable = _findings_view(data)
    risk = normalized_risk_totals(risk)
    screen = HistoryScreen()
    try:
        screen.refresh()
        screen._toggle_sess_detail(0)
        texts = [l.text() for l in screen._sess_detail_widget.findChildren(QLabel)]
        assert (f"review only: {risk['Review']:,} · protected: {risk['Protected']:,} "
                f"· optional: {risk['Optional']:,}") in texts
        assert _format_size(reclaimable) in texts
        assert f"{risk['Review'] + risk['Protected']:,}" in texts  # NEEDS REVIEW
    finally:
        screen.deleteLater()
        qapp.processEvents()


def test_home_shows_the_findings_counts(qapp, monkeypatch, v3):
    from app.screens.home import HomeScreen
    data, _ = v3
    risk, _ = _findings_view(data)
    shown = []
    original = HomeScreen._build_metrics_row

    def capture(self, **kwargs):
        shown.append(kwargs["risk_totals"])
        return original(self, **kwargs)

    monkeypatch.setattr(HomeScreen, "_build_metrics_row", capture)
    home = HomeScreen()
    try:
        shown.clear()
        home._rebuild_dynamic()
        assert [normalized_risk_totals(t) for t in shown] == [normalized_risk_totals(risk)]
    finally:
        home.deleteLater()
        qapp.processEvents()
