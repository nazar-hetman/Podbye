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
LAST_COPY = "last_copy"      # duplicates, of which a single copy is left
KEEPER_GONE = "keeper_gone"  # duplicates, but the plan of which to keep is void


class Presence(NamedTuple):
    state: str = THERE
    gone: frozenset = frozenset()    # of the files a list names, those missing
    left_bytes: int = 0              # what the others take on disk now
    offline: frozenset = frozenset()    # copies on a drive that is not connected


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
    gone, offline, left = set(), set(), 0
    for name in files:
        state = look(name, drives)
        if state:
            (offline if state == OFFLINE else gone).add(name)
            continue
        try:
            left += os.path.getsize(name)
        except OSError:
            pass
    if len(gone) + len(offline) == len(files):
        return Presence(OFFLINE if offline else MISSING, frozenset(gone | offline))
    if not copies:
        gone, offline = gone | offline, set()
    # A copy on an unplugged drive still counts as one: only its owner can say.
    if gone or offline:
        return Presence(THERE, frozenset(gone), left, frozenset(offline))
    return Presence()


def _copies_left(entity: dict, found: Presence) -> dict:
    """A duplicate group with only the copies that are still there.

    What remains is measured again, and offered only while the copy that was
    to be kept is among it.
    """
    from app.models import duplicate_copies
    from app.models.smart_entity import _format_size
    stay = [dict(c, offline=True) if c.get("path", "") in found.offline else c
            for c in entity["duplicate_locations"] if c.get("path", "") not in found.gone]
    size = found.left_bytes + sum(int(c.get("size_bytes", 0) or 0)
                                  for c in stay if c.get("offline"))
    size = min(size, int(entity.get("size_bytes", 0) or 0)) if found.gone else (
        entity.get("size_bytes", 0))
    offered = set(entity.get("removable_duplicate_paths") or [])
    extra = [c for c in stay if c.get("path", "") in offered]
    spare = sum(int(c.get("size_bytes", 0) or 0) for c in extra)
    changed = dict(entity, gone_files=len(found.gone), duplicate_locations=stay,
                   file_count=len(stay), size_bytes=size)
    apart = duplicate_copies.inspection_only(entity)
    unsure = duplicate_copies.incomplete(entity)
    if apart:
        state = (KEEPER_GONE if duplicate_copies.spans_volumes(entity)
                 and len(duplicate_copies.drives_of(changed)) < 2 else THERE)
    else:
        state = (OFFLINE if found.offline else
                 KEEPER_GONE if extra and len(extra) == len(stay) else THERE)
    if len(stay) == 1 and not unsure:       # else there may be more, unlisted
        state = LAST_COPY
    if state or apart:
        # "Extra copy candidate" was said beside a copy that is not there now.
        changed["duplicate_locations"] = duplicate_copies.with_roles(stay)
        changed.update(removable_duplicate_paths=[], dup_reclaimable=0,
                       reclaimable_bytes=0, size=_format_size(size))
        return dict(changed, gone=state, actionability="missing") if state else changed
    return dict(changed, removable_duplicate_paths=[c["path"] for c in extra],
                dup_reclaimable=spare, size=_format_size(spare or size),
                reclaimable_bytes=min(spare, entity.get("reclaimable_bytes", 0) or 0))


def overlay(entity: dict, found: Presence | None) -> dict:
    """The display dict *entity*, corrected by what was found on disk."""
    if not found or found == Presence():
        return entity
    if found.state:
        return dict(entity, gone=found.state, actionability="missing",
                    saved_size=entity.get("size", ""), size="—", size_bytes=0,
                    reclaimable_bytes=0, dup_reclaimable=0, file_count=0, folder_count=0)
    if entity.get("duplicate_locations"):
        return _copies_left(entity, found)
    from app.models.risk import reclaimable_bytes
    from app.models.smart_entity import _format_size
    changed = dict(entity, gone_files=len(found.gone))
    files = [p for p in entity.get("removable_file_paths") or [] if p not in found.gone]
    size = min(found.left_bytes, int(entity.get("size_bytes", 0) or 0))
    return dict(changed, removable_file_paths=files, file_count=len(files),
                size_bytes=size, size=_format_size(size),
                reclaimable_bytes=reclaimable_bytes(
                    entity.get("risk"), size, age_boost=entity.get("age_boost", 0.0) or 0.0))
