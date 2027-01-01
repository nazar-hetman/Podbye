"""Shared pytest fixtures.

Qt objects need a QApplication and an offscreen platform plugin. Creating one
per test module duplicated boilerplate and previously let a plain
QCoreApplication clash with a QApplication (a hard crash, exit code 9,
depending on module collection order). Create exactly one, once, here.
"""
import gc
import os

# Must be set before any QApplication is constructed.
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import shutil
import tempfile

import pytest
import shiboken6
from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtWidgets import QApplication


@pytest.fixture
def recording_batch(monkeypatch):
    """Drive the real batch adapter with an intercepted Shell in folder tests."""
    import pythoncom
    from win32com.shell import shell
    from app.services import cleanup_engine as engine

    class Item:
        def __init__(self, path):
            self.path = path

        def GetDisplayName(self, _):
            return self.path

    class Operation:
        def __init__(self):
            self.items = []

        def SetOperationFlags(self, flags):
            assert flags & 0x80000 and flags & 0x100000

        def DeleteItem(self, item, sink):
            self.items.append((item, sink))

        def PerformOperations(self):
            for item, sink in self.items:
                sink.PreDeleteItem(0x282, item)
                assert engine._recycle_one(item.path) is None
                # The receipt must carry a real identity (path -> lstat) so
                # the batch's identity check can confirm it.
                sink.PostDeleteItem(0x282, item, 0x270008, item)

        def GetAnyOperationsAborted(self):
            return False

    monkeypatch.setattr(pythoncom, "CoCreateInstance", lambda *_: Operation())
    monkeypatch.setattr(pythoncom, "WrapObject", lambda sink, *_: sink)
    monkeypatch.setattr(shell, "SHCreateItemFromParsingName", lambda path, *_: Item(path))
    monkeypatch.setattr(engine, "_recycle_one", lambda *_: pytest.fail("unexpected file"))


# The per-test fixture below redirects the profile only while a test runs.
# Anything outside that window - module imports during collection, the
# session teardown that delivers late signals, a cleanup that finishes after
# its test - saw the real %APPDATA% and wrote cleanup records into the user's
# own History. The whole process gets a throwaway profile first, so the real
# one is never the fallback.
#
# Not restored at the end: the variables die with the test process, and Qt
# can still deliver a queued signal while the interpreter shuts down.
_session_profile_root: str = ""


def pytest_configure(config):
    global _session_profile_root
    _session_profile_root = tempfile.mkdtemp(prefix="podbye-test-profile-")
    for name in ("APPDATA", "LOCALAPPDATA"):
        path = os.path.join(_session_profile_root, name)
        os.makedirs(path, exist_ok=True)
        os.environ[name] = path


def pytest_unconfigure(config):
    if _session_profile_root:
        shutil.rmtree(_session_profile_root, ignore_errors=True)


# pytest keeps the temporary folders of the last three runs, and of every run
# that was killed. A scan of the developer's disk found 60 "installed games" in
# them, all from tests/test_entity_contents.py. A passing test now takes its
# folder with it, and a run without failures takes everything.
#
# Not pytest's own "tmp_path_retention_policy = failed": that deletes while the
# test's monkeypatches are still in place, and two tests replace os.scandir and
# os.lstat.
_PASSED = pytest.StashKey[bool]()


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(item, call):
    report = yield
    if report.when == "call":
        item.stash[_PASSED] = report.passed
    return report


@pytest.hookimpl(wrapper=True)
def pytest_runtest_teardown(item):
    folder = (getattr(item, "funcargs", None) or {}).get("tmp_path")
    result = yield
    if folder is not None and item.stash.get(_PASSED, False):
        shutil.rmtree(folder, ignore_errors=True)
    return result


@pytest.fixture(scope="session", autouse=True)
def _a_clean_run_leaves_nothing(request, tmp_path_factory):
    yield
    if not request.session.testsfailed and not request.config.option.basetemp:
        shutil.rmtree(tmp_path_factory.getbasetemp(), ignore_errors=True)


@pytest.fixture(autouse=True)
def _never_touch_the_real_session_store(tmp_path_factory, monkeypatch):
    """Every test gets its own empty %APPDATA%.

    Two reasons, and both were learned the hard way.

    *Nothing may write to the user's live store.* A test that called
    save_cleanup_record without redirecting it wrote a real record into the
    running user's cleanup history, and the store keeps only
    MAX_CLEANUP_HISTORY of them, so a long enough run would evict the user's
    own records. Redirecting the public ``sessions_dir()`` looks right and does
    nothing — the writer resolves the private ``_sessions_dir()`` — so this
    redirects %APPDATA% instead, the layer both of them read and the one
    several test modules already override for themselves.

    *Per test, not per session.* Sharing one directory made the settings file
    shared mutable state: a test that configured an AI model left it configured
    for every test that ran afterwards, and a later screen then started a real
    AI worker that outlived its test and issued live HTTP requests to Ollama
    for the rest of the run. Making a directory costs nothing next to that.
    """
    monkeypatch.setenv("APPDATA", str(tmp_path_factory.mktemp("appdata")))
    # The AI explanation cache lives under %LOCALAPPDATA%; a fixture startup
    # entry once landed in the user's real cache through it.
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path_factory.mktemp("localappdata")))
    from app.services.keep_list import reset_for_tests
    reset_for_tests()
    yield
    reset_for_tests()


