"""Construct a complete, in-memory all-files scan of explicit test paths."""
from pathlib import Path

from app.services.scanner import ScanWorker
from app.state.scan_state import ScanState


def completed_scan(*paths) -> ScanState:
    roots = [Path(path).absolute() for path in paths]
    state = ScanState()
    state.clear()
    state.set_scan_mode("all")
    state.set_scan_roots([str(p) for p in roots])
    worker = ScanWorker(str(roots[0]))
    state.set_running(True, str(roots[0]))
    pending = roots.copy()
    while pending:
        path = pending.pop()
        if path.is_symlink() or path.is_junction():
            state.add_skipped_entries([{"path": str(path), "reason": "link"}])
            continue
        finding = worker._stat_entry(str(path), path.is_dir())
        assert finding is not None, path
        state.add_findings([finding])
        if path.is_dir():
            pending.extend(path.iterdir())
    state.set_running(False)
    return state
