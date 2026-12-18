"""T6: the mismatch outcome is shown as its own line — and only when there is one.

A mismatch (the receipt named a different file than the one checked) is a
subset of ``failed`` and ``unverified`` by construction, but its wording is
its own: Windows *did* report a move, so the generic "could not confirm
recovery" sentence would contradict it. A run whose only uncertain outcome is
a mismatch gets one self-contained message (stopped, check the bin, restore,
scan again). A run with other uncertain items keeps the generic sentence and
adds the short mismatch line beneath it, so nothing is said twice.

Each screen that can show a cleanup outcome is covered:

* the classifier itself (``assess_cleanup_counts``),
* the Cleanup dialog's result label,
* Quick Cleanup's overall subtitle,
* the History detail assessment.

And the invariant that makes the line trustworthy: it appears exactly when the
mismatched bucket is non-empty, never for a plain failure or a legacy record
that predates the bucket. Everything is synthetic; no file is ever touched.
"""
import json
import pathlib
import time

import pytest

from app.i18n import tr
from app.services.cleanup_engine import CleanupResult
from app.services.cleanup_result_classifier import assess_cleanup_counts

# The English source text is its own key, and tr() falls back to the key when
# no language is configured, so the tests can assert on tr(...) directly.
# Beside other uncertain items: the generic sentence already says "stopped"
# and "scan again", so the mismatch line adds only what differs.
MISMATCH_LINE = tr(
    "Windows moved a different file than the one checked. "
    "Check the Recycle Bin before emptying it, and restore "
    "anything you need.")
# When the mismatch is the only uncertain outcome: one complete message.
STOP_LINE = tr(
    "Cleanup stopped. Windows moved a different file than the one checked. "
    "Check the Recycle Bin before emptying it, restore anything you need, "
    "then scan again.")
UNCERTAIN_LINE = tr("Cleanup stopped. Windows could not confirm recovery. "
                    "Check the original location and the Recycle Bin, "
                    "then scan again.")
LOCALES = pathlib.Path(__file__).resolve().parents[1] / "app" / "locales"


# ── The classifier: one line, only when counted ──


def _assess(**kw):
    kw.setdefault("succeeded_count", 0)
    kw.setdefault("in_use_count", 0)
    kw.setdefault("category_label", "Selected items")
    kw.setdefault("retry_label", "the cleanup")
    return assess_cleanup_counts(**kw)


def _only(text, *present):
    """Exactly the named outcome lines appear, each once."""
    for line in (UNCERTAIN_LINE, MISMATCH_LINE, STOP_LINE):
        assert text.count(line) == (1 if line in present else 0), line


def test_a_mismatch_alone_gets_one_complete_message():
    # Callers pass unverified only for uncertain items other than mismatches.
    only = _assess(failed_count=1, unverified=False, mismatched_count=1)
    _only(only.explanation_text, STOP_LINE)


def test_a_mismatch_beside_other_uncertain_items_adds_the_short_line():
    mixed = _assess(failed_count=2, unverified=True, mismatched_count=1)
    _only(mixed.explanation_text, UNCERTAIN_LINE, MISMATCH_LINE)


def test_a_mismatch_beside_plain_failures_describes_only_the_others():
    text = _assess(failed_count=3, unverified=False, mismatched_count=1).explanation_text
    _only(text, STOP_LINE)
    assert tr("Windows reported an unexpected error for {n:,} item(s), so Podbye "
              "could not confirm them as recycled. Check the affected paths and the "
              "Recycle Bin before retrying.", n=2) in text


def test_no_mismatch_line_without_a_mismatch():
    _only(_assess(failed_count=1, unverified=True).explanation_text, UNCERTAIN_LINE)
    _only(_assess(failed_count=1).explanation_text)


# ── Cleanup dialog ──


