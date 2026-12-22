"""What is actually inside a folder, in one line a model can use.

"Ask AI" sends a name, a path and a total. "Detailed look" adds this: the
largest subfolders and the file types that take the space. Run it off the UI
thread; it reads the disk until it finishes or the budget runs out.
"""
from __future__ import annotations

import os
import time

SAMPLE_BUDGET_MS = 6000
MAX_FOLDERS = 10
MAX_TYPES = 8
_CHECK_EVERY = 256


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
    folders: dict[str, int] = {}
    types: dict[str, int] = {}
    partial = False
    seen = 0

    def finished() -> bool:
        return (time.perf_counter() > deadline
                or (should_stop is not None and should_stop()))

    # Breadth first, so a walk that is cut short has still been everywhere
    # near the top instead of deep inside whichever folder came last.
    queue = [(root, "")]
    index = 0
    while index < len(queue) and not partial:
        folder, top = queue[index]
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
                        queue.append((entry.path, top or entry.name))
                        continue
                    size = entry.stat(follow_symlinks=False).st_size
                except OSError:
                    continue
                if top:
                    folders[top] += size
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
    if largest := top_of(folders, MAX_FOLDERS):
        parts.append(f"largest subfolders: {largest}")
    if by_type := top_of(types, MAX_TYPES):
        parts.append(f"file types by size: {by_type}")
    if not parts:
        return ""
    scope = ("Partial sample of the contents (not everything was measured)"
             if partial else "Measured contents")
    return f"{scope}: " + "; ".join(parts) + "."
