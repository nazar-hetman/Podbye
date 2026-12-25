"""What a duplicate comparison writes in the operator feed.

A comparison looks at thousands of files, the feed keeps a thousand lines, and
the scan's own lines have to stay in it. So a file gets a line only when it is
the first one in a new top-level folder, or when nothing was said for a while.
"""
from __future__ import annotations

import os
import time

from app.i18n import tr
from app.models.finding import _format_size

_SAY_EVERY = 3.0           # seconds between lines about files
_NEW_FOLDER_AFTER = 1.0    # sooner for a new folder, but not for each of hundreds
_PATH_CHARS = 56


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
    """Called from the comparison's thread; *say* is its log_line signal."""

    def __init__(self, say, clock=time.monotonic):
        self._say, self._clock = say, clock
        self._begin(1)

    def _begin(self, step: int):
        self._step = step
        self._seen: set = set()
        self._last = float("-inf")

    def _line(self, *parts):
        self._say("[dedup] " + " · ".join(part for part in parts if part))

    def started(self, files: int):
        self._line(tr("Comparing in 2 steps"), tr("files to compare: {n:,}", n=files))

    def off(self):
        self._line(tr("Skipped (by setting)"))

    def reading(self, now):
        """The file *now* (a Progress) is at. Mostly says nothing."""
        folder, at = _top_folder(now.drive, now.path), self._clock()
        if at - self._last < (_SAY_EVERY if folder in self._seen else _NEW_FOLDER_AFTER):
            return
        self._seen.add(folder)
        self._last = at
        parts = [tr("Step {n} of 2", n=self._step),
                 tr("file {n:,} of {total:,}", n=min(now.files + 1, now.total_files),
                    total=now.total_files)]
        if self._step == 2:
            parts += [tr("{done} of {total} read", done=_format_size(now.bytes_read),
                         total=_format_size(now.total_bytes)),
                      time_left(now.seconds_left)]
        self._line(*parts, shorten_middle(now.path.replace("/", os.sep)))

    def ends_compared(self, alike: list):
        """The first step is over; *alike* are the files each set still holds."""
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
        if self._step == 2:
            self._line(tr("Step {n} of 2 finished", n=2),
                       tr("duplicate groups: {n:,}", n=len(groups)),
                       tr("reclaimable: {size}", size=_format_size(
                           sum(group.dup_reclaimable for group in groups))))
