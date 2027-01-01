"""Which groups of identical files are only shown, never offered.

A second copy on another drive is often there on purpose. Nothing in two equal
files says which of them is the backup, and the newest one, which Podbye would
keep, can be the one on the USB disk that is unplugged tomorrow. So a group
that spans volumes proposes nothing and counts nothing as reclaimable, whether
it was just found or comes from a saved scan.

The same goes for a group whose saved rows do not tell the whole story: the
copy to keep is not among them, a copy is counted but not listed, or the
volume of one cannot be confirmed. Such a group may span drives unseen.

And for a group with a copy inside a program or a build folder. Programs bring
their own copies of the same libraries, and each needs the one it has.
"""
from __future__ import annotations

import os

NEWEST, OLDER, SAME_DATE = "newest copy", "older copy", "same date as the newest"

REASON = ("Identical files on different drives — one may be a backup, so "
          "Podbye proposes nothing here")
INCOMPLETE_REASON = ("Some copies of this file are not in the saved results, so "
                     "Podbye proposes nothing here")
PROGRAMS_REASON = ("Programs and builds keep their own copies of files like this, so "
                   "Podbye proposes nothing here")
UNRECORDED = "details were not saved"


# Folders whose contents belong to a program or are made by a build tool.
_PROGRAM_FOLDERS = frozenset({
    "program files", "program files (x86)", "windowsapps", "steamapps", "windows",
    "node_modules", "site-packages", "dist-packages", "venv", ".venv", "virtualenv",
    "build", "bin", "obj", "dist", "_internal", "runtime", "runtimes",
})
_PROGRAM_PLACES = ("/library/lib/", "/torch/lib/",
                   "/.vscode/extensions/", "/.vscode-insiders/extensions/")
# Parts of programs wherever they lie. Not .exe: that may be a saved installer.
_LIBRARIES = frozenset({
    ".dll", ".pyd", ".so", ".dylib", ".sys", ".lib", ".node", ".ocx", ".drv", ".a",
})


def program_path(path: str) -> bool:
    """True for a file that a program or a build tool put where it is."""
    norm = str(path or "").replace("\\", "/").lower()
    folders = norm.split("/")[:-1]
    if (os.path.splitext(norm)[1] in _LIBRARIES or not _PROGRAM_FOLDERS.isdisjoint(folders)
            or any(place in norm for place in _PROGRAM_PLACES)
            or folders[1:2] == ["programdata"]):
        return True
    # Where programs keep what is theirs, except for the temporary files.
    return "/appdata/" in norm and "/appdata/local/temp/" not in norm


def _read(item, name: str):
    return item.get(name) if isinstance(item, dict) else getattr(item, name, None)


def _root(path: str) -> str:
    return os.path.splitdrive(str(path or "").replace("/", "\\"))[0]


def _same(path) -> str:
    """One spelling of *path*, for comparing."""
    return os.path.normcase(os.path.normpath(str(path))) if path else ""


def _rows(item) -> list[dict]:
    return [row for row in _read(item, "duplicate_locations") or []
            if isinstance(row, dict) and row.get("path")]


def _named(item) -> list[str]:
    """The paths a group names outside its rows: the keeper, then the extras."""
    return [path for path in (_read(item, "path"),
                              *(_read(item, "removable_duplicate_paths") or [])) if path]


def drive_label(row: dict) -> str:
    """"F:", a share, or the folder a drive is mounted in."""
    return str(row.get("volume") or _root(row.get("path", ""))).rstrip("\\/")


def drives_of(item) -> list[str]:
    """The volumes the copies lie on, in the order of the copies."""
    rows = _rows(item)
    labels = [drive_label(row) for row in rows]
    # Not for a group measured again after copies went: its own path may be
    # that of one that is gone. What it spans was settled before.
    if not _read(item, "gone_files"):
        known = {_same(row["path"]) for row in rows}
        labels += [_root(path) for path in _named(item) if _same(path) not in known]
    found: dict[str, str] = {}
    for label in filter(None, labels):
        found.setdefault(label.lower(), label)
    return list(found.values())


