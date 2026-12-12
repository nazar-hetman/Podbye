"""Disposable NTFS projects. No test sends a user's file to the Shell."""
import os
from pathlib import Path
import py_compile
import subprocess
import sys

import pytest

from app.services import cleanup_engine as engine, project_cache as cache, project_git

pytestmark = pytest.mark.skipif(os.name != "nt" or sys.version_info[:2] != (3, 12),
                                reason="Windows CPython 3.12 cache profile")


def git(root, *args):
    subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                    "-c", "core.hooksPath=NUL", "-c", "commit.gpgsign=false", *args],
                   cwd=root, check=True, capture_output=True)


def module(root, name):
    source = root / (name + ".py")
    source.parent.mkdir(exist_ok=True, parents=True)
    source.write_text("value = 42\n")
    return Path(py_compile.compile(str(source), doraise=True,
                invalidation_mode=py_compile.PycInvalidationMode.TIMESTAMP))


@pytest.fixture
def project(tmp_path, monkeypatch):
    root = tmp_path / "example"
    root.mkdir()
    (root / "pyproject.toml").write_text('[project]\nname="example"\n')
    (root / ".gitignore").write_text("__pycache__/\nbuild/\n.dart_tool/\n")
    module(root, "one")
    module(root, "two")
    git(root, "init", "-q")
    git(root, "add", ".")
    git(root, "commit", "-qm", "example")
    monkeypatch.setattr(engine, "_cloud_roots", lambda: {})
    monkeypatch.setattr(cache, "_activity", lambda root: "")
    monkeypatch.setattr(engine, "_refuses_to_recycle", lambda *a: "")
    monkeypatch.setattr(cache.cleanup_policy, "is_temp_path", lambda p: False)
    monkeypatch.setattr(engine, "_recycle_one", lambda p: pytest.fail("unexpected Shell call"))
    return root


def scan(root, **kwargs):
    return cache.inspect(root, lambda: True, **kwargs)


def prepare(view):
    rows = [g.row(view.id) for g in view.groups if g.files]
    paths = [p for row in rows for p in row["removable_file_paths"]]
    assert paths, view.groups
    capture = engine.capture_cleanup_scope(paths, scan_scope=view, selection_scopes=rows)
    return paths, rows, capture


def run(args):
    paths, rows, capture = args
    worker = engine.CleanupWorker(paths, approved_scope=capture, selection_scopes=rows,
                                  session_is_current=lambda: True)
    results = []
    worker.finished.connect(results.append)
    worker.run()
    return results[0]


def test_real_git_real_stamps_and_regeneration(project, monkeypatch):
    view = scan(project)
    args = prepare(view)
    assert not args[2].reasons
    assert len(args[0]) == 2
    def move(path):
        # Only move the disposable bytecode into a sibling test directory.
        Path(path).rename(project.parent / Path(path).name)
    monkeypatch.setattr(engine, "_recycle_one", move)
    result = run(args)
    assert result.succeeded == args[0], result
    assert not result.permanent_candidates
    assert not run(args).succeeded
    subprocess.run([sys.executable, "-E", "-S", "-c", "import one,two; assert one.value == two.value == 42"],
                   cwd=project, check=True)
    assert all(Path(p).is_file() for p in args[0])
    assert (project / "one.py").read_text() == "value = 42\n"


@pytest.mark.parametrize("stage", ["S1", "S2"])
@pytest.mark.parametrize("change", ["source", "extra", "index", "ignore", "lock", "stream", "link"])
def test_changed_group_never_moves(project, stage, change, monkeypatch):
    view = scan(project)
    args = prepare(view) if stage == "S2" else None
    path = view.groups[0].files[0].path
    if change == "source":
        (project / "one.py").rename(project / "different.py")
    elif change == "extra":
        (path.parent / "personal.txt").write_text("keep")
    elif change == "index":
        git(project, "add", "-f", "--", str(path))
    elif change == "ignore":
        (project / ".gitignore").write_text("*.tmp\n")
    elif change == "lock":
        (project / ".git/index.lock").touch()
    elif change == "stream":
        Path(str(path) + ":extra").write_bytes(b"test")
    else:
        try:
            os.link(path, project / "linked")
        except PermissionError:
            # Some Windows containers disallow even disposable NTFS links.
            stamp = cache.file_stamp
            original = stamp._info
            def linked(handle, layout):
                values = original(handle, layout)
                if layout == stamp._STANDARD and not values[-1]:
                    return (*values[:2], 2, *values[3:])
                return values
            monkeypatch.setattr(stamp, "_info", linked)
    if args:
        assert not run(args).succeeded
    else:
        capture = prepare(view)[2]
        assert capture.reasons and not capture.plans


