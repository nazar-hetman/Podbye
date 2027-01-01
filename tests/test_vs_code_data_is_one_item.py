"""VS Code's folder in the profile is its data, not a folder of projects.

Every extension has a package.json. A real C:/Users/<u>/.vscode came back as a
folder of 29 projects with "Delete whole folder" on it, each extension a project
of its own, and the node_modules they run on rated Safe to remove.
"""
import os

import pytest

from app.models import finding_case as fc
from app.models import whole_folder as wf
from app.models.duplicate_copies import program_path
from app.models.finding import Finding
from app.models.smart_entity import SmartEntity
from app.services.entity_detector import (
    detect_entities, editor_data_name, fold_saved_editor_data)
from app.state.scan_state import ScanState

MB = 1024 ** 2
HOME = "C:/Users/demo"
CODE = f"{HOME}/.vscode"
NAME = "VS Code (extensions and settings)"


def _tree(files: dict) -> list:
    """Findings for *files* (path -> bytes) and every folder above them."""
    folders = set()
    for path in files:
        parent = path.rpartition("/")[0]
        while parent.count("/") > 0:
            folders.add(parent)
            parent = parent.rpartition("/")[0]
    rows = [(path, 0, True) for path in sorted(folders)] + [
        (path, size, False) for path, size in files.items()]
    return [Finding(path=path.replace("/", os.sep), name=path.rpartition("/")[2], is_dir=is_dir,
                    size_bytes=size, extension="" if is_dir else os.path.splitext(path)[1],
                    modified=0, accessed=0, parent=os.path.dirname(path).replace("/", os.sep))
            for path, size, is_dir in rows]


def _projects(root: str, names, size=3 * MB) -> dict:
    files = {}
    for name in names:
        files.update({f"{root}/{name}/package.json": 900, f"{root}/{name}/README.md": 800,
                      f"{root}/{name}/src/main.ts": size, f"{root}/{name}/src/more.ts": size,
                      f"{root}/{name}/node_modules/lib/index.js": size})
    return files


EXTENSIONS = _projects(f"{CODE}/extensions", ["ms-python.python-1", "acme.theme-2", "acme.git-3"])
SETTINGS = {f"{CODE}/argv.json": 700, f"{CODE}/extensions/extensions.json": 4000,
            f"{CODE}/cli/code.zip": 2 * MB}


def _found(files: dict, root="C:/") -> dict:
    return {e.path.replace("\\", "/"): e for e in detect_entities(_tree(files), root)}


@pytest.mark.parametrize("root", ["C:/", HOME, CODE])
def test_it_is_one_item_of_application_data_with_everything_in_it(root):
    found = _found({**EXTENSIONS, **SETTINGS}, root)
    assert [path for path in found if path.startswith(CODE)] == [CODE]
    row = found[CODE]
    assert (row.entity_type, row.category, row.risk, row.name) == (
        "application_data", "Application Data", "Review", NAME)
    assert row.size_bytes == sum({**EXTENSIONS, **SETTINGS}.values())
    assert row.file_count == len(EXTENSIONS) + len(SETTINGS) and not row.contained_paths


def test_the_whole_folder_button_is_not_for_it():
    row = _found({**EXTENSIONS, **SETTINGS})[CODE].to_dict()
    assert not wf.may_go(row) and wf.plan(row, [row]) is None
    assert "projects" not in " ".join(fc._type_text(row))


def test_projects_elsewhere_and_their_own_settings_are_read_as_before():
    work = _projects("D:/work", ["one", "two", "three"])
    work["D:/work/one/.vscode/settings.json"] = 300
    # Files of its own: without any, the projects are listed and the folder is not.
    work.update({"D:/work/scratch.py": 300_000, "D:/work/notes.md": 200_000,
                 "D:/work/env.json": 100_000})
    found = _found(work, "D:/")
    assert found["D:/work"].entity_type == "dev_workspace" and wf.may_go(found["D:/work"].to_dict())
    assert found["D:/work/one"].entity_type == "dev_project"


