# Development guide

**Test safety.** Local runs of both pytest and the batch runner exclude destructive tests.
Tests that move, replace or delete fixtures must carry the `destructive` marker.
Only on a disposable machine or ephemeral CI runner, set `PODBYE_DISPOSABLE_TESTS=1`
for the test process to include those tests. A local pass is incomplete release evidence.
With `CI=true`, the batch runner fails if that variable is missing.


Podbye is a Windows desktop application built with Python and PySide6. It
analyzes local storage, presents results for review, and keeps cleanup actions
explicit and reversible by default.

## Setup

Use Python 3.12 or a compatible supported Python version on Windows.

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements-dev.txt
```

`requirements-dev.txt` adds pytest to the runtime dependencies in
`requirements.txt`.

Run the application with:

```powershell
python app/main.py
```

Run the test suite with:

```powershell
python tools/run_tests.py --selection qt
python tools/run_tests.py --selection "not qt"
```

CI uses the same runner. It runs every collected test and limits Qt batches to
50 tests per process, because accumulated native widget resources can otherwise
crash a full Windows run. Use ordinary pytest for an individual targeted test.

For packaged builds and installer instructions, see [BUILD.md](BUILD.md).

## Project structure

- `app/` — application UI, models, services, and localization resources.
- `tests/` — automated behavior, safety, localization, and layout tests.
- `installer/` — Windows installer source and installer-facing documentation.
- `tools/` — release and CI helper scripts.

The storage-analysis model is described in
[SEMANTIC_PIPELINE.md](SEMANTIC_PIPELINE.md). UI conventions are documented in
[DESIGN_RULES.md](DESIGN_RULES.md).

## Privacy boundary

The application has no Podbye cloud service and sends no telemetry. AI can be
local, or it can use a runtime hosted on a user-configured private-LAN machine.
Public AI endpoints are not supported. Treat paths and metadata used for AI
analysis as data that will be sent to that user-configured LAN host.

## Contributing

Read [CONTRIBUTING.md](CONTRIBUTING.md) before opening a pull request. In
particular, preserve cleanup safety behavior, test affected states, and keep
localizations semantic rather than literal.
