"""A locale file must be safe to interpolate and honest about its coverage.

tr() swallows a formatting error and falls back to the untranslated key, so a
translation that drops or renames a placeholder does not crash — it silently
reverts that one string to English, which is exactly the kind of defect that
survives to release. Check the files instead.
"""
import json
import re
import string

import pytest

from app.i18n import LANGUAGES, _locales_dir, available_languages
from tests.test_translation_coverage import _tr_keys

_fmt = string.Formatter()


def _placeholders(text: str):
    """The set of {named} fields in *text*, or None if it will not parse."""
    try:
        return {field for _, field, _, _ in _fmt.parse(text) if field is not None}
    except ValueError:
        return None


def _locale_files():
    out = []
    for name, code in LANGUAGES.items():
        if code == "en":
            continue
        path = _locales_dir() / f"{code}.json"
        if path.exists():
            out.append(pytest.param(path, id=code))
    return out


@pytest.mark.parametrize("path", _locale_files())
def test_translations_keep_every_placeholder(path):
    """A renamed or dropped {field} reverts the string to English at runtime."""
    data = json.loads(path.read_text(encoding="utf-8"))
    problems = []
    for key, value in data.items():
        if key.startswith("__") or not isinstance(value, str):
            continue
        want, got = _placeholders(key), _placeholders(value)
        if want is None:
            problems.append(f"source key does not parse: {key!r}")
        elif got is None:
            problems.append(f"translation does not parse: {value!r}")
        elif want != got and not (key.endswith(".__one") and want - got <= {"n", "count"}):
            problems.append(
                f"{key!r}\n      expects {sorted(want)}, translation has {sorted(got)}"
            )
    assert not problems, (
        f"{path.name}: placeholder mismatches —\n    " + "\n    ".join(problems))


@pytest.mark.parametrize("path", _locale_files())
def test_every_singular_form_belongs_to_a_template(path):
    """tr() looks up the template's own key plus ".__one" or ".__few". A form
    filed under any other key is never used: Spanish wrote "Hay 1 elementos"
    because its entry dropped the template's closing full stop."""
    data = json.loads(path.read_text(encoding="utf-8"))
    forms = [k.rpartition(".__") for k in data if ".__" in k]
    orphans = [key for key, _, form in forms
               if key not in data or form not in ("one", "few")]
    assert not orphans, f"{path.name}: forms with no template: {orphans}"
    if path.stem not in ("uk", "pl"):
        assert not [key for key, _, form in forms if form == "few"]


@pytest.mark.parametrize("code", ["uk", "pl"])
def test_a_number_before_a_word_has_both_slavic_forms(code):
    """One form without the other is how "2 категорій" got on the screen."""
    data = json.loads((_locales_dir() / f"{code}.json").read_text(encoding="utf-8"))
    used = _tr_keys()
    one = {k.removesuffix(".__one") for k in data if k.endswith(".__one")} & used
    few = {k.removesuffix(".__few") for k in data if k.endswith(".__few")} & used
    # Left out: a word that is the same after 2 and after 5.
    same = {k for k in one - few if _word_after_the_number(data[k]) not in _CHANGES[code]}
    assert one - few == same, sorted(one - few - same)
    missing = sorted(k for k in used if k not in few
                     and _word_after_the_number(data.get(k, "")) in _CHANGES[code])
    assert not missing, missing


# Words that are right after 5 and wrong after 2.
_CHANGES = {
    "uk": {"елементів", "файлів", "тек", "категорій", "операцій", "сесій", "копій",
           "однакових", "груп", "записів", "моделей", "знахідок", "проєктів",
           "параметрів", "частин", "програм", "типів"},
    "pl": {"elementów", "plików", "folderów", "kategorii", "operacji", "sesji",
           "kopii", "grup", "wpisów", "modeli", "projektów", "parametrów",
           "części", "programów", "typów", "kolejnych"},
}


def _word_after_the_number(text: str) -> str:
    found = re.search(r"\{(?:n|count|moved|files|n_cats)(?::,)?\} ([^\W\d_]+)", text)
    return found[1] if found else ""


@pytest.mark.parametrize("path", _locale_files())
def test_translations_are_not_left_empty(path):
    data = json.loads(path.read_text(encoding="utf-8"))
    blank = [k for k, v in data.items()
             if not k.startswith("__") and isinstance(v, str) and not v.strip()]
    assert not blank, f"{path.name}: empty translations for {blank}"


