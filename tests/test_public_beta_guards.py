"""Release regressions. Shell/registry mutations are always replaced by fakes."""
import os
from types import SimpleNamespace

import pytest


def test_all_drives_with_one_root_reaches_the_worker(tmp_path, monkeypatch, qapp):
    from app.screens.analyze import AnalyzeScreen
    from app.services.scanner import ScanWorker
    from app.state.scan_state import ScanState
    monkeypatch.setattr(ScanWorker, "start", lambda self: None)
    from app.services.drives import DriveInfo
    monkeypatch.setattr("app.services.drives.list_drives", lambda: [
        DriveInfo(str(tmp_path), str(tmp_path), "NTFS", "Fixed", 10000, 1000, 9000)])
    (tmp_path / "one-drive-fixture.txt").write_text("fixture")
    screen = AnalyzeScreen()
    screen.set_scan_state(ScanState())
    screen._pick_all_drives()
    for index in range(screen._mode_combo.count()):
        if screen._mode_combo.itemData(index) == "all":
            screen._mode_combo.setCurrentIndex(index)
    screen._start_scan()
    try:
        assert screen._worker._roots == [str(tmp_path)]
        screen._worker.run()
        assert any(f.name == "one-drive-fixture.txt" for f in screen._scan_state.findings)
    finally:
        screen.stop_background_work()
        screen.deleteLater()


def test_all_files_completion_leaves_findings_loading(qapp):
    from app.screens.findings_dashboard import FindingsDashboard
    from app.state.scan_state import ScanState
    state = ScanState()
    state.set_scan_mode("all")
    screen = FindingsDashboard()
    screen.set_scan_state(state)
    state.set_running(True, "T:/fixture")
    state.set_running(False)
    try:
        assert screen._current_view != "loading"
    finally:
        screen.deleteLater()


def test_history_rerun_starts_fresh_instead_of_carrying_stale_findings(tmp_path, monkeypatch, qapp):
    from app.screens.analyze import AnalyzeScreen
    from app.services.scanner import ScanWorker
    from app.state.scan_state import ScanState
    from tests.treebuild import mkfile
    monkeypatch.setattr(ScanWorker, "start", lambda self: None)
    state = ScanState()
    state.add_findings([mkfile(str(tmp_path / "stale.txt"))])
    screen = AnalyzeScreen()
    screen.set_scan_state(state)
    try:
        screen.set_target(str(tmp_path))
        assert state.findings == []
        assert screen._worker._skip_paths == set()
        assert screen._worker._resume_stack == []
    finally:
        screen.stop_background_work()
        screen.deleteLater()


def test_gradle_configuration_is_not_safe(monkeypatch):
    from app.services.entity_detector import detect_entities
    from tests.treebuild import mkdir, mkfile
    root = "C:/Users/BetaFixture/.gradle"
    findings = [mkdir(root), mkfile(root + "/gradle.properties"),
                mkdir(root + "/caches"), mkfile(root + "/caches/data.bin", 10_000_000)]
    entities = detect_entities(findings, "C:/Users/BetaFixture")
    assert all(e.risk != "Safe" for e in entities if e.path.lower() == root.lower())


def test_all_files_gradle_root_is_review():
    from tests.treebuild import mkdir
    assert mkdir("C:/Users/BetaFixture/.gradle").risk == "Review"


def test_permission_denied_startup_read_is_unknown(monkeypatch):
    from app.services import startup_control as sc
    from tests.test_startup_enable_disable import FakeRegistry, _entry
    fake = FakeRegistry()
    def denied(*args):
        raise PermissionError("denied")
    fake.OpenKey = denied
    monkeypatch.setattr(sc, "_winreg", lambda: fake)
    assert sc.read_state(_entry()) is None


def test_keep_save_failure_is_reported_and_prior_file_survives(tmp_path, monkeypatch):
    from app.config.settings_store import SettingsStore
    from app.services import keep_list
    monkeypatch.setenv("APPDATA", str(tmp_path))
    store = SettingsStore()
    keep_list.set_store(store)
    try:
        assert keep_list.keep("T:/Previous")
        before = store._path.read_bytes()
        monkeypatch.setattr(os, "replace", lambda *args: (_ for _ in ()).throw(OSError("disk full")))
        assert keep_list.keep("T:/New") is False
        assert store._path.read_bytes() == before
        assert keep_list.is_kept("T:/New") is False
    finally:
        keep_list.reset_for_tests()


