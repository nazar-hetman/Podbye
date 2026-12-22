"""Are the things these results name still on disk?

Results outlive what they describe. Of 8,590 paths in one saved scan 1,104
were gone, and their bytes were still being offered as space to win back.

This only looks; nothing is opened and nothing is changed. What it finds is
laid over the results as they are shown. The saved scan keeps what it recorded.
"""
from __future__ import annotations

import os
from typing import NamedTuple

THERE = ""
MISSING = "missing"          # Windows says there is nothing at this path
OFFLINE = "offline"          # its drive is not connected, so nobody can say
LAST_COPY = "last_copy"      # duplicates, with one copy or none left to spare


class Presence(NamedTuple):
    state: str = THERE
    gone: frozenset = frozenset()    # of the files a list names, those missing
    left_bytes: int = 0              # what the others take on disk now


def look(path: str, drives: dict | None = None) -> str:
    """THERE, MISSING or OFFLINE for *path*. Doubt counts as THERE.

    *drives* remembers which drives answered, so an unplugged one is asked once.
    """
    if not path:
        return THERE
    drives = {} if drives is None else drives
    drive = os.path.splitdrive(path)[0]
    if drive:
        if drive not in drives:
            drives[drive] = os.path.isdir(drive + os.sep)
        if not drives[drive]:
            return OFFLINE
    try:
        os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        return MISSING
    except (OSError, ValueError):
        return THERE         # not being allowed to look is not an answer
    return THERE


def question(item) -> tuple:
    """What has to be looked up for *item*, copied so a thread may keep it."""
    from app.models.item_key import _read, item_key
    copies = [c.get("path", "") for c in _read(item, "duplicate_locations") or []
              if isinstance(c, dict)]
    files = copies or list(_read(item, "removable_file_paths") or [])
    return item_key(item), _read(item, "path"), tuple(p for p in files if p), bool(copies)


def answer(asked: tuple, drives: dict) -> Presence:
    _key, path, files, copies = asked
    if not files:
        return Presence(look(path, drives))
    gone, left = set(), 0
    states = set()
    for name in files:
        state = look(name, drives)
        states.add(state)
        if state:
            gone.add(name)
            continue
        try:
            left += os.path.getsize(name)
        except OSError:
            pass
    if len(gone) == len(files):
        return Presence(OFFLINE if OFFLINE in states else MISSING, frozenset(gone))
    if copies and len(files) - len(gone) < 2:
        return Presence(LAST_COPY, frozenset(gone), left)
    return Presence(THERE, frozenset(gone), left) if gone else Presence()


def overlay(entity: dict, found: Presence | None) -> dict:
    """The display dict *entity*, corrected by what was found on disk."""
    if not found or found == Presence():
        return entity
    if found.state:
        return dict(entity, gone=found.state, actionability="missing",
                    saved_size=entity.get("size", ""), size="—", size_bytes=0,
                    reclaimable_bytes=0, dup_reclaimable=0, file_count=0, folder_count=0)
    from app.models.risk import reclaimable_bytes
    from app.models.smart_entity import _format_size
    changed = dict(entity, gone_files=len(found.gone))
    copies = entity.get("duplicate_locations") or []
    if copies:
        stay = [c for c in copies if c.get("path", "") not in found.gone]
        extra = [p for p in entity.get("removable_duplicate_paths") or []
                 if p not in found.gone]
        if len(extra) >= len(stay):
            # The copy that was to be kept is the one that went.
            return overlay(entity, found._replace(state=LAST_COPY))
        spare = sum(int(c.get("size_bytes", 0) or 0) for c in stay
                    if c.get("path", "") in set(extra))
        return dict(changed, duplicate_locations=stay, file_count=len(stay),
                    removable_duplicate_paths=extra, dup_reclaimable=spare,
                    size=_format_size(spare),
                    reclaimable_bytes=min(spare, entity.get("reclaimable_bytes", 0) or 0))
    files = [p for p in entity.get("removable_file_paths") or [] if p not in found.gone]
    size = min(found.left_bytes, int(entity.get("size_bytes", 0) or 0))
    return dict(changed, removable_file_paths=files, file_count=len(files),
                size_bytes=size, size=_format_size(size),
                reclaimable_bytes=reclaimable_bytes(
                    entity.get("risk"), size, age_boost=entity.get("age_boost", 0.0) or 0.0))
