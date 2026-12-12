"""Synthetic NTFS trees. No request to Shell, no access to actual Temp."""
import os
import time

import pytest

from app.services import cleanup_policy as policy, cloud_detector, file_stamp
from app.services.entity_detector import detect_entities
from app.services.quick_cleanup_detector import _scan_browser_cache, _scan_user_temp
from app.services.scanner import ScanWorker


def _scan(path):
    worker = ScanWorker(str(path))
    result = []
    worker.batch_ready.connect(result.extend)
    worker.run()
    assert not worker.error
    return result


def _put(path, data=b"x" * 32):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


@pytest.fixture
def temp(tmp_path, monkeypatch):
    local = tmp_path / "Local"
    root = local / "Temp"
    root.mkdir(parents=True)
    monkeypatch.setenv("LOCALAPPDATA", str(local))
    monkeypatch.setenv("TEMP", str(root))
    monkeypatch.setenv("TMP", str(root))
    monkeypatch.setattr(policy, "_known_local_appdata", lambda: str(local))
    now = time.time() + 30 * 86400
    monkeypatch.setattr(policy, "now_seconds", lambda: now)
    return root


def test_same_old_file_only_in_quick_raw_and_smart(temp):
    old = _put(temp / "nested" / "leftover.tmp")
    doc = _put(old.parent / "report.docx", b"x" * 80_000)
    for i in range(9):
        path = _put(temp / f"active{i}.tmp")
        os.utime(path, (policy.now_seconds() - 1,) * 2)
    quick = _scan_user_temp()
    assert quick.paths == [str(old)]
    assert quick.scan_scope == {str(old): file_stamp.file_token(str(old))}
    assert quick.excluded_counts == {"recent": 9, "user_content": 1}
    assert quick.size_bytes == 32 and quick.file_count == 1
    findings = _scan(temp.parent)
    assert [f.path for f in findings if f.risk == "Safe"] == [str(old)]
    assert next(f for f in findings if f.path == str(doc)).policy_code == "user_content"
    entities = detect_entities(findings, str(temp.parent))
    safe = [e for e in entities if e.risk == "Safe"]
    assert len(safe) == 1 and safe[0].removable_file_paths == quick.paths
    assert safe[0].to_dict()["rule_id"] == "temp_file"
    remainder = next(e for e in entities if e.path == str(temp) and not e.removable_file_paths)
    assert (remainder.risk, remainder.policy_code) == ("Protected", "temp_root")
    assert sum(e.size_bytes for e in entities) == 80_000 + 10 * 32


def test_temp_age_uses_both_times_and_inclusive_boundary(temp):
    assert policy.is_temp_path(str(temp))
    item = _put(temp / "old.tmp")
    os.utime(item, (time.time() - 60 * 86400,) * 2)
    created = item.stat().st_birthtime
    boundary = created + policy.TEMP_MIN_AGE_SECONDS
    assert policy.temp_issue(str(item), now=boundary - 1) == "recent"
    assert policy.temp_issue(str(item), now=boundary) == ""
    os.utime(item, (boundary - 1,) * 2)
    assert policy.temp_issue(str(item), now=boundary) == "recent"


def test_temp_walk_prunes_junction_before_examining_contents(temp, monkeypatch):
    # Exercise the explicit veto even on systems unable to create NTFS junctions.
    target = _put(temp / "link" / "outside.tmp")
    approved = _put(temp / "ordinary.tmp")
    original = file_stamp.path_issue

    def guard(path):
        assert path != str(target), "followed the link"
        return "link" if path == str(target.parent) else original(path)

    monkeypatch.setattr(file_stamp, "path_issue", guard)
    cat = _scan_user_temp()
    assert cat.paths == [str(approved)]
    assert cat.excluded_counts == {"link": 1}


@pytest.mark.parametrize("prefix", [b"PK", b"%PDF", b"SQLite format 3", b"7z\xbc\xaf\x27\x1c",
                                    b"Rar!", b"\xd0\xcf\x11\xe0"])
def test_signatures_never_earn_safe(temp, prefix):
    item = _put(temp / "misleading.tmp", prefix + b"x" * 17)
    assert policy.temp_issue(str(item)) == "temp_unverified"


