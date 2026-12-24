# Building Podbye

**Test safety.** Local runs of both pytest and the batch runner exclude destructive tests.
Tests that move, replace or delete fixtures must carry the `destructive` marker.
Only on a disposable machine or ephemeral CI runner, set `PODBYE_DISPOSABLE_TESTS=1`
for the test process to include those tests. A local pass is incomplete release evidence.
With `CI=true`, the batch runner fails if that variable is missing.


```
.venv\Scripts\python.exe -m pip install -r requirements.txt pyinstaller==6.21.0
.venv\Scripts\python.exe -m PyInstaller --noconfirm podbye.spec
```

Output: `dist\Podbye\` — **ship the whole folder**, not just the .exe.

## Why one folder and not one file

This is a licensing constraint, not a packaging preference. Podbye links Qt
under the LGPL v3, and section 4(d) requires that whoever receives the program
can replace the LGPL'd library with their own build. A one-file executable
packs the Qt DLLs inside the .exe and unpacks them to a temp directory at run
time, so nobody can swap them — that layout does not satisfy the LGPL.

`dist\Podbye\_internal\PySide6\*.dll` are ordinary files a recipient can
replace. Keep it that way: don't re-enable one-file, and don't sign, compress
or checksum the Qt DLLs in a way that stops them being replaced.

## Before shipping a build

- `LICENSE`, `THIRD-PARTY-NOTICES.md` and `licenses\*.txt` must be present in
  `dist\Podbye\_internal\`. The spec bundles them; verify after any spec edit.
- `DEPENDENCY-SOURCES.md` and `README.md` must also ship. The Release workflow
  downloads the matching Qt/PySide source archives and distributes them next
  to the binary assets. A locally distributed build needs those archives too.
- Run the tests the way CI does:
  `.venv\Scripts\python.exe tools/run_tests.py --selection qt` and
  `.venv\Scripts\python.exe tools/run_tests.py --selection "not qt"`. The Qt
  selection runs in bounded batches to avoid native-resource exhaustion. Do not rely on a
  historical test count; the expected suite changes as the product evolves.
- Smoke-check the packaged app once per build. First clear any test-only
  `QT_QPA_PLATFORM=offscreen` override from the environment; offscreen belongs
  to the test suite and hides the real window, so a launch with it still set
  does not verify what a user gets. Then launch `dist\Podbye\Podbye.exe` and
  verify the main window opens, responds and closes normally. If a Podbye
  process is left running after you close it, check whether it is waiting on an
  error dialog before killing it — the dialog may say why.
- pywin32 is required for Windows' recycle-on-delete API. No legacy deletion
  fallback is used when COM is unavailable. The startup detector retains its
  MS-SHLLINK parsing fallback; both shortcut-reading paths are exercised.

## Beta distribution

Zip `dist\Podbye\` for the portable release. The repository also includes an
Inno Setup installer source at `installer\Podbye.iss`; build and test it for a
standard installation release. It packages `dist\Podbye\` and takes its
version from `app\version.py`, passed in at compile time:

```
iscc "/DAppVersion=$(.venv\Scripts\python.exe tools\release_version.py)" installer\Podbye.iss
```

## Versions and release tags

`app\version.py` is the only place the version is written. To release, bump
`__version__` there, then push a tag that is exactly `v` followed by that
version (for example `v1.0.0-rc.1`). The Release workflow checks this first
and stops with an explanation if the two differ; it then runs the same test
jobs as `tests.yml`, builds, packages the ZIP and the installer, and creates a
draft release (marked pre-release when the version has a `-` suffix). The executable is unsigned, so Windows
SmartScreen may warn on first run. Code signing is the long-term fix.
