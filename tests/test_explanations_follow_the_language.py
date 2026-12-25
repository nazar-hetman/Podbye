"""Built-in explanations are composed in the reader's language, not frozen in English.

Two leaks around the Reason mechanism (Qwen's explanation audit, F2 and F3):

* The age pass appended " · 3y 2m old" to an entity's reason. A Reason is a
  str subclass; str + str is a plain str, so the template was lost and every
  stale row's evidence line stayed English in a translated UI — exactly the
  most common rows (node_modules, caches, temp, venvs).
* Startups built its explanation as finished English sentences when entries
  were detected, and stored a fixed English line for system-managed entries.

Also pinned: the stored age ("3y 2m") is shown in the reader's language, and
English text is unchanged.
"""
import json
import os
import time
from pathlib import Path

import pytest

from app import i18n
from app.models.reasons import display_age, translate_reason

LOCALES = Path(__file__).resolve().parents[1] / "app" / "locales"
LANGS = ("uk", "pl", "de", "fr", "es")


@pytest.fixture
def language():
    previous = i18n.get_language()

    def use(name):
        i18n.set_language(name)
    yield use
    i18n.set_language(previous)


def _table(code):
    return json.loads((LOCALES / f"{code}.json").read_text(encoding="utf-8"))


# ── F3: the age is added when the reason is shown ─────────────────

def _old_tree(root, years):
    """A node_modules whose files were last changed *years* ago."""
    from app.models.finding import Finding
    when = time.time() - years * 365.25 * 86400
    nm = f"{root}/node_modules"
    items = [Finding(path=root, name="proj", is_dir=True, size_bytes=0, extension="",
                     modified=when, accessed=when, parent="C:/Users/n"),
             Finding(path=f"{root}/package.json", name="package.json", is_dir=False,
                     size_bytes=500, extension=".json", modified=when, accessed=when,
                     parent=root),
             Finding(path=nm, name="node_modules", is_dir=True, size_bytes=0, extension="",
                     modified=when, accessed=when, parent=root)]
    for i in range(30):
        items.append(Finding(path=f"{nm}/pkg{i}/index.js", name="index.js", is_dir=False,
                             size_bytes=10_000, extension=".js", modified=when,
                             accessed=when, parent=f"{nm}/pkg{i}"))
    return items


def test_a_stale_entity_keeps_its_reason_template():
    from app.services.entity_detector import detect_entities
    ents = detect_entities(_old_tree("C:/Users/n/proj", 6), "C:/Users/n",
                           log_fn=lambda s: None)
    stale = [e for e in ents if e.age_boost]
    assert stale, "the fixture should produce a stale entity"
    for e in stale:
        d = e.to_dict()
        assert " old" not in str(e.risk_reason)
        if d["reason_key"]:
            assert d["risk_reason"] == d["reason_key"].format(**d["reason_args"])


def test_the_age_is_shown_in_the_readers_language(language):
    entity = {"reason_key": "Known directory: {name}",
              "reason_args": {"name": "node_modules"},
              "risk_reason": "Known directory: node_modules",
              "age": "3y 2m", "age_boost": 0.2}
    language("English")
    assert translate_reason(entity) == "Known directory: node_modules · 3y 2m old"
    language("Ukrainian")
    text = translate_reason(entity)
    assert "old" not in text and "3y" not in text
    assert "3 р. 2 міс." in text


def test_a_fresh_entity_gets_no_age(language):
    language("English")
    entity = {"reason_key": "Known directory: {name}",
              "reason_args": {"name": "node_modules"}, "age": "3m", "age_boost": 0.0}
    assert translate_reason(entity) == "Known directory: node_modules"


def test_a_scan_saved_with_the_english_suffix_is_translated(language):
    """Sessions from beta.8 carry the suffix in the text and no template."""
    language("German")
    saved = {"reason_key": "", "risk_reason": "Known directory · 3y 2m old",
             "age": "3y 2m", "age_boost": 0.2}
    text = translate_reason(saved)
    assert "old" not in text
    assert "3 J. 2 Mon." in text


def test_a_legacy_reason_with_values_filled_in_keeps_its_english(language):
    language("German")
    saved = {"reason_key": "", "risk_reason": "Cache folder for SomeApp · 7y old",
             "age": "7y", "age_boost": 0.4}
    text = translate_reason(saved)
    assert text.startswith("Cache folder for SomeApp")
    assert text.count("·") == 1                      # the suffix once, not twice


@pytest.mark.parametrize("stored,english", [
    ("5d", "5d"), ("4m", "4m"), ("2y", "2y"), ("3y 2m", "3y 2m"),
    ("—", "—"), ("", ""), ("soon", "soon"),
])
def test_english_ages_are_unchanged(language, stored, english):
    language("English")
    assert display_age(stored) == english


def test_every_language_has_the_age_units():
    for code in LANGS:
        table = _table(code)
        for key in ("{n}d", "{n}m", "{n}y", " · {age} old"):
            assert key in table, (code, key)
            assert ("{n}" in key) == ("{n}" in table[key])