@pytest.mark.parametrize("status", ["index", "head", "keeper", "wsl", "owner", "unignored"])
def test_git_and_owner_veto(project, monkeypatch, status):
    p = next((project / "__pycache__").glob("*.pyc"))
    if status in {"index", "head"}:
        git(project, "add", "-f", "--", str(p))
        if status == "head":
            git(project, "commit", "-qm", "track")
            git(project, "update-index", "--force-remove", "--", str(p))
    if status in {"wsl", "owner"}:
        monkeypatch.setattr(cache, "_activity", lambda root: status + "_unknown")
    if status == "unignored":
        (project / ".gitignore").write_text("*.tmp\n")
    view = scan(project, keepers=[p] if status == "keeper" else [])
    assert view.groups and not any(g.files for g in view.groups)


def test_nested_sources_exclusions_and_other_profiles(project):
    module(project, "mypkg/hello.world")
    module(project, ".venv/Lib/site-packages/skip")
    module(project, "other/skip")
    (project / "other/pyvenv.cfg").touch()
    module(project, "nested/skip")
    (project / "nested/.git").mkdir()
    module(project, "orphan")
    (project / "orphan.py").rename(project / "old.py")
    module(project, "mixed/ok")
    (project / "mixed/__pycache__/.env").touch()
    view = scan(project)
    assert {e.source.name for g in view.groups for e in g.files} == {"one.py", "two.py", "hello.world.py"}
    assert any(g.reason for g in view.groups)


def test_forged_selection(project):
    view = scan(project)
    paths, rows, capture = prepare(view)
    assert not capture.reasons
    for row in (rows[0], dict(rows[0], risk="Review"), dict(rows[0], inspection_id="other"),
                dict(rows[0], cleanup_selected_paths=[])):
        result = engine.capture_cleanup_scope(paths, scan_scope=dict(view.items()), selection_scopes=[row])
        assert result.reasons and not result.plans
    assert engine.capture_cleanup_scope(paths[:1], scan_scope=view, selection_scopes=rows).reasons
    plain = dict(path=str(project), risk="Review", removable_file_paths=paths)
    assert not engine.capture_cleanup_scope(paths, scan_scope=dict(view.items()), selection_scopes=[plain]).plans


@pytest.mark.parametrize("failure", ["unverified", "quota", "change"])
def test_partial_stop_across_groups(project, monkeypatch, failure):
    module(project, "pkg/three")
    args = prepare(scan(project))
    calls = []
    def move(path):
        calls.append(path)
        if failure == "unverified":
            return "unverified"
        Path(path).rename(project.parent / Path(path).name)
        if failure == "change":
            (Path(path).parent / "new.txt").touch()
    monkeypatch.setattr(engine, "_recycle_one", move)
    if failure == "quota":
        monkeypatch.setattr(engine, "_refuses_to_recycle", lambda *a: "too_large")
    result = run(args)
    assert len(calls) == (0 if failure == "quota" else 1)
    assert result.unattempted and not result.permanent_candidates


def test_flutter_and_android_are_inspectable_and_outputs_survive(project):
    (project / "pubspec.yaml").write_text("dependencies:\n  flutter:\n    sdk: flutter\n")
    (project / "pubspec.lock").write_text("packages: {}\n")
    for rel in ("android/app/build.gradle.kts", "android/settings.gradle.kts",
                ".dart_tool/flutter_build/001/app.dill",
                "build/app/intermediates/merged_native_libs/arm64/libflutter.so",
                "build/app/outputs/bundle/app.aab", "build/app/outputs/apk/app.apk"):
        p = project / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"preserve")
    path = project / "build/test_cache/build" / ("f" * 32 + ".cache.dill.track.dill")
    path.parent.mkdir(parents=True)
    path.write_bytes(b"\x90\xab\xcd\xef" + bytes(60))
    view = scan(project)
    assert {g.kind for g in view.groups if g.reason == "diagnostic_only"} == {
        "flutter_tests", "flutter_build", "android_libs"}
    assert all(e.path.suffix == ".pyc" for g in view.groups for e in g.files)
    assert sum(g.total for g in view.groups if g.reason) == 80


