"""Has a program been uninstalled since these results were made?

An uninstaller is another program, and it does not report back: it may be
cancelled, ask to restart, or go on working for minutes. So what is asked is
what it leaves: is the program still registered, and what is in its folder?

Only reads: Windows' list of apps, and names and sizes in the folder.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from typing import NamedTuple

from app.services import uninstall_lookup
from app.services.still_there import MISSING, OFFLINE, look


class Left(NamedTuple):
    """What is in a program's folder now. Nothing at all for one that is gone."""

    size: int = 0
    files: int = 0
    folders: int = 0
    there: bool = False


@dataclass(frozen=True)
class Program:
    """One program of the results, copied so that a thread may keep it."""

    path: str
    size: int                   # the whole folder, as the scan measured it
    command: str = ""           # its uninstaller, as Windows listed it then
    name: str = ""              # and the name it was listed under
    asked: bool = False         # Podbye opened its uninstaller or Settings for it
    own: str = ""               # the uninstaller in its folder Podbye started
    own_command: str = ""
    was_listed: bool = False    # by name only, when Settings were opened for it


def measure(folder: str) -> Left | None:
    """What is in *folder* now, links not followed. None when it cannot be told."""
    state = look(folder)
    if state == OFFLINE:
        return None
    if state == MISSING:
        return Left()
    size = files = folders = 0
    queue = [folder]
    while queue:
        try:
            with os.scandir(queue.pop()) as entries:
                for entry in entries:
                    if entry.is_symlink() or entry.is_junction():
                        files += 1
                    elif entry.is_dir(follow_symlinks=False):
                        folders += 1
                        queue.append(entry.path)
                    else:
                        files += 1
                        size += entry.stat(follow_symlinks=False).st_size
        except OSError:
            return None
    return Left(size, files, folders, True)


def _stem(name: str) -> str:
    """A name without its version: an update may register under the next one."""
    return "".join(ch for ch in name.lower() if ch.isalpha())


def _is_registered(program: Program, entries: list, match) -> bool:
    if match.entry or match.inside:
        return True
    stem = _stem(program.name)
    return any(e.command == program.command or (stem and _stem(e.name) == stem)
               for e in entries)


def _own_is_gone(program: Program) -> bool:
    from app.services.own_uninstaller import still_installed
    return not still_installed(program.own, program.own_command)


def uninstalled(program: Program, entries: list) -> Left | None:
    """What is left of *program* when it has been uninstalled, else None.

    *entries* is Windows' list as it is now. Every doubt is a None: a list that
    could not be read, a drive that is not there, a program that only lost its
    registration, or one that another version has taken the place of.
    """
    if not entries or look(program.path) == OFFLINE:
        return None
    match = uninstall_lookup.find_uninstaller(program.path, program.command, entries)
    if program.own:
        if match.entry or match.inside or not _own_is_gone(program):
            return None
    elif program.command:
        if _is_registered(program, entries, match):
            return None
    elif not (program.asked and program.was_listed) or match.listed:
        return None
    left = measure(program.path)
    if left is None or not left.there:
        return left
    # Its uninstaller was started from here and is done. How much it left says
    # nothing: most of a folder may be the user's own projects.
    if program.asked and (program.own or program.command):
        return left
    # Otherwise something has to have gone from the folder too. A registry
    # cleaner takes the entry, and the program works on.
    return left if left.size < program.size * 9 // 10 else None
