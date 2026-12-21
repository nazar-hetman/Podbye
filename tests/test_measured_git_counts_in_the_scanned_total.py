"""The scanned total counts the .git bytes the rows already count.

The scanner records .git (and other VCS folders) as one finding without
walking it, and measures what is inside into undescended_bytes. Entity sizes
include those bytes, because recycling the project takes them. The scanned
total summed size_bytes only, so on a real scan every entity total together
came to more than "scanned": about 25 GB more on one machine, 15 GB on E:
alone on another, the size of the .git folders.
"""
import pytest

from app.services.entity_detector import detect_entities
from app.state.scan_state import ScanState
from tests.treebuild import mkdir, mkfile

KB = 1024
ROOT = "T:/scan"
REPO = f"{ROOT}/client-app"
GIT_BYTES = 1_700 * KB


def _repo_findings():
    git = mkdir(f"{REPO}/.git")
    git.undescended_bytes = GIT_BYTES
    git.undescended_files = 412
    return [mkdir(REPO), git,
            mkfile(f"{REPO}/main.py", 12 * KB),
            mkfile(f"{REPO}/README.md", 3 * KB),
            mkdir(f"{REPO}/assets"),
            mkfile(f"{REPO}/assets/logo.png", 90 * KB)]


@pytest.fixture
def state(qapp):
    s = ScanState()
    s.add_findings(_repo_findings())
    return s


def test_the_scanned_total_counts_the_git_folder(state):
    assert state.total_size == 105 * KB + GIT_BYTES


def test_the_rows_and_the_scanned_total_agree():
    findings = _repo_findings()
    entities = detect_entities(findings, ROOT, log_fn=lambda _m: None)
    s = ScanState()
    s.add_findings(findings)
    assert sum(e.size_bytes for e in entities) == s.total_size


def test_a_restored_scan_keeps_the_git_bytes(state, qapp):
    data = state._build_snapshot("completed")
    restored = ScanState()
    restored.restore_from_session(data)
    assert restored.total_size == 105 * KB + GIT_BYTES


def test_cleaning_the_project_takes_its_git_bytes_out_of_the_total(state):
    state.remove_entities_by_path({REPO})
    assert state.total_size == 0
