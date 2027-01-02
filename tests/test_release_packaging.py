"""Invariants the release must not lose.

Packaging mistakes are quiet: nothing fails at run time, the app works fine,
and the problem only surfaces as a licensing complaint or a user installing
something labelled with the wrong version. These are cheap to check and
expensive to notice any other way.
"""
import json
import os
import pathlib
import re
import subprocess
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]


def _read(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8", errors="replace")


# ── the LGPL obligation lives in the spec ─────────────────────────


def test_the_build_stays_one_folder():
    """Qt is used under the LGPL v3, whose section 4(d) requires that whoever
    receives the program can replace the Qt libraries. A one-file build packs
    the DLLs inside the .exe where nobody can reach them, so the spec must
    keep producing a folder — COLLECT present, binaries excluded from EXE.
    """
    spec = _read("podbye.spec")
    assert "COLLECT(" in spec, "one-file build would break LGPL v3 s4(d)"
    assert "exclude_binaries=True" in spec, (
        "binaries must live beside the exe, not inside it")


def test_the_build_ships_the_licence_texts():
    """The LGPL and the OFL both require their text to accompany every
    distribution, so the spec has to bundle them."""
    spec = _read("podbye.spec")
    assert '("LICENSE", ".")' in spec
    assert '("THIRD-PARTY-NOTICES.md", ".")' in spec
    assert '_bundle_dir("licenses"' in spec


@pytest.mark.parametrize("name", [
    "LGPL-3.0.txt",             # Qt / PySide6
    "GPL-3.0.txt",              # referenced by the LGPL
    "SIL-Open-Font-License-1.1.txt",   # Inter, JetBrains Mono, Silkscreen
    "psutil-BSD-3-Clause.txt",
    "Python-PSF.txt", "Python-third-party.txt", "OpenSSL-Apache-2.0.txt",
    "ICU-Unicode.txt", "libffi-MIT.txt", "qtbase-third-party.txt",
    "qtsvg-third-party.txt", "PyInstaller-COPYING.txt", "pywin32-LICENSE.txt",
])
def test_every_required_licence_text_is_present(name):
    path = ROOT / "licenses" / name
    assert path.exists(), f"licenses/{name} is missing"
    assert path.stat().st_size > 500, f"licenses/{name} looks truncated"


def test_the_project_licence_is_present_and_names_its_terms():
    """The unchanged GPL text, and "or later" wherever Podbye states its terms:
    the text itself cannot say which versions apply."""
    assert _read("LICENSE") == _read("licenses/GPL-3.0.txt")
    assert "GPL-3.0-or-later" in _read("README.md")
    for name in ("README.md", "installer/Readme-before-install.txt",
                 "CONTRIBUTING.md", "THIRD-PARTY-NOTICES.md",
                 "DEPENDENCY-SOURCES.md", "app/screens/settings.py"):
        said = " ".join(_read(name).replace('"', " ").split())
        assert re.search(r"version 3(\]\(LICENSE\))? or (\(at your option\) )?"
                         r"(any )?later", said), name


def test_nothing_shipped_still_names_the_old_terms():
    for name in ("installer/Readme-before-install.txt", "CONTRIBUTING.md",
                 "THIRD-PARTY-NOTICES.md", "DEPENDENCY-SOURCES.md", "LICENSE"):
        assert not re.search(r"polyform|non-?commercial (use|purpose|terms)",
                             _read(name), re.I), name


# ── version drift ─────────────────────────────────────────────────


def test_the_installer_keeps_no_version_of_its_own():
    """Two copies of a version number always drift - the installer's did, and
    the installed program would then disagree with its own About screen.
    app/version.py is the only copy; the installer is handed it at compile
    time and must refuse to compile without it rather than fall back to a
    default that could be stale.
    """
    iss = _read("installer/Podbye.iss")
    assert not re.search(r'#define\s+AppVersion\b', iss), (
        "Podbye.iss must not define AppVersion; pass /DAppVersion=... instead")
    guard = re.search(r'#ifndef\s+AppVersion\s*\n\s*#error\b.*\n\s*#endif', iss)
    assert guard, "Podbye.iss must #error when AppVersion is not passed in"
    assert "{#AppVersion}" in iss


def test_the_release_workflow_passes_the_app_version_to_the_installer():
    workflow = _read(".github/workflows/release.yml")
    compile_line = next(line for line in workflow.splitlines()
                        if "installer\\Podbye.iss" in line and "$iscc" in line)
    assert "/DAppVersion=$env:APP_VERSION" in compile_line, compile_line
    assert "APP_VERSION: ${{ needs.version.outputs.version }}" in workflow


# ── the installer must not undo the folder layout ─────────────────


def test_the_installer_deploys_the_whole_folder():
    """The installer must ship the folder the spec builds, whole.

    The source is the spec's COLLECT folder in PyInstaller's dist\\ output,
    referenced by wildcard and recursed, so _internal\\ and the replaceable Qt
    DLLs inside it arrive as ordinary files. Comparing against the spec also
    catches the case a literal cannot: the installer packaging a folder no
    build produces.
    """
    iss = _read("installer/Podbye.iss").replace("/", "\\")
    spec = _read("podbye.spec")

    collect = spec[spec.index("COLLECT("):]
    built = re.search(r'name="([^"]+)"', collect).group(1)
    source_dir = re.search(r'#define\s+SourceDir\s+"([^"]+)"', iss).group(1)

    assert source_dir.split("\\")[-1] == built, (
        f"installer packages {source_dir!r}, but the spec builds {built!r}")
    # And the folder must be where the build actually puts it. PyInstaller
    # writes to dist\ unless told otherwise; pointing the installer at a copy
    # kept aside by hand (dist-beta5\) made the release workflow compile
    # against a folder no build creates.
    assert source_dir == f"..\\dist\\{built}", (
        f"installer packages {source_dir!r}, but the build writes dist\\{built}")
    assert "--distpath" not in _read(".github/workflows/release.yml"), (
        "a custom --distpath would move the build away from what the installer packages")
    assert re.search(r'Source:\s*"\{#SourceDir\}\\\*"', iss), (
        "the whole folder must be the source, not a hand-picked file list")
    assert "recursesubdirs" in iss, (
        "the installer must deploy _internal\\ — including the replaceable Qt DLLs")
    assert "createallsubdirs" in iss


def _install_delete_entries(iss: str) -> list[str]:
    section = re.search(r"^\[InstallDelete\]\s*$(.*?)^\[", iss, re.M | re.S)
    assert section, "Podbye.iss must remove what older versions left behind"
    return [line.strip() for line in section.group(1).splitlines()
            if line.strip() and not line.strip().startswith(";")]


def test_upgrade_cleanup_names_only_files_inside_the_program_folder():
    """An upgrade removes the files older versions shipped and this one does
    not, so they cannot be loaded in place of the tested payload. The rules
    must stay narrow: one named file each, or a folder only when it is
    already empty, and never anything outside {app}\\_internal - user data
    lives in %APPDATA%\\Podbye.
    """
    entries = _install_delete_entries(_read("installer/Podbye.iss"))
    assert entries
    for entry in entries:
        m = re.fullmatch(r'Type:\s*(\w+);\s*Name:\s*"([^"]+)"', entry)
        assert m, f"unexpected [InstallDelete] entry: {entry}"
        kind, name = m.groups()
        assert kind in {"files", "dirifempty"}, entry
        # Two Start menu shortcuts have translated names since 1.0.
        assert name.startswith("{app}\\_internal\\") or name in {
            "{group}\\License.lnk", "{group}\\Third-party notices.lnk"}, entry
        assert not set(name) & set("*?"), f"no wildcards: {entry}"
        assert ".." not in name and "userappdata" not in name.lower(), entry


def _spec_set(name: str) -> set[str]:
    spec = _read("podbye.spec")
    body = re.search(rf"^{name}\s*=\s*\{{(.*?)\}}", spec, re.M | re.S).group(1)
    return set(re.findall(r'"([^"]+)"', body))


def test_the_build_ships_the_reader_for_the_window_icon():
    """logo_icon() loads an .ico, and Qt reads .ico only through the qico
    image plugin. Filtered out of the build, the icon loaded empty and the
    title bar, dialogs, tray and taskbar showed the generic Windows icon."""
    assert '"podbye.ico"' in _read("app/widgets/logo.py")
    assert "qico.dll" in _spec_set("_plugins")


def test_upgrade_cleanup_never_names_a_file_the_build_ships():
    """[InstallDelete] runs before [Files], so naming a shipped file is not
    data loss - but it would list a file as obsolete that the build needs,
    which is how qico.dll came to be on the list."""
    shipped = {n.lower() for n in _spec_set("_plugins") | _spec_set("_qt_dlls")}
    for entry in _install_delete_entries(_read("installer/Podbye.iss")):
        name = re.search(r'Name:\s*"([^"]+)"', entry).group(1)
        assert name.rsplit("\\", 1)[-1].lower() not in shipped, entry


def test_setup_tells_the_shell_to_drop_cached_icons():
    """An upgrade replaces Podbye.exe in place; without the shell notice the
    taskbar kept drawing the previous version's icon."""
    assert re.search(r"^ChangesAssociations=yes\s*$",
                     _read("installer/Podbye.iss"), re.M)


def test_the_version_resources_carry_the_project_copyright():
    """Podbye.exe and the setup program both carry a version resource; the
    exe's copyright is read from app/version.py, the installer's is a copy that
    must stay equal to it."""
    spec = _read("podbye.spec")
    assert "version=_version_resource()" in spec
    iss = _read("installer/Podbye.iss")
    copyright_ = re.search(r'#define\s+AppCopyright\s+"([^"]+)"', iss).group(1)
    from app.version import COPYRIGHT
    assert copyright_ == COPYRIGHT
    assert '"version.py"' in spec and "COPYRIGHT" in spec
    for key in ("VersionInfoVersion", "VersionInfoTextVersion",
                "VersionInfoProductName", "VersionInfoDescription",
                "VersionInfoCompany", "VersionInfoCopyright"):
        assert re.search(rf"^{key}=\S", iss, re.M), f"{key} missing"


def test_the_installer_does_not_silently_delete_user_data():
    """Scan history lives in %APPDATA%\\Podbye. Removing it without asking would
    lose a reinstalling user's records."""
    iss = _read("installer/Podbye.iss")
    assert "userappdata" in iss
    assert "MsgBox" in iss, "user data must be removed only after asking"


# ── the release workflow ──────────────────────────────────────────


def _jobs(workflow: str) -> dict[str, str]:
    """Top-level job id -> the text of that job, from a workflow file.

    Jobs are the two-space-indented keys under ``jobs:``. Deliberately a text
    split rather than a YAML parser, so the suite needs no extra dependency.
    """
    body = workflow[workflow.index("\njobs:\n") + len("\njobs:\n"):]
    parts = re.split(r"^  ([A-Za-z0-9_-]+):\s*$", body, flags=re.M)
    return {parts[i]: parts[i + 1] for i in range(1, len(parts) - 1, 2)}


def test_the_release_workflow_tests_before_it_builds():
    """A release that fails its own tests is worse than no release.

    Enforced by job dependency, not by step order: the build job cannot start
    until the test job has passed.
    """
    jobs = _jobs(_read(".github/workflows/release.yml"))
    assert {"version", "test", "build"} <= set(jobs), sorted(jobs)
    needs = re.search(r"^    needs:\s*(.+)$", jobs["build"], re.M).group(1)
    assert "test" in needs and "version" in needs, needs
    assert "pyinstaller --noconfirm podbye.spec" in jobs["build"]


def test_the_release_is_tested_exactly_the_way_ci_is():
    """The release used to run the whole suite as one "pytest -q" process -
    the configuration tests.yml had to split because a Windows runner
    exhausts GDI handles and dies part-way with no test name. The release now
    calls tests.yml itself, so the two strategies cannot drift apart again.
    """
    release = _read(".github/workflows/release.yml")
    jobs = _jobs(release)
    assert re.search(r"^    uses:\s*\./\.github/workflows/tests\.yml\s*$",
                     jobs["test"], re.M), jobs["test"]
    assert "pytest" not in jobs["build"], (
        "tests belong in tests.yml; the build job must not run its own suite")

    tests = _read(".github/workflows/tests.yml")
    on_block = tests[tests.index("\non:\n"):tests.index("\njobs:\n")]
    assert re.search(r"^  workflow_call:", on_block, re.M), (
        "tests.yml must be callable for release.yml to reuse it")
    assert 'python tools/run_tests.py --selection "${{ matrix.selection }}"' in tests
    assert "tools/check_test_split.py" in tests


def test_a_release_run_cannot_cancel_or_be_cancelled_by_push_runs():
    """tests.yml cancels superseded runs by concurrency group. When
    release.yml calls it, the called workflow sees the caller's context, so a
    group keyed on the ref alone put a Release started by hand on a branch in
    the same group as that branch's push runs, and each cancelled the other.
    The workflow name keeps the two apart.
    """
    tests = _read(".github/workflows/tests.yml")
    group = re.search(r"^concurrency:\s*\n\s+group:\s*(.+)$", tests, re.M).group(1)
    assert "${{ github.workflow }}" in group, group
    assert "${{ github.ref }}" in group, group


def test_the_release_workflow_rejects_a_tag_that_is_not_the_app_version():
    jobs = _jobs(_read(".github/workflows/release.yml"))
    assert 'python tools/release_version.py --tag "$REF_NAME"' in jobs["version"]
    assert "REF_NAME: ${{ github.ref_name }}" in jobs["version"]


def test_the_release_workflow_publishes_exactly_the_expected_artifacts():
    workflow = _read(".github/workflows/release.yml")
    assert '"Podbye-$env:VERSION-windows-x64.zip"' in workflow
    assert '"installer\\Output\\PodbyeSetup-$env:APP_VERSION.exe"' in workflow
    assert "prerelease: ${{ contains(needs.version.outputs.version, '-') }}" in workflow


def test_the_release_workflow_checks_licence_compliance():
    workflow = _read(".github/workflows/release.yml")
    assert "Qt6*.dll" in workflow, "the workflow must verify Qt ships unpacked"
    assert "SHA256" in workflow, "releases must carry checksums"
    assert "tools/fetch_dependency_sources.py" in workflow
    assert "dependency-sources/*.tar.xz" in workflow
    assert "DEPENDENCY-SOURCES.md" in workflow
    assert "opengl32sw.dll" in workflow

def test_ci_cannot_drop_the_destructive_tests_unnoticed():
    """Without the variable run_tests.py left them out and still passed."""
    env = {k: v for k, v in os.environ.items() if k != "PODBYE_DISPOSABLE_TESTS"}
    ran = subprocess.run(
        [sys.executable, os.path.join("tools", "run_tests.py"), "--selection", "qt"],
        cwd=ROOT, env={**env, "CI": "true"}, capture_output=True, text=True, timeout=60)
    assert ran.returncode == 2 and "PODBYE_DISPOSABLE_TESTS=1" in ran.stderr
    assert "Testing" not in ran.stdout
    assert 'PODBYE_DISPOSABLE_TESTS: "1"' in _read(".github/workflows/tests.yml")
    # Linux: they are Windows tests.
    assert "PODBYE_DISPOSABLE_TESTS:" not in _read(".woodpecker.yaml")


def test_the_qt_jobs_together_run_every_qt_test_once(monkeypatch):
    """A test in no job is not reported as skipped. It just never runs."""
    monkeypatch.syspath_prepend(os.path.join(ROOT, "tools"))
    from check_test_split import QT_BATCH, QT_JOBS, qt_batches
    for count in (0, 1, QT_BATCH, QT_BATCH + 1, 3419):
        nodes = [f"tests/test_{n % 90}.py::test_{n}" for n in range(count)]
        jobs = [[node for batch in qt_batches(set(nodes), part) for node in batch]
                for part in range(1, QT_JOBS + 1)]
        assert sorted(sum(jobs, [])) == sorted(nodes)
        assert [node for batch in qt_batches(nodes) for node in batch] == sorted(nodes)
    assert all(len(batch) <= QT_BATCH for batch in qt_batches(nodes))

    matrix = _read(".github/workflows/tests.yml")
    matrix = matrix[matrix.index("        include:\n"):matrix.index("    name: tests (")]
    entries = [e for e in matrix.split("          - name: ")[1:]]
    parts = [m.group(1) for e in entries if (m := re.search(r'share: "--part (\d+)"', e))]
    assert parts == [str(n) for n in range(1, QT_JOBS + 1)]
    assert [re.search(r'selection: "([^"]+)"', e).group(1) for e in entries] == (
        ["qt"] * QT_JOBS + ["not qt"])


def test_the_qt_jobs_are_shared_by_time_not_by_number(monkeypatch):
    monkeypatch.syspath_prepend(os.path.join(ROOT, "tools"))
    from check_test_split import qt_shares, seconds
    nodes = ([f"tests/test_slow.py::test_{n}" for n in range(10)]
             + [f"tests/test_quick_{f}.py::test_{n}" for f in range(20) for n in range(20)]
             + [f"tests/test_new.py::test_{n}" for n in range(20)])
    times = {"process": 1.0, "average": 0.1, "files": {
        "tests/test_slow.py": 4.0, "tests/test_gone.py": 900.0,
        **{f"tests/test_quick_{f}.py": 0.1 for f in range(20)}}}
    shares = qt_shares(nodes, times)
    assert sorted(sum(shares, [])) == sorted(nodes)     # the new file as well
    lengths = [seconds(share, times) for share in shares]
    assert abs(lengths[0] - lengths[1]) <= 20 * (0.1 + 1.0 / 50) + 1e-6     # one quick file
    assert abs(len(shares[0]) - len(shares[1])) > 100
    # A file stays in one job, and every job comes to the same answer.
    assert not ({n.split("::")[0] for n in shares[0]} & {n.split("::")[0] for n in shares[1]})
    assert qt_shares(reversed(nodes), times) == qt_shares(set(nodes), times) == shares


def test_the_recorded_times_are_an_average_per_test(monkeypatch, tmp_path):
    monkeypatch.syspath_prepend(os.path.join(ROOT, "tools"))
    import time_tests
    lines = [json.dumps(line) for line in (
        # setup, the test itself, teardown
        {"test": "tests/test_a.py::test_1", "seconds": 1.0},
        {"test": "tests/test_a.py::test_1", "seconds": 2.0},
        {"test": "tests/test_a.py::test_1", "seconds": 0.0},
        {"process": 6.0},
        {"test": "tests/test_a.py::test_2", "seconds": 1.0},
        {"test": "tests/test_b.py::test_3[x::y]", "seconds": 0.5},
        {"process": 2.5})]
    assert time_tests.record(lines) == {
        "process": 2.0, "average": 1.5,
        "files": {"tests/test_a.py": 2.0, "tests/test_b.py": 0.5}}
    kept = time_tests.load()
    assert kept["process"] > 0 and kept["average"] > 0

    # Recorded outside CI, the destructive files keep the times they have.
    monkeypatch.setattr(time_tests, "RECORD", str(tmp_path / "times.json"))
    here = "tests/test_release_packaging.py"
    (tmp_path / "times.json").write_text(json.dumps(
        {"process": 1, "average": 1, "files": {here: 7.0, "tests/test_deleted.py": 7.0}}))
    time_tests.save(lines)
    assert time_tests.load()["files"] == {
        "tests/test_a.py": 2.0, "tests/test_b.py": 0.5, here: 7.0}

    first, measured = time_tests.summary(lines, "qt 1 of 2", 9.6)
    assert first == "Test time (qt 1 of 2): 8 s, by the record 10 s."
    assert json.loads(measured.split("(qt 1 of 2): ")[1]) == time_tests.record(lines)


def test_github_shows_all_the_times_a_job_measured(monkeypatch):
    """It cuts a notice off at 4,096 characters and ends it at the line's end,
    and shows ten of a step."""
    monkeypatch.syspath_prepend(os.path.join(ROOT, "tools"))
    import time_tests
    files = sorted(time_tests.load()["files"])
    lines = [json.dumps({"test": f"{f}::test", "seconds": 123.45678}) for f in files]
    first, *parts = time_tests.summary(lines, "qt 1 of 2", 9.6)
    assert all(len(p) < 4000 and "\n" not in p for p in parts) and len(parts) + 2 <= 10
    seen = [json.loads(p.split("(qt 1 of 2): ")[1])["files"] for p in parts]
    assert [f for part in seen for f in part] == files


def test_the_run_says_how_each_destructive_test_ended(tmp_path):
    """All passed, or all left out, read the same in the log of a green job."""
    (tmp_path / "test_some.py").write_text("""
import os, pytest
pytestmark = pytest.mark.destructive
def test_good(): pass
def test_bad(): assert False
def test_left_out(): pytest.skip("no such drive")
@pytest.fixture
def broken(): raise OSError
def test_no_setup(broken): pass
@pytest.fixture
def messy():
    yield
    raise OSError
def test_no_teardown(messy): pass
def test_crash(): os._exit(3)
""", encoding="utf-8")
    (tmp_path / "test_plain.py").write_text("def test_other(): pass", encoding="utf-8")
    (tmp_path / "pytest.ini").write_text("[pytest]\nmarkers = destructive", encoding="utf-8")
    tools, counts = os.path.join(ROOT, "tools"), tmp_path / "counts.jsonl"
    subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider",
         "-p", "count_destructive", str(tmp_path)], cwd=tmp_path, capture_output=True, timeout=60,
        env={**os.environ, "PYTHONPATH": tools, "PODBYE_DESTRUCTIVE_COUNTS": str(counts)})
    said = subprocess.run(
        [sys.executable, "-c", "import sys, count_destructive as c; print(c.summary(*sys.argv[1:]))",
         str(counts), "qt"], cwd=tools, capture_output=True, text=True, timeout=60).stdout

    lines = said.splitlines()
    assert lines[0] == ("Destructive tests (qt): 6 selected, 1 passed, 3 failed, "
                        "1 skipped, 1 not finished")
    assert [line.split("::")[1] for line in lines[1:]] == [
        "test_bad", "test_crash", "test_left_out (Skipped: no such drive)",
        "test_no_setup", "test_no_teardown"]
    runner = _read("tools/run_tests.py")
    assert '"-p", "count_destructive"' in runner and "count_destructive.summary(" in runner