def test_unknown_recycle_policy_keeps_the_file(tmp_path, monkeypatch):
    from app.services import cleanup_engine as ce
    from app.services.recycle_bin import RecyclePolicy
    from tests.cleanup_plan import isolated_disk, run_cleanup, worker_for
    isolated_disk(monkeypatch)
    path = tmp_path / "fixture.bin"
    path.write_bytes(b"fixture")
    monkeypatch.setattr("app.services.recycle_bin.recycle_bin_policy", lambda p: RecyclePolicy())
    called = []
    monkeypatch.setattr(ce, "_recycle_one", lambda p: called.append(p))
    result = run_cleanup(worker_for([path]))
    assert not result.permanent_candidates
    assert called == []
    assert result.skipped_not_recyclable == {str(path): "policy_unknown"}


def test_scanner_does_not_follow_a_directory_junction(tmp_path, monkeypatch):
    from app.services.scanner import ScanWorker
    junction = str(tmp_path / "alias")
    entry = SimpleNamespace(path=junction, name="alias",
        is_dir=lambda **kw: True, is_symlink=lambda: False,
        is_junction=lambda: True,
        stat=lambda **kw: SimpleNamespace(st_file_attributes=0x400))
    calls = []
    class Entries:
        def __iter__(self): return iter([entry])
        def __enter__(self): return self
        def __exit__(self, *args): return False
    def scandir(path):
        calls.append(path)
        return Entries() if path == str(tmp_path) else (_ for _ in ()).throw(AssertionError("followed junction"))
    monkeypatch.setattr(os, "scandir", scandir)
    worker = ScanWorker(str(tmp_path))
    worker.run()
    assert calls == [str(tmp_path)]


def test_large_session_cannot_resume_only_the_remaining_frontier():
    from app.state.scan_state import ScanState
    state = ScanState()
    state.restore_from_session(dict(target="All drives", scan_roots=["T:/"],
        findings_omitted=True, findings=[], entities=[], scan_frontier=["T:/pending"],
        status="stopped"))
    assert state.resume_frontier == []
    assert state.scan_roots == ["T:/"]


@pytest.mark.parametrize("from_history", [False, True])
def test_home_does_not_override_the_controllers_rescan_navigation(qapp, monkeypatch, from_history):
    from app.screens.home import HomeScreen
    data = {"findings_omitted": True, "entities": []}
    screen = HomeScreen()
    monkeypatch.setattr(screen, "_load_busy", lambda fn: data)
    routes = []
    screen.open_findings_requested.connect(lambda session: routes.append("Analyze"))
    screen.navigate_to.connect(routes.append)
    try:
        if from_history:
            screen._open_history_session("fixture")
        else:
            screen._on_open_findings(data)
        assert routes == ["Analyze"]
    finally:
        screen.deleteLater()


def test_unexpected_scan_failure_is_not_logged_as_complete(tmp_path, monkeypatch):
    from app.services.scanner import ScanWorker
    def fail(path):
        raise RuntimeError("fixture enumeration failure")
    monkeypatch.setattr(os, "scandir", fail)
    worker = ScanWorker(str(tmp_path))
    messages = []
    worker.log.connect(messages.append)
    worker.run()
    assert worker.error == "fixture enumeration failure"
    assert not any(line.startswith("[scan] complete") for line in messages)


def test_missing_scan_root_reports_failure(tmp_path):
    from app.services.scanner import ScanWorker
    worker = ScanWorker(str(tmp_path / "missing"))
    worker.run()
    assert worker.error and "selected scan root" in worker.error


def test_entity_failure_does_not_become_successful_empty_results(monkeypatch, qapp):
    from app.state.scan_state import ScanState
    from app.services import entity_detector
    monkeypatch.setattr(entity_detector, "detect_entities", lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("fixture grouping failed")))
    state = ScanState()
    state._entity_detection_running = True
    failures = []
    state.analysis_failed.connect(failures.append)
    state._entity_detection_worker()
    qapp.processEvents()
    assert failures == ["fixture grouping failed"]
    assert state.current_phase == "stopped"
    assert not state.is_analysis_active


def test_quick_scan_failure_is_reported(monkeypatch):
    from app.services import quick_cleanup_detector as qc
    monkeypatch.setattr(qc, "_SCANNERS", [lambda: (_ for _ in ()).throw(RuntimeError("fixture category failed"))])
    worker = qc.QuickCleanupDetector()
    failures = []
    worker.failed.connect(failures.append)
    worker.run()
    assert len(failures) == 1 and "fixture category failed" in failures[0]


def test_empty_or_failed_quick_scan_does_not_keep_scanning_labels(qapp):
    from app.screens.quick_cleanup import QuickCleanupScreen
    screen = QuickCleanupScreen()
    try:
        screen._on_scan_done()
        assert "scanning" not in screen._cat_summary_lbl.text().lower()
        screen._scan_errors = ["fixture failure"]
        screen._on_scan_done()
        assert screen._btn_clean.text() == "Scan failed"
        assert "scanning" not in screen._wc_sub.text().lower()
        assert "scanning" not in screen._cat_summary_lbl.text().lower()
    finally:
        screen.deleteLater()


