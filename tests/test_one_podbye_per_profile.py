"""One Podbye per Windows profile.

Two copies on one profile read, change and write back the same History,
session and summary files with no lock between them; a History row could be
lost, and the startup sweep then deleted the unlisted session an hour later.

Pinned: a second copy is refused while the first holds the lock and gets it
once the first is gone — including when the first was killed, not closed; a
different profile is independent; a lock that cannot be used never stops
Podbye starting; and a refused copy can bring the first one forward.
"""
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
from PySide6.QtCore import Qt

from app.single_instance import NO_ANSWER, START, InstanceGuard

REPO = Path(__file__).resolve().parents[1]


def test_a_second_copy_on_the_same_profile_is_refused(tmp_path):
    first, second = InstanceGuard(tmp_path), InstanceGuard(tmp_path)
    try:
        assert first.acquire() is True
        assert second.acquire() is False
    finally:
        first.release()
        second.release()


def test_the_lock_is_free_again_once_the_first_copy_closes(tmp_path):
    first = InstanceGuard(tmp_path)
    assert first.acquire()
    first.release()
    again = InstanceGuard(tmp_path)
    try:
        assert again.acquire()
    finally:
        again.release()


def test_another_profile_is_independent(tmp_path):
    a, b = InstanceGuard(tmp_path / "alice"), InstanceGuard(tmp_path / "bob")
    try:
        assert a.acquire() and b.acquire()
        assert a.server_name != b.server_name
    finally:
        a.release()
        b.release()


def test_a_killed_copy_does_not_keep_podbye_from_starting(tmp_path):
    """Windows releases the lock with the process, however it ends.

    The process that holds the lock is killed by its own id: a venv's
    python.exe is a launcher that starts the real interpreter as a child, and
    killing the launcher would leave the child — and the lock — alive.
    """
    import os
    import signal
    holder = subprocess.Popen(
        [sys.executable, "-c",
         "import os, sys, time; sys.path.insert(0, sys.argv[1]);"
         "from app.single_instance import InstanceGuard;"
         "g = InstanceGuard(sys.argv[2]); print(os.getpid(), g.acquire(), flush=True);"
         "time.sleep(60)",
         str(REPO), str(tmp_path)],
        stdout=subprocess.PIPE, text=True)
    try:
        pid, held = holder.stdout.readline().split()
        assert held == "True"
        assert InstanceGuard(tmp_path).acquire() is False
        os.kill(int(pid), signal.SIGTERM)       # TerminateProcess on Windows
    finally:
        holder.kill()
        holder.wait(10)
    guard = InstanceGuard(tmp_path)
    try:
        deadline = time.time() + 10
        acquired = guard.acquire()
        while not acquired and time.time() < deadline:
            time.sleep(0.1)
            acquired = guard.acquire()
        assert acquired is True
    finally:
        guard.release()


