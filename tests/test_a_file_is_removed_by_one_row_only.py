"""No file belongs to two rows, so nothing is counted or recycled twice.

Two reports, one question. A smoke-test scan listed "Cache - Bigcache" beside
"BigCache" with 0 B, which looked like one folder listed twice: it is a folder
and the only folder inside it, and the outer row owns nothing.

A real C: scan did hold an overlap. A folder named "downloads" or "documents"
is opened up wherever it sits, so its loose files get rows of their own - and
the folder around it still counted them, and would have taken them with it.

Real scans of small temporary trees. The Shell is recorded, never called.
"""
import os
import time

import pytest
from PySide6.QtWidgets import QLabel

from app.models.deletion_scope import deletion_scope_bytes, excluded_paths, is_folder_backed
from app.models.detail_actions import recycle_forecast
from app.models.entity_contents import findings_kept, items_summary
from app.models.smart_entity import SmartEntity
from app.screens.cleanup_dialog import CleanupConfirmDialog, _cleanup_targets_for_item
from app.screens.history import _cleanup_assessment_for_history, _cleanup_status
from app.services import cleanup_engine as engine
from app.services.cleanup_result_classifier import listed_apart_text
from app.services.entity_detector import _enforce_disjoint_sizes, detect_entities
from app.services.scanner import ScanWorker
from app.state.session_store import load_cleanup_records


def _write(path, size):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * size)


def _scan(root):
    found = []
    scan = ScanWorker(str(root))
    scan.batch_ready.connect(found.extend)
    scan.run()
    return found, detect_entities(found, str(root))


def _opened_up(tmp_path):
    """A folder whose "downloads" is opened up, loose files and all."""
    store = tmp_path / "disk" / "Workbench"
    _write(store / "engine.dat", 3_000_000)
    _write(store / "notes.xyz", 200_000)
    for part in range(4):
        _write(store / "downloads" / f"part{part}" / "piece.xyz", 60_000)
    _write(store / "downloads" / "big.zip", 2_500_000)
    _write(store / "downloads" / "readme.pdf", 40_000)
    _write(store / "downloads" / "guide.pdf", 50_000)
    return tmp_path / "disk"


def _one_folder_inside_another(tmp_path):
    for number in range(6):
        _write(tmp_path / "disk" / "BigCache" / "cache" / f"block{number}.bin", 300_000)
    _write(tmp_path / "disk" / "other" / "a.xyz", 200_000)
    return tmp_path / "disk"


def _named(rows, name):
    return next(r for r in rows if r["name"].lower() == name.lower())


def _clean(rows, found, monkeypatch):
    """What the confirmation counts and what a cleanup of *rows* submits."""
    targets = [t for row in rows for t in _cleanup_targets_for_item(row, measure=False)]
    paths = [t["path"] for t in targets]
    excludes = {t["path"]: t["cleanup_exclude_paths"] for t in targets
                if t.get("cleanup_exclude_paths")}
    capture = engine.capture_cleanup_scope(paths, excludes, observations=found)
    sent, results = [], []
    monkeypatch.setattr(engine, "_recycle_one", lambda path, *_: sent.append(path))
    worker = engine.CleanupWorker(paths, exclude_by_path=excludes,
                                  approved_scope=capture.snapshot(), selection_scopes=rows)
    worker.finished.connect(results.append)
    worker.run()
    return capture, recycle_forecast(capture, paths), sent, results[0]


@pytest.mark.parametrize("build", (_opened_up, _one_folder_inside_another))
@pytest.mark.parametrize("backwards", (False, True))
def test_ticking_every_row_counts_and_recycles_each_file_once(
        qapp, tmp_path, monkeypatch, recording_batch, build, backwards):
    disk = build(tmp_path)
    found, entities = _scan(disk)
    rows = [e.to_dict() for e in entities][::-1 if backwards else 1]
    files = {f.path: f.size_bytes for f in found if not f.is_dir}
    total = sum(files.values())

    assert sum(map(deletion_scope_bytes, rows)) == total
    assert sum(r["file_count"] for r in rows) == len(files)
    capture, forecast, sent, result = _clean(rows, found, monkeypatch)
    assert (capture.file_count, capture.file_bytes) == (len(files), total)
    assert (forecast.count, forecast.size) == (len(files), total)
    assert sorted(map(os.path.normcase, sent)) == sorted(map(os.path.normcase, files))
    # History and the statistics record this figure.
    assert result.total_bytes_freed == total
    assert not result.failed


