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

    A row the age pass flagged as stale (``age_boost``) gets its age added
    here, in the reader's language. Scans saved before beta.9 carry it baked
    into the English text instead (" · 3y 2m old"); that suffix is lifted off,
    and the rest translated when it is a fixed sentence.
    """
    from app.i18n import tr

    key = (entity.get("reason_key") or "").strip()
    stored = entity.get("risk_reason", "") or ""
    if key:
        args = entity.get("reason_args") or {}
        try:
            text = tr(key, **args) if args else tr(key)
        except Exception:
            text = stored or key
    else:
        text = stored
        legacy = _LEGACY_AGE_SUFFIX.match(stored)
        if legacy:
            base = legacy.group(1)
            translated = tr(base)
            # Only a sentence the locale knows is swapped; one that had its
            # values filled in stays the English it was saved as.
            text = translated if translated != base else base
    if text and entity.get("age_boost") and entity.get("age"):
        text += tr(" · {age} old", age=display_age(entity["age"]))
    return text


import re as _re

# What the detector used to append: " · 3y 2m old", " · 7y old".
_LEGACY_AGE_SUFFIX = _re.compile(r"^(.*?) · \d+[dmy](?: \d+[dmy])? old$", _re.S)
_AGE_PART = _re.compile(r"^(\d+)([dmy])$")


def display_age(age: str) -> str:
    """``3y 2m`` (how ages are stored) in the active language.

    Stored ages are compact English ("5d", "4m", "3y 2m"): saved scans keep
    them, so they are read back here rather than changed. Anything that is not
    in that form is returned unchanged.
    """
    from app.i18n import tr, tr_count

    text = (age or "").strip()
    parts = text.split()
    if not parts or len(parts) > 2:
        return age or ""
    out = []
    for part in parts:
        match = _AGE_PART.match(part)
        if not match:
            return age
        n, unit = int(match.group(1)), match.group(2)
        key = {"d": "{n}d", "m": "{n}m", "y": "{n}y"}[unit]
        out.append(tr_count(key, n, n=n))
    return " ".join(out)
