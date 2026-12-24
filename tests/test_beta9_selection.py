"""Non-destructive checks of selection, consent and verified previews."""
import os

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QMessageBox

from app.models.deletion_scope import file_paths_of
from app.screens.findings_dashboard import CategoryDetailView


def test_explicit_bulk_is_filtered_and_cancel_is_safe(qapp, monkeypatch):
    view = CategoryDetailView()
    items = [dict(path=f"E:/test/{i}", name=f"item {i}", entity_type="archive_group",
                  risk=risk, size_bytes=123) for i, risk in enumerate(
                      ("Optional", "Review", "Safe", "Protected"))]
    view.set_category("Archives", items)
    monkeypatch.setattr(QMessageBox, "question", lambda *a: QMessageBox.No)
    view._select_risk("Review")
    assert not view._model.checked_entities()
    monkeypatch.setattr(QMessageBox, "question", lambda *a: QMessageBox.Yes)
    view._select_risk("Optional")
    assert [e["risk"] for e in view._model.checked_entities()] == ["Optional"]
    view._select_risk("Review")
    assert {e["risk"] for e in view._model.checked_entities()} == {"Optional", "Review"}
    assert "Recycle Bin" not in view._btn_clean.text()
    view.close()


def test_folder_selection_intersects_scan_and_excludes_nested(tmp_path):
    from app.models.deletion_scope import folder_members
    from types import SimpleNamespace
    root = tmp_path / "demo"
    files = [root / "a", root / "b", root / "other" / "c", tmp_path / "d"]
    item = dict(path=str(root), risk="Optional", entity_type="media_collection",
                contained_paths=[str(root / "other")])
    observed = [SimpleNamespace(path=str(p), size=5, stamp=b"x" if i else b"") for i, p in enumerate(files)]
    item["_folder_members"] = folder_members(item, observed)
    item["cleanup_selected_paths"] = list(map(str, files))
    assert file_paths_of(item) == [str(files[1])]
    item["cleanup_selected_paths"] = []
    assert not file_paths_of(item)


def test_capacity_forecast_uses_verified_sizes_and_per_drive_budget(monkeypatch):
    from app.models.detail_actions import recycle_forecast
    from app.services.cleanup_engine import ScopeCapture, ApprovedFile
    from app.services.recycle_bin import RecyclePolicy
    from app.models import detail_actions
    monkeypatch.setattr(detail_actions, "_policy", lambda p: RecyclePolicy(False, 10))
    capture = ScopeCapture()
    for name, sizes in (("folder", [12, 2]), ("a", [7]), ("b", [7]), ("c", [3])):
        path = os.path.abspath(name)
        capture.files[path] = tuple(ApprovedFile(os.path.join(path, str(i)), b"s", size)
                                    for i, size in enumerate(sizes))
    result = recycle_forecast(capture, list(capture.files))
    assert (result.count, result.size) == (2, 10)
    assert [os.path.basename(p) for p in result.left] == ["folder", "b"]


def test_select_what_fits_keeps_the_rest_out_of_worker_scope(tmp_path, qapp):
    from app.screens.folder_files import FileChoices
    from app.screens.cleanup_dialog import _cleanup_targets_for_item
    from app.services.cleanup_engine import CleanupWorker
    paths = [str(tmp_path / name) for name in ("large", "a", "b", "c")]
    sizes = dict(zip(paths, (20, 7, 7, 3)))
    for path in paths:
        with open(path, "wb") as f:
            f.write(b"x" * sizes[path])
    choices = FileChoices(str(tmp_path), sizes, [], None)
    choices.choose_fitting(10)
    assert choices.checked == {paths[1], paths[3]}
    item = dict(path=str(tmp_path), entity_type="media_collection", risk="Review",
                _folder_members=sizes, cleanup_selected_paths=list(choices.checked))
    targets = _cleanup_targets_for_item(item)
    assert [t["path"] for t in targets] == [paths[1], paths[3]]
    worker = CleanupWorker([t["path"] for t in targets], selection_scopes=[item])
    assert [worker._selection_allows(p) for p in paths] == [False, True, False, True]
    assert not worker._selection_allows(str(tmp_path))


