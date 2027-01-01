"""Notice that a program of the results was uninstalled, and settle the account.

Looks when Podbye's window is activated, when results are opened, and every few
seconds for a while after Podbye itself has started an uninstaller or opened
Windows' list of apps. The looking is done on a thread. A program counts as
uninstalled after two looks that found the same, since an uninstaller that is
still at work finds less each time.
"""
from __future__ import annotations

import threading
import time
from dataclasses import replace

from PySide6.QtCore import QObject, QTimer, Signal

from app.models.finding_case import PROGRAM_TYPES
from app.services import program_check, uninstall_lookup
from app.services.program_check import Left, Program

AGAIN_MS = 4000             # between looks while something is expected
EXPECT_S = 30 * 60          # how long an uninstaller is waited for
NOT_SOONER_S = 5.0          # between looks nobody is waiting for


def _norm(path: str) -> str:
    return (path or "").replace("\\", "/").rstrip("/").lower()


class ProgramWatch(QObject):
    # {"path", "name", "category", "risk", "freed", "left": Left, "rest": the
    # finding that what is left makes, or None}
    removed = Signal(object)
    _looked = Signal(object, object, object, object)

    def __init__(self, scan_state, parent=None):
        super().__init__(parent)
        self._state = scan_state
        self._expected: dict[str, tuple[float, Program]] = {}
        # What Windows listed for a folder when it was last looked at.
        self._listed: dict[str, tuple[str, str]] = {}
        self._before: dict[str, Left] = {}
        self._busy = False
        self._last = 0.0
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(lambda: self.look(waited=True))
        self._looked.connect(self._on_looked)

    def expect(self, entity: dict):
        """Podbye has just opened the way out for the program *entity*."""
        path = entity.get("path", "")
        if not path or entity.get("entity_type") not in PROGRAM_TYPES:
            return
        own = entity.get("own_uninstaller", "") if entity.get("own_command") else ""
        self._expected[_norm(path)] = (time.monotonic() + EXPECT_S, Program(
            path, 0, entity.get("uninstall_string") or "", entity.get("uninstall_name") or "",
            asked=True, own=own, own_command=entity.get("own_command") or "",
            was_listed=bool(entity.get("listed_in_windows"))))
        self._timer.start(AGAIN_MS)

    def _programs(self) -> list[Program]:
        """The programs that could turn out to be gone, with what is known of each."""
        from app.models.risk import normalize_risk
        now = time.monotonic()
        self._expected = {k: v for k, v in self._expected.items() if v[0] > now}
        found = []
        for entity in self._state.entities:
            if (entity.entity_type not in PROGRAM_TYPES or entity.uninstalled_at
                    or normalize_risk(entity.risk) == "Protected"):
                continue
            key = _norm(entity.path)
            size = entity.size_bytes + entity.contained_bytes
            command, name = self._listed.get(key, (entity.uninstall_string, ""))
            if key in self._expected:
                asked = self._expected[key][1]
                found.append(replace(asked, size=size, command=asked.command or command,
                                     name=asked.name or name))
            else:
                found.append(Program(entity.path, size, command, name))
        return found

    def look(self, *, waited: bool = False):
        """Look once, off the UI thread. Does nothing while a scan is running."""
        if (self._busy or self._state is None or self._state.is_running
                or (not waited and time.monotonic() - self._last < NOT_SOONER_S)):
            return
        programs = self._programs()
        if not programs:
            return
        self._busy, self._last = True, time.monotonic()
        threading.Thread(target=self._look, daemon=True, name="program-watch", args=(
            self._state.session_context, programs, dict(self._before))).start()

    def _look(self, context, programs: list, before: dict):
        listed, seen, gone = {}, {}, []
        try:
            entries = uninstall_lookup.read_now()
            for program in programs:
                key = _norm(program.path)
                match = uninstall_lookup.find_uninstaller(program.path, program.command, entries)
                if match.entry:
                    listed[key] = match.entry.command, match.entry.name
                    continue
                left = program_check.uninstalled(program, entries)
                if left is None:
                    continue
                seen[key] = left
                if before.get(key) == left:
                    # A scan of whole drives holds millions of rows; not for
                    # the UI thread.
                    gone.append((program.path, left,
                                 self._state.prepare_removal({program.path})))
        except Exception:           # never a reason to stop working
            listed, seen, gone = {}, {}, []
        try:
            self._looked.emit(context, listed, seen, gone)
        except RuntimeError:
            pass                    # the window closed while this was looking

    def _on_looked(self, context, listed: dict, seen: dict, gone: list):
        self._busy = False
        if context != self._state.session_context:
            self._before = {}
            return
        self._listed.update(listed)
        self._before = seen
        for path, left, prepared in gone:
            self._settle(path, left, prepared)
        if self._before or self._expected:
            self._timer.start(AGAIN_MS)

    def _settle(self, path: str, left: Left, prepared):
        from app.state.session_store import save_uninstall_record
        key, at = _norm(path), time.time()
        taken = self._state.program_removed(path, left, at, prepared=prepared)
        self._before.pop(key, None)
        asked = self._expected.pop(key, None)
        self._listed.pop(key, None)
        if taken is None:
            return
        row = {**taken, "freed": max(0, taken["size"] - left.size), "left": left}
        # A package stays where it was kept, so it does not tell later whether
        # the program is back.
        own = "" if asked is None or asked[1].own.lower().endswith(".msi") else asked[1].own
        row["saved"] = save_uninstall_record(
            self._state.session_id, row["path"], row["name"], row["freed"],
            tuple(left), category=row["category"], risk=row["risk"], at=at,
            own_uninstaller=own)
        forget_programs()
        self.removed.emit(row)


def forget_programs():
    """Read everything about installed programs again when it is next asked for.

    The registry snapshot is obvious; the presence evidence (Start Menu,
    installed folders, PATH, processes) matters just as much. Without clearing
    it a re-scan still reports the app as installed and says to keep the very
    leftovers of what was just uninstalled.
    """
    from app.services import app_presence
    from app.services.entity_detector import invalidate_installed_programs_cache
    invalidate_installed_programs_cache()
    uninstall_lookup.reset_cache()
    app_presence.reset_cache()
