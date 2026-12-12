# Development guide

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

### Testing cleanup changes

Run the NTFS tests on a local Windows volume with permission to create test
junctions. The suite uses disposable profiles and test files. A targeted
regression run can cover scanning, selection, confirmation and permanent retry.

```powershell
python -m pytest -q tests/test_parallel_scan.py tests/test_selected_observations.py tests/test_cleanup_ui_guards.py tests/test_file_stamp.py tests/test_permanent_retry.py
```

For release testing, use a disposable Windows profile. Check that the packaged
app can scan a large folder, cancel, resume and exit without leaving helper
processes running. Verify Recycle Bin receipts and restore only with disposable
files. Check cloud-root discovery separately with a configured sync provider.

### Verifying project caches on Windows

Use a standard user, Windows, CPython 3.12 and a machine installation of Git for Windows.
Use a disposable local NTFS checkout outside Temp and synced folders for manual checks.
Other platforms and Python versions skip the automated cache profile tests.
Run `python -m pytest tests/test_project_cache.py`. The tests substitute Shell operations and
cloud discovery. They verify the selection, the existing confirmation dialog and the cleanup worker.
If a sandbox forbids hard links, the corresponding test simulates the NTFS link count.

Before distributing a new cache profile, also exercise the packaged app in an isolated Windows VM.

1. Commit the project manifest, sources and ignore rules. Leave the generated files untracked.
   Run CPython 3.12 imports, or run Flutter 3.50.0 tests with and without a Dart define to produce
   two kernels. Save checksums for sources, settings, signing material and existing release outputs.
2. Open the project in Findings. Verify empty initial selection, sizes, nested paths, Keep,
   cloud refusal and refusal while a build is running. The project itself must remain protected.
3. Recycle one group. Verify actual Shell receipts and restore the fixtures from the Recycle Bin.
   Repeat with cancellation after one successful move. Re-run imports or both Flutter test commands.
   Confirm that the caches regenerate and all preserved files retain their original checksums.
4. Introduce a staged file, a nested repository and an extra user file in separate runs.
   Change an ignore rule after confirmation. Verify refusal without permanent retry.
   Check history on cancellation, a policy refusal and a quota failure. Verify that a
   duplicate row cannot remove a reserved cache file. Run `pytest .` from the parent of
   the disposable project and confirm that selection is blocked during discovery.

Run the regular Qt and non-Qt suites. Include the junction cases on a host where the test user may
create junctions. Never use a developer's worktree as a deletion fixture.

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