def test_picker_keeps_held_nested_and_new_files_out(qapp, tmp_path, monkeypatch):
    from app.screens.folder_files import FolderFileDialog
    from app.services import cleanup_engine as engine
    from app.services.scanner import ScanWorker

    root = tmp_path / "media"
    root.mkdir()
    nested = root / "nested"
    nested.mkdir()
    for p in (root / "allowed", root / "kept", nested / "other"):
        p.write_bytes(b"abc")
    observations = []
    scan = ScanWorker(str(root))
    scan.batch_ready.connect(observations.extend)
    scan.run()
    (root / "late").write_bytes(b"abc")
    monkeypatch.setattr(engine, "kept_inside", lambda _: [str(root / "kept")])
    item = dict(path=str(root), entity_type="media_collection", risk="Review",
                contained_paths=[str(nested)])
    d = FolderFileDialog(item, observations, [], None)
    try:
        assert d.worker.wait(5000)
        qapp.processEvents()
        assert d.files.paths == [str(root / "allowed")]
    finally:
        d.reject()
        d.deleteLater()


def test_drilled_folder_uses_only_the_selected_file(qapp, tmp_path, monkeypatch):
    from app.screens.folder_files import FolderFileDialog
    from app.models.item_key import item_key
    from types import SimpleNamespace
    from app.screens.cleanup_dialog import _cleanup_targets_for_item

    view = CategoryDetailView()
    view._scan_state = SimpleNamespace(session_context=("s", 1), findings=[],
                                       cleanup_blocked_reason="")
    view.set_category("Archives", [])
    item = dict(path=str(tmp_path), entity_type="media_collection", risk="Review",
                name="Films", is_dir=True, _session_context=("s", 1))
    file = str(tmp_path / "a.mp4")
    requests = []
    monkeypatch.setattr(view, "_whole_scan", lambda: [item])
    monkeypatch.setattr(view._detail_widget, "_recycle_cb", requests.append)

    def select_file(dialog):
        assert dialog.worker.wait(5000)
        dialog.files = SimpleNamespace(paths=[file], checked={file}, sizes={file: 50})
        return 1

    monkeypatch.setattr(FolderFileDialog, "exec", select_file)

    try:
        view._drill_into(item_key(item))
        view._choose_folder_files()
        panel = view._detail_widget
        assert "1 selected" in panel._contents_meta.text()
        assert not panel._contents_section.isHidden()
        panel._on_recycle()
        assert [t["path"] for t in _cleanup_targets_for_item(requests[-1])] == [file]
        assert view._model.checked_entities() == []
    finally:
        view.stop_background_work()
        view.deleteLater()


# ── bulk selection by category ────────────────────────────────────

def group(tmp_path, name, risk="Optional", copies=3):
    from app.models.smart_entity import SmartEntity
    paths = [str(tmp_path / f"{name}{i}.bin") for i in range(copies)]
    volume = os.path.splitdrive(paths[0])[0]
    return SmartEntity(
        path=paths[0], name=name, entity_type="duplicate_group", risk=risk,
        size_bytes=10 * copies, file_count=copies, dup_reclaimable=10 * (copies - 1),
        duplicate_locations=[dict(path=p, volume=volume, size_bytes=10) for p in paths],
        removable_duplicate_paths=paths[1:]).to_dict()


def armed_paths(view):
    from app.screens.cleanup_dialog import _cleanup_targets_for_item
    return {t["path"] for e in view._model.checked_entities()
            for t in _cleanup_targets_for_item(e)}


def test_select_by_risk_follows_the_bulk_selection_rule(qapp, monkeypatch):
    from app.screens.findings_dashboard import _BULK_SELECT_CATEGORIES
    monkeypatch.setattr(QMessageBox, "question", lambda *a: QMessageBox.Yes)
    for category in ("Archives", "Duplicates", "Media", "Images", "Documents",
                     "Downloads", "Applications"):
        view = CategoryDetailView()
        view.set_category(category, [
            dict(path=f"E:/test/{risk}", name=risk, entity_type="archive_group", risk=risk,
                 size_bytes=1) for risk in ("Safe", "Optional", "Review")])
        offered = category in _BULK_SELECT_CATEGORIES
        assert view._select_by_risk.isHidden() is not offered
        assert view._btn_keep_one.isHidden() is (category != "Duplicates")
        for risk in ("Safe", "Optional", "Review"):
            view._select_risk(risk)
        assert len(view._model.checked_entities()) == (3 if offered else 0), category
        view.close()


