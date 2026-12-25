"""One set of parts and one layout rule for both detail panels.

See docs/ui-audit-detail-panels.md for what these guard against.
"""
from types import SimpleNamespace

import pytest
from PySide6.QtWidgets import QPushButton

import app.screens.findings_dashboard as fd
import app.screens.startups as st
from app.fonts import load_fonts
from app.i18n import set_language
from app.models.startup_entry import StartupEntry
from app.themes import theme_manager as tm
from app.widgets.controls import ToggleSwitch
from app.widgets.pills import Badge

GB = 1024 ** 3
PROSE = "A sentence long enough to wrap in any panel this app can show. " * 6


@pytest.fixture(autouse=True)
def dressed(qapp):
    load_fonts()        # widths mean nothing in a fallback font
    qapp.setStyleSheet(tm.build_qss("amber"))
    yield
    set_language("English")


def _finding(**over):
    entity = {
        "path": "C:/none/thing", "name": "thing", "risk": "Safe",
        "category": "Cache & Temp", "entity_type": "cache_folder",
        "entity_type_label": "Cache / Temp Folder", "is_dir": True,
        "size": "2.0 GB", "size_bytes": 2 * GB, "file_count": 10,
        "confidence_label": "Verified", "risk_reason": "Known cache"}
    return {**entity, **over}


FINDINGS = {
    "safe": _finding(),
    "answered": _finding(ai_status="ready", ai_explanation=PROSE),
    "unknown": _finding(risk="Review", entity_type="unknown_folder",
                        confidence_label="Uncertain"),
    "protected": _finding(risk="Protected", entity_type="protected_system"),
}


def _startup(risk="Optional", source="run_hkcu", enabled=True):
    return StartupEntry(
        name="App", command="C:/none/a.exe", path="C:/none/a.exe",
        publisher="Acme", source=source, source_label="Registry (User)",
        enabled=enabled, risk=risk, risk_reason="Reason.",
        impact="Game launcher", explanation_fallback=PROSE)


STARTUPS = {
    "optional": _startup(), "off": _startup(enabled=False),
    "review": _startup("Review"), "system": _startup("Review", "run_hklm"),
    "task": _startup("Review", "scheduled_task"),
}


@pytest.fixture
def show(qapp):
    made = []

    def _show(kind, state, width=460, height=1400):
        nothing = lambda *_a, **_k: ""  # noqa: E731
        if kind == "findings":
            side = fd.RightSidebar(
                nothing, nothing, recycle_cb=nothing, uninstall_cb=nothing,
                ask_ai_cb=nothing, keep_cb=nothing, entities_cb=lambda: [])
        else:
            side = st.StartupRightSidebar(ask_ai_cb=nothing)
        made.append(side)
        side.resize(width, height)
        side.show()
        if kind == "findings":
            side.populate(FINDINGS[state])
        else:
            side.set_entry(STARTUPS[state])
        for _ in range(6):
            qapp.processEvents()
        return side

    yield _show
    for side in made:
        if hasattr(side.detail_widget, "stop_background_work"):
            side.detail_widget.stop_background_work()
        side.close()
        side.deleteLater()
    qapp.processEvents()


ALL = ([("findings", s) for s in FINDINGS] + [("startups", s) for s in STARTUPS])


# ── nothing pinned, nothing over-measured ─────────────────────────

@pytest.mark.parametrize("kind,state", ALL)
def test_the_column_is_packed_from_the_top(show, kind, state):
    """No gap between blocks, and a panel no taller than its text needs."""
    side = show(kind, state)
    panel = side.detail_widget
    column = panel._info_page.layout() if kind == "findings" else panel.layout()
    items = [column.itemAt(i) for i in range(column.count())]
    boxes = [i.geometry() for i in items if not i.isEmpty()]
    for upper, lower in zip(boxes, boxes[1:]):
        assert lower.top() - upper.bottom() - 1 == column.spacing()

    short = show(kind, state, height=260)
    assert (short.detail_widget.height()
            == short.detail_widget.heightForWidth(short.detail_widget.width()))