@pytest.fixture(autouse=True)
def _fixtures_live_on_a_qualified_filesystem(monkeypatch):
    """Report NTFS for every path, so cleanup tests do not depend on where
    pytest's temporary folders happen to live.

    Cleanup refuses volumes whose file system is not qualified (T0). Fixtures
    sit under the user's temp folder, which can be a ReFS Dev Drive or an
    exFAT disk; there every cleanup test would fail for a reason it is not
    about. tests/test_unsupported_filesystem.py overrides this and also
    exercises the real lookup.
    """
    from app.services import recycle_bin
    monkeypatch.setattr(recycle_bin, "volume_filesystem", lambda _path: "NTFS")
    monkeypatch.setattr(recycle_bin, "drive_kind", lambda _path: 3)     # fixed


@pytest.fixture(autouse=True)
def _invented_paths_count_as_there(request, monkeypatch):
    """Findings asks whether what it lists is still on disk.

    Nearly every fixture path is invented, so all of them would be marked
    "not found" the moment a background thread got round to it. The tests of
    that check ask for the fixture ``real_presence``.
    """
    if "real_presence" not in request.fixturenames:
        from app.state.scan_state import ScanState
        monkeypatch.setattr(ScanState, "look_for_missing", lambda self, keys=None: None)


@pytest.fixture
def real_presence():
    """Let results be checked against the disk in this test."""


@pytest.fixture(autouse=True)
def _home_does_not_read_this_machines_drives(monkeypatch):
    """Home shows the space on every drive, read on a thread. The answer would
    come at any moment and differ on every PC.

    tests/test_home_shows_drive_space.py asks for real, with made-up drives.
    """
    from app.widgets import drive_space
    monkeypatch.setattr(drive_space, "ask", lambda: None)


@pytest.fixture(autouse=True)
def _nobody_looks_for_uninstalled_programs(monkeypatch):
    """Findings asks Windows, on a thread, which programs are still installed.
    Made-up programs never are, so their rows would go a few seconds later.

    tests/test_a_program_that_was_uninstalled.py asks with a made-up list.
    """
    from app.state.program_watch import ProgramWatch
    monkeypatch.setattr(ProgramWatch, "look", lambda self, **_: None)


@pytest.fixture(autouse=True)
def _history_does_not_compare_scans(monkeypatch):
    """History compares a scan with the one before, read on a thread as well.

    tests/test_history_shows_what_grew.py asks for real.
    """
    from app.widgets import growth_card
    monkeypatch.setattr(growth_card, "ask", lambda _session_id: None)


def _local_ai_ports():
    from urllib.parse import urlsplit
    from app.services.ollama_client import LOCAL_CANDIDATE_ENDPOINTS
    return frozenset(urlsplit(ep).port for ep in LOCAL_CANDIDATE_ENDPOINTS)


def _is_loopback(host) -> bool:
    host = str(host).strip("[]").lower()
    return host in ("localhost", "::1") or host.startswith("127.")


@pytest.fixture(autouse=True)
def _the_panel_does_not_read_this_machines_recycle_bin(monkeypatch):
    """The detail panel asks how much the drive's Recycle Bin can hold.

    That is a registry setting of whoever runs the tests, so a developer with
    a small or disabled bin would see different buttons. Only the panel's own
    lookup is replaced; cleanup keeps asking the real one.
    tests/test_detail_actions.py sets the answer it needs.
    """
    from types import SimpleNamespace
    from app.models import detail_actions
    monkeypatch.setattr(
        detail_actions, "_policy",
        lambda _path: SimpleNamespace(max_bytes=1 << 60, refuses=lambda _size: ""))


