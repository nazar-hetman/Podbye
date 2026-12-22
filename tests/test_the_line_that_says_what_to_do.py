"""One plain line under the name: what this is to you, and what to do next.

It comes from Podbye's rules. An AI answer can make it more careful, never
less. And the button that leads has to agree with it.
"""
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QPoint

import app.screens.findings_dashboard as fd
from app.models import detail_actions as da
from app.models import finding_case
from app.models.bottom_line import (
    AGREES, LESS_CAREFUL, MORE_CAREFUL, bottom_line, disagreement)
from app.models.item_key import item_key
from tests.test_detail_panel import PARTS, PROJECT, _entity, panel  # noqa: F401


def _app(path, **over):
    return _entity(**{**dict(path=path, name=path.rpartition("/")[2], risk="Optional",
                             entity_type="portable_app", category="Applications",
                             entity_type_label="Portable Application",
                             confidence_label="Strong"), **over})


# ── installed software filed as a project ─────────────────────────

GSTREAMER = _entity(
    path="C:/Program Files/gstreamer", name="gstreamer", entity_type="dev_project",
    entity_type_label="Development Project", category="Dev Artifacts", risk="Review",
    confidence_label="Uncertain", actionability="recycle",
    reason_key="Source code and configuration files")


def test_a_development_kit_in_program_files_is_a_program(panel):  # noqa: F811
    panel._windows_apps_cb = lambda: panel.state.calls.append(("apps",))
    shown = finding_case.prepare(GSTREAMER)
    assert shown["entity_type"] == "application" and shown["risk"] == "Review"
    assert item_key(shown) == item_key(GSTREAMER), "an AI answer must still find it"
    panel.populate(shown)
    assert panel._primary == da.PRIMARY_WINDOWS_APPS
    assert panel._bottom_lbl.text() == (
        "Looks like installed software. If you don't need it, remove it through "
        "Installed apps.")
    assert "source" not in panel._rec_evidence_lbl.text().lower()


def test_a_real_project_there_is_still_a_project(monkeypatch):
    monkeypatch.setattr(finding_case.os.path, "exists", lambda p: str(p).endswith(".git"))
    assert finding_case.apply_rules(GSTREAMER)["entity_type"] == "dev_project"


def test_the_same_kit_elsewhere_is_left_alone():
    elsewhere = dict(GSTREAMER, path="F:/GStreamer")
    assert finding_case.apply_rules(elsewhere) == elsewhere


def test_a_new_scan_files_it_under_applications():
    from app.models.reasons import Reason
    from app.models.smart_entity import SmartEntity
    from app.services.entity_detector import _enrich_program_files_apps
    kit, repo = (SmartEntity(path=f"C:/Program Files/{name}", name=name, risk="Review",
                             entity_type="dev_project", risk_reason=Reason(why))
                 for name, why in (("gstreamer", "Source code and configuration files"),
                                   ("mine", "Contains .git directory")))
    _enrich_program_files_apps([kit, repo])
    assert (kit.entity_type, repo.entity_type) == ("application", "dev_project")


def test_powershell_is_part_of_windows_whatever_it_was_filed_as():
    shown = finding_case.prepare(dict(
        GSTREAMER, path="C:/Program Files (x86)/WindowsPowerShell", name="WindowsPowerShell"))
    assert shown["risk"] == "Protected" and not finding_case.can_tick(shown)


# ── a whole program never leads with the Recycle Bin ──────────────

@pytest.mark.parametrize("kind", sorted(finding_case.PROGRAM_TYPES))
def test_no_program_leads_with_the_recycle_bin(kind):
    for risk in ("Safe", "Optional", "Review"):
        entity = _app("C:/none/Tool", entity_type=kind, risk=risk)
        for offered in ("recycle", "folder", ""):
            assert da.primary_action(entity, destructive=offered) == da.PRIMARY_NONE