def spans_volumes(item) -> bool:
    """True for a duplicate group with copies on more than one volume."""
    return (_read(item, "entity_type") == "duplicate_group"
            and (bool(_read(item, "spans_volumes")) or len(drives_of(item)) > 1))


def _on_its_volume(row: dict) -> bool:
    """True when it is recorded, or was just confirmed, which volume holds it."""
    volume = _same(row.get("volume")).rstrip("\\")
    path = _same(row["path"])
    return bool(volume) and (path == volume or path.startswith(volume + "\\"))


def all_readable(rows) -> bool:
    """True when every row is one that names a copy."""
    return all(isinstance(row, dict) and row.get("path") for row in rows or [])


def incomplete(item) -> bool:
    """True when the rows do not establish which copy stays and where all are."""
    if _read(item, "entity_type") != "duplicate_group":
        return False
    if _read(item, "copies_incomplete"):
        return True
    rows = _rows(item)
    listed = {_same(row["path"]) for row in rows}
    keeper = _same(_read(item, "path"))
    extras = {_same(path) for path in _read(item, "removable_duplicate_paths") or []}
    return (not keeper or keeper not in listed or keeper in extras
            or not extras <= listed
            or not all_readable(_read(item, "duplicate_locations"))
            or int(_read(item, "file_count") or 0) > len(listed)
            or any(row.get("unrecorded") or not _on_its_volume(row) for row in rows))


def in_programs(item) -> bool:
    """True for a duplicate group with a copy inside a program or a build.

    One is enough: the copy that stays is the newest, so the one to go could be
    the program's.
    """
    return (_read(item, "entity_type") == "duplicate_group"
            and (bool(_read(item, "in_programs"))
                 or any(map(program_path, [row["path"] for row in _rows(item)] + _named(item)))))


def inspection_only(item) -> bool:
    """True for a group that is listed and explained, and never offered."""
    return spans_volumes(item) or incomplete(item) or in_programs(item)


def with_named_copies(item) -> list:
    """The group's rows, and one for each copy it names without having a row.

    The added ones are marked, so that saving and reading the group again does
    not make it look whole.
    """
    rows = _rows(item)
    known = {_same(row["path"]) for row in rows}
    bare = [row for row in _read(item, "duplicate_locations") or []
            if row and isinstance(row, str)]
    for path in _named(item) + bare:
        if _same(path) not in known:
            known.add(_same(path))
            rows.append({"path": path, "name": os.path.basename(path), "size_bytes": 0,
                         "size": "—", "modified": 0, "modified_display": "—",
                         "unrecorded": True})
    return rows


def with_volumes(rows: list) -> list:
    """*rows*, each with the volume its copy is on.

    Groups saved before this was recorded have only paths. A drive can be
    mounted in a folder, so one letter is not proof of one volume.
    """
    from app.services.drives import confirmed_volume
    letters = {_root(row.get("path", "")).lower() for row in rows if isinstance(row, dict)}
    # Different letters settle it, and a share is not asked: it may be offline.
    ask = len(letters) == 1 and not next(iter(letters)).startswith("\\\\")
    return [dict(row, volume=confirmed_volume(row["path"]))
            if ask and isinstance(row, dict) and row.get("path") and not row.get("volume")
            else row for row in rows]


def with_roles(rows: list) -> list:
    """*rows*, each saying what it is. None is a candidate for anything."""
    newest = max((float(row.get("modified") or 0) for row in rows if isinstance(row, dict)),
                 default=0.0)
    first = True
    out = []
    for row in rows:
        if not isinstance(row, dict):
            out.append(row)
            continue
        role = OLDER
        if row.get("unrecorded"):
            role = UNRECORDED
        elif float(row.get("modified") or 0) == newest:
            role, first = (NEWEST if first else SAME_DATE), False
        out.append(dict(row, role=role))
    return out
