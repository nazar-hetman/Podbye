"""The detail panel, on both screens, as a person meets it.

Four questions in order: what is it, is it safe, why, what will happen. These
hold the button to the verdict and the wording to what cleanup really does.
Nothing here deletes: every callback is a recorder.
"""
import os
from types import SimpleNamespace

import pytest
from PySide6.QtWidgets import QMessageBox

import app.screens.findings_dashboard as fd
import app.screens.startups as st
from app.models import detail_actions as da
from app.models.entity_contents import MODE_CONTENTS, ContentRow, Contents
from app.models.startup_entry import StartupEntry

GB = 1024 ** 3
RESTORE = ("You can usually restore it from there, but Windows may remove old "
           "items when the bin is full.")


def _entity(**over):
    size = over.get("size_bytes", GB)
    return {"path": "C:/none/thing", "name": "thing", "entity_type": "cache_folder",
            "entity_type_label": "Cache / Temp Folder", "category": "Cache & Temp",
            "risk": "Safe", "confidence_label": "Verified", "size_bytes": size,
            "size": fd._format_size(size), "file_count": 10, "folder_count": 2,
            "ai_status": "none", **over}


PROJECT = _entity(path="C:/none/app", name="app", entity_type="dev_project",
                  entity_type_label="Software Project", risk="Review",
                  confidence_label="Strong", category="Dev Artifacts",
                  size_bytes=3 * GB)
PARTS = [_entity(path=f"C:/none/app/{name}", name=name, entity_type=kind,
                 category="Dev Artifacts", size_bytes=size * GB)
         for name, kind, size in (("node_modules", "node_modules", 41),
                                  (".venv", "venv", 9))]


@pytest.fixture
def panel(qapp):
    state = SimpleNamespace(blocked="", world=[], calls=[])

    def record(name):
        return lambda *args: state.calls.append((name, *args)) or ""

    p = fd._PreallocDetailPanel(
        record("open"), record("copy"), recycle_cb=record("recycle"),
        uninstall_cb=record("uninstall"), ask_ai_cb=record("ask"),
        keep_cb=record("keep"), entities_cb=lambda: state.world,
        review_parts_cb=record("review"), blocked_cb=lambda: state.blocked)
    p.resize(420, 1300)      # tall enough that nothing is squeezed
    p.show()
    p.state = state
    yield p
    p.stop_background_work()
    p.close()
    p.deleteLater()
    qapp.processEvents()


def _above(panel, upper, lower):
    def top(w):
        return w.mapTo(panel, w.rect().topLeft()).y()
    panel.layout().activate()
    return top(upper) < top(lower)


# ── the button and the verdict agree ──────────────────────────────

def test_a_safe_item_leads_with_the_recycle_bin(panel, qapp):
    panel.populate(_entity())
    qapp.processEvents()
    assert panel._btn_recycle.isVisible() and panel._btn_recycle.isEnabled()
    assert not panel._btn_primary.isVisible()
    assert panel._btn_recycle.text().startswith("Move to Recycle Bin")
    assert _above(panel, panel._btn_recycle, panel._btn_open)
    assert panel._preview_title.text() == "WHAT WILL HAPPEN"
    assert RESTORE in panel._outcome_lbl.text()


def test_a_project_leads_with_its_generated_parts(panel, qapp):
    panel.state.world = [PROJECT, *PARTS]
    panel.populate(PROJECT)
    qapp.processEvents()
    assert panel._btn_primary.text() == "Review 2 generated parts"
    assert _above(panel, panel._btn_primary, panel._btn_recycle)
    assert _above(panel, panel._btn_recycle, panel._btn_copy), (
        "both belong to the action card")
    assert panel._contents_title.text() == "POTENTIALLY RECLAIMABLE"

    panel._btn_primary.click()
    assert [c[0] for c in panel.state.calls] == ["review"], "it opens, no more"
    assert panel.state.calls[0][2] == PARTS


def test_one_generated_part_is_singular(panel):
    panel.state.world = [PROJECT, PARTS[0]]
    panel.populate(PROJECT)
    assert panel._btn_primary.text() == "Review 1 generated part"


