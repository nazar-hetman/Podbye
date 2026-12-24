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
from check_test_split import ROOT, _collect


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--selection", choices=["qt", "not qt"], required=True)
    args = parser.parse_args()
    selection = args.selection
    if os.environ.get("PODBYE_DISPOSABLE_TESTS") != "1":
        if os.environ.get("CI", "").lower() == "true":
            # Dropping them here would leave a green build that never ran them.
            print("CI must set PODBYE_DISPOSABLE_TESTS=1: without it the destructive "
                  "tests do not run.", file=sys.stderr, flush=True)
            return 2
        print("Local safety mode: excluding destructive tests.", flush=True)
        selection = f"({selection}) and not destructive"
    nodes = sorted(_collect("-m", selection))
    size = 50 if args.selection == "qt" else max(1, len(nodes))
    failed = False
    handle, counts = tempfile.mkstemp(prefix="podbye-destructive-", suffix=".jsonl")
    os.close(handle)
    env = {**os.environ, "QT_QPA_PLATFORM": "offscreen", count_destructive.FILE_VARIABLE: counts,
           "PYTHONPATH": os.pathsep.join(filter(None, (
               os.path.dirname(os.path.abspath(__file__)), os.environ.get("PYTHONPATH"))))}
    for offset in range(0, len(nodes), size):
        batch = nodes[offset:offset + size]
        print(f"Testing {offset + 1}-{offset + len(batch)} of {len(nodes)} ({args.selection})", flush=True)
        result = subprocess.run(
            [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider",
             "-p", "count_destructive", *(["-m", selection] if args.selection == "not qt" else batch)],
            cwd=ROOT, env=env,
        )
        if result.returncode:
            print(f"Batch exited with code {result.returncode}", flush=True)
        failed |= result.returncode != 0
    summary = count_destructive.summary(counts, args.selection)
    os.remove(counts)
    if os.environ.get("GITHUB_ACTIONS") == "true":
        # As a notice it is on the run's own page too, where no sign-in is needed.
        first, *rest = summary.splitlines()
        summary = "\n".join([f"::notice title=Destructive tests::{first}", *rest])
    print(summary, flush=True)
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