def test_temp_never_widens_to_untrusted_or_linked_locations(temp, tmp_path, monkeypatch):
    other = _put(tmp_path / "elsewhere" / "old.tmp")
    monkeypatch.setenv("TEMP", str(other.parent))
    assert policy.temp_issue(str(other)) == "temp_root"
    _put(temp / "short.tmp", b"xx")
    _put(temp / "~WRD001.tmp")
    _put(temp / "signed.part.tmp")
    _put(temp / "private.pem.tmp")
    _put(temp / "invoice.docx.tmp")
    _put(temp / "snapshot" / ".git", b"gitdir: ../../.git/worktrees/example")
    _put(temp / "snapshot" / "cache.tmp")
    kept = _put(temp / "good.tmp")
    quick = _scan_user_temp()
    assert quick.paths == [str(kept)]
    assert quick.excluded_counts["project_content"] == 1
    assert quick.excluded_counts["temp_unverified"] == 3
    assert quick.excluded_counts["secret_or_vcs"] == 2  # worktree pointer and key
    assert quick.excluded_counts["user_content"] == 1
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    assert _scan_user_temp() is None


def test_busy_file_and_error_are_not_eligible(temp, monkeypatch):
    item = _put(temp / "busy.tmp")
    with item.open("rb"):
        assert policy.temp_issue(str(item)) == "busy"
    monkeypatch.setattr(file_stamp, "temp_header", lambda p: (b"", "unreadable"))
    assert policy.temp_issue(str(item)) == "unreadable"


def test_sync_does_not_enter_temp_selection(temp, monkeypatch):
    item = _put(temp / "synced.tmp")
    monkeypatch.setattr(cloud_detector, "detect_cloud_roots",
                        lambda: {str(temp).replace("\\", "/").lower(): "Qsync"})
    assert policy.temp_issue(str(item)) == "sync_confirm"

    def unavailable():
        raise OSError

    monkeypatch.setattr(cloud_detector, "detect_cloud_roots", unavailable)
    assert policy.temp_issue(str(item)) == "sync_unknown"
    assert _scan_user_temp().paths == []


def test_quick_browser_measurement_has_no_approved_paths(temp):
    path = temp.parent / "Google" / "Chrome" / "User Data" / "Default" / "Cache"
    _put(path / "data")
    category = _scan_browser_cache()
    assert category.size_bytes == 32
    assert category.paths == [] and category.risk == "Protected"
    assert category.policy_code == "disabled"


@pytest.mark.parametrize("path, code", [
    ("x/.git/config", "secret_or_vcs"), ("x/.env.local", "secret_or_vcs"),
    ("folder/service.PEM", "secret_or_vcs"), ("x/.ssh/config", "secret_or_vcs"),
    ("x/Windows/Temp", "system"), ("x/CrashDumps/x", "disabled"),
    ("x/D3DSCache/x", "disabled"), ("x/Brave-Browser/User Data/Default/Cache", "disabled"),
    ("x/Brave/User Data/Default/Cache", "disabled"),
    ("x/Google/Chrome Dev/User Data/Default/Cache", "disabled"), ("x/INetCache", "system"),
    ("x/Mozilla/Firefox/Profiles/default/cache2", "disabled"),
])
def test_protect_individual_paths_even_when_selected_by_parent(path, code):
    assert policy.blocked_reason(path) == code


@pytest.mark.parametrize("marker", [None, ".git", ".hg", "pnpm-workspace.yaml"])
def test_workspace_and_snapshots_are_review_only(tmp_path, marker):
    root = tmp_path / "repo"
    if marker:
        _put(root / marker, b"gitdir: ../.git/worktrees/example")
    _put(root / "package.json", b'{"workspaces":["packages/*"]}')
    source = _put(root / "packages" / "core" / "src" / "index.ts", b"x" * 300_000)
    snapshot = _put(root / "__snapshots__" / "golden.snap", b"x" * 300_000)
    findings = _scan(root)
    for path in (source, snapshot):
        item = next(i for i in findings if i.path == str(path))
        assert item.risk == "Review" and item.policy_code == "project_content"
    assert not any(e.risk == "Safe" for e in detect_entities(findings, str(root)))


