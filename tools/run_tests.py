"""Run every selected test, limiting Qt's accumulated native resources.

Each collected node is passed to exactly one subprocess. No test is skipped
when another batch fails; the final exit status reports any failing batch.
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
import tempfile

import count_destructive
import time_tests
from check_test_split import QT_JOBS, ROOT, _collect, qt_batches, seconds


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--selection", choices=["qt", "not qt"], required=True)
    parser.add_argument("--part", type=int, choices=range(1, QT_JOBS + 1), default=0,
                        help="run only this CI job's share of the qt tests")
    parser.add_argument("--record-times", action="store_true",
                        help="write tools/qt_test_times.json, which the CI jobs are shared by")
    args = parser.parse_args()
    if args.record_times and (args.selection != "qt" or args.part):
        parser.error("--record-times is for the whole of --selection qt")
    if args.part and args.selection != "qt":
        parser.error("--part is for --selection qt")
    selection = args.selection
    label = f"qt {args.part} of {QT_JOBS}" if args.part else selection
    if os.environ.get("PODBYE_DISPOSABLE_TESTS") != "1":
        if os.environ.get("CI", "").lower() == "true":
            # Dropping them here would leave a green build that never ran them.
            print("CI must set PODBYE_DISPOSABLE_TESTS=1: without it the destructive "
                  "tests do not run.", file=sys.stderr, flush=True)
            return 2
        print("Local safety mode: excluding destructive tests.", flush=True)
        selection = f"({selection}) and not destructive"
    nodes = _collect("-m", selection)
    batches = qt_batches(nodes, args.part) if args.selection == "qt" else [sorted(nodes)]
    total, done = sum(map(len, batches)), 0
    failed = False
    handle, counts = tempfile.mkstemp(prefix="podbye-destructive-", suffix=".jsonl")
    os.close(handle)
    handle, times = tempfile.mkstemp(prefix="podbye-times-", suffix=".jsonl")
    os.close(handle)
    env = {**os.environ, "QT_QPA_PLATFORM": "offscreen", count_destructive.FILE_VARIABLE: counts,
           time_tests.FILE_VARIABLE: times,
           "PYTHONPATH": os.pathsep.join(filter(None, (
               os.path.dirname(os.path.abspath(__file__)), os.environ.get("PYTHONPATH"))))}
    for batch in batches:
        print(f"Testing {done + 1}-{done + len(batch)} of {total} ({label})", flush=True)
        done += len(batch)
        result = subprocess.run(
            [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider",
             "-p", "count_destructive", "-p", "time_tests",
             *(["-m", selection] if args.selection == "not qt" else batch)],
            cwd=ROOT, env=env,
        )
        if result.returncode:
            print(f"Batch exited with code {result.returncode}", flush=True)
        failed |= result.returncode != 0
    summary = count_destructive.summary(counts, label)
    os.remove(counts)
    with open(times, encoding="utf-8") as f:
        lines = f.readlines()
    os.remove(times)
    if args.record_times and not failed:
        time_tests.save(lines)
    took = [] if args.selection != "qt" else time_tests.summary(
        lines, label, seconds(sum(batches, []), time_tests.load()))
    if os.environ.get("GITHUB_ACTIONS") == "true":
        # As a notice it is on the run's own page too, where no sign-in is needed.
        first, *rest = summary.splitlines()
        summary = "\n".join([f"::notice title=Destructive tests::{first}", *rest])
        took = [f"::notice title=Test time::{line}" for line in took]
    print(summary, *took, sep="\n", flush=True)
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
