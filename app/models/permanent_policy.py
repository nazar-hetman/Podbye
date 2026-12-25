"""What every question about a permanent deletion shows, and when it needs a tick.

There is one dialog for it, PermanentCleanupDialog, whichever screen it was
opened from, and it takes both from here. Nothing here decides what may be
deleted: the cleanup engine's planner did that before, and its worker checks
each item again after the button.

The tick is needed for what Podbye rates Review, for the user's own kinds of
item, and for an Optional item with documents, media or databases in the part
that would go. Not for an extra copy of a duplicate, since one copy stays, nor
for folders that tools make again, such as node_modules.
"""
from __future__ import annotations

import os
import stat
from dataclasses import dataclass, field

from app.i18n import tr
from app.models import bottom_line
from app.models.deletion_scope import (
    covered_paths, excluded_paths, file_paths_of, is_folder_backed)
from app.models.detail_actions import _GENERATED_TYPES
from app.models.finding import _DB_EXTS, _DOC_EXTS, _MEDIA_EXTS
from app.models.risk import normalize_risk
from app.services.cleanup_engine import SCOPE_REASONS
from app.services.keep_list import kept_inside
from app.services.path_safety import is_link_or_junction

_NAMED = 4      # items whose reason to keep is spelled out before "+n more"
_PERSONAL_EXTS = _DB_EXTS | _DOC_EXTS | _MEDIA_EXTS
# English source text, translated where it is shown.
KEPT = "You excluded it from cleanup"
LISTED = "Listed as a separate item"


@dataclass(frozen=True)
class Remaining:
    """Something under a selected folder that would not be deleted."""
    path: str
    files: int
    size: int
    known: bool = True      # False when part of it could not be measured
    reason: str = ""        # English source text


def _key(path: str) -> str:
    return os.path.abspath(path).replace("\\", "/").rstrip("/").lower()


def _measure(path: str, should_stop) -> tuple[int, int, bool]:
    """(files, bytes, whether all of it could be read). Follows no link."""
    if is_link_or_junction(path):
        return 0, 0, True
    try:
        info = os.lstat(path)
    except OSError:
        return 0, 0, False
    if not stat.S_ISDIR(info.st_mode):
        return 1, info.st_size, True
    files = size = 0
    errors = []
    for root, _dirs, names in os.walk(path, onerror=errors.append):
        for name in names:
            if should_stop():
                return files, size, False
            try:
                size += os.lstat(os.path.join(root, name)).st_size
                files += 1
            except OSError as error:
                errors.append(error)
    return files, size, not errors


def remaining(roots, going, reasons: dict, should_stop=lambda: False) -> list[Remaining]:
    """What stays on disk under *roots* once *going* has been deleted.

    Read from the disk as everything *going* does not cover, rather than put
    together from the reasons to keep something: what was forgotten there would
    be missing here, on the page that promises it stays. Empty unless part of a
    root goes and part of it stays.
    """
    gone = {_key(path) for path in going}
    reasons = {_key(path): why for path, why in reasons.items()}
    above, cut = set(), set()       # folders that hold something that goes, or either
    for found, keys in ((above, gone), (cut, gone | set(reasons))):
        for key in keys:
            while (key := key.rpartition("/")[0]) and key not in found:
                found.add(key)
    if not any(key not in gone and key in above for key in map(_key, roots)):
        return []
    stays = {}

    def visit(path):
        key = _key(path)
        if key in gone or key in stays or should_stop():
            return
        if key in cut and key not in reasons and not is_link_or_junction(path):
            try:
                children = os.listdir(path)
            except OSError:
                children = None
            if children is not None:
                for name in children:
                    visit(os.path.join(path, name))
                return
        why = reasons.get(key) or (SCOPE_REASONS["link"] if is_link_or_junction(path) else "")
        stays[key] = Remaining(os.path.normpath(path), *_measure(path, should_stop), why)

    for root in roots:
        visit(root)
    return sorted(stays.values(), key=lambda left: (-left.size, left.path))


@dataclass(frozen=True)
class Sides:
    """Both sides of a permanent deletion, as the question shows them."""
    remaining: list = field(default_factory=list)   # Remaining, largest first
    personal: dict = field(default_factory=dict)    # target -> a personal file in it


