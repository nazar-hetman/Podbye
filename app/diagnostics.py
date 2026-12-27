"""Local crash diagnostics: what failed, kept on this computer, a few runs back.

The packaged app has no console, so a Python error printed to stderr and a
native crash (an access violation inside Qt or Windows) both vanished without
a trace. Each run now writes to its own file under
%LOCALAPPDATA%\\Podbye\\diagnostics:

* a native crash: Python's faulthandler stacks for every thread;
* an unhandled Python error: its type, message and traceback.

Nothing leaves the computer. Tracebacks name Podbye's own source files and
functions; messages are passed through redact(), which replaces the user's
profile folder and anything that looks like a credential. A message can name
the file it is about; file contents, settings and scan results are never
written.

A run that ends normally appends a line saying so. faulthandler stays on to
the very end, because a crash can still happen while Qt is torn down, and
Windows does not delete a file that is still open; so the next launch removes
logs that ended normally with no error recorded, and empty ones. What remains
are crashes and errors: at most KEEP files, each with at most MAX_BYTES of
error text.

Handled problems — a setting that could not be read, a model operation that
failed — are logged as warnings, which also went nowhere. They are written
here too, as ``=== WARNING`` entries: at most MAX_WARNINGS a run, and the same
message at most REPEATS times. A run with warnings but no error keeps its log,
but such logs never push out a crash: at most WARNING_KEEP of them stay, and
only in room the error logs leave.

A scan leaves a ``=== SCAN`` entry with its peak memory (see scan_memory.py).
The newest SCAN_KEEP logs with one stay as well, in the room that is left then.
"""
from __future__ import annotations

import atexit
import faulthandler
import logging
import os
import re
import sys
import threading
import time
import traceback
from pathlib import Path

KEEP = 5
WARNING_KEEP = 2
SCAN_KEEP = 2
MAX_BYTES = 256 * 1024
MAX_WARNINGS = 50
REPEATS = 3
_PREFIX = "podbye-"
_SUFFIX = ".log"
_ERROR_HEADER = "\n=== ERROR "
_WARNING_HEADER = "\n=== WARNING "
_SCAN_HEADER = "\n=== SCAN "
_CLEAN_EXIT = "=== exited normally"

_SECRET = re.compile(
    r"(?i)\b(api[_-]?key|access[_-]?token|token|password|passwd|secret|authorization)"
    r"(\s*[=:]\s*)(bearer\s+)?[^\s,;'\"&]+")
_BEARER = re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]+")
_URL_USER = re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://)[^/\s:@]+(:[^/\s@]*)?@")

_state: dict = {}


def diagnostics_dir() -> Path:
    local = os.environ.get("LOCALAPPDATA", "")
    base = Path(local) / "Podbye" if local else Path.home() / ".cache" / "podbye"
    return base / "diagnostics"


def redact(text: str) -> str:
    """*text* without the user's profile path or anything credential-like."""
    text = str(text)
    for name in ("USERPROFILE", "HOME"):
        home = os.environ.get(name, "")
        if len(home) > 3:
            for form in {home, home.replace("\\", "/"), home.replace("/", "\\")}:
                text = re.sub(re.escape(form), "%USERPROFILE%", text, flags=re.IGNORECASE)
    text = _URL_USER.sub(r"\1***@", text)
    text = _BEARER.sub("Bearer ***", text)
    return _SECRET.sub(lambda m: m.group(1) + m.group(2) + "***", text)


def _kind(path: Path, size: int) -> str:
    """"error" (a crash or an error), "warning" (handled problems only),
    "scan" (nothing but how a scan went) or ""."""
    if size == 0:
        return ""
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return "error"
    if _ERROR_HEADER in text or not text.rstrip().endswith(_CLEAN_EXIT):
        return "error"
    if _WARNING_HEADER in text:
        return "warning"
    return "scan" if _SCAN_HEADER in text else ""


def _uneventful(path: Path, size: int) -> bool:
    """Empty, or a run that ended normally without recording an error."""
    return _kind(path, size) != "error"


def _prune(directory: Path, keep: int) -> None:
    """Remove uneventful logs of earlier runs and all but the newest *keep* others.

    Logs with errors come first; logs with only warnings fill what room is
    left, at most WARNING_KEEP of them, and then those with only a scan.
    """
    errors, warnings, scans = [], [], []
    for path in directory.glob(f"{_PREFIX}*{_SUFFIX}"):
        try:
            info = path.stat()
        except OSError:
            continue
        kind = _kind(path, info.st_size)
        if not kind:
            try:
                path.unlink()      # a file still open in another instance stays
            except OSError:
                pass
            continue
        {"error": errors, "warning": warnings, "scan": scans}[kind].append((info.st_mtime, path))
    for logs in (errors, warnings, scans):
        logs.sort(reverse=True)
    keep = max(0, keep)
    kept_errors = errors[:keep]
    kept_warnings = warnings[:min(WARNING_KEEP, keep - len(kept_errors))]
    room = min(SCAN_KEEP, keep - len(kept_errors) - len(kept_warnings))
    doomed = errors[keep:] + warnings[len(kept_warnings):] + scans[room:]
    for _mtime, path in doomed:
        try:
            path.unlink()
        except OSError:
            pass


