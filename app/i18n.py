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


def tr(key: str, **kwargs) -> str:
    """Return the translated string for *key* in the active language.

    Falls back to *key* itself when the language is English or the key is not
    translated, so a partial locale file degrades to English per string.
    """
    code = LANGUAGES.get(_lang, "en")
    text = _load(code).get(key, key) if code != "en" else key
    if kwargs:
        try:
            return text.format(**kwargs)
        except Exception:
            return text
    return text


_CLEANUP_LABELS = {
    "unstable": "The folder changed during the scan.",
    "temp_root": "This is not the verified temporary folder.",
    "time_unknown": "The file date could not be verified.",
    "user_content": "This may be a personal file.",
    "modified_dependency": "This package may contain local changes.",
    "dependency": "Installed package",
    "unproven": "Review this item before cleanup.",
    "verified_temp": "Verified temporary file",
    "verified_cache": "Verified cache",
    "session_changed": "The selection has changed. Scan again before cleaning up.",
    "outdated": "The selection has changed. Scan again before cleaning up.",
    "keeper_conflict": "The copy to keep is also selected.",
    "keeper_mismatch": "The copy to keep has changed.",
    "sync_not_detected": "No sync location detected.",
}


def cleanup_reason(code: str) -> str:
    """Render stable policy codes only at the UI boundary."""
    from app.services.cleanup_engine import POLICY_REASONS, PROTECTED_REASONS, SCOPE_REASONS
    return tr(POLICY_REASONS.get(code) or PROTECTED_REASONS.get(code)
              or SCOPE_REASONS.get(code) or _CLEANUP_LABELS.get(code)
              or _CLEANUP_LABELS["unproven"])


def tr_count(key: str, count: int | float, **kwargs) -> str:
    """Translate a count-bearing template, using a locale's singular form.

    Locale entries may add ``.__one`` beside an existing plural template when
    English's ``item(s)`` shape cannot produce natural grammar.  Locales that
    do not need or provide the alternate form continue to use ``key``.
    """
    code = LANGUAGES.get(_lang, "en")
    text = ""
    if code != "en" and count == 1:
        text = _load(code).get(f"{key}.__one", "")
    if not text:
        text = _load(code).get(key, key) if code != "en" else key
    if kwargs:
        try:
            return text.format(**kwargs)
        except Exception:
            return text
    return text


# Qt draws the standard dialog buttons (Yes, No, Cancel, Close) itself and asks
# its own translators for their text, so a QMessageBox in a translated UI kept
# English buttons. Qt's source text -> the key this app's locales use.
QT_BUTTON_KEYS: dict[str, str] = {
    "&Yes": "Yes",
    "&No": "No",
    "Cancel": "Cancel",
    "Close": "Close",
}


def qt_button_text(source: str) -> str | None:
    """The active language's text for one of Qt's standard buttons, or None
    to let Qt keep its own (English, or no translation available)."""
    key = QT_BUTTON_KEYS.get(source)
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
            if context != "QPlatformTheme":
                return None
            return qt_button_text(source)

        def isEmpty(self):
            return False

    translator = _ButtonTranslator(app)
    app.installTranslator(translator)