def test_rebuilt_is_claimed_only_where_it_was_confirmed(panel, monkeypatch):
    monkeypatch.setattr(fd, "rebuild_confirmed",
                        lambda path: path.endswith("node_modules"))
    panel.state.world = [PROJECT, *PARTS]
    panel.populate(PROJECT)
    names = [r._name.full_text() for r in panel._content_row_pool if not r.isHidden()]
    assert names == ["node_modules · Can be rebuilt", ".venv"]


def test_an_unknown_folder_is_opened_and_shows_what_is_inside(panel, qapp):
    panel.populate(_entity(entity_type="unknown_folder", risk="Review",
                           confidence_label="Uncertain", children_sample=["a", "b"]))
    panel._stop_contents_walk()
    panel._on_contents_measured("C:/none/thing", Contents(
        mode=MODE_CONTENTS, total_bytes=GB, total_files=2,
        rows=[ContentRow(label="a", size_bytes=GB, path="C:/none/thing/a")]))
    qapp.processEvents()
    assert panel._btn_primary.text() == "Open in Explorer"
    assert not panel._btn_open.isVisible(), "the same button twice"
    assert panel._preview_title.text() == "WHAT'S INSIDE"
    assert "BIN" not in panel._contents_title.text()
    panel._btn_primary.click()
    assert panel.state.calls == [("open", "C:/none/thing")]


def test_the_next_item_does_not_inherit_the_last_ones_layout(panel, qapp):
    panel.populate(_entity(risk="Review"))
    panel.populate(_entity(path="C:/none/other"))
    qapp.processEvents()
    assert not panel._btn_primary.isVisible()
    assert _above(panel, panel._btn_recycle, panel._btn_open)


def test_ticking_files_makes_removal_the_headline(panel):
    files = ["C:/none/thing/a.bin", "C:/none/thing/b.bin"]
    panel.populate(_entity(risk="Review", removable_file_paths=files))
    assert panel._primary == da.PRIMARY_OPEN
    panel.set_file_selection([files[0]])
    assert panel._primary == da.PRIMARY_RECYCLE and panel._btn_recycle.isEnabled()
    panel.set_file_selection([])
    assert not panel._btn_recycle.isEnabled()


# ── results that need a rescan ────────────────────────────────────

def test_outdated_results_disable_removal_and_say_why(panel, qapp):
    panel.populate(_entity())
    panel.state.blocked = "Rescan required: because."
    panel.populate(_entity())
    qapp.processEvents()
    assert panel._btn_recycle.isVisible() and not panel._btn_recycle.isEnabled()
    assert panel._outcome_lbl.text() == "Rescan required: because."
    assert _above(panel, panel._outcome_lbl, panel._btn_recycle)
    assert not panel._btn_primary.isVisible(), "the banner has the one rescan"
    assert panel._preview_title.text() != "WHAT WILL HAPPEN" or (
        panel._contents_section.isHidden())
    panel._btn_recycle.click()
    assert panel.state.calls == []


def test_a_rescan_does_not_block_looking(panel):
    panel.state.world = [PROJECT, *PARTS]
    panel.state.blocked = "Rescan required: because."
    panel.populate(PROJECT)
    assert panel._btn_primary.isEnabled()
    assert panel._btn_primary.text() == "Review 2 generated parts"
    assert not panel._btn_recycle.isEnabled()


def test_only_results_cleanup_refuses_are_blocked():
    from app.state.result_freshness import cleanup_block_reason

    def results(current=True, unchecked=False, age=0):
        return SimpleNamespace(classifier_is_current=lambda: current,
                               restored_without_file_checks=lambda: unchecked,
                               results_age_seconds=lambda _now=None: age)

    assert cleanup_block_reason(None) == ""
    assert cleanup_block_reason(results()) == ""
    # A day old is asked about at cleanup, not refused.
    assert cleanup_block_reason(results(age=10 ** 6)) == ""
    for blocked in (results(current=False), results(unchecked=True)):
        reason = cleanup_block_reason(blocked)
        assert reason.startswith("Rescan required") and "\n" not in reason


# ── bigger than the Recycle Bin ───────────────────────────────────

@pytest.fixture
def small_bin(monkeypatch):
    monkeypatch.setattr(da, "_policy", lambda _p: SimpleNamespace(
        max_bytes=GB, refuses=lambda size: "too_large" if size > GB else ""))