def look(targets, items: list, result, should_stop=lambda: False, *,
         follow_up=False) -> Sides | None:
    """Read from the disk what the question about *targets* has to show.

    *result* is the engine's, from the plan or from the cleanup that left
    *targets*; it has the reason for whatever else was refused. In a *follow_up*
    only the folders the targets are part of matter, as the cleanup has reported
    the rest. None when stopped: half a list of what stays would be a false one.
    """
    reasons = {}
    for paths, why in ((result.skipped_not_recyclable, ""), (result.failed, ""),
                       (result.skipped_protected, ""), (result.skipped_kept, KEPT),
                       (result.skipped_cloud, "Cloud-synced")):
        for path in paths:
            if path not in targets:
                reasons[_key(path)] = why or result.errors_by_path.get(path, "")
    # A part is refused whole for a file in it that changed, and says so itself.
    for path in result.failed:
        above = _key(path)
        while above := above.rpartition("/")[0]:
            if reasons.get(above) == "":
                reasons[above] = result.errors_by_path.get(path, "")

    covered = covered_paths(items, targets)
    roots = []
    for item, going in zip(items, covered):
        if follow_up and not going:
            continue
        if not is_folder_backed(item):
            roots += (item.get("removable_duplicate_paths") or []
                      if item.get("entity_type") == "duplicate_group" else file_paths_of(item))
        elif root := item.get("path"):
            roots.append(root)
            reasons.update(dict.fromkeys(excluded_paths(item), LISTED))
            reasons.update(dict.fromkeys(kept_inside(root), KEPT))
    left = remaining(roots, targets, reasons, should_stop)
    personal = {}
    for item, going in zip(items, covered):
        if _asks_about_files(item):
            for path in going:
                if path not in personal and (mine := _personal_file(path, should_stop)):
                    personal[path] = mine
    return None if should_stop() else Sides(left, personal)


def _asks_about_files(item: dict) -> bool:
    """Whether what is in *item* decides, rather than its rating or its kind."""
    return (normalize_risk(item.get("risk", "Review")) == "Optional"
            and item.get("entity_type") not in _GENERATED_TYPES | {"duplicate_group"})


def _personal_file(path: str, should_stop) -> str:
    """A document, picture, recording or database at or under *path*, or ""."""
    def mine(name):
        return os.path.splitext(name)[1].lower() in _PERSONAL_EXTS

    if not os.path.isdir(path):
        return path if mine(path) else ""
    for root, _dirs, names in os.walk(path):
        for name in names:
            if should_stop():
                return ""
            if mine(name):
                return os.path.join(root, name)
    return ""


def advice(targets: dict, items: list, personal: dict | None = None) -> str:
    """Which of *targets* Podbye advises keeping and why, or "".

    *personal* names, for a target that holds any, one file of the user's own:
    an Optional folder's rating says nothing about that file. The dialog asks
    for the tick exactly when this returns something.
    """
    def keep_advice(item, path):
        why = bottom_line.keep_advice(item, path)
        mine = (personal or {}).get(path)
        if why or not mine or not _asks_about_files(item):
            return why
        return bottom_line.keep_advice({**item, "is_dir": False}, mine)

    chosen, keep = 0, {}
    for index, (item, paths) in enumerate(zip(items, covered_paths(items, targets))):
        chosen += bool(paths)
        why = next(filter(None, (keep_advice(item, path) for path in paths)), "")
        if why:
            keep[index] = (item.get("name") or paths[0], why)
    if not keep:
        return ""
    if chosen == 1:
        return tr("Podbye advises keeping this.") + "\n" + keep.popitem()[1][1]
    head = (tr("Podbye advises keeping all of these.") if len(keep) == chosen else
            tr("Podbye advises keeping {n} of these {total} items.", n=len(keep), total=chosen))
    lines = [f"• {name}: {why}" for name, why in list(keep.values())[:_NAMED]]
    if len(keep) > _NAMED:
        lines.append(tr("+{n} more", n=len(keep) - _NAMED))
    return "\n".join([head, *lines])
