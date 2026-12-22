"""Whether results are fit to delete from.

Findings can be reopened from History long after the scan that produced them.
Two things can make that unsafe, and the cleanup entry point asks here first:

* **Outdated** - the rows were classified by an older classifier that cannot
  be brought up to date from what a session saves (see
  entity_detector.MIGRATABLE_CLASSIFIER_VERSIONS; those that can are migrated
  when they are restored). They carry the risk and actionability they were
  saved with, so a rule that has since made Podbye more careful does not
  apply to them. Cleanup is refused until the target is scanned again, and
  Home, History and Findings say so before anyone tries.
* **Stale** - the scan is more than a day old. Files may have changed since
  anything looked at them. The user is asked before anything moves.
"""
from __future__ import annotations

USABLE = ""
STALE = "stale"
OUTDATED = "outdated"

STALE_AFTER_SECONDS = 24 * 60 * 60


def saved_results_need_rescan(version: int | None) -> bool:
    """True when results saved by classifier *version* are not fit to clean from.

    None (the version could not be read) is not treated as outdated here: the
    cleanup gate checks again from the restored results, which always know.
    """
    from app.services.entity_detector import (
        CLASSIFIER_VERSION, MIGRATABLE_CLASSIFIER_VERSIONS)
    return (version is not None and version != CLASSIFIER_VERSION
            and version not in MIGRATABLE_CLASSIFIER_VERSIONS)


def outdated_results_message() -> str:
    """What to tell someone about results an older classifier produced."""
    from app.i18n import tr
    return tr("These results were made by an earlier version of Podbye whose "
              "safety rules have changed since, and they cannot be updated "
              "without looking at the folders again. You can browse them, but "
              "scan this location again before cleaning up.")


def unchecked_results_message() -> str:
    """What to tell someone about saved results that hold no file checks."""
    from app.i18n import tr
    return tr("You can browse these saved results, but they do not include the "
              "file checks cleanup needs. Results saved by an earlier version "
              "of Podbye, or saved in compact form after a large scan, need a "
              "new scan. Scan this location again before cleaning up.")


def cleanup_gate(scan_state, now: float | None = None) -> str:
    """USABLE, STALE or OUTDATED for the results *scan_state* holds."""
    is_current = getattr(scan_state, "classifier_is_current", None)
    if callable(is_current) and not is_current():
        return OUTDATED
    age = getattr(scan_state, "results_age_seconds", None)
    if callable(age) and age(now) > STALE_AFTER_SECONDS:
        return STALE
    return USABLE


def cleanup_block_reason(scan_state) -> str:
    """One line for the detail panel when nothing may be removed, or "".

    Only for results cleanup refuses. Results that are merely a day old can
    still be cleaned from after the question _run_cleanup asks, so they are
    not blocked here either.
    """
    from app.i18n import tr
    if scan_state is None:
        return ""
    if cleanup_gate(scan_state) == OUTDATED:
        return tr("Rescan required: an earlier version of Podbye made these "
                  "results, and its safety rules have changed since.")
    unchecked = getattr(scan_state, "restored_without_file_checks", None)
    if callable(unchecked) and unchecked() is True:
        return tr("Rescan required: these saved results do not include the "
                  "file checks cleanup needs.")
    return ""
