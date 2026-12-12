"""A folder verdict must reflect the actual scan, including skipped branches."""
import os

import pytest

from app.services import file_stamp, scanner
from app.services.entity_detector import detect_entities
from tests.test_cleanup_policy import _put, _scan


def _project(root):
    _put(root / "package.json", b"{}")
    _put(root / "package-lock.json", b"{}")
    modules = root / "node_modules"
    _put(modules / "lib" / "package.json", b"{}")
    _put(modules / "lib" / "main.js", b"x" * 50_000)
    return modules


@pytest.mark.parametrize("code", ["incomplete_scope", "link"])
def test_skipped_branch_blocks_dependency_even_after_batch_flush(tmp_path, monkeypatch, code):
    root = tmp_path / "repo"
    modules = _project(root)
    monkeypatch.setattr(scanner, "_BATCH_SIZE", 1)
    if code == "link":
        linked = modules / "linked"
        linked.mkdir()
        original = scanner.is_link_or_junction
        monkeypatch.setattr(scanner, "is_link_or_junction",
                            lambda path, entry: path == str(linked) or original(path, entry))
        incomplete = modules
    else:
        incomplete = modules / "lib" / "private"
        incomplete.mkdir()
        original = os.scandir

        def deny(path):
            if str(path) == str(incomplete):
                raise PermissionError("not readable")
            return original(path)

        monkeypatch.setattr(os, "scandir", deny)

    findings = _scan(root)
    skipped = next(f for f in findings if f.path == str(incomplete))
    assert skipped.policy_code == code and not skipped.scan_token
    assert next(f for f in findings if f.name == "main.js").scan_token
    entities = detect_entities(findings, str(root))
    dependency = next(e for e in entities if e.path == str(modules))
    assert (dependency.risk, dependency.policy_code) == ("Protected", code)


def test_nested_dependency_does_not_override_workspace_protection(tmp_path):
    root = tmp_path / "repo" / "packages" / "app"
    modules = _project(root)
    entities = detect_entities(_scan(root), str(root))
    dependency = next(e for e in entities if e.path == str(modules))
    assert (dependency.risk, dependency.policy_code) == ("Review", "project_content")


def test_unsupported_volume_explains_all_descendants(tmp_path, monkeypatch):
    _project(tmp_path)
    monkeypatch.setattr(file_stamp, "local_ntfs", lambda _: False)
    findings = _scan(tmp_path)
    assert len(findings) > 1
    assert all(f.policy_code == "unsupported_volume" and not f.scan_token for f in findings)
