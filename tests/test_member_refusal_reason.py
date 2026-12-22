"""A file the Recycle Bin check refuses mid-folder says why, not "it changed".

A folder passes the Recycle Bin check before cleanup starts; each of its
files is checked again just before Windows would move it. When that second
check refused a file (the bin was turned off meanwhile, a file too large for
it, a policy that could no longer be read), the file was reported as "It
changed after Podbye checked it", which sent people looking for an app
holding it. The reason is now the refusal itself, or "unknown" when the
code is not one Podbye knows.

Only the text changes: the file is still left in place, still counted as a
refusal by Podbye's own check, the run still continues with the next file,
and no permanent deletion is offered. Nothing reaches the Shell: the batch
recycler is a fake that runs Podbye's per-file check and confirms nothing on
disk; permanent deletion fails the test if reached.
"""
import os

import pytest

from app.services import cleanup_engine as engine
from app.services.recycle_api import BatchReceipt
from tests.outcome_helpers import assert_outcome_accounting

KNOWN = ["too_large", "bin_disabled", "policy_unknown", "no_recycle_bin",
         "filesystem_unsupported"]


def run(worker):
    results = []
    worker.finished.connect(results.append)
    worker.run()
    return results[0]


@pytest.fixture
def folder(tmp_path, monkeypatch):
    """A folder of three files; the second is refused by the per-file check."""
    root = tmp_path / "cache"
    root.mkdir()
    files = []
    for name in ("a.bin", "b.bin", "c.bin"):
        (root / name).write_bytes(b"fixture")
        files.append(str(root / name))

    submitted = []

    def recycle_batch(paths, verify, _expected):
        # The real batch calls verify from PreDeleteItem and stops at the
        # first item it refuses, reporting refused=True.
        confirmed = []
        for path in paths:
            submitted.append(path)
            if not verify(path):
                return BatchReceipt(tuple(confirmed), stopped_at=path,
                                    error="Recycling refused or aborted by Windows",
                                    refused=True)
            confirmed.append(path)
        return BatchReceipt(tuple(confirmed))

    monkeypatch.setattr(engine, "_cloud_roots", lambda: {})
    monkeypatch.setattr(engine, "recycle_batch", recycle_batch)
    monkeypatch.setattr(engine, "_recycle_one",
                        lambda *_a, **_k: pytest.fail("single-file recycler was reached"))
    monkeypatch.setattr(engine, "_delete_one",
                        lambda *_a, **_k: pytest.fail("permanent deletion was reached"))
    return str(root), files, submitted


def _refuse_second_file(monkeypatch, files, code):
    # The folder itself passes; only the per-file check sees the refusal.
    monkeypatch.setattr(engine, "_refuses_to_recycle",
                        lambda path, _size: code if path == files[1] else "")


@pytest.mark.parametrize("code", KNOWN)
def test_a_known_refusal_is_reported_as_itself(folder, monkeypatch, code):
    root, files, submitted = folder
    _refuse_second_file(monkeypatch, files, code)
    result = run(engine.CleanupWorker([root],
                                       approved_scope=engine.capture_cleanup_scope([root])))

    assert result.errors_by_path[files[1]] == engine.MEMBER_REFUSAL_REASONS[code]
    assert result.errors_by_path[files[1]] != engine.SCOPE_REASONS["changed"]
    # Outcome unchanged: left in place as Podbye's own refusal, the run
    # continued with the next file, nothing offered for permanent deletion.
    assert result.failed == [files[1]]
    assert engine.count_verification_failures(result.failed, result.errors_by_path) == 1
    assert result.succeeded == [files[0], files[2]]
    assert submitted == files
    assert not result.unverified and not result.unattempted
    assert not result.permanent_candidates and not result.skipped_not_recyclable
    assert os.path.exists(files[1])
    assert_outcome_accounting(result, files)  # a folder is accounted file by file


def test_an_unrecognised_refusal_is_reported_as_unknown(folder, monkeypatch):
    root, files, _submitted = folder
    _refuse_second_file(monkeypatch, files, "a_code_podbye_does_not_know")
    result = run(engine.CleanupWorker([root],
                                       approved_scope=engine.capture_cleanup_scope([root])))

    assert result.errors_by_path[files[1]] == engine.MEMBER_REFUSAL_UNKNOWN
    assert result.failed == [files[1]]
    assert engine.count_verification_failures(result.failed, result.errors_by_path) == 1
    assert not result.permanent_candidates


def test_the_reason_for_each_code():
    assert {code: engine.member_refusal_reason(code) for code in KNOWN} == \
        engine.MEMBER_REFUSAL_REASONS
    assert engine.member_refusal_reason("") == engine.MEMBER_REFUSAL_UNKNOWN
    assert engine.member_refusal_reason("other") == engine.MEMBER_REFUSAL_UNKNOWN


@pytest.mark.parametrize("code", ["de", "es", "fr", "pl", "uk"])
def test_every_reason_is_translated(code):
    import json
    from pathlib import Path
    path = Path(__file__).resolve().parent.parent / "app" / "locales" / f"{code}.json"
    table = json.loads(path.read_text(encoding="utf-8"))
    for text in [*engine.MEMBER_REFUSAL_REASONS.values(), engine.MEMBER_REFUSAL_UNKNOWN]:
        assert table.get(text) and table[text] != text, text
