"""A quick answer and a detailed one, both kept.

"Detailed look" used to write over the quick answer, and the button that did it
was the one that had just shown it. Two rules now: looking at an answer never
runs anything, and only "Ask again" replaces one, once the new one is in.
"""
import threading
import time

import pytest

import app.screens.startups as st
from app.config.settings_store import SettingsStore
from app.models import ai_answers as aa
from app.models.smart_entity import SmartEntity
from app.models.startup_entry import StartupEntry
from app.services import ai_explainer as ax
from app.widgets.detail import AnswerBox


def _entity(**over):
    return SmartEntity(**{"path": "T:/fixture/thing", "name": "thing",
                          "entity_type": "cache_folder", "risk": "Safe",
                          "size_bytes": 10, "file_count": 3, **over})


def _until(qapp, predicate, seconds=5):
    end = time.monotonic() + seconds
    while time.monotonic() < end and not predicate():
        qapp.processEvents()
        time.sleep(.005)
    assert predicate(), "the request did not settle"


# ── the service ───────────────────────────────────────────────────

@pytest.fixture
def ai(monkeypatch, tmp_path, qapp):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    store = SettingsStore()
    store.set("ai_model", "fixture")
    monkeypatch.setattr(ax, "_load_cached", lambda *a: None)
    service = ax.AIExplainer(store)
    service.reply = (True, "Detailed.")
    monkeypatch.setattr(ax, "generate", lambda **_kw: service.reply)
    yield service
    service.stop()
    _until(qapp, lambda: service._active_count == 0)
    qapp.processEvents()


def test_a_detailed_answer_lands_beside_the_quick_one(ai, qapp):
    item = _entity(ai_status="ready", ai_explanation="Quick.")
    heard = []
    ai.finding_updated.connect(heard.append)
    assert ai.explain_item(item, facts={"detailed": True}) == ""
    assert item.ai_detailed["status"] == "pending", "said at once"
    _until(qapp, lambda: item.ai_detailed.get("status") == "ready")
    assert item.ai_detailed["text"] == "Detailed."
    assert (item.ai_status, item.ai_explanation) == ("ready", "Quick.")
    _until(qapp, lambda: heard)
    assert all(one is item for one in heard), "the screen knows only the item"


def test_a_quick_answer_leaves_the_detailed_one(ai, qapp):
    item = _entity(ai_detailed={"status": "ready", "text": "Kept."})
    ai.reply = (True, "Quick.")
    ai.explain_item(item)
    _until(qapp, lambda: item.ai_status == "ready")
    assert item.ai_explanation == "Quick."
    assert item.ai_detailed["text"] == "Kept."


@pytest.mark.parametrize("detailed", [False, True])
def test_ask_again_that_fails_keeps_the_saved_answer(ai, qapp, detailed):
    item = _entity(ai_status="ready", ai_explanation="Saved.",
                   ai_detailed={"status": "ready", "text": "Saved."})

    def state():
        return aa.answers_of(item.to_dict())[aa.DETAILED if detailed else aa.QUICK]
    ai.reply = (False, "server offline")
    ai.explain_item(item, force_refresh=True, facts={"detailed": detailed})
    _until(qapp, lambda: state()["error"])
    assert state()["status"] == "ready" and state()["text"] == "Saved."
    assert "offline" in state()["error"]

    ai.reply = (True, "New.")
    ai.explain_item(item, force_refresh=True, facts={"detailed": detailed})
    _until(qapp, lambda: state()["text"] == "New.")


def test_ask_again_that_is_stopped_keeps_the_saved_answer(ai, monkeypatch, qapp):
    started, release = threading.Event(), threading.Event()

    def slow(**_kw):
        started.set()
        release.wait(5)
        return True, "Too late."
    monkeypatch.setattr(ax, "generate", slow)
    item = _entity(ai_status="ready", ai_explanation="Saved.")
    ai.explain_item(item, force_refresh=True)
    assert started.wait(5)
    ai.stop()
    release.set()
    _until(qapp, lambda: item.ai_status == "ready")
    assert item.ai_explanation == "Saved." and item.ai_error == "cancelled"


def test_the_two_questions_do_not_push_each_other_out():
    item = _entity()
    key = ax.AIExplainer._context_key
    assert key(item) != key(aa.stand_in(item))


# ── kept on disk ──────────────────────────────────────────────────

def test_both_answers_survive_saving_and_reopening():
    from app.state.scan_state import _entity_from_dict
    from app.state import session_store as store

    def saved(entity):
        return store._strip_derived_fields([entity.to_dict()],
                                           store._DERIVED_ENTITY_KEYS)[0]
    item = _entity(ai_status="ready", ai_explanation="Quick.",
                   ai_detailed={"status": "ready", "text": "Detailed."})
    back = _entity_from_dict(saved(item))
    assert back.ai_explanation == "Quick."
    assert back.ai_detailed["text"] == "Detailed."
    assert "ai_detailed" not in saved(_entity()), (
        "thousands of items without one must not each save an empty one")


def test_an_answer_that_never_finished_is_not_reopened():
    assert aa.saved_detail({"status": "analyzing", "text": ""}) == {}
    assert aa.saved_detail({"status": "analyzing", "text": "Old."})["status"] == "ready"


# ── the box ───────────────────────────────────────────────────────

@pytest.fixture
def box(qapp):
    b = AnswerBox()
    b.requests = []
    b.asked.connect(lambda depth, replace: b.requests.append((depth, replace)))
    b.resize(420, 400)
    b.show()
    yield b
    b.close()
    b.deleteLater()


READY = {"status": "ready", "text": "Quick."}


