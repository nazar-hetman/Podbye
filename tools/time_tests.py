"""How long the Qt tests take, so that the CI jobs can share them out evenly.

Recorded with ``python tools/run_tests.py --selection qt --record-times``, which
loads this file as a pytest plugin in each of its batches. Kept as the average
per test of each file, so a file that gains tests counts for more by itself.
Only the proportions matter, so it is no harm that CI is slower than the PC that
recorded them. A file that is not in the record counts as an average one: a
stale record makes the jobs uneven, it never leaves a test out.

Files can be faster or slower in CI by different amounts, and the destructive
tests run only there. So each CI job also publishes the times it measured. The
machines differ too, by up to twice the time for the same tests. Before times of
several jobs go into the record, each job's are divided by how fast its machine
was: the median of its files' times against the record.
"""
from __future__ import annotations

import json
import os
import time
from collections import defaultdict

FILE_VARIABLE = "PODBYE_TEST_TIMES"
NOTICE_FILES = 45       # at most 85 characters each
_HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(_HERE)
RECORD = os.path.join(_HERE, "qt_test_times.json")
_started = time.time()


def _write(**line) -> None:
    if path := os.environ.get(FILE_VARIABLE):
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(line) + "\n")


def pytest_runtest_logreport(report):
    _write(test=report.nodeid, seconds=report.duration)


def pytest_unconfigure(config):
    _write(process=time.time() - _started)


def record(lines) -> dict:
    """The record for these *lines*, as the plugin wrote them."""
    tests, processes = defaultdict(float), []
    for line in map(json.loads, lines):
        if "process" in line:
            processes.append(line["process"])
        else:
            tests[line["test"]] += line["seconds"]
    files = defaultdict(list)
    for test, seconds in tests.items():
        files[file_of(test)].append(seconds)
    return {
        "process": round((sum(processes) - sum(tests.values())) / max(len(processes), 1), 2),
        "average": round(sum(tests.values()) / max(len(tests), 1), 4),
        "files": {f: round(sum(s) / len(s), 4) for f, s in sorted(files.items())},
    }


def save(lines) -> None:
    """Replace the record. Files that did not run now, as the destructive ones
    do not outside CI, keep what they had for as long as they exist."""
    new = record(lines)
    kept = {f: s for f, s in load()["files"].items() if os.path.exists(os.path.join(ROOT, f))}
    new["files"] = dict(sorted({**kept, **new["files"]}.items()))
    with open(RECORD, "w", encoding="utf-8", newline="\n") as f:
        json.dump(new, f, indent=1)
        f.write("\n")


def summary(lines, label: str, expected: float) -> list[str]:
    """How long a job took beside what the record says, then what it measured,
    in lines short enough for GitHub, which cuts a notice off at 4,096 characters."""
    lines = list(lines)
    took = sum(line.get("process", 0) for line in map(json.loads, lines))
    measured = record(lines)
    files = list(measured["files"].items())
    return [f"Test time ({label}): {took:.0f} s, by the record {expected:.0f} s."] + [
        f"Measured ({label}): " + json.dumps(
            {**measured, "files": dict(files[i:i + NOTICE_FILES])}, separators=(",", ":"))
        for i in range(0, len(files), NOTICE_FILES)]


def load() -> dict:
    with open(RECORD, encoding="utf-8") as f:
        return json.load(f)


def file_of(node: str) -> str:
    return node.split("::", 1)[0]
