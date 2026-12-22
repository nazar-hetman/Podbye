"""Identical files on different drives are only shown, never offered.

A second copy on another drive is often there on purpose. Nothing in two equal
files says which of them is the backup, and the newest one, which Podbye would
keep, can be the one on the USB disk that is unplugged tomorrow. So a group
that spans volumes proposes nothing and counts nothing as reclaimable, whether
it was just found or comes from a saved scan.
"""
from __future__ import annotations

import os

NEWEST, OLDER, SAME_DATE = "newest copy", "older copy", "same date as the newest"

REASON = ("Identical files on different drives — one may be a backup, so "
          "Podbye proposes nothing here")


def _read(item, name: str):
    return item.get(name) if isinstance(item, dict) else getattr(item, name, None)


def _root(path: str) -> str:
    return os.path.splitdrive(str(path or "").replace("/", "\\"))[0]


def drive_label(row: dict) -> str:
    """"F:", a share, or the folder a drive is mounted in."""
    return str(row.get("volume") or _root(row.get("path", ""))).rstrip("\\/")


def drives_of(item) -> list[str]:
    """The volumes the copies lie on, in the order of the copies."""
    rows = [row for row in _read(item, "duplicate_locations") or [] if isinstance(row, dict)]
    labels = [drive_label(row) for row in rows]
    known = {str(row.get("path", "")) for row in rows}
    labels += [_root(path) for path in _read(item, "removable_duplicate_paths") or []
               if path and path not in known]
    found: dict[str, str] = {}
    for label in filter(None, labels):
        found.setdefault(label.lower(), label)
    return list(found.values())


def spans_volumes(item) -> bool:
    """True for a duplicate group with copies on more than one volume."""
    return (_read(item, "entity_type") == "duplicate_group"
            and (bool(_read(item, "spans_volumes")) or len(drives_of(item)) > 1))


def with_volumes(rows: list) -> list:
    """*rows*, each with the volume its copy is on.

    Groups saved before this was recorded have only paths. A drive can be
    mounted in a folder, so one letter is not proof of one volume.
    """
    from app.services.drives import volume_root
    letters = {_root(row.get("path", "")).lower() for row in rows if isinstance(row, dict)}
    # Different letters settle it, and a share is not asked: it may be offline.
    ask = len(letters) == 1 and not next(iter(letters)).startswith("\\\\")
    return [dict(row, volume=volume_root(row["path"]))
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
        if float(row.get("modified") or 0) == newest:
            role, first = (NEWEST if first else SAME_DATE), False
        out.append(dict(row, role=role))
    return out