# ── one size per kind of button ───────────────────────────────────

def test_both_panels_use_the_same_buttons(show):
    findings = show("findings", "unknown").detail_widget
    startups = show("startups", "system").detail_widget
    assert findings._btn_open.styleSheet() == findings._btn_copy.styleSheet()
    assert startups._open_btn.styleSheet() == findings._btn_copy.styleSheet()
    assert (startups._ask_ai_btn.styleSheet()
            == findings._ai_ask_btn.styleSheet())
    small = {findings._btn_copy.height(), findings._ai_ask_btn.height(),
             startups._open_btn.height(), startups._ask_ai_btn.height()}
    card = {findings._btn_primary.height(), findings._btn_recycle.height(),
            startups._tm_btn.height()}
    assert len(small) == len(card) == 1
    assert max(small) < min(card)


@pytest.mark.parametrize("kind,state", ALL)
def test_a_panel_leads_with_one_button_at_most(show, kind, state):
    accent = f"background: {tm.get_palette()['accent']};"
    panel = show(kind, state).detail_widget
    led = [b.text() for b in panel.findChildren(QPushButton)
           if b.isVisible() and accent in b.styleSheet().split("}")[0]]
    assert len(led) <= 1, led


# ── one meaning per colour ────────────────────────────────────────

@pytest.mark.parametrize("theme", ["forest", "amber", "mono", "paper"])
def test_the_optional_badge_is_filled_with_its_own_colour(qapp, theme):
    qapp.setStyleSheet(tm.build_qss(theme))
    qss = Badge("Optional", "optional").styleSheet()
    assert tm.get_palette()["optional_soft"] in qss


def test_on_is_not_drawn_in_the_colour_of_safe(show):
    panel = show("startups", "review").detail_widget
    assert tm.get_palette()["safe"] not in panel._state_lbl.styleSheet()


# ── the switch ────────────────────────────────────────────────────

def test_the_switch_keeps_its_size_under_the_app_stylesheet(qapp, show):
    """The app-wide button minimum stretched 28px to 44."""
    panel = show("startups", "optional").detail_widget
    assert panel._toggle_btn.size() == ToggleSwitch._SIZE


def test_the_switch_is_captioned_with_the_state_not_the_click(show):
    """"Disable at startup" beside a switch that is on said the opposite."""
    panel = show("startups", "review").detail_widget
    assert panel._toggle_btn.is_on()
    assert panel._switch_caption.text() == "Starts with Windows"


# ── the rescan is offered once ────────────────────────────────────

def test_the_banner_holds_the_one_scan_again(qapp):
    state = SimpleNamespace(
        classifier_is_current=lambda: False, is_running=False,
        current_phase="done", restored_without_file_checks=lambda: False)
    dash = fd.FindingsDashboard()
    try:
        dash._scan_state = state
        dash._current_view = "category"
        dash.show()
        dash._sync_partial_notice()
        qapp.processEvents()
        buttons = [b for b in dash.findChildren(QPushButton)
                   if b.text() == "Scan again"]
        assert buttons == [dash._btn_scan_again]
        assert buttons[0].isVisible()
        asked = []
        dash.navigate_to_analyze.connect(lambda: asked.append(1))
        buttons[0].click()
        assert asked == [1]
    finally:
        dash._scan_state = None
        dash.close()
        dash.deleteLater()
        qapp.processEvents()


# ── it fits ───────────────────────────────────────────────────────

@pytest.mark.parametrize("language", [
    "English", "Ukrainian", "German", "Spanish", "French", "Polish"])
def test_both_panels_fit_their_narrowest_pane(show, language):
    set_language(language)
    for kind, state in ALL:
        # The narrowest each gets at the app's 1100px minimum window.
        side = show(kind, state, width=460 if kind == "findings" else 306)
        room = side._scroll.viewport().width()
        assert side.detail_widget.minimumSizeHint().width() <= room, (kind, state)
