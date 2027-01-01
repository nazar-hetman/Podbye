"""Podbye i18n — translation module.

Usage:
    from app.i18n import tr
    label.setText(tr("Start scan"))
    label.setText(tr("{count:,} items", count=n))

Call init_language(store) once at startup before any screen is built.
Translations live in app/locales/<code>.json, keyed by the English string.

English needs no file: an untranslated key falls back to the key itself. That
also makes a *partial* locale file useful — translated strings appear in the
chosen language, the rest stay English — instead of an incomplete file being
all-or-nothing.
"""
from __future__ import annotations

import json
from pathlib import Path

# Display name → locale file code. English is the implicit source language and
# deliberately has no file.
LANGUAGES: dict[str, str] = {
    "English": "en",
    "Ukrainian": "uk",
    "Spanish": "es",
    "German": "de",
    "French": "fr",
    "Polish": "pl",
}

# What each language calls itself, for the picker. A language list exists to be
# read by someone who wants that language — and the one person guaranteed not
# to understand "Polish" is the Polish speaker looking for it. Worse, the
# picker used to translate these names into the *current* UI language, so a
# user who had switched to a language they could not read had no way back:
# every option in the list was written in the language they were stuck in.
#
# Endonyms are stable, so they are never translated. English is its own
# endonym; the map only needs the rest.
ENDONYMS: dict[str, str] = {
    "Ukrainian": "Українська",
    "Spanish": "Español",
    "German": "Deutsch",
    "French": "Français",
    "Polish": "Polski",
}

def display_name(name: str) -> str:
    """What to show in the picker for a canonical language name."""
    return ENDONYMS.get(name, name)

_lang: str = "English"
_cache: dict[str, dict[str, str]] = {}
# Locales can remain loadable for development while temporarily withheld from
# the picker.  The set is empty while every shipped locale is production-ready.
_INCOMPLETE_UI_LANGUAGES: set[str] = set()


def _locales_dir() -> Path:
    return Path(__file__).parent / "locales"


def _load(lang_code: str) -> dict[str, str]:
    """Load and cache translations for *lang_code* from its JSON file."""
    if lang_code not in _cache:
        path = _locales_dir() / f"{lang_code}.json"
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
            _cache[lang_code] = {k: v for k, v in data.items()
                                 if not k.startswith("__") and isinstance(v, str) and v}
        except Exception:
            _cache[lang_code] = {}
    return _cache[lang_code]


def available_languages() -> list[str]:
    """Languages offered in the UI: English plus every locale file present.

    Driven by what actually ships, so a language cannot be advertised in the
    picker before its file exists.
    """
    names = ["English"]
    for name, code in LANGUAGES.items():
        if code == "en":
            continue
        if (name not in _INCOMPLETE_UI_LANGUAGES
                and (_locales_dir() / f"{code}.json").exists()):
            names.append(name)
    return names


def explanation_languages() -> list[str]:
    """Languages the AI can be asked to answer in.

    Deliberately not available_languages(): what the model writes has nothing to
    do with whether Podbye ships a locale file. Gating this on a UI translation
    meant a user running a multilingual model could not ask for German simply
    because de.json did not exist yet.
    """
    return list(LANGUAGES)


def coverage(lang: str, keys: list[str] | None = None) -> float:
    """Fraction of *keys* translated for *lang* (1.0 for English)."""
    code = LANGUAGES.get(lang, "en")
    if code == "en":
        return 1.0
    table = _load(code)
    if not keys:
        return 1.0 if table else 0.0
    hit = sum(1 for k in keys if table.get(k))
    return hit / len(keys) if keys else 0.0


def init_language(store) -> None:
    """Read ui_language from settings store and activate it."""
    global _lang
    if store:
        _lang = store.get("ui_language", "English")


def set_language(lang: str) -> None:
    global _lang
    _lang = lang


def get_language() -> str:
    return _lang


# The number in a text that decides its form. Named in every template by one of
# these; a text with several numbers counts by the first one its key names.
_COUNTS = ("n", "count", "moved", "files", "n_cats")

# English is the source and has no file, so its singulars are here.
_ENGLISH_ONE = {
    "// {n} sessions · {size} scanned": "// {n} session · {size} scanned",
    "across {n_cats} categories": "across {n_cats} category",
    "{n} categories": "{n} category",
    "{n} smaller categories": "{n} smaller category",
    "+{n} more kinds": "+{n} more kind",
    "{count:,} items were found before it stopped.": "{count:,} item was found before it stopped.",
    "{count:,} items ({size}) were found before it stopped.":
        "{count:,} item ({size}) was found before it stopped.",
    "The {n:,} smallest items are not listed or searched here.":
        "The smallest item is not listed or searched here.",
    "Removing this deletes {files:,} files.": "Removing this deletes {files:,} file.",
}


