"""Whether results are fit to delete from.

Findings can be reopened from History long after the scan that produced them.
Two things can make that unsafe, and the cleanup entry point asks here first:

* **Outdated** - the original scan cannot supply current, complete evidence.
  Presentation-only migrations never upgrade the right to clean.
* **Stale** - current, complete results older than a day need confirmation.
"""
from __future__ import annotations

import math

USABLE = ""
STALE = "stale"
OUTDATED = "outdated"
SCOPE_VERSION = 1

STALE_AFTER_SECONDS = 24 * 60 * 60


def saved_results_need_rescan(version: int | None) -> bool:
    """A missing, migrated or unknown source version requires a fresh scan."""
    from app.services.entity_detector import CLASSIFIER_VERSION
    return type(version) is not int or version != CLASSIFIER_VERSION


def outdated_results_message() -> str:
    """Applies to old, interrupted and compact sessions alike."""
    from app.i18n import tr
    return tr("The scan did not verify every item. Scan again.")


def cleanup_gate(scan_state, now: float | None = None) -> str:
    """USABLE, STALE or OUTDATED for the results *scan_state* holds."""
    is_current = getattr(scan_state, "classifier_is_current", None)
    age = getattr(scan_state, "results_age_seconds", None)
    try:
        if not callable(is_current) or is_current() is not True or not callable(age):
            return OUTDATED
        available = getattr(scan_state, "cleanup_scope_available", None)
        if not callable(available) or available() is not True:
            return OUTDATED
        seconds = age(now)
        if not math.isfinite(seconds) or seconds < 0:
            return OUTDATED
    except (TypeError, ValueError, OverflowError, RuntimeError, OSError):
        return OUTDATED
    return STALE if seconds > STALE_AFTER_SECONDS else USABLE
