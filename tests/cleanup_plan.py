"""Real scan tokens, selection and approvals for isolated cleanup tests."""
import os
from pathlib import Path

from app.services import cleanup_engine as engine
from app.services.recycle_bin import RecyclePolicy


def isolated_disk(monkeypatch):
    """Simulate a standard user, no cloud and an empty working Recycle Bin."""
    monkeypatch.setattr(engine.file_stamp, "elevation_issue", lambda: "")
    monkeypatch.setattr(engine, "_cloud_roots", lambda: {})
    monkeypatch.setattr("app.services.recycle_bin.measured_bin_status", lambda drive: (0, 0))
    monkeypatch.setattr("app.services.recycle_bin.recycle_bin_policy",
                        lambda path: RecyclePolicy(False, 10**15))


def synthetic_temp(monkeypatch, paths):
    """Stand in for Known Folder, age and format checks for these files only."""
    temporary = {os.path.normcase(str(p)) for p in paths}
    monkeypatch.setattr(engine.cleanup_policy, "is_temp_path",
                        lambda path: os.path.normcase(path) in temporary)
    monkeypatch.setattr(engine.cleanup_policy, "temp_issue",
                        lambda path, **kwargs: "" if os.path.normcase(path) in temporary else "temp_root")


def simulate_parent_issue(monkeypatch, folder, issue):
    """Keep actual file identities but fail the next ancestor observation."""
    observe = engine.file_stamp._observe

    def changed(entry, parent, expected=None):
        if entry == str(folder):
            return None, issue
        return observe(entry, parent, expected)

    monkeypatch.setattr(engine.file_stamp, "_observe", changed)


def scan_scope_for(paths):
    """The observations S0 would have supplied for the test selection."""
    scope = {}
    for path in paths:
        item = Path(path)
        scope[str(path)] = engine.file_stamp.file_token(str(path))
        if item.is_dir() and not item.is_junction() and not item.is_symlink():
            for child in item.rglob("*"):
                scope[str(child)] = engine.file_stamp.file_token(str(child))
    return scope


def worker_for(paths, *, selection_scopes=None, scan_scope=None, session_is_current=lambda: True,
               temp=False, exclude_by_path=None, **kwargs):
    paths = list(map(str, paths))
    if selection_scopes is None:
        selection_scopes = [
            {"path": path, "is_dir": os.path.isdir(path), "risk": "Safe" if temp else "Review",
             "contained_paths": (exclude_by_path or {}).get(path, [])}
            for path in paths
        ]
    if scan_scope is None:
        keepers = [s["path"] for s in selection_scopes if s.get("entity_type") == "duplicate_group"]
        scan_scope = scan_scope_for(paths + keepers)
    approval = engine.capture_cleanup_scope(paths, exclude_by_path, scan_scope=scan_scope,
                                            selection_scopes=selection_scopes)
    return engine.CleanupWorker(paths, approved_scope=approval, selection_scopes=selection_scopes,
                                session_is_current=session_is_current, exclude_by_path=exclude_by_path,
                                temp_paths=paths if temp else (),
                                temp_scan_scope=scan_scope if temp else {}, **kwargs)


def run_cleanup(worker):
    results = []
    worker.finished.connect(results.append)
    worker.run()
    assert len(results) == 1
    return results[0]
