"""Walkthrough reproductions: selected loose files must remain the delete scope."""
from pathlib import Path

import pytest

from app.screens.findings_dashboard import _PreallocDetailPanel
from app.screens.cleanup_dialog import _cleanup_targets_for_item
from app.models.findings_table_model import FindingsTableModel
from app.services import cleanup_engine as engine


def bucket(root, files):
    return dict(path=str(root), name="Loose documents in fixture",
                entity_type="document_folder", risk="Review", category="Documents",
                size_bytes=sum(p.stat().st_size for p in files),
                file_count=len(files), removable_file_paths=[str(p) for p in files])


@pytest.fixture
def files(tmp_path):
    selected, sibling = tmp_path / "selected.txt", tmp_path / "unchecked.txt"
    selected.write_bytes(b"s" * 64)
    sibling.write_bytes(b"u" * 36)
    return selected, sibling


def test_one_file_checkbox_reaches_cleanup_without_its_unchecked_sibling(qapp, files):
    selected, sibling = files
    requests = []
    panel = _PreallocDetailPanel(lambda *_: None, lambda *_: None,
                                recycle_cb=requests.append)
    try:
        panel.populate(bucket(selected.parent, files))
        panel._on_content_toggled(str(selected), True)
        panel._on_recycle()
        targets = _cleanup_targets_for_item(requests[-1])
        assert [Path(t["path"]) for t in targets] == [selected]
        assert sum(t["size_bytes"] for t in targets) == 64
        assert sibling.read_bytes() == b"u" * 36
    finally:
        panel.stop_background_work()
        panel.deleteLater()


def test_unchecking_last_individual_file_never_falls_back_to_whole_group(qapp, files):
    selected, _ = files
    requests = []
    panel = _PreallocDetailPanel(lambda *_: None, lambda *_: None,
                                recycle_cb=requests.append)
    try:
        panel.populate(bucket(selected.parent, files))
        panel._on_content_toggled(str(selected), True)
        panel._on_content_toggled(str(selected), False)
        panel._on_recycle()
        assert not requests or not _cleanup_targets_for_item(requests[-1])
    finally:
        panel.stop_background_work()
        panel.deleteLater()


def test_model_counts_subset_and_explicit_whole_entity_selection(files):
    selected, sibling = files
    model = FindingsTableModel()
    model.set_entities([bucket(selected.parent, files)])
    model.set_file_selection(0, [str(selected)])
    assert model.checked_size() == 64
    assert model.checked_entities()[0]["cleanup_selected_paths"] == [str(selected)]
    model.set_checked_rows([0], True)
    assert "cleanup_selected_paths" not in model.checked_entities()[0]
    assert model.checked_size() == 100
    model.set_file_selection(0, [])
    assert not model.checked_entities()
    model.clear_checked()
    assert model.file_selection(0) is None


def test_confirmation_risk_total_matches_selected_file_total(qapp, files):
    from PySide6.QtWidgets import QLabel
    from app.screens.cleanup_dialog import CleanupConfirmDialog
    selected, _ = files
    scope = {**bucket(selected.parent, files), "cleanup_selected_paths": [str(selected)]}
    dialog = CleanupConfirmDialog([scope])
    try:
        labels = [label.text() for label in dialog.findChildren(QLabel)]
        assert "Review — 1 item(s) · 64 B" in labels
        assert not any("100 B" in label for label in labels)
    finally:
        dialog.deleteLater()


def test_partial_cleanup_model_retains_only_unchecked_bytes(files):
    selected, sibling = files
    model = FindingsTableModel()
    model.set_entities([bucket(selected.parent, files)])
    model.remove_cleaned([str(selected)])
    survivor = model.get_entity(0)
    assert survivor["removable_file_paths"] == [str(sibling)]
    assert survivor["file_count"] == 1 and survivor["size_bytes"] == 36


def test_execution_refuses_parent_sibling_and_path_escape_even_if_queued(files, monkeypatch):
    selected, sibling = files
    root = selected.parent.resolve()
    original_delete = engine._delete_one
    deleted = []

    def contained_delete(entries, result, *rest):
        path = next(iter(entries))
        canonical = Path(path).resolve(strict=True)
        assert canonical.is_relative_to(root) and canonical != root
        assert not engine.has_link_ancestor(path)
        deleted.append(canonical)
        return original_delete(entries, result, *rest)

    monkeypatch.setattr(engine, "_delete_one", contained_delete)
    scope = {**bucket(root, files), "cleanup_selected_paths": [str(selected)]}
    plan = {str(path): engine.PermanentCandidate(engine.cleanup_scope_token(str(path)), 64, False)
            for path in (root, sibling, selected)}
    worker = engine.CleanupWorker(
        paths=[str(root), str(sibling), str(selected)], selection_scopes=[scope],
        mode=engine.CleanupWorker.MODE_PERMANENT, permanent_plan=plan)
    results = []
    worker.finished.connect(results.append)
    worker.run()
    assert deleted == [selected]
    assert results[0].succeeded == [str(selected)]
    assert results[0].total_bytes_freed == 64
    assert sibling.read_bytes() == b"u" * 36
    assert root.exists()


