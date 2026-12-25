"""Do not traverse Windows junctions or symbolic links during scan/cleanup."""
from __future__ import annotations

import os
import stat


def is_link_stat(info) -> bool:
    """is_link_or_junction() for an lstat result the caller already holds.

    Symbolic links and junctions both carry name-surrogate reparse tags.
    """
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_reparse_tag", 0) & 0x20000000)


def is_link_or_junction(path: str, entry=None) -> bool:
    try:
        item = entry if entry is not None else os.path
        if entry is not None:
            if item.is_symlink() or (hasattr(item, "is_junction") and item.is_junction()):
                return True
            info = item.stat(follow_symlinks=False)
        else:
            if os.path.islink(path) or (hasattr(os.path, "isjunction") and os.path.isjunction(path)):
                return True
            info = os.lstat(path)
        # Name-surrogate tags redirect access (cloud placeholders do not).
        tag = getattr(info, "st_reparse_tag", 0)
        return bool(tag & 0x20000000)
    except FileNotFoundError:
        return False
    except OSError:
        return True  # unknown must never cause descent/deletion


def has_link_ancestor(path: str) -> bool:
    current = os.path.abspath(path)
    while True:
        if is_link_or_junction(current):
            return True
        parent = os.path.dirname(current)
        if parent == current:
            return False
        current = parent


def link_or_unreadable(path: str) -> str:
    """"link", "unreadable" or "": what stops a whole-folder operation on *path*.

    Both answers refuse the folder; they differ only in the reason a user is
    given. A part that cannot be read was reported as a link, which sent
    people looking for a link that was not there.
    """
    if not os.path.isdir(path):
        return ""
    def unreadable(error):
        raise error
    try:
        for root, dirs, files in os.walk(path, followlinks=False, onerror=unreadable):
            if any(is_link_or_junction(os.path.join(root, name)) for name in dirs + files):
                return "link"
    except OSError:
        return "unreadable"
    return ""


def contains_links(path: str) -> bool:
    """A whole-folder operation must not reach an unmeasured link subtree.

    True for a part that cannot be read, too: what cannot be seen cannot be
    shown to hold no links.
    """
    return bool(link_or_unreadable(path))
