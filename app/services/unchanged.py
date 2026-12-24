"""Do the files a kept result is about still look the way they did?

A comparison of two drives and an AI answer outlive the run they came from.
They are only worth showing again while the files are the ones that were read:
same size, same date. Nothing is opened here, only looked at.

Not being able to look (a drive that is not connected, a folder that refuses)
says nothing either way, so it never counts as a change. Cleanup does not rely
on any of this: it checks every file again, byte for byte for duplicates.
"""
from __future__ import annotations

import hashlib
import os

from app.services.still_there import OFFLINE, look

#: Entries of a folder that are looked at. A folder with more is watched only
#: in the ones nearest its top.
_MOST_ENTRIES = 5_000
_SAME_TIME = 0.001          # seconds; dates come back from JSON as they went in


def changed_copies(rows) -> set[str]:
    """The paths among *rows* of a duplicate group that hold a different file now.

    A copy that is gone is not one of them: still_there says that.
    """
    changed = set()
    for row in rows or []:
        path = row.get("path", "")
        try:
            now = os.stat(path)
        except (OSError, ValueError):
            continue
        saved = float(row.get("modified") or 0)
        if (now.st_size != int(row.get("size_bytes") or 0)
                or (saved and abs(now.st_mtime - saved) > _SAME_TIME)):
            changed.add(path)
    return changed


def _entries(folder: str):
    """(path, size, date) of what is in *folder*, nearest the top first."""
    waiting, seen = [folder], 0
    for here in waiting:            # grows while it is walked
        try:
            with os.scandir(here) as found:
                entries = sorted(found, key=lambda entry: entry.name)
        except OSError:
            yield here, -1, -1
            continue
        for entry in entries:
            if seen == _MOST_ENTRIES:
                return
            seen += 1
            try:
                if entry.is_symlink() or entry.is_junction():
                    yield entry.path, -1, -1
                elif entry.is_dir(follow_symlinks=False):
                    waiting.append(entry.path)
                    yield entry.path, -1, -1
                else:
                    info = entry.stat(follow_symlinks=False)
                    yield entry.path, info.st_size, info.st_mtime_ns
            except OSError:
                yield entry.path, -1, -1


def stamp(path: str, files=()) -> str:
    """What *path*, or the *files* listed under it, look like now.

    "" when that cannot be said: nothing is there, or a drive is missing.
    """
    drives: dict = {}
    seen = hashlib.sha256()
    if not files:
        if look(path, drives):
            return ""
        if os.path.isdir(path):
            for row in _entries(path):
                seen.update(repr(row).encode("utf-8", "replace"))
            return seen.hexdigest()
        files = (path,)
    for name in files:
        if look(name, drives) == OFFLINE:
            return ""
        try:
            info = os.stat(name)
            row = (name, info.st_size, info.st_mtime_ns)
        except (OSError, ValueError):
            row = (name, -1, -1)
        seen.update(repr(row).encode("utf-8", "replace"))
    return seen.hexdigest()
