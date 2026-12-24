"""Run every selected test, limiting Qt's accumulated native resources.

Each collected node is passed to exactly one subprocess. No test is skipped
when another batch fails; the final exit status reports any failing batch.
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys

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
    for offset in range(0, len(nodes), size):
        batch = nodes[offset:offset + size]
        print(f"Testing {offset + 1}-{offset + len(batch)} of {len(nodes)} ({args.selection})", flush=True)
        result = subprocess.run(
            [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider",
             *(["-m", selection] if args.selection == "not qt" else batch)],
            cwd=ROOT, env={**os.environ, "QT_QPA_PLATFORM": "offscreen"},
        )
        if result.returncode:
            print(f"Batch exited with code {result.returncode}", flush=True)
        failed |= result.returncode != 0
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
