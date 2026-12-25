"""Where the window stood still. Off unless PODBYE_STALL_LOG names a file.

A timer on the UI thread beats every 20 ms. While a beat is late, another
thread notes what the UI thread is doing; once it is back, one line says for
how long it was gone and where it spent that time. Only function names and line
numbers are written, never a path of the user's.
"""
from __future__ import annotations

import os
import sys
import threading
import time
from collections import Counter

BEAT_MS = 20
STALL_S = 0.1


class StallLog:
    def __init__(self, target: str, stall_s: float = STALL_S):
        from PySide6.QtCore import QTimer
        self._target, self._stall = target, stall_s
        self._ui = threading.get_ident()
        self._last = time.perf_counter()
        self._places: Counter = Counter()
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self.stalls: list = []
        self._timer = QTimer()
        self._timer.setInterval(BEAT_MS)
        self._timer.timeout.connect(self._beat)
        self._timer.start()
        threading.Thread(target=self._watch, name="stall-log", daemon=True).start()
        self._write("started")

    def stop(self):
        self._timer.stop()
        self._stop.set()

    def _beat(self):
        now = time.perf_counter()
        late = now - self._last - BEAT_MS / 1000
        with self._lock:
            self._last = now
            places, self._places = self._places, Counter()
        if late >= self._stall:
            where = places.most_common(1)[0][0] if places else "?"
            self.stalls.append((late, where))
            self._write(f"{late * 1000:6.0f} ms  {where}")

    def _watch(self):
        while not self._stop.wait(BEAT_MS / 1000):
            if time.perf_counter() - self._last < self._stall / 2:
                continue
            frame = sys._current_frames().get(self._ui)
            where = self._place(frame)
            with self._lock:
                self._places[where] += 1

    @staticmethod
    def _place(frame) -> str:
        """The app's own calls, innermost first."""
        calls = []
        while frame is not None and len(calls) < 6:
            code = frame.f_code
            if "app" in code.co_filename.replace("\\", "/").split("/"):
                name = os.path.basename(code.co_filename)
                if name not in ("main.py", "stall_log.py") or code.co_name not in ("main", "_beat"):
                    calls.append(f"{name}:{frame.f_lineno} {code.co_name}")
            frame = frame.f_back
        return " < ".join(calls) or "Qt"

    def _write(self, line: str):
        if not self._target:
            return
        try:
            with open(self._target, "a", encoding="utf-8") as f:
                f.write(time.strftime("%H:%M:%S ") + line + "\n")
        except OSError:
            self._target = ""


def start_if_asked():
    """The log, when PODBYE_STALL_LOG is set. Keep the reference."""
    target = os.environ.get("PODBYE_STALL_LOG", "")
    return StallLog(target) if target else None
