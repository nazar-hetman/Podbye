"""The opt-in log of moments the window stood still."""
import time

from app.services import stall_log


def _spin(qapp, seconds):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        qapp.processEvents()
        time.sleep(.002)


def test_it_is_off_unless_asked(monkeypatch):
    monkeypatch.delenv("PODBYE_STALL_LOG", raising=False)
    assert stall_log.start_if_asked() is None


def test_a_stall_is_written_with_its_length_and_no_path(qapp, tmp_path, monkeypatch):
    target = tmp_path / "stalls.txt"
    monkeypatch.setenv("PODBYE_STALL_LOG", str(target))
    log = stall_log.start_if_asked()
    try:
        _spin(qapp, .2)
        before = len(log.stalls)
        time.sleep(.5)
        _spin(qapp, .2)
        long = [late for late, _ in log.stalls[before:] if late > .35]
        assert len(long) == 1 and long[0] < 2
        text = target.read_text(encoding="utf-8")
        assert " ms  " in text and str(tmp_path) not in text
    finally:
        log.stop()
