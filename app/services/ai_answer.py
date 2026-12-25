"""What Podbye asks of a model's answer before it is shown or compared.

Two things a small local model gets wrong that a reader cannot repair: words in
another alphabet in the middle of a sentence, and advice that has to be guessed
from the prose. The first is asked again once, the second is asked for as one
fixed word.
"""
from __future__ import annotations

import re
import unicodedata

KEEP, UNINSTALL, REMOVE, PARTS, CHECK = "keep", "uninstall", "remove", "parts", "check"

#: From the most careful to the least.
ADVICE = (KEEP, CHECK, UNINSTALL, PARTS, REMOVE)

ADVICE_RULE = (
    "The reader wants disk space back. After the text, add one last line "
    "holding only one of these tags, in English: [KEEP] if deleting it would "
    "lose something for good or break a program, [UNINSTALL] if it is an "
    "installed program that should go through its uninstaller, [PARTS] if only "
    "some of its subfolders may go, [REMOVE] if programs make or download it "
    "again by themselves, even when that takes time, [CHECK] if you cannot "
    "tell. The text must give the same advice as the tag."
)

_TAG = re.compile(r"[\s*_`(\[]*\b(KEEP|UNINSTALL|REMOVE|PARTS|CHECK)\b[\s*_`)\].]*$")


def split_advice(text: str) -> tuple[str, str]:
    """``(the prose, the advice word or "")``.

    A tag counts in its brackets anywhere at the end, or bare on a last line of
    its own. "Nothing to CHECK" at the end of a sentence is prose.
    """
    text = (text or "").strip()
    found = _TAG.search(text)
    if not found:
        return text, ""
    tail = found.group(0)
    if "[" not in tail and "\n" not in tail and found.start() > 0:
        return text, ""
    return text[:found.start()].rstrip(), found.group(1).lower()


# ── the alphabet ──────────────────────────────────────────────────

WRONG_ALPHABET = "answer mixes alphabets"

# The languages Podbye offers are written in one of these two.
_CYRILLIC_LANGUAGES = frozenset({"ukrainian"})


def _script(char: str) -> str:
    if char < "\u0250":
        return "LATIN"
    return unicodedata.name(char, "").split(" ")[0].split("-")[0]


def wrong_alphabet(text: str, language: str, known: str = "") -> bool:
    """True when *text* is not written the way *language* is.

    A letter of any other alphabet is enough, unless it came from *known*, the
    prompt: a folder may well be called 微信. Latin and Cyrillic do mix, in
    program names, so between those two it is the share that counts.
    """
    letters = [c for c in text if c.isalpha()]
    scripts = [_script(c) for c in letters]
    if any(script not in ("LATIN", "CYRILLIC", "GREEK", "MICRO", "MODIFIER",
                          "MASCULINE", "FEMININE", "SUPERSCRIPT") and char not in known
           for char, script in zip(letters, scripts)):
        return True
    if len(letters) < 40:
        return False
    cyrillic = scripts.count("CYRILLIC") / len(letters)
    if (language or "").strip().lower() in _CYRILLIC_LANGUAGES:
        return cyrillic < 0.3
    return cyrillic > 0.3


def checked(ask, prompt: str, language: str) -> tuple[bool, str]:
    """``ask(prompt)``, and once more when the answer mixes alphabets."""
    ok, text = ask(prompt)
    if not ok or not wrong_alphabet(text, language, prompt):
        return ok, text
    ok, text = ask(f"{prompt}\n\nWrite every word in {language or 'English'}. "
                   "Your last answer used letters of another alphabet.")
    if ok and wrong_alphabet(text, language, prompt):
        return False, WRONG_ALPHABET
    return ok, text
