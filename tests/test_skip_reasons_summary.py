"""A result summary tells protected items apart from items left for review.

The executor refuses two kinds of thing for different reasons: Podbye's fixed
protection (a drive, Windows, Podbye itself), and content it cannot vouch for
(a link, a protected subfolder, something unreadable) which the user may still
review and remove by hand. The summary called every one of them "protected ...
never moved to the Recycle Bin", which is untrue of the second kind and hides
that the user can act on it.
"""
from app.screens.cleanup_dialog import CleanupConfirmDialog
from app.services.cleanup_engine import (
    MANUAL_REVIEW_REASONS, PROTECTED_REASONS, CleanupResult)
from app.services.cleanup_result_classifier import STATE_SKIPPED, assess_cleanup_counts


def _assess(skipped, protected, review):
    return assess_cleanup_counts(
        succeeded_count=0, in_use_count=0, failed_count=0, skipped_count=skipped,
        category_label="Selected items", protected_count=protected,
        review_count=review)


def test_items_left_for_review_are_not_called_protected():
    a = _assess(2, 0, 2)
    assert a.state == STATE_SKIPPED
    assert "protected" not in a.explanation_text.lower()
    assert "review manually" in a.explanation_text.lower()
    assert a.summary_value == "2 to review manually"


def test_a_mixed_skip_names_each_kind():
    a = _assess(4, 1, 2)
    text = a.explanation_text
    assert "1 item(s) are protected" in text
    assert "2 item(s) were left for you to review manually" in text
    assert "1 other item(s) were left in place" in text
    assert a.summary_value == "1 protected · 2 to review manually · 1 left in place"


def test_only_protected_keeps_the_protected_wording():
    a = _assess(3, 3, 0)
    assert "3 item(s) are protected" in a.explanation_text
    assert a.summary_value == "3 protected"


def test_callers_that_do_not_split_are_unchanged():
    a = assess_cleanup_counts(succeeded_count=0, in_use_count=0, failed_count=0,
                              skipped_count=2)
    assert "2 item(s) are protected" in a.explanation_text


def _item(path):
    return {"path": path, "name": path.rsplit("/", 1)[-1], "category": "Cache & Temp",
            "risk": "Review", "size_bytes": 1, "reclaimable_bytes": 1,
            "entity_type": "cache_folder", "actionability": "recycle"}


def test_the_cleanup_dialog_splits_its_skips_by_reason(qapp):
    paths = ["C:/tmp/linked", "C:/tmp/unreadable", "C:/Windows/x"]
    d = CleanupConfirmDialog([_item(p) for p in paths], auto_confirm=False)
    d.show()
    qapp.processEvents()
    try:
        d._present_as_progress()
        d._armed = d._armed_targets()
        d._on_finished(CleanupResult(
            skipped_protected=list(paths),
            errors_by_path={paths[0]: MANUAL_REVIEW_REASONS["link"],
                            paths[1]: MANUAL_REVIEW_REASONS["unreadable"],
                            paths[2]: PROTECTED_REASONS["system"]}))
        qapp.processEvents()
        text = d._result_lbl.text()
        assert "1 item(s) are protected" in text
        assert "2 item(s) were left for you to review manually" in text
    finally:
        d.close()
        d.deleteLater()
        qapp.processEvents()