def test_shipped_languages_are_substantially_complete():
    """A language in the picker should cover the strings users can reach.

    Locale files retain historical and experimental entries that may no longer
    have a call site. Comparing every locale to the largest such file marks a
    finished locale incomplete for text that cannot render. Measure active
    literal ``tr()`` keys instead, while allowing deliberate technical labels
    such as ``stdout`` to remain untranslated.
    """
    keys = _tr_keys()

    for name in available_languages():
        code = LANGUAGES[name]
        if code == "en":
            continue
        data = json.loads((_locales_dir() / f"{code}.json").read_text(encoding="utf-8"))
        translated = sum(1 for k in keys if data.get(k))
        coverage = translated / len(keys)
        assert coverage >= 0.98, (
            f"{name} covers only {coverage:.1%} of the {len(keys)} known strings "
            f"({len(keys) - translated} missing) — it will render half in English"
        )


CATEGORIES = (
    "Images", "Dev Artifacts", "AI / ML", "Applications", "Unknown",
    "Downloads", "System", "Application Data", "Databases", "Cache & Temp",
    "Browser Data", "System Logs", "Archives", "Installers", "Desktop",
    "Documents", "Media",
)


@pytest.mark.parametrize("path", _locale_files())
def test_the_category_names_are_translated(path):
    """A scan stores them in English; the screens show them in the reader's language."""
    data = json.loads(path.read_text(encoding="utf-8"))
    names = [data.get(name) for name in CATEGORIES]
    assert all(names)
    assert len(set(names)) == len(names), "two categories share one name"
    # "System", "Downloads" and a few more are the same word in some languages.
    same = [name for name in CATEGORIES if data[name] == name]
    assert len(same) <= 4, same
    named_in_english = [key for key, text in data.items()
                        if "Dev Artifacts" in text and key != "Dev Artifacts"]
    assert not named_in_english


def test_ukrainian_findings_names_the_persistent_cleanup_exclusion():
    """Keep is a durable no-cleanup rule, not a save action or hidden filter."""
    data = json.loads((_locales_dir() / "uk.json").read_text(encoding="utf-8"))
    assert data["Keep"] == "Виключити з очищення"
    assert data["Kept"] == "ВИКЛЮЧЕНО"
    assert data["Remove from Keep"] == "Повернути до очищення"
    assert data["Kept paths"] == "Ігноровані шляхи"
    assert "зберег" not in data["Marked with Keep in Findings. Nothing inside these is ever selected by a bulk action, and cleanup refuses them outright."].lower()


def test_ukrainian_startups_uses_windows_startup_terms_not_internal_labels():
    data = json.loads((_locales_dir() / "uk.json").read_text(encoding="utf-8"))
    assert data["STARTUP INSPECTION"] == "ДЕТАЛІ АВТОЗАПУСКУ"
    assert data["need review or are protected"] == (
        "потребують перевірки або захищені")
    assert data["User startup registry"] == (
        "Реєстр автозапуску поточного користувача")
    assert data["Scheduled task (logon)"] == (
        "Заплановане завдання (вхід у систему)")


def test_ukrainian_copy_names_the_actual_cleanup_and_startup_actions():
    """Safety copy must not call a Recycle Bin move a permanent deletion.

    The generic Optional risk also has a different practical meaning on the
    Startups screen: users can start the program manually instead.
    """
    data = json.loads((_locales_dir() / "uk.json").read_text(encoding="utf-8"))
    assert data["Quick Cleanup"] == "Швидке очищення"
    assert data["items removed"] == "елементів прибрано з диска"
    assert data["Optional at startup"] == "Необов’язково під час запуску"
    assert data["OPTIONAL AT STARTUP"] == "НЕОБОВ’ЯЗКОВО ПІД ЧАС ЗАПУСКУ"
    # Windows Temp is no longer offered (the engine refuses C:/Windows), so its
    # explanation is gone. The same promise now lives in the Temp Files text:
    # work still in progress is left alone.
    assert "незавершена робота лишається недоторканою" in data[
        "Temporary files that Windows and applications leave behind — partial "
        "downloads, installer scratch space and app buffers. Only items nothing "
        "has touched for at least a week are included, so work still in "
        "progress is left alone. A file that is still in use simply stays where "
        "it is."
    ]