def test_a_folder_around_one_folder_owns_nothing_of_it(qapp, tmp_path, monkeypatch,
                                                       recording_batch):
    """L9 itself: two rows, two folders, and the 0 B one takes no file."""
    found, entities = _scan(_one_folder_inside_another(tmp_path))
    rows = [e.to_dict() for e in entities]
    outer = _named(rows, "BigCache")

    assert outer["size_bytes"] == 0
    assert [os.path.basename(p) for p in excluded_paths(outer)] == ["cache"]
    assert _clean([outer], found, monkeypatch)[2] == []


def test_a_folder_leaves_the_files_that_have_their_own_row(qapp, tmp_path, monkeypatch,
                                                           recording_batch):
    found, entities = _scan(_opened_up(tmp_path))
    rows = [e.to_dict() for e in entities]
    outer = _named(rows, "Workbench")

    assert outer["size_bytes"] == 3_200_000
    assert outer["contained_bytes"] == 2_830_000
    sent = _clean([outer], found, monkeypatch)[2]
    assert sorted(map(os.path.basename, sent)) == ["engine.dat", "notes.xyz"]


def test_the_panel_counts_rows_and_not_the_files_in_them(qapp, tmp_path):
    """One zip, one row for two documents and four folders are six findings."""
    _, entities = _scan(_opened_up(tmp_path))
    rows = [e.to_dict() for e in entities]
    outer = _named(rows, "Workbench")
    kept = excluded_paths(outer)

    assert len(kept) == 7
    assert findings_kept(kept, rows) == 6
    items = items_summary(outer, rows, restrict_to=kept, total_bytes=outer["contained_bytes"])
    assert len(items.rows) == 6 and not items.deeper
    assert sum(r.size_bytes for r in items.rows) == items.total_bytes == 2_830_000


def test_cleaning_the_file_row_lets_the_folder_go_on(qapp, tmp_path):
    """A list entry that is gone from the disk would block the whole folder."""
    from app.state.scan_state import ScanState
    found, entities = _scan(_opened_up(tmp_path))
    state = ScanState()
    state._findings, state._entities = found, entities
    row = next(e for e in entities if e.name == "Loose documents in downloads")

    state.remove_entities_by_path(set(row.removable_file_paths))

    outer = next(e for e in state._entities if e.name == "Workbench")
    assert outer.size_bytes == 3_200_000
    assert outer.contained_bytes == 2_740_000
    assert not [p for p in outer.contained_paths if p.endswith(".pdf")]


def _a_safe_folder_with_review_files(tmp_path):
    """The real case: a Safe folder, documents in it rated Review by their row."""
    from app.services.entity_detector import CLASSIFIER_VERSION
    from app.state.scan_state import ScanState
    found, entities = _scan(_opened_up(tmp_path))
    outer = next(e for e in entities if e.name == "Workbench")
    review = next(e for e in entities if e.name == "Loose documents in downloads")
    outer.risk = "Safe"
    assert review.risk == "Review"
    state = ScanState()
    state._session_id, state._scan_mode = "s", "smart"
    state._classifier_version = CLASSIFIER_VERSION
    state.add_findings(found)
    state._entities = entities
    return state, outer, review


def _until(qapp, done):
    deadline = time.monotonic() + 20
    while not done():
        assert time.monotonic() < deadline, "it did not finish"
        qapp.processEvents()
        time.sleep(0.005)


def _confirm(qapp, state, rows):
    dialog = CleanupConfirmDialog([r.to_dict() for r in rows], scan_state=state,
                                  session_id=state.session_context[0])
    _until(qapp, lambda: dialog._approved_scope is not None)
    return dialog


def _says(dialog):
    return [label.text() for label in dialog.findChildren(QLabel)
            if not label.isHidden() and "listed separately" in label.text()]