# ── Qt Network: shipped for the local single-instance pipe only ──────────

def _workflow_qt_allowlist() -> set[str]:
    workflow = _read(".github/workflows/release.yml")
    line = re.search(r"\$qt\.Name \| Where-Object \{ \$_ -notin @\(([^)]*)\)", workflow).group(1)
    return {name.lower() for name in re.findall(r"'([^']+)'", line)}


def test_the_spec_and_the_release_check_name_the_same_qt_libraries():
    """The release check is the gate that stops an unreviewed Qt module from
    shipping; it must accept exactly what the spec keeps."""
    assert _workflow_qt_allowlist() == {n.lower() for n in _spec_set("_qt_dlls")}
    assert "qt6network.dll" in _spec_set("_qt_dlls")


def test_qt_networks_plugins_stay_out_of_the_build():
    """Without the TLS backend Qt cannot open an encrypted connection, and
    without network information it does not watch the network."""
    plugins = {n.lower() for n in _spec_set("_plugins")}
    assert not {"qschannelbackend.dll", "qopensslbackend.dll", "qcertonlybackend.dll",
                "qnetworklistmanager.dll"} & plugins
    workflow = _read(".github/workflows/release.yml")
    assert "@('tls', 'networkinformation')" in workflow


def test_podbye_uses_qt_network_only_for_a_same_user_local_pipe():
    """Podbye's privacy promise: its only network client is the local AI
    client. Qt Network may carry the single-instance pipe and nothing else."""
    from pathlib import Path
    root = Path(__file__).resolve().parents[1] / "app"
    users = {}
    for path in root.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        if "QtNetwork" in text:
            users[path.relative_to(root).as_posix()] = text
    assert set(users) == {"single_instance.py"}
    text = users["single_instance.py"]
    imported = set(re.findall(r"from PySide6\.QtNetwork import ([\w, ]+)", text))
    assert {name.strip() for group in imported for name in group.split(",")} \
        == {"QLocalServer", "QLocalSocket"}
    assert "UserAccessOption" in text
    for name in ("QNetworkAccessManager", "QTcpSocket", "QUdpSocket", "QSslSocket",
                 "QHostInfo", "QNetworkInformation", "QDnsLookup", "QTcpServer"):
        assert name not in text


