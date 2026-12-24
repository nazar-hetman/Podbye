"""Local crash diagnostics: recorded, redacted, bounded, and cleaned up.

The windowed build has no console, so a native crash or an unhandled Python
error used to leave nothing behind (the beta.8 shutdown crash could not be
traced for that reason). app.diagnostics writes them to
%LOCALAPPDATA%\\Podbye\\diagnostics.
"""
import os
import subprocess
import sys
import textwrap
import threading
import time
from pathlib import Path

import pytest

from app import diagnostics


@pytest.fixture
def logdir(tmp_path):
    yield tmp_path / "diagnostics"
    diagnostics.uninstall()


def _logs(directory):
    return sorted(directory.glob("podbye-*.log"))


def _raise(exc):
    try:
        raise exc
    except BaseException as caught:
        return type(caught), caught, caught.__traceback__


def test_the_log_lives_with_podbyes_local_data():
    local = os.environ["LOCALAPPDATA"]
    assert diagnostics.diagnostics_dir() == Path(local) / "Podbye" / "diagnostics"
    from app.services import self_paths
    assert self_paths.is_self_path(str(diagnostics.diagnostics_dir()))


def test_an_unhandled_error_is_recorded_and_still_reported(logdir, monkeypatch):
    seen = []
    monkeypatch.setattr(sys, "excepthook", lambda *a: seen.append(a[0]))
    path = diagnostics.install(logdir)
    sys.excepthook(*_raise(ValueError("bad value")))
    text = path.read_text(encoding="utf-8")
    assert "=== ERROR " in text and "ValueError: bad value" in text
    assert "test_diagnostics.py" in text           # the traceback itself
    assert seen == [ValueError]                     # the previous hook still runs


def test_an_error_on_a_thread_is_recorded(logdir, monkeypatch):
    monkeypatch.setattr(threading, "excepthook", lambda args: None)
    path = diagnostics.install(logdir)
    worker = threading.Thread(target=lambda: 1 / 0, name="worker-x")
    worker.start()
    worker.join()
    text = path.read_text(encoding="utf-8")
    assert "ZeroDivisionError" in text and "thread worker-x" in text


def test_paths_and_credentials_are_redacted(logdir, monkeypatch):
    monkeypatch.setattr(sys, "excepthook", lambda *a: None)
    monkeypatch.setenv("USERPROFILE", r"C:\Users\Someone")
    path = diagnostics.install(logdir)
    message = (r"cannot open C:\Users\Someone\Documents\tax.pdf and "
               "c:/users/someone/secret.txt via http://bob:hunter2@10.0.0.5:11434/api "
               "api_key=sk-12345 Authorization: Bearer abc.def token=xyz")
    sys.excepthook(*_raise(OSError(message)))
    text = path.read_text(encoding="utf-8")
    for leaked in ("Someone", "someone", "bob", "hunter2", "sk-12345", "abc.def", "xyz"):
        assert leaked not in text, leaked
    assert r"%USERPROFILE%\Documents\tax.pdf" in text
    assert "http://***@10.0.0.5:11434/api" in text


def test_ordinary_words_are_not_redacted():
    assert diagnostics.redact("token expired; password reset needed") == \
        "token expired; password reset needed"


def test_error_text_per_run_is_bounded(logdir, monkeypatch):
    monkeypatch.setattr(sys, "excepthook", lambda *a: None)
    monkeypatch.setattr(diagnostics, "MAX_BYTES", 2000)
    path = diagnostics.install(logdir)
    for _ in range(20):
        sys.excepthook(*_raise(RuntimeError("x" * 500)))
    assert path.stat().st_size <= 2000


def _write(directory, name, text, age):
    path = directory / name
    path.write_text(text, encoding="utf-8")
    stamp = time.time() - age
    os.utime(path, (stamp, stamp))
    return path


def test_earlier_runs_are_pruned_to_crashes_and_errors(logdir):
    logdir.mkdir(parents=True)
    empty = _write(logdir, "podbye-empty.log", "", 10)
    clean = _write(logdir, "podbye-clean.log",
                   "Windows fatal exception: code 0xc0000005\n\n=== exited normally\n", 10)
    crash = _write(logdir, "podbye-crash.log", "Windows fatal exception: access violation\n", 10)
    error_then_clean = _write(logdir, "podbye-error.log",
                              "\n=== ERROR 2026-12-18 x\nValueError\n\n=== exited normally\n", 10)
    old = [_write(logdir, f"podbye-old{n}.log", "Fatal Python error\n", 1000 + n)
           for n in range(6)]
    other = _write(logdir, "notes.txt", "", 10)

    new = diagnostics.install(logdir, keep=5)

    left = set(_logs(logdir))
    assert empty not in left and clean not in left
    assert crash in left and error_then_clean in left and new in left
    assert len(left) == 5                         # the newest four, plus this run
    assert old[0] in left and old[1] in left and old[2] not in left
    assert other.exists()                          # only Podbye's own logs


def test_a_normal_exit_marks_the_log_for_removal(logdir):
    path = diagnostics.install(logdir)
    diagnostics.mark_clean_exit()
    diagnostics.uninstall()
    assert path.read_text(encoding="utf-8").rstrip().endswith("=== exited normally")
    diagnostics.install(logdir)
    # By content, not name: a new log made in the same millisecond has the old one's.
    [left] = _logs(logdir)
    assert "exited normally" not in left.read_text(encoding="utf-8")


def test_an_unusable_folder_never_stops_the_app(tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("x", encoding="utf-8")
    assert diagnostics.install(blocker / "diagnostics") is None


def test_a_native_crash_is_recorded(tmp_path):
    """A separate interpreter crashes on purpose; only its own temp folder is used."""
    root = Path(__file__).resolve().parents[1]
    script = textwrap.dedent(f"""
        import sys
        sys.path.insert(0, {str(root)!r})
        from app import diagnostics
        diagnostics.install({str(tmp_path / "diagnostics")!r})
        import faulthandler
        faulthandler._sigsegv()
    """)
    proc = subprocess.run([sys.executable, "-c", script], capture_output=True, timeout=60)
    assert proc.returncode != 0
    logs = _logs(tmp_path / "diagnostics")
    assert len(logs) == 1
    text = logs[0].read_text(encoding="utf-8", errors="replace")
    assert "access violation" in text or "Fatal Python error" in text
    assert "exited normally" not in text
