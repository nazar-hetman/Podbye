"""One item, one case: the rules in docs/ui-case-matrix.md.

Every example here was wrong on a real scan. A browser cache was told to use
"the application's own uninstaller", a protected Windows folder led with "Run
uninstaller", and 97 of 127 programs said to uninstall them and offered only
the Recycle Bin.
"""
from types import SimpleNamespace

import pytest
from PySide6.QtWidgets import QMessageBox

import app.screens.findings_dashboard as fd
from app.models import detail_actions as da
from app.models import finding_case as fc
from app.services import uninstall_lookup as ul

GB = 1024 ** 3
PF = "C:/Program Files/"


def _entity(**over):
    size = over.get("size_bytes", GB)
    return {"path": "C:/none/thing", "name": "thing", "entity_type": "cache_folder",
            "entity_type_label": "Cache / Temp Folder", "category": "Cache & Temp",
            "risk": "Safe", "confidence_label": "Strong", "size_bytes": size,
            "size": fd._format_size(size), "file_count": 10, "folder_count": 2,
            "ai_status": "none", **over}


def _app(path=PF + "Acme", **over):
    return _entity(path=path, name="Acme", entity_type="application", risk="Review",
                   category="Applications", entity_type_label="Installed Application",
                   **over)


# ── whose uninstaller is it ───────────────────────────────────────

@pytest.fixture
def runnable(monkeypatch):
    monkeypatch.setattr(ul, "uninstaller_is_runnable", bool)


def _listed(name, command, location=""):
    return ul._make(name, command, "machine", location)


def test_an_uninstaller_in_the_folder_is_found_without_a_location(runnable):
    ollama = _listed("Ollama", '"C:\\P\\Ollama\\unins000.exe"')
    assert ul.find_uninstaller("C:/P/Ollama", entries=[ollama]).entry is ollama


def test_a_game_does_not_lend_its_uninstaller_to_the_launcher(runnable):
    """Real: one game named no location, so Steam's 14.7 GB folder offered to
    run that game's uninstaller as its own."""
    game = _listed("Some Game", '"E:\\Steam\\steam.exe" steam://uninstall/322330')
    match = ul.find_uninstaller("E:/Steam", entries=[game])
    assert match.entry is None
    placed = _listed("Some Game", '"E:\\Steam\\steam.exe" steam://uninstall/1',
                     "E:\\Steam\\steamapps\\common\\Game")
    assert ul.find_uninstaller("E:/Steam", entries=[placed]).entry is None
    assert ul.find_uninstaller("E:/Steam/steamapps/common/Game",
                               entries=[placed]).entry is placed


def test_a_folder_of_several_programs_has_no_uninstaller(runnable):
    entries = [_listed(n, f'"C:\\Program Files\\V\\{n}\\u.exe"',
                       f"C:\\Program Files\\V\\{n}") for n in ("A", "B")]
    match = ul.find_uninstaller(PF + "V", entries=entries)
    assert match.entry is None and match.inside == 2


def test_an_msi_package_is_only_known_by_name(runnable):
    msi = _listed("Tailscale", "MsiExec.exe /X{1}")
    match = ul.find_uninstaller(PF + "Tailscale", entries=[msi])
    assert match.entry is None and match.listed


def test_two_uninstallers_for_one_folder_are_not_guessed_between(runnable):
    entries = [_listed(n, f'"C:\\P\\X\\{n}.exe"') for n in ("u1", "u2")]
    assert ul.find_uninstaller("C:/P/X", entries=entries).entry is None
    assert ul.find_uninstaller("C:/P/X", entries[1].command, entries).entry is entries[1]


def test_a_command_windows_no_longer_lists_for_this_folder_is_not_run(runnable):
    """What the scan recorded, alone or listed for another place, is no match."""
    command = '"C:\\P\\Acme\\unins.exe"'
    assert ul.find_uninstaller("C:/P/Acme", command, []) == ul.Match()
    moved = _listed("Acme", command, "D:\\Acme")
    assert ul.find_uninstaller("C:/P/Acme", command, [moved]).entry is None
    launcher = _listed("Suite", '"C:\\P\\Acme\\bin\\setup.exe" /x Acme')
    assert ul.find_uninstaller("C:/P/Acme", launcher.command, [launcher]).entry is None


@pytest.mark.parametrize("reason,label", [
    ("Installed application from registry: Acme", "Likely"),
    ("Steam game installation", "Verified")])
