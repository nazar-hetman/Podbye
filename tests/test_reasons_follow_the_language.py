"""The reason for a finding is shown in the reader's language, also with an age.

The age pass appended " · 3y 2m old" to an entity's reason. A Reason is a str
subclass and str + str is a plain str, so the template was lost and the line
stayed English in a translated window, on the most common rows: node_modules,
caches, temp folders. Now the reason stays as it is, and the age is added when
it is shown.
"""
import json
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


@pytest.mark.parametrize("years", [3, 6])
def test_a_stale_entity_keeps_its_reason_template(years):
    from app.services.entity_detector import detect_entities
    ents = detect_entities(_old_tree("C:/Users/n/proj", years), "C:/Users/n",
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


def test_a_reason_that_says_folder_gets_its_age_too(language):
    """The age used to be left out wherever the reason contained "old"."""
    language("English")
    entity = {"reason_key": "Cache folder", "risk_reason": "Cache folder",
              "age": "7y", "age_boost": 0.4}
    assert translate_reason(entity) == "Cache folder · 7y old"


def test_a_saved_and_restored_scan_can_still_change_language(language):
    from app.services.entity_detector import detect_entities
    from app.state.scan_state import _restore_reason
    stale = [e.to_dict() for e in detect_entities(
        _old_tree("C:/Users/n/proj", 6), "C:/Users/n", log_fn=lambda s: None) if e.age_boost]
    assert stale
    for saved in stale:
        restored = _restore_reason(json.loads(json.dumps(saved)))
        assert restored == saved["risk_reason"]
        language("English")
        english = translate_reason(saved)
        language("Ukrainian")
        assert " old" not in translate_reason(saved) and "без змін" in translate_reason(saved)
        assert english.endswith(f" · {saved['age']} old")


def test_a_fresh_entity_gets_no_age(language):
    language("English")
    entity = {"reason_key": "Known directory: {name}",
              "reason_args": {"name": "node_modules"}, "age": "3m", "age_boost": 0.0}
    assert translate_reason(entity) == "Known directory: node_modules"


def test_a_scan_saved_with_the_english_suffix_is_translated(language):
    """Sessions up to beta.9 carry the suffix in the text and no template."""
    language("German")
    saved = {"reason_key": "", "risk_reason": "Known directory · 3y 2m old",
             "age": "3y 2m", "age_boost": 0.2}
    text = translate_reason(saved)
    assert "old" not in text
    assert "3 J. 2 Mon." in text
    language("Ukrainian")
    saved["risk_reason"] = "Cache folder · 3y 2m old"
    assert translate_reason(saved).startswith("Тека кешу · ")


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


def test_the_details_show_a_translated_age(language):
    from app.screens.findings_dashboard import _entity_activity_text
    language("Ukrainian")
    text = _entity_activity_text({"entity_type": "cache_folder", "age": "3y 2m"})
    assert "3 р. 2 міс." in text and "3y" not in text