def test_shutdown_waits_for_emptying_without_touching_real_bin(monkeypatch, qapp):
    import time
    from app.main import PodbyeWindow
    from app.services import bin_emptier, recycle_bin
    monkeypatch.setattr(recycle_bin, "empty_recycle_bin", lambda drive=None: (time.sleep(.15), (True, "fixture"))[1])
    window = PodbyeWindow()
    try:
        bin_emptier.start()
        window._shutdown()
        assert not bin_emptier.is_emptying()
    finally:
        bin_emptier.wait()
        bin_emptier.reset_for_tests()
        window.deleteLater()


def test_shutdown_finishes_current_cleanup_and_preserves_result(tmp_path, monkeypatch, qapp):
    import threading
    import time
    from app.main import PodbyeWindow
    from app.services import cleanup_engine as ce
    from app.services.recycle_bin import RecyclePolicy
    entered = threading.Event()
    def recycle(path):
        entered.set()
        time.sleep(.15)
        return None
    monkeypatch.setattr("app.services.recycle_bin.recycle_bin_policy", lambda p: RecyclePolicy(False, 10**15))
    monkeypatch.setattr(ce, "_recycle_one", recycle)
    paths = [str(tmp_path / name) for name in ("first", "second")]
    for path in paths:
        with open(path, "w") as f: f.write("fixture")
    window = PodbyeWindow()
    from tests.cleanup_plan import isolated_disk, worker_for
    isolated_disk(monkeypatch)
    worker = worker_for(paths, parent=window)
    results = []
    worker.finished.connect(results.append)
    worker.start()
    assert entered.wait(2)
    try:
        window._shutdown()
        assert not worker.isRunning()
        assert results and results[0].succeeded == paths[:1]
        assert all(os.path.exists(p) for p in paths)
    finally:
        worker.wait()
        window.deleteLater()


def test_ai_transport_refuses_redirects_and_disables_proxies(monkeypatch):
    from email.message import Message
    from urllib.error import HTTPError
    from urllib.request import Request, ProxyHandler
    from app.services import ollama_client as ai
    with pytest.raises(HTTPError):
        ai._NoAIRedirects().redirect_request(Request(ai.LOCAL_ENDPOINT), None, 302,
            "Found", Message(), "http://public.invalid/api/tags")
    captured = []
    class Opener:
        def open(self, request, timeout=None): return "fixture"
    def build(*handlers):
        captured.extend(handlers)
        return Opener()
    monkeypatch.setattr(ai, "build_opener", build)
    assert ai.urlopen(Request(ai.LOCAL_ENDPOINT)) == "fixture"
    assert next(h for h in captured if isinstance(h, ProxyHandler)).proxies == {}


def test_custom_onedrive_environment_root_is_detected(monkeypatch):
    from app.services.cloud_detector import detect_cloud_roots, is_cloud_path
    monkeypatch.setenv("OneDriveCommercial", "T:/CompanySync")
    assert is_cloud_path("T:/CompanySync/report.docx", detect_cloud_roots()) == "OneDrive"


def test_cleanup_refuses_a_path_through_a_junction(tmp_path, monkeypatch):
    from app.services import path_safety, cleanup_engine as ce
    alias = tmp_path / "alias"
    child = alias / "important.txt"
    original = path_safety.is_link_or_junction
    monkeypatch.setattr(path_safety, "is_link_or_junction", lambda p, entry=None:
        os.path.normcase(os.path.normpath(p)) == os.path.normcase(str(alias)) or original(p, entry))
    monkeypatch.setattr(ce, "_recycle_one", lambda p: pytest.fail("attempted deletion through junction"))
    assert ce.move_to_recycle_bin([str(child)]).skipped_protected == [str(child)]


def test_keep_cannot_be_bypassed_with_dot_segments(tmp_path):
    from app.services import keep_list
    keep_list.reset_for_tests()
    try:
        project = tmp_path / "project"
        project.mkdir()
        assert keep_list.keep(str(project))
        assert keep_list.is_kept(str(tmp_path / "other" / ".." / "project" / "data"))
    finally:
        keep_list.reset_for_tests()


def test_snapshot_keeps_actual_drive_roots():
    from app.state.scan_state import ScanState
    state = ScanState()
    state.set_scan_roots(["T:/"])
    assert state._build_snapshot("stopped")["scan_roots"] == ["T:/"]


