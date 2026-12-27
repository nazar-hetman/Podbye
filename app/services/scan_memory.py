"""How much memory a scan needed at most, for the local diagnostics log.

Windows keeps the highest use of the whole run. When that rises, it is exact,
also for a peak between two looks. A later scan that needs less than an earlier
one doesn't raise it, so memory is looked at every second as well.
"""
from __future__ import annotations

import time

from PySide6.QtCore import QObject, QTimer

from app import diagnostics

try:
    import psutil
except Exception:       # pragma: no cover - only when psutil is not installed
    psutil = None

EVERY_MS = 1000
GB = 1024 ** 3          # as Task Manager counts


def _read():
    """(in memory now, its highest this run, committed now, its highest), in bytes."""
    info = psutil.Process().memory_info()
    return info.rss, info.peak_wset, info.pagefile, info.peak_pagefile


class ScanMemory(QObject):
    """Looks at Podbye's memory from the start of a scan to its end."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._timer = QTimer(self)
        self._timer.setInterval(EVERY_MS)
        self._timer.timeout.connect(self._look)
        self._running = False

    def started(self, stage: str) -> None:
        self._timer.stop()
        self._running = False
        if psutil is None or not diagnostics.is_recording():
            return
        try:
            self._last = _read()
        except Exception:       # a measurement never gets in the way of a scan
            return
        self._running = True
        self._began, self._before = time.monotonic(), self._last[0]
        self._stage, self._stages, self._committed = stage, {stage: self._last[0]}, self._last[2]
        self._timer.start()

    def _look(self) -> None:
        if not self._running:
            return
        try:
            now = _read()
        except Exception:
            return
        used, highest, committed, most_committed = now
        used = highest if highest > self._last[1] else used
        committed = most_committed if most_committed > self._last[3] else committed
        self._stages[self._stage] = max(self._stages.get(self._stage, 0), used)
        self._committed = max(self._committed, committed)
        self._last = now

    def stage(self, name: str) -> None:
        """What was used up to now belongs to the stage before this one."""
        self._look()
        self._stage = name

    def ended(self, how: str, files: int) -> None:
        if not self._running:
            return
        self._look()
        self._running = False
        self._timer.stop()
        minutes, seconds = divmod(round(time.monotonic() - self._began), 60)
        diagnostics.record_scan(
            f"{how} after {minutes} min {seconds} s, {files:,} files and folders\n"
            f"peak memory {max(self._stages.values()) / GB:.2f} GB "
            f"(committed {self._committed / GB:.2f} GB), {self._before / GB:.2f} GB before the scan\n"
            + "by stage: " + ", ".join(f"{name} {used / GB:.2f} GB"
                                       for name, used in self._stages.items()))