def test_keep_one_copy_selects_the_rest_and_never_a_whole_group(qapp, monkeypatch, tmp_path):
    asked = []
    answer = [QMessageBox.No]
    monkeypatch.setattr(QMessageBox, "question", lambda *a: asked.append(a) or answer[0])
    groups = [group(tmp_path, "a"), group(tmp_path, "b", "Review", copies=2)]
    whole = group(tmp_path, "whole")          # names its own keeper as an extra
    whole["removable_duplicate_paths"].append(whole["path"])
    system = group(tmp_path, "system", "Protected")
    view = CategoryDetailView()
    view.set_category("Duplicates", groups + [whole, system])
    view._btn_keep_one.click()
    assert not armed_paths(view) and asked[0][-1] == QMessageBox.No
    assert "2 groups" in asked[0][2] and "Review: 1" in asked[0][2]

    answer[0] = QMessageBox.Yes
    view._btn_keep_one.click()
    assert armed_paths(view) == {p for g in groups for p in g["removable_duplicate_paths"]}
    for g in groups:
        assert g["path"] not in armed_paths(view)
    assert not view._btn_keep_one.isEnabled()
    view._clear_selection_state()
    assert view._btn_keep_one.isEnabled()
    view.close()


def test_keep_one_copy_leaves_out_kept_copies_and_filtered_groups(qapp, monkeypatch, tmp_path):
    from app.services.keep_list import keep
    monkeypatch.setattr(QMessageBox, "question", lambda *a: QMessageBox.Yes)
    free, keeper, extra, hidden = (group(tmp_path, n) for n in (
        "free", "keeper", "extra", "hidden"))
    assert keep(keeper["path"]) and keep(extra["removable_duplicate_paths"][1])
    view = CategoryDetailView()
    view.set_category("Duplicates", [free, keeper, extra, hidden])
    view._select_extra_copies()
    assert armed_paths(view) == set(free["removable_duplicate_paths"]
                                    + hidden["removable_duplicate_paths"])
    view._clear_selection_state()
    view._search.setText("free")
    view._apply_search_now()
    view._select_extra_copies()
    assert armed_paths(view) == set(free["removable_duplicate_paths"])
    view.close()


def test_keep_one_copy_drops_an_answer_to_an_older_list(qapp, monkeypatch, tmp_path):
    view = CategoryDetailView()
    view.set_category("Duplicates", [group(tmp_path, "a"), group(tmp_path, "b")])

    def change(*_):
        view._model.setData(view._model.index(0, 0), Qt.Checked, Qt.CheckStateRole)
        return QMessageBox.Yes

    monkeypatch.setattr(QMessageBox, "question", change)
    view._select_extra_copies()
    assert len(view._model.checked_entities()) == 1
    view.close()


# ── rows after a partial cleanup ──────────────────────────────────

def cleaned_view(monkeypatch, category, entities, findings, succeeded, choose):
    """Open *category*, let *choose* tick, then recycle *succeeded* in pretence."""
    from app.models.finding import Finding
    from app.screens import findings_dashboard as fd
    from app.models.detail_actions import BinOutlook
    from app.services.cleanup_engine import CleanupResult
    from app.services.entity_detector import CLASSIFIER_VERSION
    from app.state.scan_state import ScanState
    state = ScanState()
    state._scan_mode = "smart"
    state._classifier_version = CLASSIFIER_VERSION
    state.add_findings([Finding(
        path=path, name=os.path.basename(path), is_dir=False, size_bytes=size, extension="",
        modified=0, accessed=0, parent=os.path.dirname(path)) for path, size in findings.items()])
    state._entities = entities
    result = CleanupResult(succeeded=list(succeeded),
                           bytes_by_path={p: findings[p] for p in succeeded},
                           total_bytes_freed=sum(findings[p] for p in succeeded))

    class Dialog:
        for_good, pick_files = (), None

        def __init__(self, **kwargs):
            pass

        def exec(self):
            state.remove_entities_by_path(set(succeeded), bytes_by_path=result.bytes_by_path)

        def cleanup_result(self):
            return result

    monkeypatch.setattr(fd, "CleanupConfirmDialog", Dialog)
    monkeypatch.setattr(fd, "together_outlook", lambda items: BinOutlook())
    for box in ("information", "question"):         # unexpected here: fail, do not wait
        monkeypatch.setattr(QMessageBox, box, lambda *a: pytest.fail(str(a[1:3])))
    view = CategoryDetailView()
    view.set_scan_state(state)
    view.set_category(category, [e.to_dict() for e in entities])
    choose(view)
    return view