def test_sync_and_user_veto_after_confirmation(project, monkeypatch):
    for cloud in (True, False):
        with monkeypatch.context() as patch:
            args = prepare(scan(project))
            if cloud:
                patch.setattr(engine, "_cloud_roots", lambda: {project.as_posix().lower(): "OneDrive"})
            else:
                patch.setattr(engine, "is_kept", lambda name: name == args[0][0])
            assert not run(args).succeeded


def test_revocation_and_forged_rows_with_real_inspection(project):
    valid = True
    view = cache.inspect(project, lambda: valid)
    paths, rows, approved = prepare(view)
    assert approved.plans
    for row in [dict(rows[0], risk="Review"), dict(rows[0], inspection_id="bad")]:
        assert engine.capture_cleanup_scope(paths, scan_scope=view, selection_scopes=[row]).reasons
    valid = False
    assert not run((paths, rows, approved)).succeeded


def test_does_not_launch_local_git_or_fsmonitor(project):
    (project / "git.exe").write_bytes(b"not an executable")
    assert scan(project).groups[0].files
    git(project, "config", "core.fsmonitor", "./not-a-command")
    assert scan(project).groups[0].reason == "git_unknown"


@pytest.mark.qt
def test_project_inspector_and_mandatory_confirmation(project, qapp, monkeypatch):
    from app.screens.project_cache_dialog import ProjectCacheDialog
    from app.screens.cleanup_dialog import CleanupConfirmDialog
    from app.state.scan_state import ScanState
    from PySide6.QtCore import Qt
    import time

    state = ScanState()
    monkeypatch.setattr(state, "cleanup_guard", lambda: lambda: True)
    def until(ready):
        deadline = time.monotonic() + 10
        while not ready() and time.monotonic() < deadline:
            qapp.processEvents()
            time.sleep(.01)
        assert ready()
    dialog = ProjectCacheDialog(str(project), state)
    dialog.show()
    until(lambda: dialog.worker is None)
    assert dialog.view and dialog.units, dialog.summary.text()
    assert not dialog.move.isEnabled()
    dialog.tree.topLevelItem(0).setCheckState(0, Qt.Checked)
    assert dialog.move.isEnabled()
    rows = [g.row(dialog.view.id) for g in dialog.selected()]
    confirm = CleanupConfirmDialog(rows, scan_state=state, auto_confirm=True)
    until(lambda: confirm._approved_scope is not None)
    assert confirm._verified and not confirm._worker and not confirm._may_skip_confirmation()
    assert confirm._plan_list.model().rowCount() == 2
    confirm.reject()
    dialog.reject()
    assert state.project_inspection is None


def test_valid_flutter_layout_and_bad_kernel(project):
    import json
    (project / "pubspec.yaml").write_text("dependencies:\n  flutter:\n    sdk: flutter\n")
    (project / "pubspec.lock").write_text("packages: {}\n")
    dot = project / ".dart_tool"
    dot.mkdir()
    (dot / "version").write_text("3.50.0\n")
    (dot / "package_config.json").write_text(json.dumps({
        "generator": "pub", "flutterVersion": "3.50.0", "generatorVersion": "3.14.0",
        "packages": [{"name": "flutter_test"}]}))
    folder = project / "build/test_cache/build"
    folder.mkdir(parents=True)
    file = folder / ("f" * 32 + ".cache.dill.track.dill")
    file.write_bytes(bytes.fromhex("90abcdef0000008d") + b"fa8c1270c3" + bytes(64))
    view = scan(project)
    assert {g.kind for g in view.groups if g.files} == {"python", "flutter_tests"}
    assert not prepare(view)[2].reasons
    file.write_bytes(b"different file" * 5)
    assert not next(g for g in scan(project).groups if g.kind == "flutter_tests").files


def test_project_root_stays_protected(project):
    from app.models.finding import Finding
    from app.services.entity_detector import detect_entities
    entries = [Finding(path=str(p), name=p.name, parent=str(p.parent), extension=p.suffix,
                       is_dir=p.is_dir(), size_bytes=0 if p.is_dir() else p.stat().st_size,
                       modified=0, accessed=0)
               for p in (project, *project.rglob("*"))]
    # Model a visible project above the dashboard's small-item threshold.
    next(f for f in entries if f.name == "one.py").size_bytes = 8 * 1024 * 1024
    rows = detect_entities(entries, str(project.parent), log_fn=lambda _: None)
    assert rows, [(f.name, f.size_bytes) for f in entries[:6]]
    row = next(e for e in rows if Path(e.path) == project)
    assert row.entity_type == "dev_project" and row.risk == "Protected"
    assert row.to_dict()["cache_inspectable"]