def test_a_program_with_an_uninstaller_in_its_folder_leads_there(panel, tmp_path):  # noqa: F811
    (tmp_path / "bin").mkdir()
    tool = tmp_path / "bin" / "Uninstall.exe"
    tool.write_bytes(b"")
    entity = _app(str(tmp_path))
    entity["own_uninstaller"] = finding_case.own_uninstaller(entity["path"])
    assert entity["own_uninstaller"] == str(tool)
    panel.populate(entity)
    assert panel._btn_primary.text() == "Show its uninstaller"
    assert "run the uninstaller in its folder" in panel._bottom_lbl.text()
    assert panel._btn_recycle.isHidden(), "its uninstaller is the way out"
    panel._btn_primary.click()
    assert panel.state.calls == [("open", str(tool))], "shown, never run"


def test_what_is_not_an_uninstaller_is_not_taken_for_one(tmp_path):
    for name in ("setup.exe", "tool.exe", "uninstall.txt"):
        (tmp_path / name).write_bytes(b"")
    assert finding_case.own_uninstaller(str(tmp_path)) == ""


# ── the line, case by case ────────────────────────────────────────

def _line(entity, lead="", action="recycle", **over):
    return bottom_line(entity, action=action, lead=lead, **over)


@pytest.mark.parametrize("entity,lead,action,starts", [
    (_entity(), da.PRIMARY_RECYCLE, "recycle", "Safe to remove"),
    (_entity(risk="Optional"), da.PRIMARY_RECYCLE, "recycle", "Your choice."),
    (_entity(risk="Protected"), "", "protected", "Leave this alone."),
    (_entity(), "", "kept", "You chose to keep this"),
    (_entity(gone="missing"), "", "missing", "This is already gone."),
    (_entity(entity_type="unknown_folder", risk="Review"), "", "recycle",
     "Podbye does not know what this is."),
    (_entity(entity_type="photo_collection", risk="Review"), "", "recycle",
     "These look like your own files."),
    (_entity(entity_type="application_data", risk="Review", confidence_label="Uncertain"),
     "", "recycle", "A program keeps your settings or data here."),
    (_entity(confidence_label="Uncertain"), "", "recycle", "Podbye is not sure"),
    (PROJECT, da.PRIMARY_REVIEW_PARTS, "recycle", "Your project. Keep it"),
])
def test_each_kind_of_item_gets_its_own_line(entity, lead, action, starts):
    assert _line(entity, lead, action).startswith(starts)


def test_old_results_say_what_comes_first():
    line = _line(_entity(), da.PRIMARY_RECYCLE, blocked=True)
    assert line.endswith("Scan this location again first.")
    # Nothing is removed by looking a program up in Windows' own list.
    apps = _line(_app("C:/none/x"), da.PRIMARY_WINDOWS_APPS, blocked=True)
    assert "Scan" not in apps
    # And "keep it ... scan again first" would ask for a scan to do nothing.
    keep = _line(_entity(entity_type="application_data", risk="Review"), blocked=True)
    assert "Scan" not in keep


# ── when the AI and the rules differ ──────────────────────────────

def _asked(advice, **over):
    return _entity(ai_status="ready", ai_explanation="Text.", ai_advice=advice, **over)


@pytest.mark.parametrize("lead,advice,action,stance", [
    (da.PRIMARY_RECYCLE, "keep", "recycle", MORE_CAREFUL),
    (da.PRIMARY_RECYCLE, "uninstall", "recycle", MORE_CAREFUL),
    (da.PRIMARY_RECYCLE, "remove", "recycle", AGREES),
    (da.PRIMARY_RECYCLE, "check", "recycle", AGREES),      # "I cannot tell"
    (da.PRIMARY_RECYCLE, "", "recycle", AGREES),
    (da.PRIMARY_WINDOWS_APPS, "remove", "recycle", LESS_CAREFUL),
    (da.PRIMARY_REVIEW_PARTS, "uninstall", "recycle", MORE_CAREFUL),
    (da.PRIMARY_REVIEW_PARTS, "remove", "recycle", LESS_CAREFUL),
    ("", "remove", "protected", LESS_CAREFUL),
])
def test_who_is_more_careful(lead, advice, action, stance):
    assert disagreement(_asked(advice), lead, action) == stance