@pytest.mark.skipif(os.name != "nt", reason="Windows junction behavior")
def test_real_windows_junction_is_never_scanned_or_cleaned(tmp_path, monkeypatch):
    import subprocess
    from app.services import scanner, cleanup_engine as ce
    target = tmp_path / "outside"
    target.mkdir()
    important = target / "important.txt"
    important.write_text("fixture must survive", encoding="utf-8")
    root = tmp_path / "scan"
    root.mkdir()
    alias = root / "alias"
    result = subprocess.run([
        "powershell", "-NoProfile", "-Command",
        "New-Item -ItemType Junction -Path $env:PODBYE_TEST_LINK -Target $env:PODBYE_TEST_TARGET | Out-Null",
    ], env={**os.environ, "PODBYE_TEST_LINK": str(alias), "PODBYE_TEST_TARGET": str(target)},
       capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    findings = []
    worker = scanner.ScanWorker(str(root))
    worker.batch_ready.connect(findings.extend)
    worker.run()
    assert not worker.error
    assert all("important.txt" not in f.path for f in findings)
    monkeypatch.setattr(ce, "_recycle_one", lambda p: pytest.fail("junction cleanup attempted"))
    for path in (str(alias), str(alias / "important.txt"), str(root)):
        assert ce.move_to_recycle_bin([path]).skipped_protected == [path]
    assert important.read_text(encoding="utf-8") == "fixture must survive"


@pytest.mark.parametrize("host", ["model.private", "localhost"])
def test_ai_dns_change_cannot_send_a_prompt_to_a_public_address(monkeypatch, host):
    from app.services import ollama_client as ai
    monkeypatch.setattr(ai.socket, "gethostbyname", lambda host: "8.8.8.8")
    monkeypatch.setattr(ai.socket, "create_connection", lambda *a, **kw: pytest.fail("connected to public address"))
    with pytest.raises(OSError):
        ai._lan_connection((host, 8080), timeout=1)


def test_ai_lan_hostname_connection_pins_the_validated_ip(monkeypatch):
    from app.services import ollama_client as ai
    monkeypatch.setattr(ai.socket, "gethostbyname", lambda host: "192.168.1.42")
    connected = []
    monkeypatch.setattr(ai.socket, "create_connection", lambda address, **kw: connected.append(address))
    ai._lan_connection(("model.private", 8080), timeout=1)
    assert connected == [("192.168.1.42", 8080)]


@pytest.mark.skipif(os.name != "nt", reason="Windows COM callback")
def test_recycle_callback_refuses_permanent_fallback_and_requires_receipt():
    import pythoncom
    from win32com.shell import shell
    from app.services.recycle_api import _make_sink
    sink = _make_sink(pythoncom, shell)
    with pytest.raises(pythoncom.com_error):
        sink.PreDeleteItem(0, None)
    assert sink.refused
    safe = _make_sink(pythoncom, shell)
    safe.PreDeleteItem(0x80, None)
    safe.PostDeleteItem(0x80, None, 0, None)
    assert not safe.recycled
    safe.PostDeleteItem(0x80, None, 0, object())
    assert safe.recycled


@pytest.mark.skipif(os.name != "nt", reason="Windows COM operation")
def test_modern_recycle_requires_successful_receipt(monkeypatch, tmp_path):
    import pythoncom
    from win32com.shell import shell
    from app.services import recycle_api as api
    class Operation:
        aborted = False
        receipt = True
        flags = 0
        def SetOperationFlags(self, flags): self.flags = flags
        def DeleteItem(self, item, sink): self.sink = sink
        def PerformOperations(self):
            self.sink.PreDeleteItem(0x80, None)
            self.sink.PostDeleteItem(0x80, None, getattr(self, "hr", 0), object() if self.receipt else None)
            return 0
        def GetAnyOperationsAborted(self): return self.aborted
    operation = Operation()
    monkeypatch.setattr(pythoncom, "CoCreateInstance", lambda *args: operation)
    monkeypatch.setattr(pythoncom, "WrapObject", lambda sink, *args: sink)
    monkeypatch.setattr(shell, "SHCreateItemFromParsingName", lambda *args: object())
    assert api.recycle_one(str(tmp_path / "fixture")) is None
    assert operation.flags & 0x80000 and operation.flags & 0x100000
    operation.receipt = False
    assert "did not confirm" in api.recycle_one(str(tmp_path / "fixture"))
    operation.aborted = True
    assert "aborted" in api.recycle_one(str(tmp_path / "fixture"))
    from app.services.cleanup_engine import _is_expected_in_use_error
    operation.aborted = False
    operation.hr = -2147024864
    assert _is_expected_in_use_error(api.recycle_one(str(tmp_path / "fixture")))
    def locked():
        raise Exception(-2147024864, "Файл занят")
    monkeypatch.setattr(operation, "PerformOperations", locked)
    assert _is_expected_in_use_error(api.recycle_one(str(tmp_path / "fixture")))
