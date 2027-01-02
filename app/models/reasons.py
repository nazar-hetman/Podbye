"""Why Podbye classified something the way it did — in the reader's language.

The detector writes one explanation per finding ("Known directory: node_modules",
"Installed application in Program Files — …"). It is the evidence line in the
inspector, so it is read more than almost anything else on the screen, and it
was always English.

Translating it where it is *generated* would be wrong: a scan is saved to disk
and reopened later, possibly after the user changes language, and the stored
text would stay frozen in whatever language was active when the scan ran. So
the template and its values are stored, and the sentence is composed in the
reader's language at display time.

``Reason`` subclasses ``str`` deliberately. ``risk_reason`` is consumed all
over — the AI prompt embeds it, session JSON serialises it, the game-saves
pass does ``.startswith("entity type:")`` on it — and every one of those keeps
working unchanged on a str subclass, while the UI gets ``.key`` / ``.args`` to
re-render from.
"""
from __future__ import annotations

import re

# What versions up to beta.9 appended to the text: " · 3y 2m old", " · 7y old".
_SAVED_AGE = re.compile(r" · \d+[dmy](?: \d+[dmy])? old$")
_AGE_PART = re.compile(r"(\d+)([dmy])")


class Reason(str):
    """Rendered English text that remembers the template it came from."""

    __slots__ = ("key", "args")

    def __new__(cls, key: str, **args):
        try:
            text = key.format(**args) if args else key
        except (KeyError, IndexError, ValueError):
            text = key
        obj = super().__new__(cls, text)
        obj.key = key
        obj.args = args
        return obj

    def __reduce__(self):
        # Keep key/args across pickling; plain str.__reduce__ would drop them.
        return (_rebuild_reason, (self.key, self.args))


def _rebuild_reason(key: str, args: dict) -> "Reason":
    return Reason(key, **(args or {}))


def reason_key_of(value) -> str:
    """The template behind *value*, or "" for a plain string."""
    return getattr(value, "key", "") or ""


def reason_args_of(value) -> dict:
    return dict(getattr(value, "args", None) or {})


def translate_reason(entity: dict) -> str:
    """The explanation for *entity*, in the active language.

    Falls back to the stored English for sessions saved before reasons carried
    their template — those cannot be re-rendered, and showing the English is
    better than showing nothing.

    What was not touched for years (``age_boost``) says so at the end. That is
    added here and not to the stored reason, which would lose its template.
    Versions up to beta.9 did store it: there it is taken off again, and the
    rest is translated when it is a sentence without values.
    """
    from app.i18n import tr
    from app.models.stored_text import reason_text

    key = (entity.get("reason_key") or "").strip()
    stored = entity.get("risk_reason", "") or ""
    if key:
        args = entity.get("reason_args") or {}
        try:
            text = tr(key, **args) if args else tr(key)
        except Exception:
            text = stored or key
    else:
        text = _SAVED_AGE.sub("", stored)
        text = tr(text) if text != stored else reason_text(text)
    if text and entity.get("age_boost") and entity.get("age"):
        text += tr(" · {age} old", age=display_age(entity["age"]))
    return text


def display_age(age: str) -> str:
    """A stored age ("5d", "4m", "3y 2m") in the active language.

    Anything that is not in that form comes back as it is.
    """
    from app.i18n import tr_count

    parts = [_AGE_PART.fullmatch(part) for part in (age or "").split()]
    if not parts or not all(parts):
        return age or ""
    return " ".join(tr_count("{n}" + part[2], int(part[1]), n=int(part[1])) for part in parts)