def test_a_more_careful_answer_stops_removal_leading(panel):  # noqa: F811
    panel.populate(_asked("remove"))
    assert panel._primary == da.PRIMARY_RECYCLE and panel._answers.stance.isHidden()
    panel.populate(_asked("keep"))
    assert panel._primary == da.PRIMARY_NONE
    assert panel._btn_recycle.isEnabled(), "the rules still decide which buttons there are"
    assert panel._bottom_lbl.text() == (
        "The AI says to keep this, Podbye's rules say it can go. "
        "Look inside before you decide.")
    assert "More careful" in panel._answers.stance.text()


def test_a_less_careful_answer_changes_nothing_but_says_so(panel):  # noqa: F811
    panel.state.world = [PROJECT, *PARTS]
    plain = dict(PROJECT)
    panel.populate(plain)
    before = (panel._primary, panel._bottom_lbl.text())
    panel.populate(dict(plain, ai_status="ready", ai_explanation="Delete it all.",
                        ai_advice="remove"))
    assert (panel._primary, panel._bottom_lbl.text()) == before
    assert "Less careful" in panel._answers.stance.text()


# ── what cannot be pressed does not dominate ──────────────────────

def test_a_blocked_removal_is_not_the_widest_thing_on_the_panel(panel, qapp):  # noqa: F811
    from app.fonts import load_fonts
    load_fonts()
    panel.populate(_entity())
    qapp.processEvents()
    wide = panel._btn_recycle.width()
    panel.state.blocked = "Not now."
    panel.populate(_entity())
    qapp.processEvents()
    assert panel._btn_recycle.width() < wide * 0.7
    panel.state.blocked = ""
    panel.populate(_entity())
    qapp.processEvents()
    assert panel._btn_recycle.width() == wide


def test_the_badge_explains_its_word(panel):  # noqa: F811
    panel.populate(_entity(risk="Review", entity_type="database"))
    assert panel._risk_badge.toolTip().startswith("Review: look at it yourself first.")


# ── the list and the strips above it ──────────────────────────────

def _rows(*risks):
    return [_entity(path=f"C:/none/{i}", name=f"item {i}", risk=risk, size_bytes=1000 + i)
            for i, risk in enumerate(risks)]


@pytest.fixture
def view(qapp):
    v = fd.CategoryDetailView(on_back=lambda: None)
    v.resize(1100, 700)
    yield v
    v.deleteLater()


def test_one_press_selects_only_what_podbye_calls_safe(view):
    view.set_category("Cache & Temp", _rows("Safe", "Review", "Safe", "Optional", "Review"))
    assert view._btn_select_all.text() == "Select 2 safe items"
    view._select_all_visible()
    assert {e["risk"] for e in view._model.checked_entities()} == {"Safe"}
    view.set_category("Cache & Temp", _rows("Review", "Review"))
    assert not view._btn_select_all.isEnabled()


def test_the_screen_gives_one_total(view, monkeypatch):
    monkeypatch.setattr(fd.CategoryDetailView, "_ROW_RENDER_CAP", 3)
    view.set_category("Cache & Temp", _rows(*["Safe"] * 8), total=8)
    assert view._stats_lbl.text().startswith("// 8 items")
    assert view._list_count_lbl.text() == "// first 3 shown — search or filter for the rest"
    assert view._cap_lbl.isHidden() and view._footer_lbl.isHidden()
    view.set_category("Cache & Temp", _rows(*["Safe"] * 8), total=20)
    assert view._stats_lbl.text().startswith("// 20 items")
    assert "12 smallest" in view._cap_lbl.text()