@pytest.mark.parametrize("path, is_it", [
    (CODE, True), (CODE.replace("/", "\\") + "\\", True), (f"{HOME}/.vscode-insiders", True),
    ("D:/work/one/.vscode", False), (f"{HOME}/work/.vscode", False), ("C:/.vscode", False),
    (f"{CODE}/extensions", False), (f"{HOME}/vscode", False)])
def test_only_the_folder_in_the_profile_is_meant(path, is_it):
    assert bool(editor_data_name(path)) is is_it


# ── a scan saved before this ──────────────────────────────────────

def _saved() -> list:
    """What such a scan holds: the folder, its extensions and a part of one."""
    def row(path, kind, size, **over):
        return SmartEntity(path=path, name=path.rpartition("/")[2], entity_type=kind,
                           risk=over.pop("risk", "Review"), size_bytes=size * MB, **over)
    one, two = f"{CODE}/extensions/one", f"{CODE}/extensions/two"
    return [
        row(CODE, "dev_workspace", 17, file_count=5, folder_count=3, contained_bytes=90 * MB,
            contained_files=40, contained_paths=[one, two, f"{one}/node_modules"]),
        row(one, "dev_project", 50, file_count=20, folder_count=4, contained_bytes=10 * MB,
            contained_files=8, contained_paths=[f"{one}/node_modules"]),
        row(f"{one}/node_modules", "node_modules", 10, file_count=8, folder_count=2, risk="Safe"),
        row(two, "dev_project", 30, file_count=12, folder_count=1),
        row(f"{HOME}/.vscode-shared", "application_data", 1),
        row("D:/work", "dev_workspace", 3, contained_paths=["D:/work/a"]),
        row("D:/work/a", "dev_project", 7),
        row(f"{two}/a.json", "duplicate_group", 2)]


def test_a_saved_scan_is_put_right_when_it_is_opened():
    rows = _saved()
    assert fold_saved_editor_data(rows) == 3
    assert [e.path for e in rows] == [
        CODE, f"{HOME}/.vscode-shared", "D:/work", "D:/work/a", f"{CODE}/extensions/two/a.json"]
    row = rows[0]
    assert (row.entity_type, row.risk, row.name) == ("application_data", "Review", NAME)
    assert (row.size_bytes, row.file_count, row.folder_count) == (107 * MB, 45, 3 + 5 + 3 + 2)
    assert row.contained_bytes == row.contained_files == 0 and row.contained_paths == []
    assert "107" in row.size and not wf.may_go(row.to_dict())
    assert rows[2].entity_type == "dev_workspace", "a real folder of projects stays one"
    assert fold_saved_editor_data(rows) == 0 and row.size_bytes == 107 * MB, "once is enough"


def test_opening_it_from_history_does_so():
    state = ScanState()
    state.restore_from_session({
        "session_id": "s", "target": "C:/", "classifier_version": 5, "scanned_count": 9,
        "findings": [], "findings_omitted": True,
        "entities": [e.to_dict() for e in _saved()]})
    code = [e for e in state._entities
            if e.path.startswith(CODE + "/") or e.path == CODE]
    assert [e.entity_type for e in code] == ["application_data", "duplicate_group"]
    assert state.category_summary()["Application Data"]["size_bytes"] == 108 * MB


def test_what_was_cleaned_up_since_comes_off_it():
    """A file recycled from an extension after the scan was saved."""
    state = ScanState()
    state.restore_from_session({
        "session_id": "s", "target": "C:/", "classifier_version": 5, "scanned_count": 9,
        "findings": [], "findings_omitted": True,
        "entities": [e.to_dict() for e in _saved()],
        "cleaned": {f"{CODE}/extensions/one/node_modules/x.js": 4 * MB}})
    assert next(e for e in state._entities if e.path == CODE).size_bytes == 103 * MB


def test_copies_inside_extensions_belong_to_the_extensions():
    assert program_path(f"{CODE}/extensions/ms-vscode.powershell-1/modules/win_core.json")
    assert not program_path("D:/work/.vscode/settings.json")
    assert not program_path("D:/photos/extensions/a.json")