def folder(path, sizes, kind="media_collection"):
    from app.models.smart_entity import SmartEntity
    return SmartEntity(path=path, name=os.path.basename(path), entity_type=kind,
                       size_bytes=sum(sizes), file_count=len(sizes), risk="Review")


def test_a_folder_row_shrinks_and_drops_the_recycled_ticks(qapp, monkeypatch):
    files = {"T:/films/a": 100, "T:/films/b": 80, "T:/films/c": 120, "T:/other/d": 7}
    chosen = {"T:/films/a": 100, "T:/films/b": 80}

    def choose(view):
        view._model.set_file_selection(0, list(chosen), folder_sizes=chosen)
        view._model.set_checked_rows([1], True)
        assert view._sel_count_lbl.text() == "3 selected"

    view = cleaned_view(
        monkeypatch, "Media",
        [folder("T:/films", [100, 80, 120]), folder("T:/other", [7])], files,
        ["T:/films/a"], choose)
    view._show_selected_cleanup(view._model.cleanup_entity(0))
    row = view._model.get_entity(0)
    assert (row["size_bytes"], row["file_count"], row["size"]) == (200, 2, "200 B")
    assert view._model.file_selection(0) == ["T:/films/b"]      # it was not recycled
    assert view._model.is_checked(1)                            # nor was this
    assert view._sel_count_lbl.text() == "2 selected"
    assert "207 B" in view._stats_lbl.text()
    shown = {r._thing["name"]: r._thing["size_bytes"] for r in view._row_pool
             if not r.isHidden()}
    assert shown == {"films": 200, "other": 7}
    view.close()


def test_a_folder_row_with_nothing_ticked_left_is_unticked(qapp, monkeypatch):
    files = {"T:/films/a": 100, "T:/films/b": 80}
    view = cleaned_view(
        monkeypatch, "Media", [folder("T:/films", [100, 80])], files, ["T:/films/a"],
        lambda v: v._model.set_file_selection(
            0, ["T:/films/a"], folder_sizes={"T:/films/a": 100}))
    view._show_selected_cleanup(view._model.cleanup_entity(0))
    assert view._model.get_entity(0)["size_bytes"] == 80
    assert not view._model.is_checked(0) and view._model.file_selection(0) is None
    assert view._sel_count_lbl.text() == "0 selected" and not view._btn_clean.isEnabled()
    view.close()


def test_an_emptied_folder_row_is_unticked(qapp, monkeypatch):
    files = {"T:/films/a": 100}
    view = cleaned_view(monkeypatch, "Media", [folder("T:/films", [100])], files,
                        ["T:/films/a"], lambda v: v._model.set_checked_rows([0], True))
    view._show_selected_cleanup(view._model.get_entity(0))
    row = view._model.get_entity(0)
    assert (row["size_bytes"], row["file_count"]) == (0, 0)
    assert not view._model.is_checked(0)
    view.close()


