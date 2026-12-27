"""Each scan writes its peak memory to the local diagnostics log.

Until now the memory an all-drives scan needs was worked out from made-up files.
The log of a run with a scan stays for the next runs, or closing Podbye after the
scan and opening it again would remove the number.
"""
import os
import re

import pytest

from app import diagnostics
from app.services import scan_memory
from app.services.scan_memory import GB, ScanMemory
from app.state.scan_state import ScanState


@pytest.fixture
def log(tmp_path):
    path = diagnostics.install(tmp_path / "diagnostics")
    yield lambda: path.read_text(encoding="utf-8")
    diagnostics.uninstall()


@pytest.fixture
def memory(qapp, monkeypatch):
    """Memory as Windows would report it; set .now and .committed in GB."""
    class Windows:
        now = highest = committed = most = 1.0

        def read(self):
            self.highest = max(self.highest, self.now)
            self.most = max(self.most, self.committed)
            return tuple(int(x * GB) for x in (self.now, self.highest, self.committed, self.most))

    windows = Windows()
    monkeypatch.setattr(scan_memory, "_read", windows.read)
    windows.scan = ScanMemory()
    return windows


def test_the_highest_use_is_logged_with_its_stage(log, memory):
    scan = memory.scan
    scan.started("filesystem")
    memory.now = 3.0
    scan._look()
    memory.now, memory.highest, memory.most = 2.0, 5.25, 4.5    # a peak between two looks
    scan.stage("entity_detection")
    memory.now = 4.0
    scan._look()
    scan.ended("complete", 5_400_000)
    text = log()
    assert "=== SCAN " in text and "5,400,000 files and folders" in text
    assert "peak memory 5.25 GB (committed 4.50 GB), 1.00 GB before the scan" in text
    assert "by stage: filesystem 5.25 GB, entity_detection 4.00 GB" in text


def test_a_smaller_scan_afterwards_has_its_own_peak(log, memory):
    memory.highest = memory.most = 9.0          # an earlier scan of this run
    memory.scan.started("filesystem")
    memory.now = memory.committed = 2.5
    memory.scan._look()
    memory.now = memory.committed = 1.5
    memory.scan.ended("complete", 10)
    assert "peak memory 2.50 GB (committed 2.50 GB)" in log()


def test_memory_is_looked_at_only_while_a_scan_runs(log, memory):
    timer = memory.scan._timer
    assert not timer.isActive()
    memory.scan.started("filesystem")
    assert timer.isActive() and timer.interval() == 1000
    memory.scan.ended("complete", 1)
    memory.scan.ended("complete", 1)
    assert not timer.isActive() and log().count("=== SCAN ") == 1


def test_a_failing_measurement_costs_only_the_number(log, memory, monkeypatch):
    def broken():
        raise OSError("no access")
    memory.scan.started("filesystem")
    monkeypatch.setattr(scan_memory, "_read", broken)
    memory.scan.stage("entity_detection")
    memory.scan.ended("complete", 1)
    assert "peak memory 1.00 GB" in log()
    memory.scan.started("filesystem")
    memory.scan.ended("complete", 1)
    assert log().count("=== SCAN ") == 1


def test_without_a_diagnostics_log_nothing_is_measured(memory):
    memory.scan.started("filesystem")
    assert not memory.scan._timer.isActive()
    memory.scan.ended("complete", 1)


def test_this_process_can_be_measured(qapp):
    used, highest, committed, most = scan_memory._read()
    assert 0 < used <= highest and 0 < committed <= most


@pytest.mark.parametrize("ending", ["complete", "stopped", "closed during AI", "failed"])
def test_a_scan_is_measured_from_start_to_end(log, memory, monkeypatch, tmp_path, ending):
    monkeypatch.setenv("APPDATA", str(tmp_path / "profile"))
    state = ScanState()
    monkeypatch.setattr(state, "_run_entity_detection",
                        lambda: state._set_phase("entity_detection"))
    state.set_running(True, "C:/")
    assert state._memory._timer.isActive()
    memory.now = 2.0
    if ending == "stopped":
        state.stop_all()
    elif ending == "failed":
        state.fail_analysis("the drive is gone")
    else:
        state.set_running(False)
        memory.now = 6.0
        state._set_phase("ai_classification")
        memory.now = 3.0
        assert "=== SCAN " not in log()
        if ending == "complete":
            state._set_phase("complete", "done")
        else:
            state.stop_all()
    text = log()
    assert text.count("=== SCAN ") == 1 and not state._memory._timer.isActive()
    if ending in ("stopped", "failed"):
        assert "\nstopped after" in text and "peak memory 2.00 GB" in text
    else:
        assert "peak memory 6.00 GB" in text
        assert "filesystem 2.00 GB, entity_detection 6.00 GB, ai_classification 3.00 GB" in text


def test_the_log_names_nothing_that_was_scanned(log, memory, tmp_path, monkeypatch):
    monkeypatch.setenv("APPDATA", str(tmp_path / "profile"))
    state = ScanState()
    state.set_running(True, "C:/Users/Somebody/Private")
    state.stop_all()
    assert "=== SCAN " in log() and "Somebody" not in log() and "Private" not in log()


# ── The number is still there after closing Podbye ───────────────────────

def _old_log(directory, name, text, age):
    path = directory / f"podbye-{name}.log"
    path.write_text(text, encoding="utf-8")
    os.utime(path, (1_700_000_000 - age, 1_700_000_000 - age))
    return path


def test_a_run_with_a_scan_keeps_its_log(tmp_path):
    directory = tmp_path / "diagnostics"
    first = diagnostics.install(directory)
    diagnostics.record_scan("complete after 1 min 0 s")
    diagnostics.mark_clean_exit()
    diagnostics.uninstall()
    assert re.search(r"=== SCAN \S+ \S+ Podbye \S+\ncomplete after", first.read_text("utf-8"))
    second = diagnostics.install(directory)
    diagnostics.uninstall()
    assert first.exists() and second != first


def test_scan_logs_take_only_the_room_the_others_leave(tmp_path):
    scan = "\n=== SCAN 1\nx\n\n=== exited normally\n"
    warning = "\n=== WARNING 1\nx\n\n=== exited normally\n"
    crash = "\n=== ERROR 1\nx\n"
    scans = [_old_log(tmp_path, f"s{n}", scan, n) for n in range(4)]
    diagnostics._prune(tmp_path, 4)
    assert [p.exists() for p in scans] == [True, True, False, False]
    warnings = [_old_log(tmp_path, f"w{n}", warning, 50 + n) for n in range(2)]
    crashes = [_old_log(tmp_path, f"c{n}", crash, 90 + n) for n in range(2)]
    diagnostics._prune(tmp_path, 4)
    assert all(p.exists() for p in warnings + crashes) and not any(p.exists() for p in scans)