def _item(path, risk="Optional", size=1024):
    return {"path": path, "name": path.rsplit("/", 1)[-1], "category": "Cache & Temp",
            "risk": risk, "size_bytes": size, "reclaimable_bytes": size,
            "entity_type": "cache_folder", "actionability": "recycle"}


@pytest.fixture
def dlg(qapp):
    from app.screens.cleanup_dialog import CleanupConfirmDialog
    items = [_item(f"C:/tmp/f{i}", risk="Review") for i in range(3)]
    d = CleanupConfirmDialog(items)
    d.show()
    qapp.processEvents()
    yield d
    d.close()
    d.deleteLater()
    qapp.processEvents()


def _finish(dlg, qapp, **kw):
    result = CleanupResult(**kw)
    dlg._armed = dlg._armed_targets()
    dlg._on_finished(result)
    qapp.processEvents()
    return result


def test_dialog_shows_the_mismatch_line_when_the_bucket_is_non_empty(dlg, qapp):
    _finish(dlg, qapp, failed=["C:/tmp/f1"], unverified=["C:/tmp/f1"],
            mismatched=["C:/tmp/f1"])
    _only(dlg._result_lbl.text(), STOP_LINE)


def test_dialog_mixed_mismatch_and_uncertain_says_each_once(dlg, qapp):
    _finish(dlg, qapp, failed=["C:/tmp/f1", "C:/tmp/f2"],
            unverified=["C:/tmp/f1", "C:/tmp/f2"], mismatched=["C:/tmp/f1"])
    _only(dlg._result_lbl.text(), UNCERTAIN_LINE, MISMATCH_LINE)


def test_dialog_omits_the_line_for_a_plain_failure(dlg, qapp):
    _finish(dlg, qapp, failed=["C:/tmp/f1"], unverified=["C:/tmp/f1"],
            mismatched=[])
    _only(dlg._result_lbl.text(), UNCERTAIN_LINE)


def test_dialog_omits_the_line_for_a_mismatch_a_permanent_followup_deleted(dlg, qapp):
    """A mismatch no longer to look for is not a mismatch to report.

    Defensive only: the engine never offers a mismatched path for permanent
    deletion, so a real follow-up cannot contain one.
    """
    _finish(dlg, qapp, failed=["C:/tmp/f1"], unverified=["C:/tmp/f1"],
            mismatched=["C:/tmp/f1"])
    assert STOP_LINE in dlg._result_lbl.text()
    # The permanent follow-up deleted the very path that was mismatched, so
    # there is nothing left in the bin for the user to check.
    dlg._permanent_followup = CleanupResult(succeeded=["C:/tmp/f1"])
    dlg._show_outcome()
    qapp.processEvents()
    assert STOP_LINE not in dlg._result_lbl.text()
    assert MISMATCH_LINE not in dlg._result_lbl.text()


# ── Quick Cleanup ──


def _drive_quick_cleanup(qapp, monkeypatch, result):
    from app.screens import quick_cleanup as qc
    from app.services.quick_cleanup_detector import QuickCleanupCategory

    monkeypatch.setattr("app.services.recycle_bin.recycle_bin_status", lambda: (0, 0))
    screen = qc.QuickCleanupScreen()
    try:
        screen._on_category_found(QuickCleanupCategory(
            key="user_temp", label="Temp Files", subtitle="fixture",
            paths=["T:/Temp/folder/a"], file_count=1, size_bytes=0))
        screen._state = qc._READY
        screen._cleaning_plan = [(row, row.category) for row in screen._rows]
        screen._cleanup_start_time = time.monotonic()
        screen._on_cleanup_done(result)
        qapp.processEvents()
        return screen
    finally:
        screen.deleteLater()