def test_node_modules_requires_package_manifests_lock_and_no_patches(tmp_path):
    root = tmp_path / "tool"
    modules = root / "node_modules"
    _put(root / "package.json", b"{}")
    _put(modules / ".bin" / "tool.cmd")
    _put(modules / ".package-lock.json", b"{}")
    scoped = modules / "@acme" / "tools"
    _put(scoped / "package.json", b"{}")
    _put(scoped / "index.js")
    _put(scoped / "README.md")
    _put(scoped / "node_modules" / "nested" / "package.json", b"{}")
    assert policy.dependency_verdict(str(modules), _scan(modules))[1] == "unproven"
    grouped = detect_entities(_scan(root), str(root))
    assert next(e for e in grouped if e.path == str(modules)).policy_code == "unproven"
    for invalid_lock in (b"", b"{broken"):
        _put(root / "package-lock.json", invalid_lock)
        assert policy.dependency_verdict(str(modules), _scan(modules))[1] == "unproven"
    _put(root / "package-lock.json", b"{}")
    assert policy.dependency_verdict(str(modules), _scan(modules)) == ("dep_node", "dependency")
    grouped = detect_entities(_scan(root), str(root))
    row = next(e for e in grouped if e.path == str(modules))
    assert row.risk == "Optional" and row.policy_code == "dependency"
    assert policy.dependency_issue(row.to_dict(), row.rule_id) == ""
    _put(modules / ".bin" / "resume.docx")
    assert policy.dependency_verdict(str(modules), _scan(modules))[1] == "user_content"
    _put(root / "package-lock.json", b'{"new":"version"}')
    assert policy.dependency_issue(row.to_dict(), row.rule_id) == "changed"
    _put(root / "patches" / "fix.patch")
    assert policy.dependency_verdict(str(modules), _scan(modules))[1] == "modified_dependency"


def test_python_environment_requires_installed_file_evidence(tmp_path):
    venv = tmp_path / ".venv"
    _put(tmp_path / "requirements.txt", b"wheel")
    _put(venv / "pyvenv.cfg")
    base = venv / "Lib" / "site-packages"
    records = ["wheel/main.py", "wheel.pth", "wheel.dist-info/RECORD",
               "../../Scripts/tool.py", "../../share/help.txt"]
    for name in records:
        _put(base / name)
    _put(base / "wheel.dist-info" / "RECORD", "\n".join(records).encode())
    assert policy.dependency_verdict(str(venv), _scan(venv)) == ("dep_venv", "dependency")
    _put(base / "wheel.dist-info" / "direct_url.json", b'{"dir_info": {"editable": true}}')
    assert policy.dependency_verdict(str(venv), _scan(venv))[1] == "modified_dependency"


def test_packages_not_nuget_on_name_alone(tmp_path):
    packages = tmp_path / "packages"
    _put(tmp_path / "example.sln")
    _put(packages / "lib" / "lib.nupkg")
    assert policy.dependency_verdict(str(packages), _scan(packages)) == ("dep_nuget", "dependency")
    _put(packages / "lib" / "src" / "data.cs")
    assert not policy.dependency_verdict(str(packages), _scan(packages))[0]


def test_unknown_cloud_is_probed_once_per_detection(temp, monkeypatch):
    calls = []
    for n in range(8):
        _put(temp / f"item-{n}.tmp")

    def unavailable():
        calls.append(1)
        return None

    monkeypatch.setattr(cloud_detector, "detect_cloud_roots", unavailable)
    assert not _scan_user_temp().paths
    assert len(calls) == 1
    assert not _scan_user_temp().paths
    assert len(calls) == 2


def test_temp_project_cache_expires_on_ancestor_change(temp, monkeypatch):
    from tests.cleanup_plan import isolated_disk, worker_for, run_cleanup
    from app.services import cleanup_engine

    isolated_disk(monkeypatch)
    parent = temp / "job"
    files = [_put(parent / "logs" / f"item-{i}.tmp") for i in range(8)]
    listings = []
    scandir = os.scandir

    def counted(path):
        if path == str(parent):
            listings.append(path)
        return scandir(path)

    monkeypatch.setattr(os, "scandir", counted)
    worker = worker_for(files, temp=True)
    assert len(listings) == 1
    calls = []

    def recycle(path):
        calls.append(path)
        if len(calls) == 2:
            _put(parent / "package.json", b"{}")

    monkeypatch.setattr(cleanup_engine, "_recycle_one", recycle)
    result = run_cleanup(worker)
    assert calls == [str(files[0]), str(files[1])]
    assert result.policy_codes_by_path[str(files[2])] == "project_content"
    assert len(listings) >= 3