def test_new_nested_repository_disables_candidate(project):
    module(project, "sub/another")
    view = scan(project)
    (project / "sub/.git").mkdir()
    assert prepare(view)[2].reasons


def test_unknown_cloud_never_grants_cleanup(project, monkeypatch):
    monkeypatch.setattr(engine, "_cloud_roots", lambda: None)
    with pytest.raises(ValueError, match="cache_location"):
        scan(project)


def test_cancelled_or_stale_approval(project):
    view = scan(project)
    paths, rows, capture = prepare(view)
    worker = engine.CleanupWorker(paths, approved_scope=capture, selection_scopes=rows,
                                  session_is_current=lambda: True)
    results = []
    worker.finished.connect(results.append)
    worker.cancel()
    worker.run()
    assert results[0].cancelled and not results[0].succeeded
    assert results[0].unattempted == paths


@pytest.mark.qt
def test_protected_project_exposes_only_inspection(project, qapp, monkeypatch):
    from app.screens.findings_dashboard import CategoryDetailView
    from app.screens.project_cache_dialog import ProjectCacheDialog
    from app.state.scan_state import ScanState

    state = ScanState()
    monkeypatch.setattr(state, "cleanup_scope_available", lambda: True)
    view = CategoryDetailView()
    view.set_scan_state(state)
    view._app_index_cache = {}
    view.resize(1400, 800)
    view.show()
    entity = dict(path=str(project), name=project.name, size_bytes=8000000, size="8 MB",
                  category="Dev Artifacts", risk="Protected", entity_type="dev_project",
                  cache_inspectable=True, file_count=6, folder_count=1)
    view.set_category("Dev Artifacts", [entity])
    qapp.processEvents()
    view._show_detail_sidebar(view._model.get_entity(0))
    panel = view._detail_widget
    assert panel._btn_recycle.isHidden()
    assert not panel._inspect_cache.isHidden()
    opened = []
    monkeypatch.setattr(ProjectCacheDialog, "start", lambda self: None)
    monkeypatch.setattr(ProjectCacheDialog, "exec", lambda self: opened.append(self.path))
    panel._inspect_cache.click()
    assert opened == [str(project)]
    panel.populate(dict(entity, cache_inspectable=False))
    assert panel._inspect_cache.isHidden()
    view.close()
    view.deleteLater()


@pytest.mark.parametrize("marker", [".git/MERGE_HEAD", ".git/info/sparse-checkout",
                                   "pyvenv.cfg", "sub/package.json", "sub/Project.sln"])
def test_new_boundary_after_approval(project, marker):
    module(project, "sub/another")
    view = scan(project)
    group = next(g for g in view.groups if g.folder.parent.name == "sub")
    rows = [group.row(view.id)]
    paths = rows[0]["removable_file_paths"]
    capture = engine.capture_cleanup_scope(paths, scan_scope=view, selection_scopes=rows)
    assert not capture.reasons
    (project / marker).touch()
    assert not run((paths, rows, capture)).succeeded


def test_activity_matches_path_segments(tmp_path, monkeypatch):
    from types import SimpleNamespace
    root = tmp_path / "app"
    args = ["python", str(tmp_path / "app_backend/main.py")]
    proc = SimpleNamespace(info={"name": "python.exe"}, pid=-1, cmdline=lambda: args,
                           cwd=lambda: str(tmp_path))
    monkeypatch.setattr(cache.psutil, "process_iter", lambda attrs: [proc])
    assert not cache._activity(root)
    args[1] = str(root / "language-server.py")
    assert cache._activity(root) == "busy"
    args.clear()
    assert cache._activity(root) == "owner_unknown"


def test_inspection_limit_includes_cache_contents(project, monkeypatch):
    monkeypatch.setattr(cache, "MAX_ENTRIES", len(list(project.iterdir())) + 1)
    monkeypatch.setattr(project_git, "_git", lambda *a: pytest.fail("Git after incomplete scan"))
    with pytest.raises(ValueError, match="incomplete_scope"):
        scan(project)


def test_cancellation_during_cache_read_prevents_git(project, monkeypatch):
    cancelled = False
    original = cache.file_stamp.cache_header
    def cancel(path):
        nonlocal cancelled
        cancelled = True
        return original(path)
    monkeypatch.setattr(cache.file_stamp, "cache_header", cancel)
    monkeypatch.setattr(project_git, "_git", lambda *a: pytest.fail("Git after cancellation"))
    with pytest.raises(ValueError, match="incomplete_scope|cancelled"):
        scan(project, stop=lambda: cancelled)