@pytest.mark.parametrize("both", (False, True))
def test_review_files_go_only_with_their_own_row(qapp, tmp_path, monkeypatch,
                                                 recording_batch, both):
    """Through the real confirmation: the rest of the folder goes, they stay."""
    state, outer, review = _a_safe_folder_with_review_files(tmp_path)
    sent = []
    monkeypatch.setattr(engine, "_recycle_one", lambda path, *_: sent.append(path))
    monkeypatch.setattr(engine, "_cloud_roots", lambda: {})
    dialog = _confirm(qapp, state, [outer, review] if both else [outer])
    try:
        assert dialog._btn_confirm.isEnabled()
        # The zip and the four parts have rows of their own as well.
        stay = f"{5 if both else 7} files stay because they're listed separately."
        assert _says(dialog) == [stay]
        dialog._btn_confirm.click()
        _until(qapp, lambda: dialog._result is not None)
        documents = ["guide.pdf", "readme.pdf"] if both else []
        assert sorted(map(os.path.basename, sent)) == sorted(
            ["engine.dat", "notes.xyz", *documents])
        assert not dialog._result.failed
        assert dialog._result.total_bytes_freed == 3_200_000 + 90_000 * both
        assert any(e.name == review.name for e in state._entities) is not both
        assert any(stay in text for text in _says(dialog))
        record = load_cleanup_records()[0]
        assert record["listed_apart_count"] == (5 if both else 7)
        assert _cleanup_status(record)[0] == "Partial"
        assert _cleanup_assessment_for_history(record).explanation_text == stay
    finally:
        dialog.reject()
        dialog.deleteLater()


def test_a_folder_cleaned_whole_is_not_called_partial(qapp, tmp_path, monkeypatch,
                                                      recording_batch):
    """Every row ticked: nothing stays, so nothing is said."""
    state, *_ = _a_safe_folder_with_review_files(tmp_path)
    monkeypatch.setattr(engine, "_recycle_one", lambda *_: None)
    monkeypatch.setattr(engine, "_cloud_roots", lambda: {})
    dialog = _confirm(qapp, state, list(state._entities))
    try:
        assert not _says(dialog)
        dialog._btn_confirm.click()
        _until(qapp, lambda: dialog._result is not None)
        record = load_cleanup_records()[0]
        assert not record["listed_apart_count"]
        assert _cleanup_status(record)[0] == "Complete"
    finally:
        dialog.reject()
        dialog.deleteLater()


def test_a_folder_that_owns_nothing_says_where_its_files_are(qapp, tmp_path):
    """L9's 0 B row on its own: nothing to move, because it is all listed apart."""
    from app.state.scan_state import ScanState
    found, entities = _scan(_one_folder_inside_another(tmp_path))
    state = ScanState()
    state._session_id = "s"
    state.add_findings(found)
    state._entities = entities
    dialog = _confirm(qapp, state, [next(e for e in entities if e.name == "BigCache")])
    try:
        assert not dialog._btn_confirm.isEnabled()
        assert _says(dialog) == ["6 files stay because they're listed separately."]
    finally:
        dialog.reject()
        dialog.deleteLater()


def test_one_file_and_every_language_have_their_own_words(qapp):
    from app import i18n
    before = i18n.get_language()
    try:
        assert listed_apart_text(1) == "1 file stays because it's listed separately."
        texts = set()
        for language in i18n.LANGUAGES:
            i18n.set_language(language)
            texts.add((listed_apart_text(1), listed_apart_text(1234)))
            assert "1,234" in listed_apart_text(1234)
        assert len(texts) == len(i18n.LANGUAGES) == 6
    finally:
        i18n.set_language(before)


def test_a_permanent_deletion_is_recorded_as_partial_too(qapp, tmp_path, monkeypatch):
    from app.screens.permanent_cleanup import PermanentCleanupDialog
    state, outer, review = _a_safe_folder_with_review_files(tmp_path)
    monkeypatch.setattr(engine, "_cloud_roots", lambda: {})
    monkeypatch.setattr(engine, "_refuses_to_recycle", lambda *_: "too_large")
    monkeypatch.setattr(engine, "_recycle_one", lambda *_: pytest.fail("recycled"))
    monkeypatch.setattr(engine, "_delete_one", lambda *_: None)      # recorded, not made
    dialog = PermanentCleanupDialog.for_findings(
        [outer.to_dict()], session_id="s", observations=state.findings)
    try:
        _until(qapp, lambda: dialog._plan is None)
        assert "Will stay on disk" in dialog._stays.text()
        if dialog._understood is not None:
            dialog._understood.setChecked(True)
        dialog._start()
        _until(qapp, lambda: dialog.result is not None)
        record = load_cleanup_records()[0]
        assert (record["mode"], record["listed_apart_count"]) == ("permanent", 7)
        assert _cleanup_status(record)[0] == "Partial"
    finally:
        dialog.reject()
        dialog.deleteLater()