def _write(text: str) -> None:
    handle = _state.get("file")
    if handle is None:
        return
    with _state["lock"]:
        room = MAX_BYTES - _state["written"]
        if room <= 0:
            return
        data = text.encode("utf-8", "replace")[:room]
        try:
            handle.write(data.decode("utf-8", "ignore"))
            handle.flush()
        except (OSError, ValueError):
            return
        _state["written"] += len(data)


def record_exception(exc_type, exc, tb, where: str = "") -> None:
    """Append one unhandled error, redacted, to this run's log."""
    from app.version import __version__
    lines = traceback.format_exception(exc_type, exc, tb)
    header = (f"{_ERROR_HEADER}{time.strftime('%Y-%m-%d %H:%M:%S')} Podbye {__version__}"
              f"{' — ' + where if where else ''}\n")
    _write(header + redact("".join(lines)))


def is_recording() -> bool:
    return _state.get("file") is not None


def record_scan(text: str) -> None:
    """Append how a scan went: numbers only, never what was scanned."""
    from app.version import __version__
    _write(f"{_SCAN_HEADER}{time.strftime('%Y-%m-%d %H:%M:%S')} Podbye {__version__}\n{text}\n")


class _WarningHandler(logging.Handler):
    """Handled problems, logged as warnings, into this run's log — bounded."""

    def __init__(self):
        super().__init__(logging.WARNING)
        self._seen: dict = {}
        self._written = 0

    def emit(self, record):
        # Already written by record_exception, with its traceback.
        if getattr(record, "podbye_recorded", False):
            return
        # A handler on the root logger turns off the one Python falls back to,
        # which prints to the console Podbye has when it is run from source.
        if logging.lastResort is not None and logging.getLogger().handlers == [self]:
            logging.lastResort.handle(record)
        if self._written > MAX_WARNINGS:
            return
        try:
            key = (record.name, str(record.msg))
            seen = self._seen.get(key, 0) + 1
            self._seen[key] = seen
            if seen > REPEATS:
                return
            self._written += 1
            if self._written > MAX_WARNINGS:
                _write(f"{_WARNING_HEADER}— further warnings this run are not recorded\n")
                return
            from app.version import __version__
            text = record.getMessage()
            if record.exc_info:
                text += "\n" + "".join(traceback.format_exception(*record.exc_info))
            if seen == REPEATS:
                text += "\n(repeated; later copies of this warning are not recorded)"
            _write(f"{_WARNING_HEADER}{time.strftime('%Y-%m-%d %H:%M:%S')} Podbye "
                   f"{__version__} — {record.name}\n{redact(text)}\n")
        except Exception:
            pass        # a log line must never become an error of its own


def install(directory: Path | None = None, keep: int = KEEP) -> Path | None:
    """Start recording this run. Returns the log path, or None if unavailable."""
    if _state.get("file") is not None:
        return _state["path"]
    directory = diagnostics_dir() if directory is None else Path(directory)
    try:
        directory.mkdir(parents=True, exist_ok=True)
        _prune(directory, max(0, keep - 1))
        now = time.time()
        stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(now))
        path = directory / f"{_PREFIX}{stamp}-{int(now * 1000) % 1000:03d}-{os.getpid()}{_SUFFIX}"
        # newline="": what is counted against MAX_BYTES is what reaches the disk.
        handle = open(path, "x", encoding="utf-8", errors="replace", newline="")
    except OSError:
        return None
    _state.update(file=handle, path=path, written=0,
                  lock=threading.Lock(), was_enabled=faulthandler.is_enabled(),
                  excepthook=sys.excepthook, threading_hook=threading.excepthook)
    faulthandler.enable(file=handle, all_threads=True)

    def excepthook(exc_type, exc, tb):
        record_exception(exc_type, exc, tb)
        _state["excepthook"](exc_type, exc, tb)

    def threading_hook(args):
        if args.exc_type is not SystemExit:
            name = getattr(args.thread, "name", "") if args.thread else ""
            record_exception(args.exc_type, args.exc_value, args.exc_traceback,
                             f"thread {name}".strip())
        _state["threading_hook"](args)

    sys.excepthook = excepthook
    threading.excepthook = threading_hook
    handler = _WarningHandler()
    logging.getLogger().addHandler(handler)
    _state["log_handler"] = handler
    atexit.register(mark_clean_exit)
    return path


def mark_clean_exit() -> None:
    """Say the run ended normally. Recording continues until the process ends."""
    if _state.get("file") is not None and not _state.get("marked"):
        _state["marked"] = True
        _write(f"\n{_CLEAN_EXIT}\n")


def uninstall() -> None:
    """Stop recording and close the log (tests; the app never needs it)."""
    handle = _state.get("file")
    if handle is None:
        return
    atexit.unregister(mark_clean_exit)
    if _state.get("log_handler") is not None:
        logging.getLogger().removeHandler(_state["log_handler"])
    faulthandler.disable()
    if _state["was_enabled"]:
        faulthandler.enable(file=sys.__stderr__, all_threads=True)
    sys.excepthook = _state["excepthook"]
    threading.excepthook = _state["threading_hook"]
    _state.clear()
    try:
        handle.close()
    except OSError:
        pass