def test_quick_cleanup_subtitle_shows_the_line_only_with_a_mismatch(qapp, monkeypatch):
    with_mismatch = CleanupResult(failed=["T:/Temp/folder/a"],
                                  unverified=["T:/Temp/folder/a"],
                                  mismatched=["T:/Temp/folder/a"],
                                  total_bytes_freed=0)
    screen = _drive_quick_cleanup(qapp, monkeypatch, with_mismatch)
    _only(screen._subtitle_lbl.text(), STOP_LINE)
    screen.deleteLater()
    qapp.processEvents()

    without = CleanupResult(failed=["T:/Temp/folder/a"],
                            unverified=["T:/Temp/folder/a"], mismatched=[],
                            total_bytes_freed=0)
    screen = _drive_quick_cleanup(qapp, monkeypatch, without)
    _only(screen._subtitle_lbl.text(), UNCERTAIN_LINE)


def test_quick_cleanup_category_reports_only_its_own_mismatch():
    from app.screens import quick_cleanup as qc
    from app.services.quick_cleanup_detector import QuickCleanupCategory

    temp = QuickCleanupCategory(key="user_temp", label="Temp Files", subtitle="fixture",
                                paths=["T:/Temp"], file_count=2, size_bytes=0)
    cache = QuickCleanupCategory(key="browser_cache", label="Browser Cache",
                                 subtitle="fixture", paths=["T:/Cache"],
                                 file_count=1, size_bytes=0)
    result = CleanupResult(failed=["T:/Temp/a", "T:/Cache/b"],
                           unverified=["T:/Temp/a", "T:/Cache/b"],
                           mismatched=["T:/Temp/a"], unattempted=["T:/Temp/c"])
    by_key = {cat.key: assessment for cat, _, assessment in
              qc.category_outcomes([temp, cache], result)}
    _only(by_key["user_temp"].explanation_text, STOP_LINE)
    _only(by_key["browser_cache"].explanation_text, UNCERTAIN_LINE)


# ── History ──


def _record(**overrides):
    record = {
        "type": "cleanup", "record_id": "r1", "created_at_ns": 1,
        "timestamp": 1, "session_id": "sess-1", "mode": "recycle_bin",
        "follow_up_of": "", "cancelled": False, "session_changed": False,
        "total_bytes_freed": 0, "succeeded_count": 0, "in_use_count": 0,
        "failed_count": 1, "skipped_protected_count": 0, "skipped_kept_count": 0,
        "skipped_cloud_count": 0, "skipped_not_recyclable_count": 0,
        "skipped_count": 0, "result_state": "failed", "items": [],
        "outcomes": {"failed": ["T:/fixture/a"], "unverified": ["T:/fixture/a"],
                     "unattempted": []},
        "errors_by_path": {},
    }
    record.update(overrides)
    return record


def test_history_shows_the_line_only_when_the_record_carries_a_mismatch():
    from app.screens.history import _cleanup_assessment_for_history

    with_mismatch = _record()
    with_mismatch["outcomes"]["mismatched"] = ["T:/fixture/a"]
    _only(_cleanup_assessment_for_history(with_mismatch).explanation_text, STOP_LINE)

    legacy = _record()  # older records simply lack the key
    _only(_cleanup_assessment_for_history(legacy).explanation_text, UNCERTAIN_LINE)
    # ...and it stays absent after a round trip through the store, which is
    # the point of the .get() readers: the record loads unchanged.
    assert MISMATCH_LINE not in _cleanup_assessment_for_history(
        _record(outcomes={"failed": ["T:/fixture/a"], "unverified": ["T:/fixture/a"],
                          "unattempted": []})).explanation_text


# ── Translations ──


@pytest.mark.parametrize("line", [MISMATCH_LINE, STOP_LINE], ids=["short", "complete"])
@pytest.mark.parametrize("code", ["de", "es", "fr", "pl", "uk"])
def test_the_line_is_translated_in_every_locale(code, line):
    data = json.loads((LOCALES / f"{code}.json").read_text(encoding="utf-8"))
    value = data.get(line)
    assert isinstance(value, str) and value.strip() and value != line
    # The line must not merely be present: a placeholder-free source sentence
    # keeps the same key, so the translated value is what ships.
    assert "{" not in value