def test_only_a_current_entry_verifies_a_program(runnable, reason, label):
    app = _app(confidence_label="Verified", risk_reason=reason, uninstall_string="old")
    entry = _listed("Acme", '"C:\\Program Files\\Acme\\u.exe"')
    assert fc.with_uninstaller(
        app, lambda *_: ul.Match(None, 2, True))["confidence_label"] == label
    changed = fc.with_uninstaller(app, lambda *_: ul.Match(entry, 1, True))
    assert (changed["confidence_label"], changed["uninstall_string"]) == (
        "Verified", entry.command)


# ── the case decides ──────────────────────────────────────────────

def test_windows_own_folders_are_protected():
    for path in (PF + "Windows Defender", "C:/Program Files (x86)/Common Files"):
        fixed = fc.apply_rules(_app(path))
        assert fixed["risk"] == "Protected" and not fc.can_tick(fixed)
    for path in (PF + "Acme", "C:/tools/Common Files", PF + "Acme/Common Files"):
        assert fc.apply_rules(_app(path))["risk"] == "Review"


def test_a_cache_is_never_told_to_use_an_uninstaller():
    parts = [_entity(path=f"C:/none/{n}") for n in "ab"]
    for entity in (_entity(), {**_entity(), "is_group": True, "group_parts": parts}):
        assert "ninstall" not in " ".join(fc.describe(entity))


@pytest.mark.parametrize("reason", [
    "entity type: mixed_folder", "Content analysis", "Ungrouped folder",
    "Known monolith distribution: ffmpeg", "Portable application marker: steam.exe"])
def test_the_name_of_a_rule_is_not_a_reason(reason):
    assert fc.stored_reason({"risk_reason": reason}) == ""


def test_a_reason_that_says_something_is_kept():
    entity = _entity(risk_reason="Chrome rebuilds it as you browse")
    assert fc.describe(entity)[0] == "Chrome rebuilds it as you browse"


def test_a_groups_reason_is_named_as_one_parts():
    parts = [_entity(path="C:/none/a", size_bytes=5, risk_reason="About A."),
             _entity(path="C:/none/b", size_bytes=1, risk_reason="About B.")]
    what, meaning = fc.describe({"is_group": True, "group_parts": parts})
    assert "About" not in what
    assert "The largest one: About A." in meaning and "About B" not in meaning


@pytest.mark.parametrize("entity,through", [
    (_app(), True),
    (_app("C:/tools/x"), False),
    (_app("C:/tools/x", listed_in_windows=True), True),
    (dict(_app("C:/tools/x"), entity_type="portable_app"), False),
    (dict(_app("E:/Steam", programs_inside=4), entity_type="portable_app"), True),
    (_entity(path="C:/U/AppData/Local/Packages/Clip", entity_type="application_data"), True),
    (_entity(path="C:/U/AppData/Roaming/Clip", entity_type="application_data"), False),
    (_entity(), False),
])
def test_what_is_removed_through_windows(entity, through):
    assert fc.leaves_through_windows(entity) is through


# ── on the panel ──────────────────────────────────────────────────

@pytest.fixture
def view(qapp, monkeypatch):
    monkeypatch.setattr(ul, "installed_entries", lambda: [])
    v = fd.CategoryDetailView()
    v._app_index_cache = {}
    v.resize(1400, 900)
    v.cleaned = []
    monkeypatch.setattr(v, "_run_cleanup", lambda items, **kwargs: v.cleaned.append(items) or False)
    yield v
    v.stop_background_work()
    v.close()
    v.deleteLater()
    qapp.processEvents()


def _open(view, *entities, category="Applications"):
    view.set_category(category, list(entities))
    return view._detail_widget


def test_a_protected_folder_never_offers_an_uninstaller(view, monkeypatch):
    monkeypatch.setattr(fd, "_has_uninstaller", lambda _e: True)
    panel = _open(view, _app(PF + "Microsoft", uninstall_string="x",
                             **{"actionability": "protected"}) | {"risk": "Protected"})
    assert panel._btn_uninstall.isHidden() and panel._btn_primary.isHidden()
    assert panel._btn_recycle.isHidden()


