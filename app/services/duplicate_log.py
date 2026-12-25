"""What a duplicate comparison writes in the operator feed.

A comparison looks at thousands of files, the feed keeps a thousand lines, and
the scan's own lines have to stay in it. So a file gets a line only when it is
the first one in a new top-level folder, or when nothing was said for a while.
Copies mostly share a name, and a line for each of them reads as the same line
again and again: they get one, which counts them.
"""
from __future__ import annotations

import os
import time
from dataclasses import replace

from app.i18n import tr
from app.models.finding import _format_size

_SAY_EVERY = 3.0           # seconds between lines about files
_NEW_FOLDER_AFTER = 1.0    # sooner for a new folder, but not for each of hundreds
_PATH_CHARS = 56
_FOLDER_CHARS = 40


def shorten_middle(path: str, limit: int = _PATH_CHARS) -> str:
    """*path* in at most *limit* characters: the drive and the file name stay."""
    if len(path) <= limit:
        return path
    tail = (limit - 1) * 2 // 3
    return f"{path[:limit - 1 - tail]}…{path[-tail:]}"


def time_left(seconds: int | None) -> str:
    if seconds is None:
        return ""
    if seconds < 60:
        return tr("less than a minute left")
    minutes = round(seconds / 60)
    if minutes < 90:
        return tr("about {n} min left", n=minutes)
    return tr("about {n} h left", n=round(minutes / 60))


def _top_folder(drive: str, path: str) -> tuple[str, str]:
    inside = path.replace("/", "\\")
    root = drive.replace("/", "\\").rstrip("\\")
    if inside.lower().startswith(root.lower()):
        inside = inside[len(root):]
    folders = inside.strip("\\").split("\\")[:-1]
    return root.lower(), folders[0].lower() if folders else ""


class ComparisonLog:
    """Called from the comparison's thread; *say* is its log_line signal.

    *instead* gets (a line said before, what it should say now).
    """

    def __init__(self, say, instead=None, clock=time.monotonic):
        self._say, self._instead, self._clock = say, instead, clock
        self._begin(1)

    def _begin(self, step: int):
        self._step = step
        self._seen: set = set()
        self._last = float("-inf")
        # The file name the last line is about, what was read under it since, and
        # the line itself.
        self._name = self._said = ""
        self._count = 0
        self._folders: dict = {}
        self._at = None

    def _line(self, *parts):
        self._say("[dedup] " + " · ".join(part for part in parts if part))

    def started(self, files: int):
        self._line(tr("Comparing in 2 steps"), tr("files to compare: {n:,}", n=files))

    def off(self):
        self._line(tr("Skipped (by setting)"))

    def reading(self, now):
        """The file *now* (a Progress) is at. Mostly says nothing."""
        name = os.path.basename(now.path)
        same = bool(self._said) and name.lower() == self._name.lower()
        if same and now.path != self._at.path:
            self._count += 1
            self._add_folder(now.path)
            self._at = replace(now)
        folder, at = _top_folder(now.drive, now.path), self._clock()
        if at - self._last < (_SAY_EVERY if folder in self._seen else _NEW_FOLDER_AFTER):
            return
        self._seen.add(folder)
        self._last = at
        if same:
            self._at = replace(now)
            self._say_anew()
            return
        self._say_anew()                # with what came after it was last said
        self._name, self._count, self._at = name, 1, replace(now)
        self._folders = {}
        self._add_folder(now.path)
        self._said = self._text()
        self._say(self._said)

    def _add_folder(self, path: str):
        """Keep, for each drive, the deepest folder that holds what was read."""
        drive, folder = os.path.splitdrive(path)[0].upper(), os.path.dirname(path)
        known = self._folders.get(drive)
        self._folders[drive] = os.path.commonpath([known, folder]) if known else folder

    def _say_anew(self):
        """Bring the last line about a file up to date, in its place."""
        before, self._said = self._said, self._text() if self._said else ""
        if before != self._said:
            (self._instead or (lambda _old, new: self._say(new)))(before, self._said)

    def _text(self) -> str:
        if self._count == 1:
            what = shorten_middle(self._at.path.replace("/", os.sep))
        else:
            folders = [folder.replace("/", os.sep) for folder in self._folders.values()]
            many = {"n": self._count,
                    "folder": shorten_middle(" + ".join(folders), _FOLDER_CHARS)}
            what = f"{self._name} " + (
                tr("×{n:,} copies in {folder}", **many) if self._step == 2
                else tr("×{n:,} files in {folder}", **many))
        return "[dedup] " + " · ".join([*self._where(self._at), what])

    def _where(self, now) -> list:
        parts = [tr("Step {n} of 2", n=self._step),
                 tr("file {n:,} of {total:,}", n=min(now.files + 1, now.total_files),
                    total=now.total_files)]
        if self._step == 2:
            parts += [tr("{done} of {total} read", done=_format_size(now.bytes_read),
                         total=_format_size(now.total_bytes)),
                      time_left(now.seconds_left)]
        return [part for part in parts if part]

    def ends_compared(self, alike: list):
        """The first step is over; *alike* are the files each set still holds."""
        self._say_anew()
        if not alike:
            self._line(tr("Step {n} of 2 finished", n=1), tr("no candidates left"))
            return
        self._line(tr("Step {n} of 2 finished", n=1),
                   tr("candidates left: {n:,}", n=sum(map(len, alike))),
                   tr("possible groups: {n:,}", n=len(alike)),
                   tr("up to {size} reclaimable", size=_format_size(
                       sum(ff.size_bytes for files in alike for ff in files[1:]))))
        self._begin(2)

    def finished(self, groups: list):
        """Everything was read. Nothing to add if the first step settled it."""
        self._say_anew()
        if self._step == 2:
            self._line(tr("Step {n} of 2 finished", n=2),
                       tr("duplicate groups: {n:,}", n=len(groups)),
                       tr("reclaimable: {size}", size=_format_size(
                           sum(group.dup_reclaimable for group in groups))))
