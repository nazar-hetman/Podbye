"""The four beta.8 QA findings, pinned.

Each test here reproduces one report from the beta.8 QA pass:

1. History's TOP CLEANED breakdown came out empty when a cleanup recorded
   member files as receipts while the item named the selected parent folder —
   the exact-path match dropped every item — and a retained folder (the
   intended outcome) was listed under "Still requires attention".
2. History labelled every unverified outcome "NOT REMOVED", claiming a
   certainty the run did not have: unverified means the bin was never confirmed
   to take the file. Those now get their own UNCERTAIN figure.
3. The language Apply button reported success after a failed settings save,
   leaving the live language diverged from the stored one. A False from
   set_and_save now rolls the stored value back, keeps the button dirty and
   shows the persistence error — the same pattern the theme chips use.
4. Quick Cleanup said "Cleanup finished" after the user cancelled the run.
   A cancelled run now says "Cleanup cancelled" and its subtitle says the
   rest is still in place.
"""
import time

import pytest
from PySide6.QtWidgets import QLabel

import app.screens.history as H
from app.screens.quick_cleanup import QuickCleanupScreen, _READY
from app.screens.settings import SettingsScreen
from app.services.cleanup_engine import CleanupResult
from app.services.quick_cleanup_detector import QuickCleanupCategory


def _label_texts(widget):
    return [l.text() for l in widget.findChildren(QLabel)]


def _stat_value(texts, key):
    """The value label sitting directly under its eyebrow key in a metrics row."""
    return texts[texts.index(key) + 1]


# ── finding 1: the breakdown survives parent-folder items ─────────

def _member_receipt_record():
    """A queued folder expanded into child operations: the items name the
    selected parent folders, the receipts name the member files."""
    return {
        "timestamp": time.time(), "mode": "recycle_bin",
        "total_bytes_freed": 0,
        "items": [{"path": "C:/Cache/Browser", "size": 100},
                  {"path": "C:/Cache/Thumbs", "size": 50}],
        "succeeded_count": 2, "in_use_count": 0, "failed_count": 0,
        "skipped_protected_count": 0, "session_id": "s1",
        "result_state": "success",
        "outcomes": {
            "succeeded": ["C:/Cache/Browser/a.dat", "C:/Cache/Browser/b.dat",
                          "C:/Cache/Thumbs/thumbcache.db"],
            "failed": [], "in_use": [], "unattempted": [], "unverified": [],
        },
    }


def test_member_file_receipts_still_produce_a_category_breakdown(qapp):
    panel = H.CleanupRecordDetail(_member_receipt_record())
    panel.resize(700, 500)
    panel.show()
    qapp.processEvents()
    try:
        texts = _label_texts(panel)
        assert "No cleaned categories recorded" not in texts, (
            "the breakdown emptied because items name parent folders while "
            "receipts name member files")
        # The item paths fall back to their folder name as the target label.
        assert "Browser" in texts
        assert "Thumbs" in texts
    finally:
        panel.deleteLater()
        qapp.processEvents()


def test_folder_retention_is_not_flagged_as_needing_attention(qapp):
    """A folder that survives with its files recycled is the intended
    outcome, not something to act on."""
    rec = _member_receipt_record()
    rec["outcomes"]["retained_folders"] = ["C:/Cache/Browser"]
    panel = H.CleanupRecordDetail(rec)
    panel.show()
    qapp.processEvents()
    try:
        assert not [t for t in _label_texts(panel)
                    if "Still requires attention" in t]
    finally:
        panel.deleteLater()
        qapp.processEvents()


# ── finding 2: uncertain outcomes are not "not removed" ────────────

def _outcomes_record(failed, unverified):
    return {
        "timestamp": time.time(), "mode": "recycle_bin",
        "total_bytes_freed": 0,
        "items": [{"path": "C:/a", "size": 1}] * (1 + len(failed)),
        "succeeded_count": 1, "in_use_count": 0, "failed_count": len(failed),
        "skipped_protected_count": 0, "session_id": "s1",
        "result_state": "partial",
        "outcomes": {
            "succeeded": ["C:/ok"], "failed": failed,
            "unverified": unverified, "in_use": [], "unattempted": [],
        },
    }


def test_unverified_outcomes_get_their_own_stat(qapp):
    rec = _outcomes_record(failed=["C:/a", "C:/b", "C:/c"],
                           unverified=["C:/a", "C:/b"])
    panel = H.CleanupRecordDetail(rec)
    panel.show()
    qapp.processEvents()
    try:
        texts = _label_texts(panel)
        assert _stat_value(texts, "UNCERTAIN") == "2"
        assert _stat_value(texts, "NOT REMOVED") == "1", (
            "two of the three failures are uncertain; only the confirmed one "
            "may be called not removed")
    finally:
        panel.deleteLater()
        qapp.processEvents()