def test_duplicate_rows_follow_the_copies_that_are_left(qapp, monkeypatch):
    from app.models.smart_entity import SmartEntity

    def copies(name, n):
        paths = [f"T:/{name}/{i}.bin" for i in range(n)]
        return SmartEntity(
            path=paths[0], name=f"{name} · {n} copies", entity_type="duplicate_group",
            risk="Optional", size_bytes=10 * n, file_count=n, dup_reclaimable=10 * (n - 1),
            duplicate_locations=[dict(path=p, volume="T:", size_bytes=10) for p in paths],
            removable_duplicate_paths=paths[1:])

    groups = [copies("whole", 2), copies("part", 3)]
    files = {row["path"]: 10 for g in groups for row in g.duplicate_locations}
    view = cleaned_view(monkeypatch, "Duplicates", groups, files,
                        ["T:/whole/1.bin", "T:/part/1.bin"],
                        lambda v: v._model.set_checked_rows([0, 1], True))
    view._show_cleanup()
    assert view._model.rowCount() == 1
    row = view._model.get_entity(0)
    assert (row["name"], row["file_count"]) == ("part · 2 copies", 2)
    assert row["removable_duplicate_paths"] == ["T:/part/2.bin"]
    assert view._model.checked_entities() == []
    view.close()


# ── nothing fits the Recycle Bin ──────────────────────────────────

NOTHING = "None of these files can go to the Recycle Bin right now."


def small_bin(monkeypatch, limit):
    from app.models import detail_actions
    from app.screens import cleanup_dialog, quick_cleanup
    from app.services.recycle_bin import RecyclePolicy
    for screen in (cleanup_dialog, quick_cleanup):      # no test here may start one
        monkeypatch.setattr(screen, "CleanupWorker", lambda *a, **k: pytest.fail("started"))
    monkeypatch.setattr(detail_actions, "_drive_refusal", lambda path: "")
    monkeypatch.setattr(detail_actions, "_policy", lambda path: RecyclePolicy(False, limit))


def capture_of(sizes):
    from app.services.cleanup_engine import ApprovedFile, ScopeCapture
    capture = ScopeCapture()
    for path, size in sizes.items():
        capture[path] = b"token"
        capture.files[path] = (ApprovedFile(path, b"s", size),)
    capture.file_count, capture.file_bytes = len(sizes), sum(sizes.values())
    return capture


@pytest.mark.parametrize("auto", [False, True])
def test_the_dialog_offers_no_move_when_nothing_fits(qapp, monkeypatch, tmp_path, auto):
    from types import SimpleNamespace
    from app.screens.cleanup_dialog import CleanupConfirmDialog
    small_bin(monkeypatch, 10)
    monkeypatch.setattr(CleanupConfirmDialog, "_start_scope_capture", lambda *_: None)
    sizes = {str(tmp_path / name): 50 for name in "ab"}
    items = [dict(path=p, name=os.path.basename(p), entity_type="cache_folder", risk="Safe",
                  category="Cache & Temp", size_bytes=50, is_dir=False) for p in sizes]
    dialog = CleanupConfirmDialog(items, scan_state=SimpleNamespace(
        findings=[], session_context=("s", 1)), auto_confirm=auto)
    try:
        if auto:
            dialog._on_confirm()                    # queued while the check still runs
            assert dialog._confirm_pending
        dialog._on_scope_captured(capture_of(sizes))
        assert dialog._sub_lbl.text() == NOTHING
        assert not dialog._btn_confirm.isHidden() and not dialog._btn_confirm.isEnabled()
        assert dialog._progress_frame.isHidden() and dialog.windowTitle() == "Nothing to move"
        dialog._update_confirm_btn()
        dialog._on_confirm()
        assert dialog._worker is None and not dialog._btn_confirm.isEnabled()
    finally:
        dialog.deleteLater()
        qapp.processEvents()


def test_the_dialog_still_moves_what_fits(qapp, monkeypatch, tmp_path):
    from types import SimpleNamespace
    from app.screens.cleanup_dialog import CleanupConfirmDialog
    small_bin(monkeypatch, 10)
    monkeypatch.setattr(CleanupConfirmDialog, "_start_scope_capture", lambda *_: None)
    sizes = {str(tmp_path / "a"): 50, str(tmp_path / "b"): 5}
    dialog = CleanupConfirmDialog(
        [dict(path=p, name="x", entity_type="cache_folder", risk="Safe", size_bytes=1,
              is_dir=False) for p in sizes], scan_state=SimpleNamespace(
        findings=[], session_context=("s", 1)))
    dialog._on_scope_captured(capture_of(sizes))
    assert dialog._sub_lbl.text() == "Fits current bin limits · 1 file · 5 B"
    assert dialog._btn_confirm.isEnabled()
    dialog.deleteLater()