def test_permanent_deletion_leaves_them_too(qapp, tmp_path, monkeypatch):
    from app.screens.permanent_cleanup import PlanWorker
    state, outer, review = _a_safe_folder_with_review_files(tmp_path)
    monkeypatch.setattr(engine, "_cloud_roots", lambda: {})
    monkeypatch.setattr(engine, "_refuses_to_recycle", lambda *_: "too_large")
    monkeypatch.setattr(engine, "_recycle_one", lambda *_: pytest.fail("recycled"))
    monkeypatch.setattr(engine, "_delete_one", lambda *_: pytest.fail("deleted"))
    results = []
    plan = PlanWorker([outer.to_dict()], observations=state.findings)
    plan.finished.connect(results.append)
    plan.run()

    assert sorted(map(os.path.basename, results[0].permanent_candidates)) == [
        "engine.dat", "notes.xyz"]


def test_a_listed_file_that_is_gone_blocks_the_folder_and_says_scan_again(
        qapp, tmp_path, monkeypatch):
    state, outer, _ = _a_safe_folder_with_review_files(tmp_path)
    outer.contained_paths.append(os.path.join(outer.path, "downloads", "deleted-since.pdf"))
    dialog = _confirm(qapp, state, [outer])
    try:
        assert not dialog._btn_confirm.isEnabled()
        assert "scan again" in dialog._scope_lbl.text()
    finally:
        dialog.reject()
        dialog.deleteLater()


@pytest.mark.parametrize("raw_rows", (True, False))
def test_a_scan_saved_before_this_is_told_apart_when_opened(qapp, tmp_path, raw_rows):
    from app.state.scan_state import ScanState
    state, outer, review = _a_safe_folder_with_review_files(tmp_path)
    current = [e.to_dict() for e in state._entities]
    now = next(e for e in current if e["name"] == "Workbench")
    before = dict(now, contained_paths=[p for p in now["contained_paths"] if os.path.isdir(p)],
                  contained_bytes=240_000, contained_files=4,
                  size_bytes=now["size_bytes"] + 2_590_000, file_count=now["file_count"] + 3)
    saved = [before if e is now else e for e in current]
    for rows in (saved, current):       # opening a current one changes nothing
        opened = ScanState()
        opened.restore_from_session({
            "session_id": "s", "classifier_version": state._classifier_version,
            "entities": rows,
            "findings": [f.to_dict() for f in state.findings] if raw_rows else []})
        got = next(e.to_dict() for e in opened._entities if e.name == "Workbench")
        assert sorted(got["contained_paths"]) == sorted(now["contained_paths"])
        for field in ("size_bytes", "size", "file_count", "contained_bytes", "contained_files"):
            assert got[field] == now[field], field


class _Scan:
    """What _enforce_disjoint_sizes reads: three archives, two of them deeper."""
    subtree_entity_paths = {"c:/u/zips"}

    def __init__(self, *names):
        self.findings = [SmartFile(f"C:/U/Zips/{name}") for name in names]

    def subtree(self, _):
        return 30, 3, 1, 0, 0


class SmartFile:
    is_dir, size_bytes = False, 10

    def __init__(self, path):
        self.path = path


@pytest.mark.parametrize("own, left", ((["a.zip", "downloads/b.zip"], ["a.zip"]),
                                       (["downloads/b.zip"], ["downloads/b.zip"])))
def test_a_row_that_removes_a_list_never_becomes_a_whole_folder(own, left):
    outer = SmartEntity(path="C:/U/Zips", name="Zips", entity_type="archive_group",
                        size_bytes=30, file_count=3,
                        removable_file_paths=[f"C:/U/Zips/{name}" for name in own])
    inner = SmartEntity(path="C:/U/Zips/downloads/b.zip", name="b.zip",
                        entity_type="archive_group", size_bytes=10, file_count=1,
                        removable_file_paths=["C:/U/Zips/downloads/b.zip"])

    _enforce_disjoint_sizes(_Scan(*own), [outer, inner], lambda *_: None)

    assert outer.removable_file_paths == [f"C:/U/Zips/{name}" for name in left]
    assert not is_folder_backed(outer.to_dict())
    assert outer.size_bytes + inner.size_bytes == 30