def plural_form(code: str, count) -> str:
    """Which form of a word goes with *count*: "one", "few" or "many".

    Ukrainian: 1, 21, 31 | 2-4, 22-24 | 0, 5-20, 25. Polish has "one" for 1 alone.
    The other languages have "one" for 1 and "many" for the rest.
    """
    if count == 1:
        return "one"
    if code not in ("uk", "pl") or count != int(count):
        return "many"
    tens, units = abs(int(count)) % 100, abs(int(count)) % 10
    if 11 <= tens <= 14:
        return "many"
    if units == 1 and code == "uk":
        return "one"
    return "few" if 2 <= units <= 4 else "many"


def _as_number(value):
    """*value* as a number; the screens also pass "1,234" already formatted."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return value
    digits = value.replace(",", "") if isinstance(value, str) else ""
    return int(digits) if digits.isdigit() else None


def _counted(key: str, kwargs: dict):
    """The number that *key* is about, or None."""
    named = [(key.find("{" + name), name) for name in _COUNTS if name in kwargs]
    for position, name in sorted(named):
        if position >= 0 and key[position + len(name) + 1] in "}:":
            return _as_number(kwargs[name])
    return None


def _template(key: str, count=None, singular: str = "") -> str:
    """The active language's text for *key*, in the form that goes with *count*.

    A locale files the other forms beside the template: "key.__one" and, for
    Ukrainian and Polish, "key.__few". The template itself is the form for many,
    and stands in for a form that is not there.
    """
    code = LANGUAGES.get(_lang, "en")
    form = "many" if count is None else plural_form(code, count)
    if code == "en":
        return (singular or _ENGLISH_ONE.get(key, key)) if form == "one" else key
    table = _load(code)
    return (table.get(f"{key}.__{form}") if form != "many" else "") or table.get(key, key)


def _filled(text: str, kwargs: dict) -> str:
    if kwargs:
        try:
            return text.format(**kwargs)
        except Exception:
            return text
    return text


def tr(key: str, **kwargs) -> str:
    """Return the translated string for *key* in the active language.

    Falls back to *key* itself when the language is English or the key is not
    translated, so a partial locale file degrades to English per string. A text
    with a number in it takes the form that goes with the number.
    """
    return _filled(_template(key, _counted(key, kwargs) if kwargs else None), kwargs)


def tr_count(key: str, count: int | float, /, *, singular: str = "", **kwargs) -> str:
    """tr() for a text whose number is *count*, whatever its template calls it.

    English callers can supply a singular template directly.
    """
    return _filled(_template(key, count, singular), kwargs)


# Qt draws the standard dialog buttons (Yes, No, Cancel, Close) itself and asks
# its own translators for their text, so a QMessageBox in a translated UI kept
# English buttons. Qt's source text -> the key this app's locales use.
QT_BUTTON_KEYS: dict[str, str] = {
    "&Yes": "Yes",
    "&No": "No",
    "Cancel": "Cancel",
    "Close": "Close",
}

_QT_DETAILS_KEYS = {
    "Show Details...": "Show Details…",
    "Hide Details...": "Hide Details…",
    "Show Details…": "Show Details…",
    "Hide Details…": "Hide Details…",
}

# The menu on a right click in a text field or a text that can be selected.
_QT_MENU_CONTEXTS = frozenset({"QLineEdit", "QWidgetTextControl"})
_QT_MENU_KEYS = {
    "&Undo": "Undo",
    "&Redo": "Redo",
    "Cu&t": "Cut",
    "&Copy": "Copy",
    "&Paste": "Paste",
    "Delete": "Delete",
    "Select All": "Select All",
    "Copy &Link Location": "Copy link address",
}


def qt_button_text(source: str) -> str | None:
    """The active language's text for one of Qt's standard buttons or menu
    commands, or None
    to let Qt keep its own (English, or no translation available)."""
    key = (QT_BUTTON_KEYS.get(source) or _QT_DETAILS_KEYS.get(source)
           or _QT_MENU_KEYS.get(source))
    if not key or LANGUAGES.get(_lang, "en") == "en":
        return None
    text = tr(key)
    if text == key:
        return None
    # Keep the Alt-key accelerator Qt's own label had.
    return f"&{text}" if source.startswith("&") else text


def install_qt_button_translator(app) -> None:
    """Translate Qt's standard dialog buttons through tr().

    The lookup happens each time Qt builds a button, so a live language switch
    applies to every dialog opened after it, without reinstalling anything.
    """
    from PySide6.QtCore import QTranslator

    class _ButtonTranslator(QTranslator):
        def translate(self, context, source, disambiguation=None, n=-1):
            # None, not "": Qt treats an empty string as the translation.
            if (context == "QPlatformTheme"
                    or (context == "QMessageBox" and source in _QT_DETAILS_KEYS)
                    or (context in _QT_MENU_CONTEXTS and source in _QT_MENU_KEYS)):
                return qt_button_text(source)
            return None

        def isEmpty(self):
            return False

    translator = _ButtonTranslator(app)
    app.installTranslator(translator)
