"""What deleting a whole folder would have to leave, and what the scan only measured.

The cleanup engine refuses a folder outright when it holds a link or anything
named like a Windows folder, and it removes no file that was not checked. Both
are right, and both would stop most folders of projects: an environment links to
its packages, a library has a folder called "windows", and a scan measures .git
without listing it. So this looks first. What the engine refuses is named, to be
carved around, and the files in .git are recorded, so that they go with the
project they belong to. It removes nothing and approves nothing: the engine
checks every file again, twice.
"""
from __future__ import annotations

import os
import threading
from dataclasses import dataclass, field

from PySide6.QtCore import QObject, Signal

from app.services.cleanup_engine import observe_cleanup_files, protected_by_name
from app.services.path_safety import is_link_or_junction
from app.services.scanner import _VCS_DIRS

LINK, SYSTEM_NAME, UNREADABLE, CHANGED = "link", "system_name", "unreadable", "changed"


def norm(path: str) -> str:
    return (path or "").replace("\\", "/").rstrip("/").lower()


@dataclass(frozen=True)
class Look:
    left: dict = field(default_factory=dict)    # path -> (why, bytes)
    history: tuple = ()                         # the files in .git, as they are now
    cancelled: bool = False


def _out_of_reach(path: str) -> bool:
    """Listed by Windows, but too long a path to open. One of these would stop
    the whole cleanup, so the folder it is in stays."""
    return len(path) >= 248 and not os.path.lexists(path)


def _bytes_in(path: str, should_stop) -> int:
    try:
        total = os.lstat(path).st_size if not os.path.isdir(path) else 0
    except OSError:
        return 0
    for root, _dirs, files in os.walk(path, followlinks=False):
        if should_stop():
            break
        for name in files:
            try:
                total += os.lstat(os.path.join(root, name)).st_size
            except OSError:
                pass
    return total


def look(root: str, stays=(), findings=(), should_stop=lambda: False, progress=None) -> Look:
    """Walk *root*, except what already *stays*. *findings* are the scan's."""
    top = norm(root) + "/"
    measured = {norm(f.path): (f.undescended_files, f.undescended_bytes) for f in findings
                if getattr(f, "undescended_files", 0) and norm(f.path).startswith(top)}
    stays = {norm(path) for path in stays}
    left, stores, seen = {}, [], 0
    pending = [(os.path.normpath(root), False)]
    while pending:
        folder, in_store = pending.pop()
        if should_stop():
            return Look(cancelled=True)
        try:
            with os.scandir(folder) as listing:
                entries = list(listing)
        except OSError:
            left[folder] = (UNREADABLE, 0)
            continue
        if any(_out_of_reach(entry.path) for entry in entries):
            left[folder] = (UNREADABLE, _bytes_in(folder, should_stop))
            continue
        for entry in entries:
            if should_stop():
                return Look(cancelled=True)
            seen += 1
            if progress is not None and seen % 2000 == 0:
                progress(seen)
            if stays and norm(entry.path) in stays:
                continue
            if is_link_or_junction(entry.path, entry):
                left[entry.path] = (LINK, 0)
            elif protected_by_name(entry.path):
                left[entry.path] = (SYSTEM_NAME, _bytes_in(entry.path, should_stop))
            elif entry.is_dir(follow_symlinks=False):
                store = not in_store and entry.name.lower() in _VCS_DIRS
                if store:
                    stores.append(entry.path)
                pending.append((entry.path, in_store or store))

    history = []
    for store in stores:
        if should_stop():
            return Look(cancelled=True)
        known = measured.get(norm(store))
        _, files = observe_cleanup_files(store, should_stop)
        if files and known == (len(files), sum(f.size for f in files)):
            history.extend(files)
            continue
        if not files and known is None and not _bytes_in(store, should_stop):
            continue                        # nothing in it: nothing to check
        # Newer than the scan, or not to be read: work nobody has looked at.
        size = known[1] if known else 0
        left = {path: why for path, why in left.items()
                if not norm(path).startswith(norm(store) + "/")}
        left[store] = (CHANGED, size)
    if progress is not None:
        progress(seen)
    return Look(left, tuple(history), should_stop())


class Seen:
    """The scan's findings, and then *more*, without copying either."""

    def __init__(self, findings, more):
        self._both = (findings or (), more)

    def __iter__(self):
        for part in self._both:
            yield from part


class LookWorker(QObject):
    """look() on a thread no widget owns, as ScopeCaptureWorker is."""
    progress = Signal(int)
    looked = Signal(object)

    def __init__(self, *args):
        super().__init__()
        self._args = args
        self._cancel = False
        self._thread = threading.Thread(target=self._run, name="podbye-folder-look", daemon=True)

    def start(self):
        self._thread.start()

    def cancel(self):
        self._cancel = True

    requestInterruption = cancel

    def isRunning(self) -> bool:
        return self._thread.is_alive()

    def wait(self, timeout_ms: int | None = None) -> bool:
        if self._thread.ident is not None:
            self._thread.join(None if timeout_ms is None else timeout_ms / 1000)
        return not self.isRunning()

    def _emit(self, signal, value):
        try:
            signal.emit(value)
        except RuntimeError:
            pass                            # the question is closed

    def _run(self):
        try:
            found = look(*self._args, lambda: self._cancel,
                         lambda n: self._emit(self.progress, n))
        except Exception:
            found = None                    # the question then can't be agreed to
        self._emit(self.looked, found)
