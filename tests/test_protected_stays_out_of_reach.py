"""What Podbye protects cannot be ticked, in whole or file by file.

Three installer rows of Windows' WinSxS folder said "Leave this alone" above
two live checkboxes and "Only these files are removed", and one tick armed the
toolbar's button. Cleanup would have refused them; the screen should not ask.
"""
from types import SimpleNamespace

import pytest

import app.screens.findings_dashboard as fd
from app.models import finding_case
from app.models.findings_table_model import COL_CHECK
from app.models.item_key import item_key
from PySide6.QtCore import Qt

MB = 1024 ** 2


def _entity(**over):
    return {"path": "C:/none/thing", "name": "thing", "entity_type": "cache_folder",
            "category": "Cache & Temp", "risk": "Safe", "confidence_label": "Verified",
            "size_bytes": MB, "size": "1 MB", "file_count": 2, "folder_count": 0,
            "ai_status": "none", **over}


def _files(tmp_path, **over):
    paths = []
    for name in ("a.msi", "b.msi"):
        (tmp_path / name).write_bytes(b"x" * 1000)
        paths.append(str(tmp_path / name))
    return _entity(**{**dict(path=str(tmp_path), entity_type="installer_group",
                             category="Installers", removable_file_paths=paths), **over})


# ── protection comes before the type ──────────────────────────────

@pytest.mark.parametrize("kind", ["dev_project", "dev_workspace", "portable_app", "application"])
def test_correcting_the_type_does_not_unprotect(monkeypatch, kind):
    from app.services import uninstall_lookup as ul
    command = "C:/Program Files/Kit/unins000.exe"
    monkeypatch.setattr(ul, "find_uninstaller", lambda *_a, **_k: ul.Match(
        ul.Entry("Kit", command, "machine"), 1, True))
    shown = finding_case.prepare(_entity(
        path="C:/Program Files/Kit", entity_type=kind, risk="Protected",
        actionability="protected", uninstall_string=command))
    assert (shown["risk"], shown["actionability"], shown["reclaimable_bytes"]) == (
        "Protected", "protected", 0)
    assert not finding_case.can_tick(shown)


def test_an_unprotected_misread_install_is_still_corrected():
    shown = finding_case.apply_rules(_entity(
        path="C:/Program Files/Kit", entity_type="dev_project", risk="Review"))
    assert (shown["entity_type"], shown["risk"]) == ("application", "Review")


def test_a_verdict_counts_even_where_the_saved_action_disagrees():
    entity = _entity(risk="Protected", actionability="recycle")
    assert not finding_case.can_tick(entity)
    assert finding_case.apply_rules(entity)["actionability"] == "protected"


# ── the files of a protected item ─────────────────────────────────

pytest_qt = pytest.mark.qt


@pytest.fixture
def view(qapp, monkeypatch):
    v = fd.CategoryDetailView()
    v._app_index_cache = {}
    v.resize(1400, 800)
    v.cleaned, v.blocked = [], ""
    monkeypatch.setattr(v, "_run_cleanup", lambda items: v.cleaned.append(items) or False)
    monkeypatch.setattr("app.state.result_freshness.cleanup_block_reason",
                        lambda _state: v.blocked)
    yield v
    v.stop_background_work()
    v.close()
    v.deleteLater()
    qapp.processEvents()


def _shown_rows(panel):
    return [row for row in panel._content_row_pool if not row.isHidden()]


def _open(view, entity):
    view.set_category(entity["category"], [entity])
    entity = view._model.get_entity(0)
    view._show_detail_sidebar(entity)
    return view._detail_widget, entity


@pytest_qt
@pytest.mark.parametrize("over", [dict(risk="Protected", actionability="protected")])
def test_a_protected_items_files_have_no_box_and_no_promise(view, tmp_path, over):
    panel, entity = _open(view, _files(tmp_path, **over))
    rows = _shown_rows(panel)
    assert rows and not any(row._check.isVisibleTo(row) for row in rows)
    assert panel._consequence_lbl.isHidden()

    path = entity["removable_file_paths"][0]
    panel._on_content_toggled(path, True)
    assert panel._checked_files == set()
    view._on_file_selection_changed(entity, [path])
    view._apply_check(0, True)
    assert view._model.checked_entities() == [] and not view._btn_clean.isEnabled()


@pytest_qt
def test_an_ordinary_items_files_keep_both(view, tmp_path):
    panel, entity = _open(view, _files(tmp_path))
    assert all(row._check.isVisibleTo(row) for row in _shown_rows(panel))
    assert "Only these files" in panel._consequence_lbl.text()
    panel._on_content_toggled(entity["removable_file_paths"][0], True)
    assert view._btn_clean.isEnabled()
    panel._on_content_toggled(entity["removable_file_paths"][0], False)
    assert not view._btn_clean.isEnabled()


# ── the toolbar and the panel ask the same questions ──────────────

@pytest_qt
def test_saved_results_disable_both_buttons(view):
    view.blocked = "Scan this location again first."
    panel, _ = _open(view, _entity())
    view._apply_check(0, True)
    assert not panel._btn_recycle.isEnabled() and not view._btn_clean.isEnabled()
    assert view._btn_clean.toolTip() == view.blocked
    view.blocked = ""
    view._update_selection_display()
    assert view._btn_clean.isEnabled() and view._btn_clean.toolTip() == ""


@pytest_qt
def test_a_protected_row_ticked_some_other_way_goes_nowhere(view):
    _open(view, _entity(risk="Protected", actionability="protected"))
    view._model.setData(view._model.index(0, COL_CHECK), Qt.Checked, Qt.CheckStateRole)
    assert not view._btn_clean.isEnabled()
    view._show_cleanup()
    assert view.cleaned == []


@pytest_qt
def test_the_way_to_cleanup_refuses_saved_results(qapp, monkeypatch):
    v = fd.CategoryDetailView()
    try:
        told, context = [], ("s1", 1)
        v._session_context = context
        v._scan_state = SimpleNamespace(
            session_context=context, classifier_is_current=lambda: True,
            results_age_seconds=lambda _now=None: 60,
            restored_without_file_checks=lambda: True)
        monkeypatch.setattr(fd.QMessageBox, "information", lambda *a: told.append(a[2]))
        monkeypatch.setattr(fd, "CleanupConfirmDialog",
                            lambda **_k: pytest.fail("the dialog opened"))
        assert not v._run_cleanup([_entity(_session_context=context)])
        assert len(told) == 1 and "saved results" in told[0]
    finally:
        v.stop_background_work()
        v.deleteLater()
        qapp.processEvents()
