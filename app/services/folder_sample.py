"""What is actually inside a folder, in one line a model can use.

The quick analysis sends a name, a path, a total and up to eight names from
inside. The detailed one adds this: the largest subfolders and the file types
that take the space. Run it off the UI thread; it reads the disk until it
finishes or the budget runs out.

No dates. They say when files changed, and models read them as proof that a
folder is in use.
"""
from __future__ import annotations

import os
import time

SAMPLE_BUDGET_MS = 6000
MAX_FOLDERS = 10
MAX_TYPES = 8
_CHECK_EVERY = 256
# A folder that holds only one other folder says nothing at its own level:
# gstreamer is gstreamer/1.0/msvc_x86_64/{bin,lib,...}.
MAX_DESCENT = 8
# One subfolder with this much of the size is broken down as well.
DOMINANT = 0.6


def descend(root: str, skip=()) -> str:
    """The first folder at or under *root* that holds more than one thing.

    *skip* names folders to pass over, as normalised paths: findings with a row
    of their own are not part of what is being described.
    """
    for _ in range(MAX_DESCENT):
        inner = ""
        try:
            with os.scandir(root) as entries:
                for entry in entries:
                    if skip and entry.path.replace("\\", "/").lower() in skip:
                        continue
                    if (inner or entry.is_symlink() or entry.is_junction()
                            or not entry.is_dir(follow_symlinks=False)):
                        return root
                    inner = entry.path
        except OSError:
            return root
        if not inner:
            return root
        root = inner
    return root


def sample_folder(root: str, budget_ms: int = SAMPLE_BUDGET_MS,
                  should_stop=None) -> str:
    """Largest subfolders and file types under *root*, or "" for nothing.

    Links and junctions are not followed: what they point at is not in this
    folder. A walk that ran out of time says so, so the figures are never
    presented as the whole.
    """
    if not root or not os.path.isdir(root):
        return ""
    deadline = time.perf_counter() + budget_ms / 1000
    asked, root = root, descend(root)
    folders: dict[str, int] = {}
    inner: dict[str, dict[str, int]] = {}
    types: dict[str, int] = {}
    partial = False
    seen = total = 0

    def finished() -> bool:
        return (time.perf_counter() > deadline
                or (should_stop is not None and should_stop()))

    # Breadth first, so a walk that is cut short has still been everywhere
    # near the top instead of deep inside whichever folder came last.
    queue = [(root, "", "")]
    index = 0
    while index < len(queue) and not partial:
        folder, top, second = queue[index]
        index += 1
        if finished():
            partial = True
            break
        try:
            entries = os.scandir(folder)
        except OSError:
            continue
        with entries:
            for entry in entries:
                try:
                    if entry.is_symlink() or entry.is_junction():
                        continue
                    if entry.is_dir(follow_symlinks=False):
                        folders.setdefault(top or entry.name, 0)
                        queue.append((entry.path, top or entry.name,
                                      second or (entry.name if top else "")))
                        continue
                    info = entry.stat(follow_symlinks=False)
                except OSError:
                    continue
                size = info.st_size
                total += size
                if top:
                    folders[top] += size
                if second:
                    below = inner.setdefault(top, {})
                    below[second] = below.get(second, 0) + size
                kind = os.path.splitext(entry.name)[1].lower() or "no extension"
                types[kind] = types.get(kind, 0) + size
                seen += 1
                if seen % _CHECK_EVERY == 0 and finished():
                    partial = True
                    break

    from app.models.finding import _format_size

    def top_of(sizes: dict, limit: int) -> str:
        ranked = sorted(sizes.items(), key=lambda item: -item[1])[:limit]
        return ", ".join(f"{name} ({_format_size(size)})"
                         for name, size in ranked if size > 0)

    parts = []
    if root != asked:
        parts.append(f"everything is inside {os.path.relpath(root, asked)}")
    if largest := top_of(folders, MAX_FOLDERS):
        parts.append(f"largest subfolders: {largest}")
        biggest = max(folders, key=folders.get)
        if folders[biggest] >= DOMINANT * total and inner.get(biggest):
            parts.append(f"inside {biggest}: {top_of(inner[biggest], MAX_FOLDERS)}")
    if by_type := top_of(types, MAX_TYPES):
        parts.append(f"file types by size: {by_type}")
    if not total:
        return ""
    scope = ("Partial sample of the contents (not everything was measured)"
             if partial else "Measured contents")
    return f"{scope}: " + "; ".join(parts) + "."