BIG_FILE = _entity(path="C:/none/big.iso", name="big.iso", is_dir=False,
                   size_bytes=5 * GB)


def test_an_oversized_file_says_it_will_be_deleted_for_good(panel, small_bin, qapp):
    panel.populate(BIG_FILE)
    qapp.processEvents()
    assert panel._btn_recycle.text().startswith("Delete permanently…")
    assert "deleted permanently" in panel._outcome_lbl.text()
    assert "restore it from" not in panel._outcome_lbl.text()
    assert _above(panel, panel._btn_primary, panel._outcome_lbl)
    assert _above(panel, panel._outcome_lbl, panel._btn_recycle), (
        "the warning sits on the button it is about")
    assert panel._primary != da.PRIMARY_RECYCLE


def test_an_oversized_folder_is_refused_not_destroyed(panel, small_bin):
    panel.populate(_entity(size_bytes=5 * GB))
    assert not panel._btn_recycle.isEnabled()
    assert "will not remove it in one go" in panel._outcome_lbl.text()


@pytest.fixture
def view(qapp, monkeypatch):
    v = fd.CategoryDetailView()
    v._app_index_cache = {}
    v.resize(1400, 800)
    v.cleaned = []
    monkeypatch.setattr(v, "_run_cleanup",
                        lambda items: v.cleaned.append(items) or False)
    yield v
    v.stop_background_work()
    v.close()
    v.deleteLater()
    qapp.processEvents()


@pytest.mark.parametrize("answer,runs", [(QMessageBox.No, 0), (QMessageBox.Yes, 1)])
def test_an_oversized_file_needs_a_confirm(view, small_bin, monkeypatch, answer, runs):
    asked = []
    monkeypatch.setattr(QMessageBox, "question",
                        lambda *args: asked.append(args) or answer)
    view._show_selected_cleanup(BIG_FILE)
    assert len(view.cleaned) == runs
    assert len(asked) == 1
    assert "cannot be restored" in asked[0][2]
    assert asked[0][-1] == QMessageBox.No, "the safe answer is the default"


def test_an_item_that_fits_is_not_asked_about_twice(view, small_bin, monkeypatch):
    monkeypatch.setattr(QMessageBox, "question",
                        lambda *a: pytest.fail("asked for nothing"))
    view._show_selected_cleanup(_entity(size_bytes=10))
    assert len(view.cleaned) == 1


# ── opening the generated parts ───────────────────────────────────

def test_the_parts_open_with_their_own_checkboxes_and_a_way_back(view, qapp):
    view.set_category("Dev Artifacts", [PROJECT, *PARTS])
    view._show_detail_sidebar(PROJECT)
    panel = view._detail_widget
    assert panel._btn_primary.text() == "Review 2 generated parts"

    panel._btn_primary.click()
    qapp.processEvents()
    assert set(panel.part_rows()) == {p["path"] for p in PARTS}
    assert view._model.checked_entities() == [], "opening arms nothing"
    assert view.cleaned == []
    assert panel._btn_recycle.isHidden() and panel._ai_ask_btn.isHidden()

    view._select_all_parts()
    assert ({e["path"] for e in view._model.checked_entities()}
            == {p["path"] for p in PARTS}), "the source must not be armed"

    view._drill_back()
    assert panel._current_entity["path"] == PROJECT["path"]
    assert not panel._current_entity.get("parts_review")


@pytest.mark.parametrize("language", ["English", "Ukrainian", "German",
                                      "Spanish", "French", "Polish"])
def test_the_project_and_its_parts_fit_a_narrow_panel(qapp, language):
    from app.i18n import get_language, set_language
    before = get_language()
    set_language(language)
    v = fd.CategoryDetailView()
    try:
        v._app_index_cache = {}
        v.resize(820, 620)
        v.show()
        v.set_category("Dev Artifacts", [PROJECT, *PARTS])
        v._show_detail_sidebar(PROJECT)
        viewport = v._right_sidebar._scroll.viewport()
        for _ in range(2):
            for _ in range(4):
                qapp.processEvents()
            assert v._detail_widget.minimumSizeHint().width() <= viewport.width()
            v._detail_widget._btn_primary.click()
    finally:
        set_language(before)
        v.stop_background_work()
        v.close()
        v.deleteLater()


