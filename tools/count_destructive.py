"""Say how the destructive tests ended, not only that they were selected.

Each is skipped wherever PODBYE_DISPOSABLE_TESTS is not 1, and a job whose
every test passed looks the same with and without them. run_tests.py loads this
file as a pytest plugin in each of its batches. The plugin adds a line to one
file as each test is selected and as it ends, so a batch that crashes leaves its
last tests counted as not finished; summary() reads the file after the last one.
"""
from __future__ import annotations

import json
import os
from collections import Counter

FILE_VARIABLE = "PODBYE_DESTRUCTIVE_COUNTS"
_SEVERITY = {"passed": 0, "skipped": 1, "failed": 2}
_mine: set[str] = set()


def _write(**line) -> None:
    if path := os.environ.get(FILE_VARIABLE):
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(line) + "\n")


def pytest_collection_finish(session):
    for item in session.items:
        if item.get_closest_marker("destructive") is not None:
            _mine.add(item.nodeid)
            _write(test=item.nodeid)


def pytest_runtest_logreport(report):
    # Setup and teardown count only when they decide something.
    if report.nodeid in _mine and (report.when == "call" or not report.passed):
        why = report.longrepr[2] if report.skipped and isinstance(report.longrepr, tuple) else ""
        _write(test=report.nodeid, outcome=report.outcome, why=why)


def summary(path: str, selection: str) -> str:
    """One line on the destructive tests of *selection*, and one per test that
    did not pass."""
    ended: dict[str, tuple[str, str]] = {}
    with open(path, encoding="utf-8") as f:
        for line in map(json.loads, f):
            outcome = line.get("outcome", "")
            before = ended.setdefault(line["test"], ("", ""))
            if outcome and _SEVERITY[outcome] >= _SEVERITY.get(before[0], -1):
                ended[line["test"]] = (outcome, line["why"])
    counts = Counter(outcome or "not finished" for outcome, _ in ended.values())
    text = (f"Destructive tests ({selection}): {len(ended)} selected, "
            + ", ".join(f"{counts[name]} {name}" for name in (
                "passed", "failed", "skipped", "not finished")))
    return "\n".join([text] + [
        f"  {outcome or 'not finished'}: {test}" + (f" ({why})" if why else "")
        for test, (outcome, why) in sorted(ended.items()) if outcome != "passed"])