def test_a_record_without_outcomes_gets_no_uncertain_stat(qapp):
    """Legacy records carry counts only — nothing may invent uncertainty."""
    rec = {"timestamp": time.time(), "mode": "recycle_bin",
           "total_bytes_freed": 0,
           "items": [{"path": "C:/a", "size": 1}] * 3,
           "succeeded_count": 0, "in_use_count": 0, "failed_count": 3,
           "skipped_protected_count": 0, "session_id": "s1"}
    panel = H.CleanupRecordDetail(rec)
    panel.show()
    qapp.processEvents()
    try:
        texts = _label_texts(panel)
        assert "UNCERTAIN" not in texts
        assert _stat_value(texts, "NOT REMOVED") == "3"
    finally:
        panel.deleteLater()
        qapp.processEvents()


# ── finding 3: a failed settings save is not applied ───────────────

class _WritableStore:
    """A store whose disk write can be refused, like a read-only config."""

    def __init__(self):
        self._d = {"ui_language": "English"}
        self.writable = False

    def get(self, key, default=None):
        return self._d.get(key, default)

    def set(self, key, value):
        self._d[key] = value

    def set_and_save(self, key, value):
        if not self.writable:
            return False
        self._d[key] = value


@pytest.fixture
def settings(qapp):
    s = SettingsScreen()
    s.resize(1200, 900)
    s.show()
    qapp.processEvents()
    yield s
    s.deleteLater()


def test_a_failed_language_save_rolls_back_and_says_so(settings):
    store = _WritableStore()
    settings._store = store
    settings._lang_combo.blockSignals(True)
    settings._lang_combo.setCurrentText("English")
    settings._lang_combo.blockSignals(False)
    settings._on_language_changed()
    settings._lang_combo.setCurrentText("Deutsch")
    settings._on_language_changed()
    assert settings._btn_apply_lang.isEnabled()

    emitted = []
    settings.settings_saved.connect(lambda: emitted.append(1))
    settings._apply_language()

    assert store.get("ui_language") == "English", "the stored choice was rolled back"
    assert emitted == [], "a refused save must not announce a saved change"
    assert settings._btn_apply_lang.isEnabled(), "the retry must stay available"
    assert "could not be saved" in settings._persistence_error_lbl.text()


def test_a_successful_retry_after_a_failed_save_lands(settings):
    store = _WritableStore()
    settings._store = store
    settings._lang_combo.blockSignals(True)
    settings._lang_combo.setCurrentText("English")
    settings._lang_combo.blockSignals(False)
    settings._on_language_changed()
    settings._lang_combo.setCurrentText("Deutsch")
    settings._on_language_changed()

    settings._apply_language()                 # refused: rolled back
    assert store.get("ui_language") == "English"

    store.writable = True
    settings._apply_language()                  # retried: lands
    assert store.get("ui_language") == "German"
    assert not settings._btn_apply_lang.isEnabled()


# ── finding 4: a cancelled run says so ─────────────────────────────

@pytest.fixture
def qc_screen(qapp):
    s = QuickCleanupScreen()
    s.resize(1400, 860)
    s._on_category_found(QuickCleanupCategory(
        key="temp", label="Temp", subtitle="C:/temp", paths=["C:/temp"],
        size_bytes=10 ** 8, file_count=100))
    s._state = _READY
    s._on_scan_done()
    s.show()
    qapp.processEvents()
    yield s
    s.deleteLater()


def test_a_cancelled_run_is_not_called_finished(qc_screen):
    result = CleanupResult(succeeded=["C:/temp/a"], failed=["C:/temp/b"],
                           cancelled=True)
    qc_screen._on_cleanup_done(result)
    qc_screen_text = qc_screen._btn_clean.text()
    assert qc_screen_text == "Cleanup cancelled"
    subtitle = qc_screen._subtitle_lbl.text()
    assert "cancelled" in subtitle.lower()
    assert "still in place" in subtitle.lower()


def test_an_uncancelled_failed_run_still_reads_as_finished(qc_screen):
    """The cancellation wording must not swallow ordinary endings."""
    result = CleanupResult(succeeded=["C:/temp/a"], failed=["C:/temp/b"])
    qc_screen._on_cleanup_done(result)
    assert qc_screen._btn_clean.text() == "Cleanup finished"