@pytest.mark.parametrize("where", ["dashboard", "category", "tree"])
def test_nothing_sits_against_the_strip_above_the_results(qapp, where):
    from app.models.smart_entity import SmartEntity
    from app.state.scan_state import ScanState
    state = ScanState()
    state._autosave.stop()
    state._entities = [SmartEntity(path="C:/none/a", name="a", entity_type="cache_folder",
                                   size_bytes=5000, risk="Safe")]
    state._scan_mode, state._current_phase = "smart", "complete"
    state.classifier_is_current = lambda: True
    state._restored_unchecked = True
    screen = fd.FindingsDashboard(state)
    screen.resize(1100, 700)
    screen.show()
    screen._show_dashboard()
    if where == "category":
        screen._show_category(state._entities[0].category)
    elif where == "tree":
        screen._show_tree()
    qapp.processEvents()
    strip = screen._outdated_notice
    assert strip.isVisible()
    bottom = strip.mapTo(screen, QPoint(0, strip.height())).y()
    top = screen._stack.mapTo(screen, QPoint(0, 0)).y()
    assert top - bottom >= fd.NOTICE_GAP
    state._restored_unchecked = False
    screen._sync_partial_notice()
    qapp.processEvents()
    assert screen._notices.isHidden(), "and it takes no space when there is no strip"
    screen.close()
    screen.deleteLater()


# ── startups ──────────────────────────────────────────────────────

def _startup(**over):
    base = dict(enabled=True, system_managed=False, impact="Background sync", risk="Optional",
                publisher="Acme", path="", source="run_hkcu")
    return SimpleNamespace(**{**base, **over})


@pytest.mark.parametrize("over,starts", [
    ({}, "You can turn this off"),
    ({"enabled": False}, "This is already off."),
    ({"impact": "Update helper"}, "You can turn this off. Its updates then wait"),
    ({"system_managed": True, "risk": "Review"}, "Leave this on. Windows"),
    ({"system_managed": True, "enabled": False}, "This belongs to Windows"),
    ({"impact": "Remote access service", "risk": "Review"}, "Turn this off only if you never"),
    ({"publisher": "", "risk": "Review"}, "Podbye cannot tell who made this."),
    ({"impact": "Startup item", "risk": "Review"}, "Podbye is not sure what this is for."),
])
def test_each_startup_entry_gets_its_own_line(over, starts):
    from app.screens.startups import _bottom_line
    assert _bottom_line(_startup(**over)).startswith(starts)


def test_an_entry_whose_program_is_gone_says_so(tmp_path):
    from app.screens.startups import _bottom_line
    there, gone = tmp_path / "a.exe", tmp_path / "b.exe"
    there.write_bytes(b"")
    assert _bottom_line(_startup(path=str(there))).startswith("You can turn this off")
    for system in (False, True):
        line = _bottom_line(_startup(path=str(gone), system_managed=system))
        assert line.startswith("Its program is no longer there")
    # A command cut short is not a program that went away.
    assert _bottom_line(_startup(path=str(tmp_path / "Program"))).startswith("You can")


# ── settings ──────────────────────────────────────────────────────

def test_lm_studio_is_not_offered_ollama_downloads(qapp):
    from app.screens.settings import SettingsScreen
    from app.services import ollama_client as oc
    screen = SettingsScreen()
    screen.resize(1200, 900)
    screen.show()
    screen._switch_section("ai")
    qapp.processEvents()
    endpoint = screen._endpoint_input.text().strip()
    screen._on_connection_result(oc.STATUS_ONLINE, oc.BACKEND_OPENAI, [{"name": "qwen", "size": 0}], "", endpoint)
    assert screen._pull_controls.isHidden()
    assert "Ollama" not in screen._pull_help_lbl.text()
    screen._on_connection_result(oc.STATUS_ONLINE, oc.BACKEND_OLLAMA, [{"name": "gemma", "size": 0}], "", endpoint)
    for _ in range(4):
        qapp.processEvents()
    assert screen._btn_download.isVisible()
    assert screen._pull_controls.height() >= screen._btn_download.height() > 0
    assert screen._pull_controls.geometry().bottom() <= screen._pull_box.height()
    assert "Ollama" in screen._pull_help_lbl.text()
    screen.deleteLater()