@pytest.mark.parametrize("limit, movable", [(2, False), (10, True)])
@pytest.mark.parametrize("confirm", [True, False])
def test_quick_cleanup_offers_no_move_when_nothing_fits(
        qapp, monkeypatch, tmp_path, limit, movable, confirm):
    from app.screens.quick_cleanup import QuickCleanupScreen
    from app.services.quick_cleanup_detector import QuickCleanupCategory
    small_bin(monkeypatch, limit)
    paths = [tmp_path / "a.tmp", tmp_path / "b.tmp"]
    for path in paths:
        path.write_bytes(b"12345678")
    seen = []

    def look(box):
        move = next(b for b in box.buttons() if box.buttonRole(b) == QMessageBox.AcceptRole)
        seen.append((box.text(), move.isEnabled()))
        return 0

    monkeypatch.setattr(QMessageBox, "exec", look)
    screen = QuickCleanupScreen()
    screen.set_settings_store({"confirm_risky_cleanup": confirm})
    screen._on_category_found(QuickCleanupCategory(
        "browser_cache", "Cache", "", list(map(str, paths)), 16, 2))
    screen._on_scan_done()
    screen._btn_clean.click()
    if screen._scope_worker is not None:
        assert screen._scope_worker.wait(5000)
        qapp.processEvents()
    assert screen._worker is None and len(seen) == 1
    assert seen[0] == (("Fits current bin limits · 1 file · 8 B", True) if movable
                       else (NOTHING, False))
    screen.deleteLater()


# ── the advice before a permanent deletion ────────────────────────

def test_advice_reads_every_kind_of_finding_as_coverage_does():
    """One pass over the targets must match asking each finding about each path."""
    from app.models.deletion_scope import coverage, covered_paths
    items = [
        dict(path="C:/root", entity_type="cache_folder", contained_paths=["C:/root/own"]),
        dict(path="c:\\Root\\own\\", entity_type="media_collection"),
        dict(path="C:/root", entity_type="loose_files",
             removable_file_paths=["C:/root/a", "C:/root/own/b"]),
        dict(path="C:/keep", entity_type="duplicate_group",
             removable_duplicate_paths=["C:/root/a", "D:/x/copy", "D:/x/copy"]),
        dict(path="C:/pick", entity_type="media_collection", cleanup_selected_paths=["C:/pick/1"],
             _folder_members={"C:/pick/1": 1, "C:/pick/2": 1}),
        dict(path="C:/pick", entity_type="media_collection", cleanup_selected_paths=[]),
        dict(path="//server/share/films", entity_type="media_collection"),
        dict(path="D:/", entity_type="unknown_folder"),
        dict(path="", entity_type="unknown_folder"),
    ]
    paths = ["C:/root", "C:/ROOT/a", "C:\\root\\own", "C:/root/own/b", "C:/root/owner/c",
             "C:/rooted/a", "C:/keep", "D:/x/copy", "D:/", "C:/pick", "C:/pick/1", "C:/pick/2",
             "//server/share/films/a", "//server/share/other", ""]
    expected = [list(filter(coverage(item), paths)) for item in items]
    assert covered_paths(items, paths) == expected
    assert sum(map(bool, expected)) == 7


@pytest.mark.parametrize("listed", [False, True])
def test_advice_for_two_thousand_findings_is_quick(listed):
    """It runs on the GUI thread and took 7.7 s: every finding asked about every path."""
    from time import perf_counter
    from app.models.permanent_policy import advice as _advice
    paths = [f"C:/films/{i // 50}/{i}" for i in range(2000)]
    items = [dict(path=p, name=f"film {i}", entity_type="media_collection", risk="Review",
                  **({"removable_file_paths": [p]} if listed else {}))
             for i, p in enumerate(paths)]
    targets = dict.fromkeys(paths)
    start = perf_counter()
    text = _advice(targets, items)
    took = perf_counter() - start
    assert text.startswith("Podbye advises keeping all of these.\n• film 0: ")
    assert text.endswith("+1996 more")
    assert took < 1.0, f"{took:.2f} s"