def test_a_program_without_an_uninstaller_leads_to_windows_list(view, monkeypatch):
    opened = []
    monkeypatch.setattr(fd.os, "startfile", opened.append, raising=False)
    panel = _open(view, _app())
    assert panel._btn_primary.text() == "Uninstall in Settings…"
    assert panel._btn_recycle.isHidden(), "recycling the folder is not uninstalling"
    panel._btn_primary.click()
    assert opened == ["ms-settings:appsfeatures"] and view.cleaned == []


def _group(*risks):
    root = "C:/Users/n/AppData/Local/Contoso"
    return [_entity(path=f"{root}/{i}/Cache", name=f"Cache {i}", size_bytes=GB,
                    risk=risk) for i, risk in enumerate(risks)]


def test_a_groups_button_removes_its_safe_parts_and_says_so(view):
    panel = _open(view, *_group("Safe", "Safe", "Review"), category="Cache & Temp")
    assert panel._current_entity["is_group"]
    assert panel._rec_status_lbl.text() == "2 safe · 1 review"
    assert panel._btn_primary.text() == "Move 2 safe parts to Recycle Bin · 2.0 GB"
    panel._btn_primary.click()
    assert [e["risk"] for e in view.cleaned[0]] == ["Safe", "Safe"]


def test_ticking_a_part_changes_what_the_button_takes(view):
    panel = _open(view, *_group("Safe", "Safe", "Review"), category="Cache & Temp")
    row = next(r for r, e in panel._parts if e["risk"] == "Review")
    view._set_checked_state(row, True)
    assert panel._btn_primary.text() == "Move 1 ticked part to Recycle Bin · 1.0 GB"
    panel._btn_primary.click()
    assert [e["risk"] for e in view.cleaned[0]] == ["Review"]


def test_a_group_with_nothing_safe_waits_for_a_tick(view):
    panel = _open(view, *_group("Review", "Review"), category="Cache & Temp")
    assert not panel._btn_primary.isEnabled()
    assert panel._primary_step.note.text() == "Tick the parts you want to remove."


def test_a_rescan_disables_a_groups_button(view, monkeypatch):
    panel = view._detail_widget
    panel._blocked_cb = lambda: "Rescan required: because."
    _open(view, *_group("Safe", "Safe"), category="Cache & Temp")
    assert not panel._btn_primary.isEnabled()
    assert panel._primary_step.note.text() == "Rescan required: because."


def test_clearing_the_last_tick_means_nothing_is_selected(view):
    """It used to fall back to every Safe part: untick one, lose three."""
    panel = _open(view, *_group("Safe", "Safe", "Safe"), category="Cache & Temp")
    assert panel._btn_primary.isEnabled(), "nobody has chosen: Safe is suggested"

    view._set_checked_state(0, True)
    assert "1 ticked part" in panel._btn_primary.text()
    view._set_checked_state(0, False)
    assert panel._parts_scope() == ([], True)
    assert not panel._btn_primary.isEnabled()
    assert "Nothing is ticked" in panel._primary_step.note.text()
    panel._btn_primary.click()
    assert view.cleaned == []

    # The footer's own Clear is the same decision.
    view._set_checked_state(1, True)
    view._clear_selection_state()
    assert panel._parts_scope() == ([], True)


def test_a_choice_podbye_took_away_says_so_and_selects_nothing(view, monkeypatch):
    entities = _group("Safe", "Safe", "Review")
    panel = _open(view, *entities, category="Cache & Temp")
    view._set_checked_state(2, True)
    kept = []
    monkeypatch.setattr(fd, "is_kept", lambda p: p in kept)
    monkeypatch.setattr(fd, "can_keep", lambda _p: True)
    monkeypatch.setattr(fd, "keep_path", lambda p: kept.append(p) or True)
    monkeypatch.setattr("app.services.keep_list.is_kept", lambda p: p in kept)
    view._toggle_keep(entities[2]["path"])
    view._inspect_parent()
    assert panel._current_entity["is_group"]
    assert panel._parts_scope() == ([], True)
    assert "because these items changed" in panel._primary_step.note.text()