def test_mixed_nested_protected_and_partial_execution_stays_in_disposable_root(tmp_path, monkeypatch):
    from app.services.keep_list import keep
    root = tmp_path.resolve()
    folder = root / "whole-folder"
    nested = folder / "protected-child"
    nested.mkdir(parents=True)
    survivor = nested / "retain.bin"
    survivor.write_bytes(b"protected")
    own = folder / "owned.bin"
    own.write_bytes(b"owned")
    selected = root / "selected.txt"
    failed = root / "locked.txt"
    unchecked = root / "unchecked.txt"
    for path in (selected, failed, unchecked):
        path.write_bytes(b"fixture")
    assert keep(str(nested))
    original_delete = engine._delete_one
    attempted = []

    def contained_delete(entries, result, *rest):
        path = next(iter(entries))
        canonical = Path(path).resolve(strict=True)
        assert canonical.is_relative_to(root) and canonical != root
        assert not engine.has_link_ancestor(path)
        attempted.append(canonical)
        return "Access denied (5)" if canonical == failed else original_delete(entries, result, *rest)

    monkeypatch.setattr(engine, "_delete_one", contained_delete)
    file_scope = {**bucket(root, [selected, failed, unchecked]),
                  "cleanup_selected_paths": [str(selected), str(failed)]}
    folder_scope = dict(path=str(folder), risk="Review", size_bytes=5,
                        contained_paths=[str(nested)], is_dir=True)
    paths = [t["path"] for scope in (file_scope, folder_scope)
             for t in _cleanup_targets_for_item(scope)]
    excluded = {str(folder): [str(nested)]}
    monkeypatch.setattr(engine, "_refuses_to_recycle", lambda *_: "bin_disabled")
    recycle = engine.CleanupWorker(paths, selection_scopes=[file_scope, folder_scope],
        exclude_by_path=excluded, approved_scope=engine.capture_cleanup_scope(paths, excluded))
    refused = []
    recycle.finished.connect(refused.append)
    recycle.run()
    worker = engine.CleanupWorker.for_permanent_retry(refused[0].permanent_candidates)
    results = []
    worker.finished.connect(results.append)
    worker.run()
    assert set(attempted) == {selected, failed, own}
    assert not selected.exists() and not own.exists()
    assert failed.read_bytes() == unchecked.read_bytes() == b"fixture"
    assert survivor.read_bytes() == b"protected"
    assert set(map(Path, results[0].succeeded)) == {selected, own}
    assert list(map(Path, results[0].failed)) == [failed]


def test_explicit_empty_subset_and_foreign_path_never_expand_to_bucket(files):
    selected, _ = files
    for paths in ([], [str(selected.parent / "outside.txt")]):
        scope = {**bucket(selected.parent, files), "cleanup_selected_paths": paths}
        assert _cleanup_targets_for_item(scope) == []


def test_explicitly_selected_ssh_file_is_refused_by_executor(tmp_path, monkeypatch):
    root = tmp_path.resolve()
    protected = root / ".ssh" / "config"
    protected.parent.mkdir()
    protected.write_bytes(b"credential fixture")
    scope = {**bucket(root, [protected]), "cleanup_selected_paths": [str(protected)]}
    monkeypatch.setattr(engine, "_delete_one", lambda *_: pytest.fail("protected deletion attempted"))
    plan = {str(protected): engine.PermanentCandidate(engine.cleanup_scope_token(str(protected)), 18, False)}
    worker = engine.CleanupWorker([str(protected)], selection_scopes=[scope],
        mode=engine.CleanupWorker.MODE_PERMANENT, permanent_plan=plan)
    results = []
    worker.finished.connect(results.append)
    worker.run()
    assert results[0].skipped_protected == [str(protected)]
    assert protected.read_bytes() == b"credential fixture"


def test_cancellation_preserves_the_next_selected_disposable_file(files, monkeypatch):
    selected, next_file = files
    root = selected.parent.resolve()
    native_delete = engine._delete_one
    calls = []
    def contained_delete(entries, result, *rest):
        path = next(iter(entries))
        canonical = Path(path).resolve(strict=True)
        assert canonical.is_relative_to(root) and canonical != root
        assert not engine.has_link_ancestor(path)
        calls.append(canonical)
        outcome = native_delete(entries, result, *rest)
        worker.cancel()
        return outcome
    monkeypatch.setattr(engine, "_delete_one", contained_delete)
    paths = list(map(str, files))
    plan = {path: engine.PermanentCandidate(engine.cleanup_scope_token(path), 64, False)
            for path in paths}
    worker = engine.CleanupWorker.for_permanent_retry(plan)
    results = []
    worker.finished.connect(results.append)
    worker.run()
    assert calls == [selected] and not selected.exists()
    assert next_file.read_bytes() == b"u" * 36
    assert results[0].total_bytes_freed == 64
    assert results[0].cancelled and results[0].unattempted == [str(next_file)]
