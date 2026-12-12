"""Scan helpers preserve S0 observations and the existing Qt handoff."""
from pathlib import Path

import pytest
from PySide6.QtCore import Qt

from app.services import scanner
from app.services.file_stamp import file_token


@pytest.fixture
def tree(tmp_path, monkeypatch):
    if not file_token(str(tmp_path)):
        pytest.skip("Requires a local NTFS directory with readable identity")
    monkeypatch.setattr(scanner, "_PARALLEL_AFTER", 0)
    monkeypatch.setattr(scanner, "_MIN_FILE_BATCH", 4)
    monkeypatch.setattr(scanner, "_BATCH_SIZE", 12)
    sub = tmp_path / "каталог"
    sub.mkdir()
    for i in range(31):
        (sub / f"{i}.log").write_bytes(b"x" * i)
    (sub / "busy.tmp").write_bytes(b"new")
    (sub / "readme.md").write_bytes(b"text")
    return tmp_path


def scan(root, helpers, *, stop=False, **kwargs):
    worker = scanner.ScanWorker(str(root), **kwargs)
    worker._helpers = helpers
    rows, checkpoints, active, log = [], [], [], []

    def receive(batch):
        rows.extend(batch)
        if worker._pool is not None:
            active.append(True)
            if stop:
                worker.cancel()

    worker.batch_ready.connect(receive, Qt.DirectConnection)
    worker.frontier_update.connect(lambda stack: checkpoints.append((len(rows), stack)),
                                   Qt.DirectConnection)
    worker.log.connect(log.append, Qt.DirectConnection)
    worker.run()
    assert not worker.error and worker._pool is None
    assert checkpoints[-1][0] == len(rows)
    return rows, checkpoints[-1][1], active, log


def comparable(rows):
    return [(r.path, r.parent, r.name, r.size_bytes, r.scan_token, r.category,
             r.risk, r.policy_code, r.rule_id, r.risk_reason) for r in rows]


def test_parallel_scan_matches_serial_including_mixed_batches(tree):
    serial, _, active, _ = scan(tree, 0)
    assert not active
    parallel, pending, active, _ = scan(tree, 2)
    assert active and not pending
    assert len(serial) == 35 and comparable(serial) == comparable(parallel)
    assert all(row.scan_token for row in parallel)


def test_halt_then_resume_does_not_drop_or_duplicate_files(tree):
    serial = scan(tree, 0)[0]
    first, frontier, active, _ = scan(tree, 2, stop=True)
    assert active and frontier and 0 < len(first) < len(serial)
    seen = {r.path.replace("\\", "/").lower() for r in first}
    rest, pending, _, _ = scan(tree, 2, resume_stack=frontier, skip_paths=seen)
    assert not pending
    assert comparable(first + rest) == comparable(serial)


def test_spawn_failure_keeps_original_listing_and_reports_fallback(tree, monkeypatch):
    serial = scan(tree, 0)[0]

    def unavailable(**kwargs):
        raise OSError("no worker process")

    monkeypatch.setattr(scanner, "ProcessPoolExecutor", unavailable)
    rows, pending, active, log = scan(tree, 2)
    assert not pending and not active and comparable(rows) == comparable(serial)
    assert sum("continuing locally" in line for line in log) == 1


def test_changed_file_cannot_gain_token_while_waiting_for_batch(tree, monkeypatch):
    original = scanner.ScanWorker._observe_batch
    changed = []

    def change_first(worker, records):
        if not changed:
            changed.append(records[0][0])
            Path(changed[0]).write_bytes(b"changed" * 100)
        return original(worker, records)

    monkeypatch.setattr(scanner.ScanWorker, "_observe_batch", change_first)
    rows, _, active, _ = scan(tree, 2)
    assert active
    row = next(row for row in rows if row.path == changed[0])
    assert not row.scan_token and row.risk == "Protected"
    assert row.policy_code == "unstable"
