"""Bulk AI is opt-in; per-item "Ask AI" always works.

A scan can produce hundreds of entities, and explaining every one at once
chokes a local model. So automatic explanation is off by default — but the
on-demand button must still work, or the feature is simply gone.
"""
import json

from app.config.settings_store import _DEFAULTS

_AI_CHOICES = {"ai_tone": "Neutral", "ai_length": "Standard",
               "ai_explanation_language": "English", "ai_findings_enabled": False,
               "ai_startups_enabled": False, "ai_explain_risky_only": False}


def test_bulk_findings_ai_is_off_by_default():
    assert _DEFAULTS["ai_findings_enabled"] is False


def test_ask_ai_bypasses_the_bulk_toggle():
    """explain_item must run even with bulk explanations disabled."""
    import inspect
    from app.services.ai_explainer import AIExplainer
    src = inspect.getsource(AIExplainer.explain_item)
    assert "force=True" in src, (
        "on-demand Ask AI no longer bypasses ai_findings_enabled — with bulk "
        "AI off by default that would leave no way to ask about an item")


def test_start_honours_force_over_the_toggle():
    import inspect
    from app.services.ai_explainer import AIExplainer
    src = inspect.getsource(AIExplainer.start)
    assert "force" in src and "ai_findings_enabled" in src


def test_a_fresh_install_explains_nothing_on_its_own():
    assert {key: _DEFAULTS[key] for key in _AI_CHOICES} == _AI_CHOICES


def test_a_fresh_settings_page_shows_those_defaults(qapp, monkeypatch):
    from app.config.settings_store import SettingsStore
    from app.screens.settings import SettingsScreen
    monkeypatch.setattr(SettingsScreen, "_auto_test_connection", lambda self: None)
    monkeypatch.setattr(SettingsScreen, "_refresh_model_facts", lambda self: None)
    screen = SettingsScreen(settings_store=SettingsStore())
    try:
        assert (screen._tone_combo.currentData(), screen._length_combo.currentData(),
                screen._ai_lang_combo.currentData()) == ("Neutral", "Standard", "English")
        assert not any(box.isChecked() for box in (
            screen._cb_findings, screen._cb_startups, screen._cb_risky_only))
    finally:
        screen.close()
        screen.deleteLater()


def test_saved_choices_outlive_the_new_defaults():
    from app.config import settings_store
    path = settings_store._config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    saved = {"ai_tone": "Friendly", "ai_length": "Detailed",
             "ai_explanation_language": "Ukrainian", "ai_findings_enabled": True,
             "ai_startups_enabled": True, "ai_explain_risky_only": True}
    path.write_text(json.dumps(saved), encoding="utf-8")
    store = settings_store.SettingsStore()
    assert {key: store.get(key) for key in saved} == saved
    assert store.set_and_save("theme", "paper")
    again = settings_store.SettingsStore()
    assert {key: again.get(key) for key in saved} == saved
