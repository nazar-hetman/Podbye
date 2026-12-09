import os
import subprocess
import sys
from pathlib import Path

import pytest


@pytest.mark.skipif(sys.platform != "win32", reason="Windows Qt shutdown regression")
def test_native_window_exits_zero_during_findings_contents_walk(tmp_path):
    script = """
import os
import time
from pathlib import Path
from threading import Event

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication

from app.main import PodbyeWindow
from app.models import entity_contents
from app.screens.settings import SettingsScreen

entered = Event()
original_walk = entity_contents.walk_contents

def slow_walk(path, *, should_stop, **kwargs):
    entered.set()
    deadline = time.monotonic() + 6
    while not should_stop() and time.monotonic() < deadline:
        time.sleep(0.01)
    if should_stop():
        # Model a filesystem call that takes time to return after cancellation.
        time.sleep(0.15)
    # Let the real worker observe cooperative cancellation.
    return original_walk(path, should_stop=should_stop, **kwargs)

entity_contents.walk_contents = slow_walk
SettingsScreen._auto_test_connection = lambda self: None
SettingsScreen._refresh_model_facts = lambda self: None

app = QApplication([])
app.setQuitOnLastWindowClosed(False)
window = PodbyeWindow()
window._navigate("Findings")
window.show()
panel = window._screens["Findings"]._category_view._detail_widget
root = Path(os.environ["APPDATA"]) / "fixture"
root.mkdir()

def close_during_walk():
    panel._start_contents_walk(str(root))
    worker = panel._contents_worker
    if not entered.wait(3) or not worker.isRunning():
        app.exit(2)
        return

    def late_callback():
        panel._start_contents_walk(str(root))
        if panel._contents_worker is worker:
            print("late measurement blocked during shutdown", flush=True)

    print("closing with active ContentsWalkWorker", flush=True)
    QTimer.singleShot(10, late_callback)
    window.close()
    if worker.wait(0):
        print("native worker joined", flush=True)

QTimer.singleShot(0, close_during_walk)
QTimer.singleShot(8000, lambda: app.exit(3))
raise SystemExit(app.exec())
"""
    result = subprocess.run(
        [sys.executable, "-X", "faulthandler", "-c", script],
        cwd=Path(__file__).resolve().parents[1],
        env={**os.environ, "QT_QPA_PLATFORM": "windows", "APPDATA": str(tmp_path),
             "LOCALAPPDATA": str(tmp_path), "TEMP": str(tmp_path), "TMP": str(tmp_path)},
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=25,
    )
    assert "closing with active ContentsWalkWorker" in result.stdout, result.stderr
    assert result.returncode == 0, f"exit {result.returncode}\n{result.stdout}\n{result.stderr}"
    assert "late measurement blocked during shutdown" in result.stdout
    assert "native worker joined" in result.stdout