# ── one Ask AI, two depths ────────────────────────────────────────

def test_ask_ai_becomes_detailed_look_then_ask_again(panel):
    panel.populate(_entity())
    assert panel._ai_ask_btn.text() == "Ask AI"
    panel._on_ask_ai_clicked()
    assert panel.state.calls[-1][2:] == (False,)

    panel.populate(_entity(ai_status="ready", ai_explanation="Quick."))
    assert panel._ai_ask_btn.text() == "Detailed look"
    panel._on_ask_ai_clicked()
    assert panel.state.calls[-1][2:] == (False, True)

    panel.populate(_entity(ai_status="pending"))
    assert panel._ai_ask_btn.isHidden()
    panel.populate(_entity(ai_status="ready", ai_explanation="Detailed."))
    assert panel._ai_ask_btn.text() == "Ask again"
    panel._on_ask_ai_clicked()
    assert panel.state.calls[-1][2:] == (True, True), "again, at the same depth"


def test_the_preview_rows_have_no_ask_ai_of_their_own(panel, qapp):
    panel.state.world = [PROJECT, *PARTS]
    panel.populate(PROJECT)
    qapp.processEvents()
    rows = [r for r in panel._content_row_pool if not r.isHidden()]
    assert rows and not any(r._askable for r in rows)


# ── Startups ──────────────────────────────────────────────────────

def _startup(risk="Optional", source="run_hkcu", enabled=True, path="C:/none/a.exe"):
    return StartupEntry(
        name="App", command=path, path=path, publisher="Acme", source=source,
        source_label="Registry (User)", enabled=enabled, risk=risk,
        risk_reason="Reason.", impact="Game launcher")


@pytest.fixture
def startup_panel(qapp):
    p = st.StartupInspectorPanel(ask_ai_cb=lambda *_a: "")
    p.resize(420, 900)
    p.show()
    yield p
    p.close()
    p.deleteLater()
    qapp.processEvents()


def test_the_switch_waits_below_the_reasons_on_a_review(startup_panel, qapp):
    p = startup_panel
    for risk, below in (("Optional", False), ("Review", True), ("Safe", False)):
        p.set_entry(_startup(risk))
        qapp.processEvents()
        assert p._toggle_btn.isVisible()
        assert _above(p, p._explanation_host, p._toggle_btn) is below, risk
        assert _above(p, p._state_lbl, p._explanation_host), "the state stays on top"


def test_the_switch_shows_windows_not_the_click(startup_panel):
    p = startup_panel
    asked = []
    p.toggle_requested.connect(lambda entry, on: asked.append(on))
    p.set_entry(_startup(enabled=True))
    assert p._toggle_btn.is_on()
    p._toggle_btn.click()
    assert asked == [False]
    assert p._toggle_btn.is_on(), "nothing has confirmed the change yet"


def test_a_system_wide_entry_has_no_switch_but_says_where_to_change_it(
        startup_panel, qapp):
    p = startup_panel
    p.set_entry(_startup("Review", source="run_hklm"))
    qapp.processEvents()
    assert not p._toggle_btn.isVisible()
    assert p._tm_btn.isVisible()
    assert "administrator" in p._change_note.text()


def test_startups_offer_a_detailed_look_only_at_the_programs_own_folder(
        startup_panel, tmp_path, monkeypatch):
    folder = tmp_path / "Acme"
    folder.mkdir()
    exe = folder / "a.exe"
    exe.write_bytes(b"x")
    entry = _startup(path=str(exe))
    entry.ai_status, entry.ai_explanation = "ready", "Quick."
    startup_panel.set_entry(entry)
    assert startup_panel._ask_ai_btn.text() == "Detailed look"

    monkeypatch.setenv("ProgramFiles", str(folder))
    startup_panel.set_entry(entry)
    assert startup_panel._ask_ai_btn.text() == "Ask again"
    assert st._program_folder(_startup(path=os.path.join(
        os.environ.get("SystemRoot", "C:/Windows"), "System32", "cmd.exe"))) == ""