@pytest.fixture(scope="session", autouse=True)
def _no_real_local_ai_server():
    """Refuse connections to the ports real local AI runtimes listen on.

    The Settings screen probes this machine for Ollama, LM Studio and the like
    as soon as it opens. With LM Studio running on the developer's machine, a
    language test failed: the probe found it, saved the endpoint, and that save
    re-applied the stored language. Ports nothing listens on also cost time:
    on Windows a loopback connection to them can wait for its full timeout.

    Each such connection is refused at once, as if nothing were running.
    Tests that need a server start their own on a port the OS assigns
    (ThreadingHTTPServer(("127.0.0.1", 0), ...)), which this never touches;
    tests that stub the probe (oc._port_is_open, urlopen) are unaffected.

    Session-wide, not per test: the probe runs on daemon threads that can
    outlive the test that opened the screen, and a per-test patch let them
    reach the real ports once it was undone.
    """
    import errno
    import socket
    ports = _local_ai_ports()
    real_connect, real_connect_ex = socket.socket.connect, socket.socket.connect_ex

    def blocked(address):
        return (isinstance(address, tuple) and len(address) >= 2
                and address[1] in ports and _is_loopback(address[0]))

    def connect(self, address):
        if blocked(address):
            raise ConnectionRefusedError(
                errno.ECONNREFUSED, "test run: no real local AI server")
        return real_connect(self, address)

    def connect_ex(self, address):
        return errno.ECONNREFUSED if blocked(address) else real_connect_ex(self, address)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(socket.socket, "connect", connect)
        patch.setattr(socket.socket, "connect_ex", connect_ex)
        yield


@pytest.fixture(scope="session", autouse=True)
def qapp():
    """One QApplication for the whole test session.

    The teardown matters as much as the setup. Screens start threads on their
    own — QuickCleanupScreen.showEvent() kicks off a real disk scan — and a
    QThread still running when the interpreter tears Qt down takes the process
    with it: all tests pass, the summary prints, and then the run exits with an
    access violation. Stop everything and wait before letting Qt go.
    """
    app = QApplication.instance() or QApplication([])
    yield app

    try:
        for widget in QApplication.allWidgets():
            stop = getattr(widget, "stop_background_work", None)
            if callable(stop):
                try:
                    stop(2000)
                except (RuntimeError, TypeError):
                    pass
        from app.services.workers import _ORPHANED
        for worker in list(_ORPHANED):
            try:
                worker.wait(2000)
            except RuntimeError:
                pass
        app.processEvents()
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        app.processEvents()
    except Exception:
        pass


SHARED_ACROSS_TESTS = "sharedAcrossTests"      # a property that keeps a window


def lone_windows() -> dict:
    """Every widget without a parent, by its address."""
    return {shiboken6.getCppPointer(widget)[0]: widget
            for widget in QApplication.topLevelWidgets() if widget.parentWidget() is None}


def remove_windows_left(before) -> None:
    """Delete the windows that are not in *before* and not shared on purpose.

    A screen that a test builds and forgets is kept alive by what it connected
    to the app-wide signals, so no garbage collection frees it. It stayed for
    the rest of its batch, and every later test that set a style sheet had to
    restyle it as well: up to 5,000 forgotten widgets, 5 seconds a test.
    """
    for address, window in lone_windows().items():
        if address not in before and not window.property(SHARED_ACROSS_TESTS):
            window.deleteLater()


@pytest.fixture(autouse=True)
def _drain_deferred_deletes(qapp, request):
    """Actually destroy the widgets each test built.

    deleteLater() only *posts* a DeferredDelete event, and Qt holds those back
    until the event loop that was running when they were posted unwinds. No
    such loop exists under pytest, so processEvents() never delivers them and
    every screen a test builds stays alive for the rest of the session. Past
    ~500 widget-heavy tests the process runs out of Windows GDI/window handles
    and dies with an access violation — which surfaces as a bare traceback and
    a non-zero exit rather than a test failure, so it reads like flakiness.

    sendPostedEvents with the type named explicitly is what forces delivery.
    """
    # Addresses only: holding the widgets would keep their wrappers alive.
    before = set(lone_windows())
    yield
    try:
        # Stop background threads BEFORE forcing the deletes. Several screens
        # start work on their own — QuickCleanupScreen.showEvent() kicks off a
        # real disk scan — and destroying a widget that owns a running QThread
        # aborts the process (see app/services/workers.py). Draining without
        # this made the suite crash with an access violation part-way through
        # rather than merely leak.
        for widget in QApplication.allWidgets():
            stop = getattr(widget, "stop_background_work", None)
            if callable(stop):
                try:
                    stop(2000)
                except (RuntimeError, TypeError):
                    pass
        remove_windows_left(before)
        qapp.processEvents()
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        # Then free what the test left in reference cycles, here rather than
        # whenever the collector next runs. Tests build their own ScanState
        # (a QObject with two QTimers, no parent) and connect widgets to it;
        # collected in the middle of a later test's processEvents(), a timer
        # was destroyed while being dispatched: an access violation that
        # took down a whole batch at random. The app makes one ScanState,
        # owned by its main window for the session, so it never meets this.
        # Only tests that can build widgets run the event loop; elsewhere a
        # collection costs time (~50 ms a test) and prevents nothing.
        if request.node.get_closest_marker("qt") is not None:
            gc.collect()
            QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        qapp.processEvents()
    except Exception:
        # Best-effort cleanup: a widget whose C++ side vanished mid-sweep, or
        # an application already torn down, must never turn a passing test
        # into an error.
        pass