def test_every_installer_language_has_podbyes_own_texts():
    """Inno Setup translates its own pages; these four and the page shown before
    installing are Podbye's."""
    script = (ROOT / "installer" / "Podbye.iss").read_bytes()
    assert script.startswith(b"\xef\xbb\xbf"), "Inno Setup reads it as ANSI without the mark"
    text = script.decode("utf-8-sig")
    languages = re.findall(r'^Name: "(\w+)"; +MessagesFile:', text, re.M)
    assert len(languages) == 6
    for language in languages:
        for message in ("LicenseShortcut", "NoticesShortcut", "DeleteData", "KeepData"):
            assert re.search(rf"^{language}\.{message}=\S", text, re.M), (language, message)
    shown = re.findall(r'InfoBeforeFile: "([^"]+)"', text)
    assert len(shown) == 5
    english = (ROOT / "installer" / "Readme-before-install.txt").read_text(encoding="utf-8")
    for name in shown:
        raw = (ROOT / "installer" / name).read_bytes()
        assert raw.startswith(b"\xef\xbb\xbf"), name
        translated = raw.decode("utf-8-sig")
        for fact in ("https://github.com/nazar-hetman/Podbye", "_internal/DEPENDENCY-SOURCES.md"):
            assert fact in english and fact in translated, (name, fact)
