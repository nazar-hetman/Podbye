"""A cleanup while duplicates are being compared, with a large scan in memory.

Reported: the dialog stood still at "Moving 0 / 5…" under the title "Cleanup
finished with issues" while "Compare F: too" ran. All files had been moved.
The window then took what was gone off a scan of millions of files, on the
thread that draws it. Nothing here is recycled: the Shell is intercepted.
"""
import os
import threading
import time

import pytest
from PySide6.QtCore import QThread, QTimer
from PySide6.QtWidgets import QProgressBar  # noqa: F401  (loads the style first)

from app.i18n import tr
from app.models.finding import Finding
from app.models.smart_entity import SmartEntity
from app.screens.cleanup_dialog import CleanupConfirmDialog
from app.services import cleanup_engine as engine
from app.services import duplicate_detector as dd
from app.services.scanner import ScanWorker
from app.state import session_store
from app.state.scan_state import ScanState


def _finding(path, directory=False):
    path = str(path).replace("\\", "/")
    st = os.stat(path) if os.path.exists(path) else None
    return Finding(path=path, name=path.rsplit("/", 1)[-1], is_dir=directory,
                   size_bytes=0 if directory or not st else st.st_size, extension="",
                   modified=st.st_mtime if st else 0, accessed=0, parent=path.rpartition("/")[0])


@pytest.fixture
def steam(tmp_path, monkeypatch, recording_batch):
    """htmlcache with two parts that have rows of their own, all three ticked."""
    monkeypatch.setattr(engine, "_cloud_roots", lambda: {})
    monkeypatch.setattr(engine, "_refuses_to_recycle", lambda *_: "")
    top = tmp_path / "htmlcache"
    rows = {top: 6, top / "Default" / "GPUCache": 5, top / "ShaderCache": 5}
    for folder, count in rows.items():
        folder.mkdir(parents=True, exist_ok=True)
        for i in range(count):
            (folder / f"data_{i}").write_bytes(b"x" * (10 + i))
    files = [p for p in top.rglob("*") if p.is_file()]
    state = ScanState()
    scan = ScanWorker(str(top))
    scan.batch_ready.connect(state.add_findings)
    scan.run()
    nested = [str(p).replace("\\", "/") for p in rows if p != top]
    state._entities = [
        SmartEntity(path=str(p).replace("\\", "/"), name=p.name, entity_type="cache_folder",
                    risk="Safe",
                    size_bytes=sum(f.stat().st_size for f in p.iterdir() if f.is_file()),
                    file_count=n, contained_paths=nested if p == top else [])
        for p, n in rows.items()]
    sent = []

    def recycle(path, *_verification):
        sent.append(os.path.normcase(path))
        time.sleep(.005)        # stays on disk: the receipt check looks at it there
    monkeypatch.setattr(engine, "_recycle_one", recycle)
    yield state, files, sent
    state.deleteLater()


@pytest.fixture
def comparison(tmp_path, monkeypatch):
    """A real detector that is in the middle of reading a file."""
    reading, go_on = threading.Event(), threading.Event()

    def sample(path, size):
        reading.set()
        go_on.wait(20)
        return "same"
    monkeypatch.setattr(dd, "_sample_file", sample)
    copies = []
    for name in "ab":
        copies.append(tmp_path / f"copy_{name}")
        copies[-1].write_bytes(b"z" * 300_000)
    worker = dd.DuplicateDetector([_finding(p) for p in copies], threshold_mb=0, mode="all")
    worker.start()
    assert reading.wait(10)
    yield worker, go_on
    worker.halt()
    go_on.set()
    assert worker.wait(10_000)


def _until(app, ready, seconds=15):
    deadline = time.monotonic() + seconds
    while not ready():
        assert time.monotonic() < deadline, [w.text() for w in app.allWidgets() if hasattr(w, "text") and callable(w.text) and w.isVisible()]
        app.processEvents()
        time.sleep(.001)


def _clean(app, state, *, on_tick=None):
    """Confirm the dialog and run the event loop as the app does."""
    dialog = CleanupConfirmDialog([e.to_dict() for e in state.entities], scan_state=state)
    dialog.show()
    ticks, seen = [], []
    timer = QTimer()
    timer.setInterval(5)

    def tick():
        ticks.append(time.monotonic())
        seen.append((dialog.windowTitle(), dialog._progress_lbl.text(),
                     dialog._result is not None))
        if on_tick:
            on_tick(dialog)
    timer.timeout.connect(tick)
    timer.start()
    _until(app, lambda: dialog._approved_scope is not None)
    ticks.clear()
    seen.clear()
    dialog._on_confirm()
    _until(app, lambda: dialog._result is not None)
    app.processEvents()
    timer.stop()
    dialog._worker.wait()
    return dialog, ticks, seen