@pytest.fixture(scope="module")
def _shared_panel():
    """One panel for the whole module, not one per test.

    _PreallocDetailPanel is the heaviest tree in the app — it pre-builds every
    widget it will ever need. Six of them per file, across three files, was
    enough to push a full run into an access violation inside the garbage
    collector, surfacing ~1500 tests away in ast.parse under a locale test.
    conftest already drains deferred deletes after every test; what it cannot
    do is stop the trees being built in the first place.

    Rebinding is what the panel does on every row click anyway, so one
    instance answers every case here.
    """
    from PySide6.QtCore import QCoreApplication, QEvent
    from PySide6.QtWidgets import QApplication
    from app.screens.findings_dashboard import _PreallocDetailPanel

    app = QApplication.instance()
    holder = {}

    def make(world):
        panel = holder.get("panel")
        if panel is None:
            panel = _PreallocDetailPanel(
                lambda *_a: None, lambda *_a: None,
                recycle_cb=lambda *_a: None,
                entities_cb=lambda: holder.get("world") or [])
            panel.resize(600, 900)
            panel.setProperty(SHARED_ACROSS_TESTS, True)
            holder["panel"] = panel
        holder["world"] = world
        return panel

    yield make

    panel = holder.get("panel")
    if panel is not None:
        stop = getattr(panel, "_stop_contents_walk", None)
        if callable(stop):
            stop(200)
        panel.close()
        panel.setParent(None)
        panel.deleteLater()
        app.processEvents()
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        app.processEvents()

# ── Qt / pure split ───────────────────────────────────────────────
# CI runs this suite as two selections, "-m qt" and "-m 'not qt'", so that widget
# tests do not accumulate in the same interpreter as everything else.
#
# The reason is in _drain_deferred_deletes above: past several hundred
# widget-heavy tests the process runs out of Windows GDI handles and dies with
# an access violation - not a test failure, a crash, which reads as flakiness
# and hides whatever was actually wrong. It has killed local runs and, now,
# CI. The split does not reduce how many widgets the Qt job builds; it takes
# everything that is not Qt out of the interpreter those widgets accumulate
# in, including the locale tests whose AST walk over every module in app/ is
# where the crash has landed every single time.
#
# Marked from the module's imports rather than from a list in the workflow: a
# list drifts the moment someone adds a file, and a test that quietly moved to
# the wrong job would be invisible. Import-level and deliberately
# over-inclusive - a module that imports a screen *can* build one, whether or
# not it does today, and putting a widget test in the wrong job is the only
# error that matters here.
_QT_IMPORT_HINTS = ("PySide6", "app.screens", "app.widgets")
_qt_module_cache: dict = {}


def _module_can_build_widgets(path: str) -> bool:
    cached = _qt_module_cache.get(path)
    if cached is None:
        try:
            with open(path, encoding="utf-8", errors="replace") as fh:
                src = fh.read()
        except OSError:
            # Unreadable means unknown, and unknown goes to the Qt job: it is
            # the one that can cope with a widget test, so a mistake there is
            # slow rather than wrong.
            cached = True
        else:
            cached = any(hint in src for hint in _QT_IMPORT_HINTS)
        _qt_module_cache[path] = cached
    return cached


# These modules move, rename or delete fixtures, exercise permanent cleanup,
# or intentionally change files during a cleanup. test_duplicate_shutdown opens
# and closes the real window and starts processes. Keep even targeted pytest
# invocations safe. Mark new destructive tests with @pytest.mark.destructive.
_DISPOSABLE_MODULES = frozenset("""
test_a_fixed_drive_has_its_bin test_a_refused_file_stays test_bound_cleanup
test_cleanup_beta_safeguards test_cleanup_settings_integrity
test_duplicate_shutdown test_file_recycling test_partial_cleanup_size
test_permanent_cancel test_permanent_retry test_recycle_never_escalates
test_recycle_verification test_resume_frontier test_scan_cleanup_identity
test_walkthrough_selection_safety test_what_is_no_longer_there
""".split())


def pytest_collection_modifyitems(items):
    for item in items:
        if item.path.stem in _DISPOSABLE_MODULES:
            item.add_marker(pytest.mark.destructive)
        if (item.get_closest_marker("destructive") is not None
                and os.environ.get("PODBYE_DISPOSABLE_TESTS") != "1"):
            item.add_marker(pytest.mark.skip(reason="Requires a disposable test environment"))
        if _module_can_build_widgets(str(item.path)):
            item.add_marker(pytest.mark.qt)