def test_the_three_kinds_of_no_tick_stay_apart():
    from app.models.findings_table_model import (
        CHOSEN, CLEARED, NEVER_CHOSEN, RESET, FindingsTableModel)
    model = FindingsTableModel()
    parts = _group("Safe", "Safe", "Safe")
    model.set_entities(parts)
    rows = range(3)
    assert model.choice_state(rows) == NEVER_CHOSEN
    model.set_checked_rows([0, 1])
    assert model.choice_state(rows) == CHOSEN and model.choice_state([2]) == NEVER_CHOSEN
    model.set_checked_rows([0, 1], False)
    assert model.choice_state(rows) == CLEARED
    # New results under the same screen: a tick is gone, and not by choice.
    model.set_checked_rows([1])
    model.set_entities(list(reversed(parts)))
    assert model.checked_entities() == []
    assert model.choice_state(rows) == RESET
    assert [model.choice_state([r]) for r in rows] == [NEVER_CHOSEN, RESET, CLEARED]
    # Leaving the category forgets all of it.
    model.forget_choices()
    assert model.choice_state(rows) == NEVER_CHOSEN


def test_parts_too_big_together_say_they_go_one_by_one(view, monkeypatch):
    """Each fits the bin alone; what would push the first ones out stays on disk."""
    monkeypatch.setattr(da, "_policy", lambda _p: SimpleNamespace(
        max_bytes=GB + 1, refuses=lambda size: "too_large" if size > GB + 1 else ""))
    panel = _open(view, *_group("Safe", "Safe"), category="Cache & Temp")
    assert "Together these are larger" in panel._primary_step.note.text()
    assert panel._btn_primary.isEnabled()
    assert "ermanent" not in panel._btn_primary.text()
    view._model.set_checked_rows([0])
    panel.refresh_parts_state()
    assert panel._btn_primary.isEnabled()
    assert "Together these are larger" not in panel._primary_step.note.text()


# ── a scheduled task's program ────────────────────────────────────

def test_a_task_path_with_spaces_is_not_cut_at_the_first():
    """Real: four tasks ran "C:\\Program", which has no publisher."""
    from app.services.startup_detector import _task_exe
    path = r"C:\none\Some Vendor Name\With Many Words In It\App Dir\run.exe"
    assert _task_exe(path) == path
    assert _task_exe(f'""{path}""') == path


# ── one number, and no doubt where there is none ──────────────────

def test_protected_is_not_said_to_be_uncertain(view):
    panel = _open(view, _app(PF + "Windows Defender", confidence_label="Uncertain"))
    assert panel._current_entity["risk"] == "Protected"
    assert "onfidence" not in panel._rec_status_lbl.text()


def test_the_button_uses_what_is_there_now(view):
    """Real: build trees of 15.5 GB at the scan, 133 MB on disk, and a button
    that went on promising 15.5 GB."""
    from app.models.entity_contents import MODE_CONTENTS, ContentRow, Contents
    panel = _open(view, _entity(size_bytes=16 * GB), category="Cache & Temp")
    assert panel._btn_recycle.text().endswith("16.0 GB")
    small = Contents(mode=MODE_CONTENTS, total_bytes=GB, rows=[
        ContentRow(label="left", size_bytes=GB)])
    panel._contents = small
    panel._render_contents()
    assert panel._btn_recycle.text().endswith("· 1.0 GB")


def test_findings_too_deep_to_list_are_still_accounted_for():
    """Real: "1 items · 202 MB" above a single row of 94 KB."""
    from app.models.entity_contents import items_summary
    root = "C:/none/p"
    near = _entity(path=f"{root}/lib", name="lib", size_bytes=10)
    deep = _entity(path=f"{root}/a/b/c/d/e/f/g/h", name="h", size_bytes=90)
    project = _entity(path=root, entity_type="dev_project")
    contents = items_summary(project, [project, near, deep], total_bytes=100,
                             restrict_to=[near["path"], deep["path"]])
    assert [r.label for r in contents.rows] == ["lib", "1 more, deeper inside"]
    assert sum(r.size_bytes for r in contents.rows) == contents.total_bytes == 100
    assert contents.deeper == 1


def test_only_a_row_that_opens_something_has_an_arrow(view):
    near = _entity(path="C:/none/p/lib", name="lib", category="Dev Artifacts")
    deep = _entity(path="C:/none/p/a/b/c/d/e/f/g/h", category="Dev Artifacts")
    project = _entity(path="C:/none/p", name="p", entity_type="application_data",
                      category="Dev Artifacts", contained_bytes=9 * GB,
                      contained_paths=[near["path"], deep["path"]])
    view.set_category("Dev Artifacts", [project, near, deep])
    view._show_detail_sidebar(project)
    panel = view._detail_widget
    rows = [w for w in panel._content_row_pool if not w.isHidden()]
    assert [not w._chevron.isHidden() for w in rows] == [True, False]
    assert "2 items" in panel._contents_meta.text()