def test_the_findings_table_shows_a_translated_age(language):
    from PySide6.QtCore import Qt
    from app.models.findings_table_model import COL_AGE, FindingsTableModel
    model = FindingsTableModel()
    model.set_entities([{"name": "x", "path": "C:/x", "age": "1y", "size_bytes": 1}])
    language("French")
    assert model.data(model.index(0, COL_AGE), Qt.DisplayRole) == "1 an"


# ── F2: Startups ──────────────────────────────────────────────────

def _entry(**kw):
    from app.models.startup_entry import StartupEntry
    from app.services.startup_detector import _build_explanation
    base = dict(name="Steam", command="steam.exe -silent", path="C:/Steam/steam.exe",
                publisher="Valve", source="run_hkcu", source_label="Registry (User)",
                enabled=True, risk="Optional", risk_reason="", impact="Game launcher")
    base.update(kw)
    entry = StartupEntry(**base)
    entry.explanation_fallback = _build_explanation(
        entry.name, entry.publisher or "Unknown publisher", entry.impact, entry.risk)
    return entry


def test_startup_english_is_what_beta8_showed(language):
    from app.services.startup_detector import startup_explanation_text
    language("English")
    entry = _entry()
    assert startup_explanation_text(entry) == entry.explanation_fallback
    assert entry.explanation_fallback.startswith(
        "Steam from Valve starts with Windows to keep game services")


@pytest.mark.parametrize("lang,fragment", [
    ("Ukrainian", "запускається разом із Windows"),
    ("Polish", "uruchamia się razem z Windows"),
    ("German", "startet mit Windows"),
    ("French", "démarre avec Windows"),
    ("Spanish", "se inicia con Windows"),
])
def test_startup_explanations_are_translated(language, lang, fragment):
    from app.services.startup_detector import startup_explanation_text
    language(lang)
    text = startup_explanation_text(_entry())
    assert fragment in text
    assert "starts with Windows" not in text
    assert "Steam" in text and "Valve" in text


def test_an_unknown_publisher_reads_naturally_in_translation(language):
    from app.services.startup_detector import startup_explanation_text
    language("Ukrainian")
    text = startup_explanation_text(_entry(publisher=""))
    assert "(видавець: невідомий)" in text
    assert "Unknown publisher" not in text


def test_an_explanation_from_elsewhere_is_shown_as_stored(language):
    from app.services.startup_detector import startup_explanation_text
    language("Ukrainian")
    entry = _entry()
    entry.explanation_fallback = "Written by hand."
    assert startup_explanation_text(entry) == "Written by hand."


def test_every_startup_sentence_has_a_translation_with_its_placeholders():
    from app.services import startup_detector as d
    keys = list(d._ROLE_TEXT.values()) + list(d._EFFECT_TEXT.values()) + [
        d._NO_PRODUCT, d._NO_MAKER, "Unknown publisher",
        "Managed by Windows or the device vendor — the reason above is exact."]
    keys += sorted({d._build_recommendation(r, role) for r in ("Safe", "Optional", "Review")
                    for role in list(d._ROLE_TEXT) + ["other"]})
    for code in LANGS:
        table = _table(code)
        for key in keys:
            assert key in table, (code, key)
            for slot in ("{product}", "{maker}"):
                assert (slot in key) == (slot in table[key]), (code, key)


def test_a_system_managed_entry_stores_no_english_sentence(language, qapp):
    """The AI pass used to write the English fallback into ai_explanation."""
    from app.screens.startups import StartupInspectorPanel
    language("German")
    entry = _entry(system_managed=True)
    entry.explanation_fallback = ""
    entry.ai_status, entry.ai_explanation = "disabled", ""
    text = StartupInspectorPanel._resolve_explanation(entry)
    assert text == "Von Windows oder dem Gerätehersteller verwaltet — der oben genannte Grund ist exakt."


def test_the_ai_worker_leaves_system_managed_explanations_empty():
    import inspect
    from app.screens import startups
    source = inspect.getsource(startups)
    assert '"Managed by Windows or the device vendor — the reason above is exact.")' not in \
        source.split("def _resolve_explanation")[0]


def test_a_missing_publisher_is_named_in_the_readers_language(language, qapp):
    """The row caption and the inspector showed the English words in every language."""
    from app.screens.startups import StartupInspectorPanel
    language("Ukrainian")
    entry = _entry(publisher="")
    panel = StartupInspectorPanel()
    try:
        panel.set_entry(entry)
        unknown = _table("uk")["Unknown publisher"]
        assert panel._publisher_lbl.text() == unknown
        assert "Unknown publisher" not in panel._publisher_lbl.text()
    finally:
        panel.deleteLater()


def test_a_named_publisher_is_shown_as_written(language, qapp):
    from app.screens.startups import StartupInspectorPanel
    language("Ukrainian")
    panel = StartupInspectorPanel()
    try:
        panel.set_entry(_entry(publisher="Valve"))
        assert panel._publisher_lbl.text() == "Valve"
    finally:
        panel.deleteLater()
