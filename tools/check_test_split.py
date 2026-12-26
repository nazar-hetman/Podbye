"""Prove the CI test split covers the whole suite, exactly once.

CI runs the suite as ``-m qt``, itself shared between QT_JOBS jobs, and
``-m "not qt"``. That is only safe while the selections are exact complements.
If they ever stop adding up, the missing tests are not reported as skipped or
failed - they simply never run, and nothing says so. This collects all three
sets and compares them, so a gap fails the build at the point it appears.

Collection only: no test is executed here.
"""
from __future__ import annotations

import os
import subprocess
import sys
from collections import defaultdict

import time_tests

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


# As many as tests.yml has "--part" entries; a test compares the two.
QT_JOBS = 2
QT_BATCH = 50


def seconds(nodes, times: dict) -> float:
    """What *nodes* should take, with their share of the processes they run in."""
    return sum(times["files"].get(time_tests.file_of(node), times["average"])
               + times["process"] / QT_BATCH for node in nodes)


def qt_shares(nodes, times: dict | None = None) -> list[list[str]]:
    """The Qt tests of each CI job, so that all jobs take about as long. Whole
    files, the slowest first, each to the job with the least to do so far. Every
    job works this out for itself, so nothing here may depend on order or chance."""
    times = times or time_tests.load()
    files = defaultdict(list)
    for node in sorted(nodes):
        files[time_tests.file_of(node)].append(node)
    cost = {name: seconds(tests, times) for name, tests in files.items()}
    shares, load = [[] for _ in range(QT_JOBS)], [0.0] * QT_JOBS
    for name in sorted(files, key=lambda name: (-cost[name], name)):
        job = load.index(min(load))
        shares[job] += files[name]
        load[job] += cost[name]
    return shares


def qt_batches(nodes, part: int = 0) -> list[list[str]]:
    """The Qt tests in batches of one process each: all of them, or those of
    job *part* (1 to QT_JOBS)."""
    nodes = sorted(qt_shares(nodes)[part - 1] if part else nodes)
    return [nodes[i:i + QT_BATCH] for i in range(0, len(nodes), QT_BATCH)]


def _collect(*extra: str) -> set[str]:
    """Node ids pytest would run for *extra* selection arguments."""
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", "--collect-only", "-q",
         "-p", "no:cacheprovider", *extra],
        cwd=ROOT, capture_output=True, text=True,
        encoding="utf-8", errors="replace",
        env={**os.environ, "QT_QPA_PLATFORM": "offscreen"},
    )
    if proc.returncode != 0:
        sys.stderr.write(proc.stdout + "\n" + proc.stderr + "\n")
        raise SystemExit("collection failed for: %s" % (extra or ("<all>",),))
    ids = set()
    for line in proc.stdout.splitlines():
        line = line.strip()
        # Collected node ids are the only lines carrying "::"; the trailing
        # summary ("123 tests collected in 0.5s") does not.
        if "::" in line and not line.startswith(("<", "=")):
            ids.add(line)
    return ids


def main() -> int:
    everything = _collect()
    qt = _collect("-m", "qt")
    logic = _collect("-m", "not qt")

    print("all           : %5d" % len(everything))
    print("qt            : %5d" % len(qt))
    print("logic         : %5d" % len(logic))
    print("qt + logic    : %5d" % (len(qt) + len(logic)))

    problems = []
    shared = []
    times = time_tests.load()
    for part in range(1, QT_JOBS + 1):
        mine = [node for batch in qt_batches(qt, part) for node in batch]
        print("qt job %d of %d : %5d, about %d s where the times were recorded"
              % (part, QT_JOBS, len(mine), seconds(mine, times)))
        shared += mine
    new = [node for node in qt if time_tests.file_of(node) not in times["files"]]
    print("no time yet   : %5d" % len(new))
    if sorted(shared) != sorted(qt):
        problems.append("the qt jobs run %d test(s), %d of them different, instead of %d"
                        % (len(shared), len(set(shared)), len(qt)))
    both = qt & logic
    if both:
        problems.append("%d test(s) selected by BOTH jobs, e.g. %s"
                        % (len(both), sorted(both)[:3]))
    missed = everything - qt - logic
    if missed:
        problems.append("%d test(s) selected by NEITHER job, e.g. %s"
                        % (len(missed), sorted(missed)[:3]))
    extra = (qt | logic) - everything
    if extra:
        problems.append("%d test(s) selected that full collection does not "
                        "list, e.g. %s" % (len(extra), sorted(extra)[:3]))
    if len(qt) + len(logic) != len(everything):
        problems.append("counts do not add up: %d + %d != %d"
                        % (len(qt), len(logic), len(everything)))

    if problems:
        print()
        for p in problems:
            print("FAIL: " + p)
        return 1
    print("\nOK: every test is in exactly one job.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
