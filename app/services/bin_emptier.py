"""Empty the Recycle Bin off the UI thread, without pretending it can stop.

``SHEmptyRecycleBinW`` is a synchronous shell call with no cancel handle. On a
bin holding tens of thousands of files it blocks for as long as the delete
takes, and run from a click handler that means the window paints "Not
Responding" for the duration.

Moving it to a thread is easy. The part that needs care is that it does not
fit the contract every other background job in Podbye is built on. See
``app/services/workers.py``: that module's rule is *cancel, wait a few seconds,
and cut the thread loose from its parent if it will not stop*. Two of those
three are unavailable here — there is nothing to cancel, and "cut it loose" is
how you end up deleting a widget tree while a shell call is still walking
``$Recycle.Bin``. So this is deliberately not a cancellable worker. It is an
operation the app is *busy with*, and the only correct response to a shutdown
is to wait for it.

Which is also why it does not belong to a screen. A widget-owned thread dies
with its widget — that is the crash workers.py exists to prevent — and the one
job here that genuinely cannot be interrupted is the worst candidate for that
ownership. The worker is held at module level, parented to nothing, and
outlives any screen that started it.
"""
from __future__ import annotations

import threading

from PySide6.QtCore import QObject, QThread, Signal

from app.i18n import tr


class _EmptyWorker(QThread):
    """Runs one SHEmptyRecycleBinW call. No cancel — see the module docstring."""

    done = Signal(bool, str)        # ok, message

    def __init__(self, drive: str | None = None):
        super().__init__(None)      # no parent: nothing may destroy this
        self._drive = drive

    def run(self):
        from app.services.recycle_bin import empty_recycle_bin
        try:
            ok, message = empty_recycle_bin(self._drive)
        except Exception as exc:                      # never take the app down
            ok, message = False, str(exc)
        self.done.emit(ok, message)


class _Signaller(QObject):
    """Module-level broadcaster, so screens can follow the operation without
    owning it. Same shape as theme_manager's theme_signaller()."""

    started = Signal()
    finished = Signal(bool, str)    # ok, message
    measured = Signal(object)       # (bytes, items)


_signaller = _Signaller()
# A Python reference is as load-bearing as the missing parent: drop the last
# one and PySide destroys the C++ QThread mid-run.
_worker: _EmptyWorker | None = None


def signaller() -> _Signaller:
    """Subscribe once, in a constructor, and stay subscribed."""
    return _signaller


def is_emptying() -> bool:
    try:
        return _worker is not None and _worker.isRunning()
    except RuntimeError:            # C++ side already gone
        return False


def busy_reason() -> str:
    """Why the app must not be torn down right now, or ""."""
    return tr("the Recycle Bin is being emptied") if is_emptying() else ""


def start(drive: str | None = None) -> bool:
    """Begin emptying. False when one is already running.

    The caller must first confirm that the entire bin will be permanently emptied.
    """
    global _worker
    if is_emptying():
        return False
    # The previous worker can still be in its exit path (see wait()); join it
    # before its last reference is replaced.
    wait()

    worker = _EmptyWorker(drive)
    worker.done.connect(_on_done)
    _worker = worker
    _signaller.started.emit()
    worker.start()
    return True


def _on_done(ok: bool, message: str):
    _signaller.finished.emit(ok, message)


def wait(timeout_ms: int | None = None) -> bool:
    """Block until the emptying finishes. True when nothing is left running.

    ``timeout_ms=None`` waits indefinitely, and that is the default on
    purpose. The usual three-second worker timeout is a cancellation deadline:
    ask a thread to stop, give it a moment, orphan it if it refuses. None of
    that applies to a call that cannot be asked to stop — a timeout here would
    only mean "carry on tearing down while the shell is still deleting", which
    is the crash rather than the fix.

    Joined through QThread.wait() even when is_emptying() is already False.
    In Qt 6, isRunning() turns False while the thread is still in its exit
    path (emitting finished, flushing deferred deletes, releasing thread
    storage); wait() blocks through that and returns at once only when the
    thread has fully finished. Returning on isRunning() alone let a caller
    drop the last reference to this parentless QThread, and PySide destroy
    it, while the native thread was still using it.
    """
    if _worker is None:
        return True
    try:
        if timeout_ms is None:
            _worker.wait()
            return True
        return bool(_worker.wait(timeout_ms))
    except RuntimeError:
        return True


# ── How full it is ────────────────────────────────────────────────
#
# Windows opens every entry to answer this. With 6,000 fresh entries the first
# answer took 40 seconds and later ones 1.1, and it used to be asked on the UI
# thread: on showing Quick Cleanup, on "Empty Recycle Bin" and after a cleanup.
# That was the freeze, not the emptying. A plain daemon thread, because nothing
# is lost when the app closes before the answer comes.

_measuring = threading.Lock()       # held while a measuring thread is running
_ask_again = threading.Event()


def measure() -> None:
    """Ask how full the bin is. The answer arrives through ``measured``.

    Asking while a query runs repeats it, so a call always gets an answer
    of its own or one finished at that very moment.
    """
    _ask_again.set()
    if _measuring.acquire(blocking=False):
        threading.Thread(target=_measure, name="recycle-bin-size", daemon=True).start()


def _measure() -> None:
    from app.services import recycle_bin
    status = (0, 0)
    try:
        while _ask_again.is_set():
            _ask_again.clear()
            status = recycle_bin.recycle_bin_status()
        _signaller.measured.emit(status)
    except RuntimeError:            # the app is closing
        pass
    finally:
        _measuring.release()
    if _ask_again.is_set():         # asked between the last check and the release
        measure()


def wait_until_measured(timeout: float = 10.0) -> bool:
    """Block until no query is running. For tests."""
    if not _measuring.acquire(timeout=timeout):
        return False
    _measuring.release()
    return True


def reset_for_tests() -> None:
    """Drop the retained worker, once it has fully finished. Tests only."""
    global _worker
    wait()
    _worker = None
