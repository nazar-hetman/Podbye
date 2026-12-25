"""Each fact on a detail panel is said once, and named for what it is.

Seen on real results: "Installed software", "Installed Application" and
"Windows lists this as an installed program" on one panel; "Confidence:
verified" beside REVIEW; "WHAT WILL HAPPEN" over a plain list of folders; and
a panel 1,470px wide on a 1440p screen.
"""
import json
from pathlib import Path

import pytest

import app.screens.findings_dashboard as fd
import app.screens.startups as st
from app.models import finding_case as fc
from app.models.entity_contents import MODE_CONTENTS, ContentRow, Contents
from app.widgets.detail import PANEL_MAX_WIDTH
from tests.test_detail_panel import PROJECT, _entity, panel  # noqa: F401
from tests.test_finding_cases import _open, view  # noqa: F401
from tests.test_text_fits_its_space import _settled, _startups
from tests.test_startups_claims_no_change_it_did_not_make import _entry

GB = 1024 ** 3
PROGRAM = _entity(
    path="C:/Program Files/Acme", name="Acme", entity_type="application",
    entity_type_label="Installed Application", category="Applications",
    risk="Review", uninstall_string="x", programs_inside=1)


# ── the type, once ────────────────────────────────────────────────

@pytest.mark.parametrize("entity", [
    PROGRAM, _entity(), PROJECT,
    _entity(entity_type="document_folder", entity_type_label="Documents Folder",
            category="Documents", risk="Review"),
    _entity(entity_type="image_folder", entity_type_label="Images / Photos",
            category="Images", risk="Review"),
], ids=lambda e: e["entity_type"])
def test_the_why_title_does_not_repeat_the_type(entity):
    first = fd._why_lines(entity)[0].lower().rstrip(".")
    label = entity["entity_type_label"].lower()
    assert first and first not in label and label not in first
    assert not first.startswith(("installed", "windows lists this as"))


def test_an_installed_program_says_where_it_was_found():
    assert fd._why_lines(PROGRAM)[0].startswith(
        "In Windows' app list with its uninstaller")


# ── the grade is about what it is ─────────────────────────────────

@pytest.mark.parametrize("entity,said", [
    (PROGRAM, "Identified: verified · Windows app list"),
    ({**PROJECT, "risk_reason": "Contains .git directory"},
     "Identified: strong · .git folder"),
    (_entity(risk_reason=""), "Identified: verified"),
])
def test_the_grade_is_named_as_identification(entity, said):
    assert fd._verdict_caption(entity) == said


def test_a_folder_name_alone_is_never_called_verified():
    """LLaMA-Factory/docker was "verified" as Docker because of its name."""
    named = _entity(path="C:/src/docker", name="docker", entity_type="application",
                    risk="Review", confidence_label="Verified",
                    risk_reason="Known monolith distribution: docker")
    shown = fc.apply_rules(named)
    assert shown["confidence_label"] == "Likely"
    assert fc.identified_by(shown) == "folder name"


# ── the heading over the list ─────────────────────────────────────

def _measured(p, entity, kept=()):
    p.populate(entity)
    p._stop_contents_walk(200)
    p._contents = Contents(
        mode=MODE_CONTENTS, total_bytes=entity["size_bytes"], total_files=9,
        rows=[ContentRow(label="a", size_bytes=entity["size_bytes"] // 2),
              ContentRow(label="b", size_bytes=entity["size_bytes"] // 2)])
    p._render_contents()
    p._sync_actions()


def test_a_plain_list_is_what_is_inside(panel):  # noqa: F811
    _measured(panel, _entity())
    assert panel._preview_title.text() == "WHAT'S INSIDE"


def test_a_list_that_leaves_something_behind_is_what_will_happen(panel):  # noqa: F811
    nested = _entity(path="C:/none/thing/kept", name="kept", size_bytes=2 * GB)
    whole = _entity(size_bytes=4 * GB, contained_bytes=2 * GB,
                    contained_paths=[nested["path"]])
    panel.state.world = [whole, nested]
    _measured(panel, whole)
    assert panel._preview_title.text() == "WHAT WILL HAPPEN"
    assert panel._contents_title.text() == "WILL BE MOVED TO RECYCLE BIN"


# ── the queue, only when there is one ─────────────────────────────

def test_an_idle_queue_is_not_announced(view):  # noqa: F811
    _open(view, _entity())
    assert view._ai_summary_lbl.isHidden() and view._ai_summary_lbl.text() == ""


# ── startups ──────────────────────────────────────────────────────

def test_the_switch_promises_no_exact_restore(qapp):
    said = []
    p = st.StartupInspectorPanel()
    for enabled in (True, False):
        p.set_entry(_entry(enabled=enabled))
        said.append(p._change_note.text())
    p.deleteLater()
    assert all(said) and said[0] != said[1]
    assert not any("exactly" in text for text in said)
    english = [k for k in json.loads(
        Path("app/locales/uk.json").read_text(encoding="utf-8"))]
    assert not any("exactly as it was" in str(k) for k in english)


# ── width ─────────────────────────────────────────────────────────

@pytest.mark.parametrize("width", [1724, 2364])
def test_neither_panel_grows_past_a_readable_line(view, qapp, monkeypatch, width):  # noqa: F811
    """The content width of a 1080p and a 1440p window. The list gets the rest."""
    screen = _startups(qapp, monkeypatch, hostile=False)
    _open(view, _entity())
    for whole in (view, screen):
        _settled(qapp, whole, width)
        side = whole._right_sidebar
        assert 600 < side.width() <= PANEL_MAX_WIDTH
        assert side.mapTo(whole, side.rect().topRight()).x() > width - 60
    screen.close()
    screen.deleteLater()