def _drop(dialog):
    dialog.close()
    dialog.deleteLater()


def test_a_cleanup_finishes_while_a_comparison_is_reading(qapp, steam, comparison):
    state, files, sent = steam
    worker, go_on = comparison
    dialog, _ticks, seen = _clean(qapp, state)
    result = dialog._result

    # Every file of the three rows went once, though two lie inside the third.
    assert sorted(sent) == sorted(os.path.normcase(str(p)) for p in files)
    assert len(result.succeeded) == len(files) and not result.failed
    assert [e.file_count for e in state.entities] == [0, 0, 0] and state.total_size == 0
    record, = session_store.load_cleanup_records()
    detail = session_store.load_cleanup_detail(record)
    assert detail["result_state"] == "success"
    assert detail["total_bytes_freed"] == sum(10 + i for i in range(6)) + 2 * sum(10 + i for i in range(5))

    # The comparison was neither waited for nor ended.
    assert worker.isRunning() and not worker.cancel_requested
    found = []
    worker.finished_with.connect(found.append)
    go_on.set()
    assert worker.wait(10_000)
    qapp.processEvents()
    assert len(found) == 1 and not found[0].skipped
    _drop(dialog)


def test_the_title_names_the_result_only_when_there_is_one(qapp, steam):
    state, files, _sent = steam
    dialog, _ticks, seen = _clean(qapp, state)
    moving = [(title, text) for title, text, done in seen if not done]
    assert moving and {title for title, _ in moving} == {tr("Moving to Recycle Bin")}
    assert dialog.windowTitle() == dialog._header_lbl.text() == tr("Cleanup complete")
    _drop(dialog)


def test_the_title_changes_after_the_scan_and_history_are_up_to_date(qapp, steam, monkeypatch):
    state, _files, _sent = steam
    titles = []
    for owner, name in ((ScanState, "remove_entities_by_path"),
                        (session_store, "save_cleanup_record")):
        real = getattr(owner, name)

        def spy(*args, _real=real, **kw):
            titles.append(shown[0].windowTitle())
            return _real(*args, **kw)
        monkeypatch.setattr(owner, name, spy)
    shown = []
    dialog, *_ = _clean(qapp, state, on_tick=lambda d: shown or shown.append(d))
    assert titles == [tr("Moving to Recycle Bin")] * 2
    _drop(dialog)


def test_the_count_runs_once_over_all_parts(qapp, steam):
    """It used to start again in every folder, so the last one said 0 / 5."""
    state, files, _sent = steam
    dialog = CleanupConfirmDialog([e.to_dict() for e in state.entities], scan_state=state)
    _until(qapp, lambda: dialog._approved_scope is not None)
    counts = []
    dialog._on_progress = lambda *a: counts.append(a)
    dialog._on_confirm()
    _until(qapp, lambda: dialog._result is not None)
    assert {total for _, total, _ in counts} == {len(files)}
    done = [n for n, _, _ in counts]
    assert done == sorted(done) and done[0] == 0 and counts[-1] == (len(files), len(files), "")
    _drop(dialog)


def test_the_window_keeps_drawing_while_a_large_scan_is_searched(qapp, steam, monkeypatch):
    """The search over all findings belongs to the worker, however long it takes."""
    state, _files, _sent = steam
    real, threads = ScanState.prepare_removal, []

    def slow(self, paths):
        threads.append(QThread.currentThread() is qapp.thread())
        time.sleep(.6)
        return real(self, paths)
    monkeypatch.setattr(ScanState, "prepare_removal", slow)
    dialog, ticks, seen = _clean(qapp, state)
    assert threads == [False], "searched on the thread that draws the window"
    assert max(b - a for a, b in zip(ticks, ticks[1:])) < .4
    assert any(text == tr("Updating the scan results…") for _, text, _ in seen)
    _drop(dialog)


def test_an_answer_for_older_findings_is_not_used(steam):
    state, files, _sent = steam
    gone = [str(files[0])]
    prepared = state.prepare_removal(gone)
    late = _finding("T:/late/one.bin")
    state.add_findings([late])
    state.remove_entities_by_path(set(gone), prepared=prepared)
    left = {f.path for f in state.findings}
    assert late.path in left and gone[0].replace("\\", "/") not in left