def test_a_folder_that_cannot_be_used_never_stops_podbye(tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("x")
    assert InstanceGuard(blocker / "sub").acquire() is True


def test_a_refused_copy_brings_the_first_one_forward(tmp_path, qapp):
    first = InstanceGuard(tmp_path)
    assert first.acquire()
    shown = []
    try:
        assert first.listen(lambda: shown.append(True))
        asker = subprocess.Popen(
            [sys.executable, "-c",
             "import os, sys; sys.path.insert(0, sys.argv[1]);"
             "os.environ['QT_QPA_PLATFORM'] = 'offscreen';"
             "from PySide6.QtCore import QCoreApplication; app = QCoreApplication([]);"
             "from app.single_instance import InstanceGuard;"
             "g = InstanceGuard(sys.argv[2]);"
             "print(g.acquire(), g.activate_existing(), flush=True)",
             str(REPO), str(tmp_path)],
            stdout=subprocess.PIPE, text=True)
        deadline = time.time() + 15
        while not shown and time.time() < deadline:
            qapp.processEvents()
            time.sleep(0.02)
        out, _ = asker.communicate(timeout=15)
        assert out.split() == ["False", "True"]
        assert shown == [True]
    finally:
        first.release()


def test_with_nobody_listening_activation_says_so(tmp_path, qapp):
    assert InstanceGuard(tmp_path / "nobody").activate_existing(timeout_ms=200) is False


def _window(**state):
    from app.main import PodbyeWindow
    calls = []

    class Stub:
        _in_background = _shutting_down = minimized = False
        visible = True
        bring_to_front = PodbyeWindow.bring_to_front
        _restore_from_tray = lambda self: calls.append("tray")
        isVisible = lambda self: self.visible
        isMinimized = lambda self: self.minimized
        windowState = lambda self: Qt.WindowMinimized | Qt.WindowMaximized
        setWindowState = lambda self, wanted: calls.append(wanted)
        raise_ = lambda self: calls.append("raise")
        activateWindow = lambda self: calls.append("activate")
    window = Stub()
    for name, value in state.items():
        setattr(window, name, value)
    window.bring_to_front()
    return calls


def test_the_window_comes_forward_from_wherever_it_is():
    assert _window() == ["raise", "activate"]
    assert _window(_in_background=True, visible=False) == ["tray"]
    assert _window(minimized=True) == [Qt.WindowMaximized, "raise", "activate"]
    assert _window(_shutting_down=True, visible=False) == []


def test_a_second_launch_waits_for_a_copy_that_is_closing(tmp_path, qapp):
    """Quitting can take seconds. Starting Podbye again meanwhile must open it,
    not ask a window that is going away to come forward."""
    first, second = InstanceGuard(tmp_path), InstanceGuard(tmp_path)
    try:
        assert first.begin() == START and first.listen(lambda: None)
        first.stop_listening()
        assert second.begin(patience=0.3) == NO_ANSWER
        threading.Timer(0.3, first.release).start()
        assert second.begin(patience=5) == START
    finally:
        first.release()
        second.release()


def test_without_qts_network_library_a_second_copy_says_so_and_does_not_crash(
        tmp_path, monkeypatch):
    """The build ships only the Qt libraries it names; if the pipe's library
    were missing, the second copy must fall back to its message, not crash."""
    monkeypatch.setitem(sys.modules, "PySide6.QtNetwork", None)
    assert InstanceGuard(tmp_path).activate_existing(timeout_ms=50) is False



def test_main_says_podbye_is_running_when_it_cannot_bring_it_forward():
    """If the first copy cannot be reached over the pipe, a second launch
    explains why it is closing instead of vanishing."""
    import inspect
    from app import main
    source = inspect.getsource(main.main)
    assert source.index("guard.begin()") < source.index("PodbyeWindow()")
    refused = source[source.index("if turn == NO_ANSWER:"):source.index("PodbyeWindow()")]
    assert 'tr("Podbye is already running")' in refused
    assert "if turn != START:\n        sys.exit(0)" in refused


# ── When the lock file cannot be used, the named mutex still guards ──────

pytestmark_windows = pytest.mark.skipif(sys.platform != "win32", reason="Windows mutex")


def _unusable_file_lock(monkeypatch):
    import errno
    import msvcrt

    def refuse(*_args):
        raise OSError(errno.EINVAL, "locking not supported here")
    monkeypatch.setattr(msvcrt, "locking", refuse)


@pytestmark_windows
def test_without_a_usable_lock_file_the_mutex_still_refuses_a_second_copy(
        tmp_path, monkeypatch):
    _unusable_file_lock(monkeypatch)
    first, second = InstanceGuard(tmp_path), InstanceGuard(tmp_path)
    try:
        assert first.acquire() is True and first.guarded
        assert second.acquire() is False
    finally:
        first.release()
        second.release()
    third = InstanceGuard(tmp_path)
    try:
        assert third.acquire() is True      # released with the first copy
    finally:
        third.release()


@pytestmark_windows
def test_a_copy_with_a_working_lock_file_defers_to_one_running_on_the_mutex(
        tmp_path, monkeypatch):
    first = InstanceGuard(tmp_path)
    with monkeypatch.context() as patch:
        _unusable_file_lock(patch)
        assert first.acquire() is True      # holds only the mutex
    second = InstanceGuard(tmp_path)
    try:
        assert second.acquire() is False
        assert second._handle is None       # and gave the lock file back
    finally:
        second.release()
        first.release()
    later = InstanceGuard(tmp_path)
    try:
        assert later.acquire() is True and later.guarded
    finally:
        later.release()


def test_with_neither_guard_podbye_starts_and_says_so(tmp_path, monkeypatch, caplog):
    import logging
    guard = InstanceGuard(tmp_path / "file" / "sub")
    (tmp_path / "file").write_text("x")             # the folder cannot exist
    monkeypatch.setattr(InstanceGuard, "_hold_mutex", lambda self: None)
    with caplog.at_level(logging.WARNING, logger="app.single_instance"):
        assert guard.acquire() is True
    assert guard.guarded is False
    assert "without its one-copy guard" in caplog.text


@pytestmark_windows
def test_a_killed_copy_holding_only_the_mutex_does_not_keep_podbye_from_starting(
        tmp_path, monkeypatch):
    import os
    import signal
    holder = subprocess.Popen(
        [sys.executable, "-c",
         "import errno, msvcrt, os, sys, time; sys.path.insert(0, sys.argv[1]);"
         "msvcrt.locking = lambda *a: (_ for _ in ()).throw(OSError(errno.EINVAL, 'no'));"
         "from app.single_instance import InstanceGuard;"
         "g = InstanceGuard(sys.argv[2]); print(os.getpid(), g.acquire(), g.guarded, flush=True);"
         "time.sleep(60)",
         str(REPO), str(tmp_path)],
        stdout=subprocess.PIPE, text=True)
    try:
        pid, held, guarded = holder.stdout.readline().split()
        assert (held, guarded) == ("True", "True")
        assert InstanceGuard(tmp_path).acquire() is False
        os.kill(int(pid), signal.SIGTERM)
    finally:
        holder.kill()
        holder.wait(10)
    _unusable_file_lock(monkeypatch)
    guard = InstanceGuard(tmp_path)
    try:
        deadline = time.time() + 10
        acquired = guard.acquire()
        while not acquired and time.time() < deadline:
            time.sleep(0.1)
            guard.release()
            acquired = guard.acquire()
        assert acquired is True
    finally:
        guard.release()


def test_the_mutex_is_named_for_the_profile_and_the_session(tmp_path):
    a, b = InstanceGuard(tmp_path / "a"), InstanceGuard(tmp_path / "b")
    assert a.mutex_name.startswith("Local\\podbye-")
    assert a.mutex_name != b.mutex_name
