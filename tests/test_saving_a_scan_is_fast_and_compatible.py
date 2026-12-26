"""Saving a finished scan holds the window up for less time, and beta.9 can
still open what is saved.

Two things took the time: ``json.dump(indent=2)`` runs Python's own encoder,
and every finding was turned into its display texts only for build_snapshot to
strip them. Now each element goes through the C encoder and those texts are
not made.

What must stay: the same keys and values, files of earlier versions that open,
and a layout that beta.9 can read. Its reader for large files looks for the end
of "findings" by its exact bytes, so a copy of that reader is kept here.
"""
import json

import pytest

from app.models.finding import Finding
from app.state import session_store
from app.state.session_store import _DERIVED_FINDING_KEYS, _dumps_layout, _strip_derived_fields


def _beta_9_reads(raw: bytes) -> dict | None:
    """_read_skipping_findings of v1.0.0-beta.9, on bytes. Do not update it."""
    before, key, window = raw.partition(b'"findings":')
    if not key:
        return None
    if window.lstrip()[:2] == b"[]":
        tail = window
    else:
        end_at = window.find(b"\n  ]")
        if end_at == -1:
            return None
        tail = b" []" + window[end_at + len(b"\n  ]"):]
    try:
        return json.loads((before + key + tail).decode("utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError):
        return None


def _finding(i=0, **kw):
    base = dict(path=f"C:/Users/n/AppData/Local/App/Cache/f{i}.bin", name=f"f{i}.bin",
                is_dir=False, size_bytes=1000 + i, extension=".bin",
                modified=1.7e9 + i, accessed=1.6e9 + i,
                parent="C:/Users/n/AppData/Local/App/Cache")
    base.update(kw)
    return Finding(**base)


def _snapshot(n=50):
    findings = [_finding(i) for i in range(n)]
    return session_store.build_snapshot(
        session_id="s1", target="C:/", scan_mode="smart", status="completed",
        start_time=0.0, scanned_count=n, total_size=1, category_totals={"Cache": 1},
        risk_totals={}, findings_dicts=[f.to_dict(for_storage=True) for f in findings],
        entities_dicts=[], scan_frontier=["C:/a", "C:/b"])


@pytest.fixture
def sessions(tmp_path, monkeypatch):
    monkeypatch.setattr(session_store, "_sessions_dir", lambda: tmp_path / "sessions")
    return tmp_path / "sessions"


def test_the_written_file_is_the_same_json(sessions):
    data = _snapshot()
    session_store.save_session(data)
    text = session_store._last_run_path().read_text(encoding="utf-8")
    assert json.loads(text) == json.loads(json.dumps(data, default=str))


def test_tricky_values_survive(sessions):
    data = {"findings": [{"name": "line\nbreak \u2014 ünïcode \\ \"quoted\"", "n": None,
                          "f": 1.5, "nested": {"a": [1, {"b": 2}]}}],
            "entities": [], "empty": {}, "roots": ["C:/"]}
    assert json.loads(_dumps_layout(data)) == data


def test_the_large_file_reader_still_skips_findings(sessions, monkeypatch):
    data = _snapshot(200)
    session_store.save_session(data)
    monkeypatch.setattr(session_store, "_SKIP_FINDINGS_ABOVE_BYTES", 1)
    loaded = session_store.load_session()
    assert loaded["findings"] == [] and loaded.get("findings_omitted") is True
    assert loaded["scan_frontier"] == ["C:/a", "C:/b"]
    assert loaded["category_totals"] == {"Cache": 1}


def test_a_finding_whose_text_looks_like_the_array_end_cannot_cut_the_file(sessions, monkeypatch):
    """The reader stops at newline + two spaces + "]". Inside an element a
    newline is always escaped, so no element can produce that sequence."""
    data = _snapshot(3)
    data["findings"][1]["name"] = "evil\n  ]\n}"
    session_store.save_session(data)
    monkeypatch.setattr(session_store, "_SKIP_FINDINGS_ABOVE_BYTES", 1)
    loaded = session_store.load_session()
    assert loaded is not None and loaded["scan_frontier"] == ["C:/a", "C:/b"]


def test_a_file_written_by_an_earlier_build_still_opens(sessions, monkeypatch):
    data = _snapshot(20)
    path = session_store._last_run_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")
    assert len(session_store.load_session()["findings"]) == 20
    monkeypatch.setattr(session_store, "_SKIP_FINDINGS_ABOVE_BYTES", 1)
    assert session_store.load_session()["findings"] == []


@pytest.mark.parametrize("n", [0, 1, 3])
def test_beta_9_can_open_what_is_saved_now(sessions, n):
    data = _snapshot(n)
    if n:
        data["findings"][0]["name"] = "evil\n  ]\n}"
    data["entities"] = [{"name": "one ]\n  ]"}, {"name": "two", "paths": ["C:/a", "C:/b"]}]
    session_store.save_session(data)
    raw = session_store._last_run_path().read_bytes()
    assert json.loads(raw)["findings"] == data["findings"]      # small: read whole
    skipped = _beta_9_reads(raw)                                # large: findings skipped
    assert skipped == {**json.loads(raw), "findings": []}


def test_file_checks_stays_ahead_of_the_findings(sessions):
    """History reads it from the head of the file."""
    session_store.save_session(_snapshot())
    text = session_store._last_run_path().read_text(encoding="utf-8")
    assert text.index('"file_checks"') < text.index('"findings"')


def test_the_storage_form_of_a_finding_saves_exactly_what_was_saved_before():
    for f in (_finding(), _finding(is_dir=True, size_bytes=0, modified=0, accessed=0),
              _finding(ai_status="ready", ai_explanation="An answer.")):
        old = _strip_derived_fields([f.to_dict()], _DERIVED_FINDING_KEYS)
        new = _strip_derived_fields([f.to_dict(for_storage=True)], _DERIVED_FINDING_KEYS)
        assert new == old and list(new[0]) == list(old[0])


def test_the_storage_form_skips_only_display_fields():
    full, stored = _finding().to_dict(), _finding().to_dict(for_storage=True)
    assert set(full) - set(stored) == {"why", "recommendation", "last_access", "first_seen"}
    assert set(full) - set(stored) <= _DERIVED_FINDING_KEYS


def test_scan_state_saves_with_the_storage_form(sessions, qapp):
    from app.state.scan_state import ScanState
    state = ScanState()
    state._session_id = "s2"
    state.add_findings([_finding(i) for i in range(5)])
    assert state.save_session_final("stopped") is True
    saved = session_store.load_session()["findings"]
    assert len(saved) == 5 and "why" not in saved[0] and "path" in saved[0]
