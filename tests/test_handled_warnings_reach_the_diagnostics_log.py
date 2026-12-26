"""Handled problems reach the local diagnostics log — bounded.

The packaged app has no console, so every ``logging.warning`` — a setting that
could not be read, the Keep list that could not be verified, a model
operation that failed — went nowhere. The diagnostics log recorded only
crashes and unhandled errors.

Warnings are now written there too, redacted like everything else, at most
MAX_WARNINGS a run and the same message at most REPEATS times. A run with
warnings keeps its log, but never at the expense of a crash: warning-only
logs take only the room error logs leave, and at most WARNING_KEEP of them.
"""
import logging
import os

import pytest

from app import diagnostics


@pytest.fixture
def log(tmp_path):
    path = diagnostics.install(tmp_path / "diagnostics")
    yield lambda: path.read_text(encoding="utf-8")
    diagnostics.uninstall()


def test_a_handled_warning_is_recorded_and_redacted(log):
    home = os.environ.get("USERPROFILE") or os.path.expanduser("~")
    logging.getLogger("podbye.test").warning("Could not read %s\\config.json", home)
    text = log()
    assert "=== WARNING " in text and "podbye.test" in text
    assert "config.json" in text and home not in text


def test_the_traceback_of_a_logged_exception_is_kept(log):
    try:
        raise ValueError("bad value")
    except ValueError:
        logging.getLogger("podbye.test").exception("operation failed")
    text = log()
    assert "operation failed" in text and "ValueError: bad value" in text


def test_info_and_debug_are_not_recorded(log):
    logging.getLogger("podbye.test").info("routine")
    logging.getLogger("podbye.test").debug("noise")
    assert "routine" not in log() and "noise" not in log()


def test_a_repeated_warning_is_recorded_a_few_times(log):
    for i in range(20):
        logging.getLogger("podbye.test").warning("same thing %d", i)
    text = log()
    assert text.count("same thing") == diagnostics.REPEATS
    assert "later copies of this warning are not recorded" in text


def test_warnings_per_run_are_bounded(log):
    for i in range(diagnostics.MAX_WARNINGS + 30):
        logging.getLogger("podbye.test").warning(f"distinct {i}")
    text = log()
    assert text.count("=== WARNING ") == diagnostics.MAX_WARNINGS + 1
    assert "further warnings this run are not recorded" in text


def test_a_failure_already_recorded_as_an_error_is_not_doubled(log):
    from app.state.session_store import report_save_failure
    report_save_failure("saving the scan", OSError(28, "There is not enough space on the disk"))
    text = log()
    assert text.count("not enough space") == 1
    assert "=== ERROR " in text and "=== WARNING " not in text


def _alone(patch):
    """Only Podbye's handler on the root logger, as in the app (not pytest's)."""
    root = logging.getLogger()
    patch.setattr(root, "handlers", [h for h in root.handlers
                                     if isinstance(h, diagnostics._WarningHandler)])


def test_warnings_still_reach_the_console_when_run_from_source(log, capsys):
    with pytest.MonkeyPatch.context() as patch:
        _alone(patch)
        logging.getLogger("podbye.test").warning("seen in both places")
    assert "seen in both places" in capsys.readouterr().err
    assert "seen in both places" in log()


def test_a_windowed_app_without_a_console_records_it_too(log):
    import sys
    with pytest.MonkeyPatch.context() as patch:
        _alone(patch)
        patch.setattr(sys, "stderr", None)
        logging.getLogger("podbye.test").warning("no console here")
    assert "no console here" in log()


def test_uninstall_removes_the_handler(tmp_path):
    diagnostics.install(tmp_path / "d")
    diagnostics.uninstall()
    assert not any(isinstance(h, diagnostics._WarningHandler)
                   for h in logging.getLogger().handlers)


# ── what is kept between runs ─────────────────────────────────────

def _write(directory, name, text, mtime):
    path = directory / name
    path.write_text(text, encoding="utf-8")
    os.utime(path, (mtime, mtime))
    return path


WARN = "\n=== WARNING 2026-12-19 x\nsomething\n\n=== exited normally\n"
CRASH = "Windows fatal exception: access violation\n"


def test_a_run_with_only_warnings_keeps_its_log(tmp_path):
    d = tmp_path / "d"
    d.mkdir()
    warned = _write(d, "podbye-warn.log", WARN, 100)
    diagnostics.install(d, keep=5)
    diagnostics.uninstall()
    assert warned.exists()


def test_warning_logs_never_push_out_a_crash(tmp_path):
    d = tmp_path / "d"
    d.mkdir()
    crashes = [_write(d, f"podbye-crash{n}.log", CRASH, 10 + n) for n in range(4)]
    warns = [_write(d, f"podbye-warn{n}.log", WARN, 1000 + n) for n in range(4)]
    new = diagnostics.install(d, keep=5)
    diagnostics.uninstall()
    left = set(d.glob("podbye-*.log"))
    assert all(c in left for c in crashes)        # older, but crashes
    assert new in left
    assert not any(w in left for w in warns)      # no room left for them


def test_at_most_two_warning_logs_are_kept(tmp_path):
    d = tmp_path / "d"
    d.mkdir()
    warns = [_write(d, f"podbye-warn{n}.log", WARN, 1000 + n) for n in range(5)]
    diagnostics.install(d, keep=5)
    diagnostics.uninstall()
    left = set(d.glob("podbye-warn*.log"))
    assert left == {warns[4], warns[3]}
