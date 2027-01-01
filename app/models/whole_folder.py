"""A folder of several projects, as the one thing it is when all of it goes.

Its row stands for the files that belong to none of the projects, and the
projects are findings of their own, so neither a tick nor a cleanup may take it
(finding_case.can_tick). "Delete whole folder" is the one way to remove it at
once. plan() makes the item for that, after which every check is the usual one:
the cleanup engine refuses what is protected or kept whatever this says.

What is protected, what the user keeps and what has an uninstaller stays, with
the folders around it. So does what the engine would refuse the whole folder for:
folder_look finds that on disk, and with_look() leaves it out.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field, replace

from app.models import finding_case
from app.models.deletion_scope import contained_bytes, file_paths_of, own_bytes
from app.models.entity_contents import child_entities
from app.services.keep_list import is_kept, kept_inside

_COPIES = "duplicate_group"     # lists files that belong to other rows


@dataclass(frozen=True)
class Inside:
    """One thing in the folder, with everything in it."""
    name: str
    path: str
    size: int
    project: bool = False
    why: str = ""       # folder_look's reason to leave it, or "" for a rule


@dataclass(frozen=True)
class WholeFolder:
    item: dict                                      # for the cleanup
    going: list = field(default_factory=list)       # Inside, projects first, largest first
    staying: list = field(default_factory=list)     # Inside, largest first
    loose: int = 0                                  # bytes that belong to none of them
    history: tuple = ()                             # files in .git, which no finding lists

    @property
    def size(self) -> int:
        return own_bytes(self.item)


def _norm(path: str) -> str:
    return (path or "").replace("\\", "/").rstrip("/").lower()


def _full_size(row: dict) -> int:
    return own_bytes(row) + contained_bytes(row)


def _stays(row: dict) -> bool:
    """True for what must not go with the folder around it."""
    row = finding_case.apply_rules(row)
    if finding_case._is_protected(row) or row.get("actionability") == "kept":
        return True
    if is_kept(row.get("path", "")):
        return True
    if not finding_case.is_program(row):
        return False
    # An uninstaller, a launcher or Windows' list removes this one. A portable
    # program is its folder, and what an uninstaller left is no program.
    row = finding_case.with_uninstaller(row)
    return finding_case.goes_alone(row) and not finding_case.folder_can_go(row)


def may_go(entity: dict, kept: bool | None = None) -> bool:
    """True for a folder of projects that nothing protects or keeps."""
    return (entity.get("entity_type") == "dev_workspace" and not entity.get("is_group")
            and bool(entity.get("path")) and entity.get("is_dir") is not False
            and finding_case.can_tick({**entity, finding_case.WHOLE_FOLDER: True}, kept))


def plan(entity: dict, world: list) -> WholeFolder | None:
    """What deleting all of *entity* means, from every finding of the scan."""
    if not may_go(entity):
        return None
    root = _norm(entity["path"])
    inside = []
    for row in world:
        if row.get("entity_type") == _COPIES:
            continue
        paths = file_paths_of(row) or [row.get("path", "")]
        if any(_norm(path).startswith(root + "/") for path in paths):
            inside.append((row, paths))

    # Outermost first: what lies in something that stays, stays with it.
    left, staying, kept_bytes = {}, [], 0
    for row, paths in sorted(inside, key=lambda r: min(map(len, r[1]))):
        mine = [path for path in paths if _norm(path).startswith(root + "/")
                and not _under(_norm(path), left)]
        if mine and _stays(row):
            left.update({_norm(path): path for path in mine})
            size = _full_size(row)
            kept_bytes += size
            staying.append(Inside(row.get("name") or mine[0], mine[0], size))
    # A Keep mark on something that has no row. Its size is not known here.
    for path in kept_inside(entity["path"]):
        if not _under(_norm(path), left):
            left[_norm(path)] = path
            staying.append(Inside(path, path, 0))

    going = [Inside(row.get("name") or row.get("path", ""), row.get("path", ""),
                    _full_size(row), row.get("entity_type") == "dev_project")
             for row in child_entities(entity, [r for r, _ in inside], None)
             if not _under(_norm(row.get("path", "")), left)]
    going.sort(key=lambda one: (not one.project, -one.size, one.path))
    total = _full_size(entity)
    item = {
        **entity, finding_case.WHOLE_FOLDER: True,
        "contained_paths": list(left.values()),
        "contained_bytes": min(kept_bytes, total),
        "size_bytes": max(0, total - kept_bytes),
        "file_count": (int(entity.get("file_count", 0) or 0)
                       + int(entity.get("contained_files", 0) or 0)),
    }
    return WholeFolder(item, going, sorted(staying, key=lambda one: -one.size),
                       own_bytes(entity))


def with_look(whole: WholeFolder, look) -> WholeFolder:
    """*whole*, leaving what folder_look found the cleanup would refuse."""
    going, loose, less = list(whole.going), whole.loose, 0
    staying = list(whole.staying)
    for path, (why, size) in look.left.items():
        staying.append(Inside(os.path.basename(path), path, size, why=why))
        owner = max((n for n, one in enumerate(going)
                     if _under(_norm(path), {_norm(one.path)})),
                    key=lambda n: len(going[n].path), default=None)
        if owner is None:
            size = min(size, loose)
            loose -= size
        else:
            size = min(size, going[owner].size)
            going[owner] = replace(going[owner], size=going[owner].size - size)
        less += size
    left = {_norm(path) for path in look.left}
    going = [one for one in going if _norm(one.path) not in left]
    going.sort(key=lambda one: (not one.project, -one.size, one.path))
    staying.sort(key=lambda one: (-one.size, one.path))
    item = {**whole.item,
            "contained_paths": [*whole.item["contained_paths"], *look.left],
            "contained_bytes": whole.item["contained_bytes"] + less,
            "size_bytes": max(0, whole.size - less)}
    return WholeFolder(item, going, staying, loose, look.history)


def _under(norm: str, folders) -> bool:
    """True when *norm* is one of *folders*, or in one."""
    while norm:
        if norm in folders:
            return True
        norm = norm.rpartition("/")[0]
    return False


def at_a_glance(entity: dict) -> dict:
    """All of *entity* as one size, for the button. plan() looks closer."""
    return {**entity, finding_case.WHOLE_FOLDER: True, "size_bytes": _full_size(entity),
            "contained_paths": [], "contained_bytes": 0}