@pytest.mark.parametrize("extra", ["[core]\nbare = false\n\tworktree = ../other",
                                   "[core]\nbare = false\n\t[include]\n\tpath = extra.cfg",
                                   '[filter\t"lfs"]\n\tclean = unused'])
def test_git_config_checked_before_opening_checkout(project, monkeypatch, extra):
    with (project / ".git/config").open("a") as stream:
        stream.write("\n" + extra + "\n")
    original = project_git._git
    def checked(*args, **kwargs):
        assert kwargs.get("config_only"), "must not run Git in redirected repository"
        return original(*args, **kwargs)
    monkeypatch.setattr(project_git, "_git", checked)
    assert scan(project).groups[0].reason == "git_unknown"


@pytest.mark.parametrize("rel", ["__pycache__/one.cpython-312.pyc", ".dart_tool/flutter_build/x",
                                 "build/app/intermediates/merged_native_libs/arm64/libflutter.so",
                                 "build/test_cache/build/test.dill"])
def test_other_profile_cannot_remove_project_cache(project, rel):
    path = project / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        path.write_bytes(b"keep")
    keeper = project / "other.bin"
    keeper.write_bytes(path.read_bytes())
    paths = [str(path)]
    row = dict(entity_type="duplicate_group", path=str(keeper), risk="Optional",
               removable_duplicate_paths=paths)
    scope = {str(p): cache.file_stamp.file_token(str(p)) for p in (keeper, path)}
    capture = engine.capture_cleanup_scope(paths, scan_scope=scope, selection_scopes=[row])
    assert "project_content" in capture.reasons.values() and not capture.plans


def test_failed_rearm_does_not_wait_on_reset_event(project, monkeypatch):
    import win32file
    import win32event
    watch = cache.Watch(project / "__pycache__")
    win32file.CancelIo(watch.handle)
    assert win32event.WaitForSingleObject(watch.pending.hEvent, 2000) == 0
    def fail(*args):
        raise OSError("no longer accessible")
    monkeypatch.setattr(win32file, "ReadDirectoryChangesW", fail)
    with pytest.raises(OSError):
        watch._arm()
    monkeypatch.setattr(win32event, "WaitForSingleObject", lambda *a: pytest.fail("no pending I/O"))
    watch.close()


@pytest.mark.parametrize("exe", ["py.exe", "python3.exe", "python3.12.exe", "pytest.exe"])
def test_active_relative_invocation(tmp_path, monkeypatch, exe):
    from types import SimpleNamespace
    proc = SimpleNamespace(info={"name": exe}, pid=-1, cmdline=lambda: [exe, "-m", "pytest", "app"],
                           cwd=lambda: str(tmp_path))
    monkeypatch.setattr(cache.psutil, "process_iter", lambda attrs: [proc])
    assert cache._activity(tmp_path / "app") == "busy"


def test_stale_python_and_utf16_manifest(project):
    (project / "pyproject.toml").rename(project / "old.toml")
    (project / "requirements.txt").write_text("requests\n", encoding="utf-16")
    (project / "two.py").write_text("value = 123456\n")
    group = scan(project).groups[0]
    assert len(group.entries) == 2 and [e.source.name for e in group.files] == ["one.py"]


def test_unreadable_diagnostic_group_does_not_hide_other_projects(project, monkeypatch):
    (project / "pubspec.yaml").write_text("dependencies:\n  flutter:\n    sdk: flutter\n")
    (project / "pubspec.lock").write_text("packages: {}\n")
    folder = project / ".dart_tool/flutter_build"
    folder.mkdir(parents=True)
    old = cache.file_stamp.path_issue
    monkeypatch.setattr(cache.file_stamp, "path_issue", lambda p: "link" if Path(p) == folder else old(p))
    view = scan(project)
    assert any(g.files for g in view.groups)
    assert any(g.kind == "flutter_build" and g.reason and g.total is None for g in view.groups)


@pytest.mark.parametrize("args", [["pytest.exe"], ["pytest.exe", "."], ["python.exe", "-m", "pytest", "."]])
def test_recursive_test_discovery_from_parent(tmp_path, monkeypatch, args):
    from types import SimpleNamespace
    proc = SimpleNamespace(info={"name": args[0]}, pid=-1, cmdline=lambda: args,
                           cwd=lambda: str(tmp_path))
    monkeypatch.setattr(cache.psutil, "process_iter", lambda attrs: [proc])
    assert cache._activity(tmp_path / "app") == "owner_unknown"