def test_looking_at_a_view_runs_nothing(box):
    box.set_answers("a", {aa.QUICK: READY}, deep=True)
    assert box.text.toPlainText() == "Quick." and box.button.text() == "Ask again"
    box.tabs[aa.DETAILED].click()
    assert box.requests == []
    assert box.text.isHidden() and "what takes the space" in box.note.text()
    assert box.button.text() == "Run detailed analysis"
    box.button.click()
    assert box.requests == [(aa.DETAILED, False)]


def test_only_ask_again_asks_for_a_replacement(box):
    box.set_answers("a", {aa.QUICK: READY,
                          aa.DETAILED: {"status": "ready", "text": "Deep."}}, deep=True)
    box.tabs[aa.DETAILED].click()
    assert box.text.toPlainText() == "Deep."
    box.tabs[aa.QUICK].click()
    assert box.text.toPlainText() == "Quick."
    assert box.requests == []
    assert "replace" in box.button.toolTip()
    box.button.click()
    assert box.requests == [(aa.QUICK, True)]


def test_the_chosen_view_stays_with_its_item(box):
    box.set_answers("a", {aa.QUICK: READY}, deep=True)
    box.tabs[aa.DETAILED].click()
    box.set_answers("b", {aa.QUICK: READY}, deep=True)
    assert box.view == aa.QUICK
    box.set_answers("a", {aa.QUICK: READY,
                          aa.DETAILED: {"status": "analyzing"}}, deep=True)
    assert box.view == aa.DETAILED and not box.button.isEnabled()


def test_one_file_has_one_kind_of_answer(box):
    box.set_answers("a", {}, deep=False)
    assert all(tab.isHidden() for tab in box.tabs.values())
    assert box.button.text() == "Ask AI" and box.note.isHidden()


def test_a_kept_answer_says_why_it_did_not_change(box):
    box.set_answers("a", {aa.QUICK: dict(READY, error="server offline")}, deep=True)
    assert "still the saved one" in box.note.text()
    assert box.text.toPlainText() == "Quick."


# ── Startups ──────────────────────────────────────────────────────

def _startup(name="App", **over):
    return StartupEntry(**{**dict(
        name=name, command="C:/none/a.exe", path="C:/none/a.exe", publisher="Acme",
        source="run_hkcu", source_label="Registry (User)", enabled=True,
        risk="Optional", risk_reason="Reason.", impact="Game launcher"), **over})


def _run(monkeypatch, entry, reply):
    import app.services.ollama_client as oc
    monkeypatch.setattr(oc, "detect_backend", lambda *a, **k: "fixture")
    monkeypatch.setattr(oc, "generate", lambda *a, **k: reply)
    st.StartupAIWorker([entry], {"ai_model": "m"}, detailed=False).run()


def test_a_startup_keeps_its_answer_when_asking_again_fails(monkeypatch, qapp):
    entry = _startup(ai_status="pending", ai_explanation="Saved.")
    _run(monkeypatch, entry, (False, "boom"))
    assert (entry.ai_status, entry.ai_explanation, entry.ai_error) == (
        "ready", "Saved.", "boom")
    _run(monkeypatch, entry, (True, "New."))
    assert (entry.ai_explanation, entry.ai_error) == ("New.", "")


def test_a_detailed_startup_answer_does_not_touch_the_quick_one(monkeypatch, qapp):
    entry = _startup(ai_status="ready", ai_explanation="Quick.")
    twin = aa.stand_in(entry)
    _run(monkeypatch, twin, (True, "Deep."))
    assert aa.land(twin) is entry
    assert entry.ai_explanation == "Quick." and entry.ai_detailed["text"] == "Deep."


def test_reading_the_startup_list_again_loses_no_answer(monkeypatch, qapp):
    import app.services.startup_detector as det
    monkeypatch.setattr(det, "detect_startup_entries",
                        lambda: [_startup(), _startup("New")])
    asked = []
    monkeypatch.setattr(st.StartupAIWorker, "start",
                        lambda self: asked.extend(e.name for e in self._entries))
    screen = st.StartupsScreen()
    try:
        screen._settings_store = {"ai_startups_enabled": True, "ai_model": "m"}
        screen._entries = [_startup(ai_status="ready", ai_explanation="Quick.",
                                    ai_detailed={"status": "ready", "text": "Deep."})]
        screen._analyze()
        kept = next(e for e in screen._entries if e.name == "App")
        assert kept.ai_explanation == "Quick." and kept.ai_detailed["text"] == "Deep."
        assert asked == ["New"], "only what has no answer"
    finally:
        screen.deleteLater()
        qapp.processEvents()


def test_an_answer_reaches_the_entry_that_replaced_the_one_asked_about(qapp):
    screen = st.StartupsScreen()
    try:
        asked, current = _startup(), _startup()
        screen._entries = [current]
        asked.ai_status, asked.ai_explanation = "ready", "Late."
        screen._on_ai_entry_updated(asked)
        assert current.ai_explanation == "Late."
    finally:
        screen.deleteLater()
        qapp.processEvents()


def test_an_answer_about_the_old_program_is_not_kept_for_the_new_one():
    """Same name in the registry, another program behind it."""
    import app.screens.startups as st
    from app.models.startup_entry import StartupEntry

    def entry(path, **over):
        return StartupEntry(name="Updater", command=f'"{path}"', path=path, publisher="",
                            source="run_hkcu", source_label="", enabled=True, risk="Review",
                            risk_reason="", impact="Startup item", **over)
    old = entry("C:/a/u.exe", ai_status="ready", ai_explanation="Harmless.")
    screen = type("Screen", (), {"_entries": [old], "_AI_FIELDS": st.StartupsScreen._AI_FIELDS})()
    same, other = entry("C:/a/u.exe"), entry("C:/temp/u.exe")
    st.StartupsScreen._carry_answers(screen, [same, other])
    assert same.ai_explanation == "Harmless." and other.ai_explanation == ""
