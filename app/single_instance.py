"""One Podbye per Windows profile.

Two copies of Podbye on the same profile share its History, sessions and
summary files. Those are read, changed and written back without a lock
between processes, so two scans finishing together could drop a History row,
and the startup sweep then deleted the unlisted session an hour later.

The authority is a lock on a file in the profile's own Podbye folder
(%APPDATA%\\Podbye\\instance.lock). Windows releases it when the process ends,
however it ends, so a crash never leaves Podbye refusing to start. A second
copy does not start: it asks the first, over a local pipe only the same user
can open, to bring its window forward (also out of the tray), and exits.

Every copy also holds a named mutex for the same profile. A mutex is a
kernel object, so it still works where the file lock cannot (a folder that
cannot be written, a file system without byte-range locks), and Windows also
releases it when the process ends. A copy that finds either of them taken
does not start.

Only if neither can be used does Podbye start without the guard; that is
recorded in the diagnostics log. Settings stay consistent even then (a save
refuses to replace a file that changed on disk, and cleanup refuses when the
Keep list on disk differs); a History row could again be lost if two scans
finish in the same instant. This guard exists to protect data, never to keep
anyone out.
"""
from __future__ import annotations

import errno
import hashlib
import logging
import os
import time
from pathlib import Path

_log = logging.getLogger(__name__)
_ACTIVATE = b"activate\n"
_ERROR_ALREADY_EXISTS = 183

START, SHOWN, NO_ANSWER = "start", "shown", "no answer"


def profile_dir() -> Path:
    appdata = os.environ.get("APPDATA", "")
    if appdata:
        return Path(appdata) / "Podbye"
    return Path.home() / ".config" / "podbye"


class InstanceGuard:
    """Hold the profile's instance lock and answer later copies."""

    def __init__(self, directory: Path | None = None):
        self.directory = Path(directory) if directory is not None else profile_dir()
        digest = hashlib.sha256(
            str(self.directory.resolve()).lower().encode("utf-8")).hexdigest()[:16]
        self.server_name = f"podbye-{digest}"
        self.mutex_name = f"Local\\{self.server_name}"
        self._handle = None
        self._mutex = None
        self._server = None
        self.guarded = False

    def begin(self, patience: float = 10.0) -> str:
        """START when this copy may run, SHOWN when the other one was asked to
        come forward, NO_ANSWER when it is there but cannot be reached.

        A copy that is still starting does not listen yet, and one that is
        closing no longer does: the first will answer, the second will let go.
        """
        until = time.monotonic() + patience
        while not self.acquire():
            if self.activate_existing():
                return SHOWN
            if time.monotonic() >= until:
                return NO_ANSWER
            time.sleep(0.1)
        return START

    # ── The lock ────────────────────────────────────────────────

    def acquire(self) -> bool:
        """True if this is the only Podbye on the profile (or nothing can tell)."""
        file_lock = self._lock_file()
        if file_lock is False:
            return False
        other = self._hold_mutex()
        if other is True:
            # A copy whose file lock could not be used holds the mutex.
            self.release()
            return False
        if file_lock is True or other is False:
            self.guarded = True
            return True
        _log.warning("Podbye started without its one-copy guard: neither the "
                     "instance lock nor the named mutex could be used")
        return True

    def _lock_file(self) -> bool | None:
        """True: locked. False: another copy holds it. None: cannot be used."""
        try:
            self.directory.mkdir(parents=True, exist_ok=True)
            handle = open(self.directory / "instance.lock", "a+b")
        except OSError:
            return None
        try:
            handle.seek(0)
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            handle.close()
            held = exc.errno in (errno.EACCES, errno.EAGAIN, errno.EDEADLK,
                                 getattr(errno, "EDEADLOCK", errno.EDEADLK))
            return False if held else None
        self._handle = handle   # kept open: closing it would release the lock
        return True

    def _hold_mutex(self) -> bool | None:
        """Create the profile's mutex. True: another copy already had it.
        False: this copy holds it. None: it cannot be used."""
        if os.name != "nt":
            return None
        try:
            import ctypes
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.CreateMutexW.restype = ctypes.c_void_p
            kernel32.CreateMutexW.argtypes = (ctypes.c_void_p, ctypes.c_int,
                                              ctypes.c_wchar_p)
            handle = kernel32.CreateMutexW(None, 0, self.mutex_name)
            existed = ctypes.get_last_error() == _ERROR_ALREADY_EXISTS
        except Exception:
            return None
        if not handle:
            return None
        self._mutex = handle    # kept open: closing the last handle ends it
        return existed

    def stop_listening(self) -> None:
        """This copy is closing: a new one should wait and start, not ask it."""
        if self._server is not None:
            self._server.close()
            self._server = None

    def release(self) -> None:
        self.stop_listening()
        if self._handle is not None:
            try:
                self._handle.close()
            except OSError:
                pass
            self._handle = None
        if self._mutex is not None:
            try:
                import ctypes
                ctypes.windll.kernel32.CloseHandle(ctypes.c_void_p(self._mutex))
            except Exception:
                pass
            self._mutex = None
        self.guarded = False

    # ── Bringing the first copy forward ─────────────────────────

    def listen(self, on_activate) -> bool:
        """Call *on_activate* when a later copy asks. Needs a running QApplication."""
        from PySide6.QtNetwork import QLocalServer

        server = QLocalServer()
        server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
        if not server.listen(self.server_name):
            # A pipe left by a copy that crashed: the lock says it is gone.
            QLocalServer.removeServer(self.server_name)
            if not server.listen(self.server_name):
                return False

        def accept():
            while server.hasPendingConnections():
                socket = server.nextPendingConnection()
                if socket is None:
                    continue

                def read(sock=socket):
                    if bytes(sock.readAll().data()).startswith(_ACTIVATE.strip()):
                        on_activate()
                    sock.disconnectFromServer()

                socket.readyRead.connect(read)
                socket.disconnected.connect(socket.deleteLater)

        server.newConnection.connect(accept)
        self._server = server
        return True

    def activate_existing(self, timeout_ms: int = 1500) -> bool:
        """Ask the copy holding the lock to show itself. False if it did not answer."""
        if os.name == "nt":
            try:
                import ctypes
                # Let the first copy take the foreground; Windows otherwise
                # only flashes its taskbar button.
                ctypes.windll.user32.AllowSetForegroundWindow(-1)  # ASFW_ANY
            except Exception:
                pass
        try:
            from PySide6.QtNetwork import QLocalSocket
        except ImportError:
            # A build without Qt's network library: the caller says Podbye
            # is already running instead of bringing it forward.
            return False

        socket = QLocalSocket()
        socket.connectToServer(self.server_name)
        if not socket.waitForConnected(timeout_ms):
            return False
        socket.write(_ACTIVATE)
        ok = socket.waitForBytesWritten(timeout_ms)
        socket.disconnectFromServer()
        return bool(ok)
