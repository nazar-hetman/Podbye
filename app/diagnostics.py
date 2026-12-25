"""Local crash diagnostics: what failed, kept on this computer, a few runs back.

The packaged app has no console, so a Python error printed to stderr and a
native crash (an access violation inside Qt or Windows) both vanished without
a trace. Each run now writes to its own file under
%LOCALAPPDATA%\\Podbye\\diagnostics:

* a native crash: Python's faulthandler stacks for every thread;
* an unhandled Python error: its type, message and traceback.

Nothing leaves the computer. Tracebacks name Podbye's own source files and
functions; messages are passed through redact(), which replaces the user's
profile folder and anything that looks like a credential. File contents,
settings and scan results are never written.

A run that ends normally appends a line saying so. faulthandler stays on to
the very end, because a crash can still happen while Qt is torn down, and
Windows does not delete a file that is still open; so the next launch removes
logs that ended normally with no error recorded, and empty ones. What remains
are crashes and errors: at most KEEP files, each with at most MAX_BYTES of
error text.
"""
from __future__ import annotations

import atexit
import faulthandler
import os
import re
import sys
import threading
import time
import traceback
from pathlib import Path

KEEP = 5
MAX_BYTES = 256 * 1024
_PREFIX = "podbye-"
_SUFFIX = ".log"
_ERROR_HEADER = "\n=== ERROR "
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


def _uneventful(path: Path, size: int) -> bool:
    """Empty, or a run that ended normally without recording an error."""
    if size == 0:
        return True
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    return text.rstrip().endswith(_CLEAN_EXIT) and _ERROR_HEADER not in text


def _prune(directory: Path, keep: int) -> None:
    """Remove uneventful logs of earlier runs and all but the newest *keep* others."""
    logs = []
    for path in directory.glob(f"{_PREFIX}*{_SUFFIX}"):
        try:
            info = path.stat()
        except OSError:
            continue
        if _uneventful(path, info.st_size):
            try:
                path.unlink()      # a file still open in another instance stays
            except OSError:
                pass
            continue
        logs.append((info.st_mtime, path))
    logs.sort(reverse=True)
    for _mtime, path in logs[max(0, keep):]:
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
