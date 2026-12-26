"""Prompt builder for local AI explanations.

Generates tone- and length-aware prompts for Ollama-compatible models.
Each prompt describes a single scan finding and asks the model to explain
what it is, why it was flagged, and whether it is safe to remove.
"""
from __future__ import annotations

from app.models.reasons import _SAVED_AGE


# ── Tone preambles ──────────────────────────────────────────────

_TONE_PREAMBLE = {
    "neutral": "You are a storage analysis assistant. Be concise and practical.",
    "friendly": "You are a helpful cleanup advisor. Be direct and practical.",
    "professional": "You are a systems consultant. Be concise and actionable.",
    "technical": "You are a systems engineer. Be precise about impacts.",
}

# ── Format rules ───────────────────────────────────────────────
#
# CRITICAL: All three lengths must produce PLAIN PROSE only.
# The LLM mirrors the structure of the instructions, so these rules
# use prose examples instead of numbered lists to prevent list output.

_FORMAT_RULES = {
    "compact": (
        "Write ONE sentence: what it is, then whether it is safe to remove. "
        "Example: 'TeamViewer is a remote desktop app — safe to remove if unused.' "
        "No bullets, no numbers, no markdown."
    ),
    "standard": (
        "Write exactly 3 sentences as plain prose in this order: "
        "(1) what it is and its purpose, "
        "(2) what breaks or is lost if it is removed, "
        "(3) a direct recommendation — keep, remove, or review. "
        "Example: 'Chrome User Data stores your browser profile including bookmarks, saved passwords and extensions. "
        "Removing it deletes all Chrome personalisation but does not break Windows. "
        "Safe to remove if you no longer use Chrome.' "
        "If you do not recognise the item, start with: 'Purpose unknown — limited information available.' "
        "No bullets, no numbers, no markdown."
    ),
    "detailed": (
        "Write exactly 4 sentences as plain prose in this order: "
        "(1) what it is — name and specific purpose, "
        "(2) what it stores or does on this system, "
        "(3) what breaks if removed — be specific, not generic, "
        "(4) a clear recommendation: keep, safe to remove, or review first. "
        "Example: 'TeamViewer is a remote desktop application for PC access and support. "
        "It stores connection profiles, session logs and configuration files. "
        "Removing it will uninstall TeamViewer but will not affect Windows stability. "
        "Safe to remove if you do not use remote access.' "
        "If you do not recognise the item, start with: 'Purpose unknown — limited information available.' "
        "No bullets, no numbers, no headings, no markdown."
    ),
}

# ── Directness rule ────────────────────────────────────────────

_DIRECTNESS = (
    "Say what kind of tool or data this is and what people use it for, in plain "
    "words a non-expert understands. If unsure of the exact product, "
    "name the closest well-known equivalent, e.g. 'an AI code-completion "
    "tool like GitHub Copilot'. Never define an item by repeating its own name "
    "('X contains files for X'), and avoid vague filler like 'contains files' "
    "or 'stores data'. State concrete impacts. "
)
_CARE = (
    "Never recommend deletion solely because a file is small, old, or unfamiliar. "
    "Review personal documents unless explicit evidence shows they are disposable; "
    "metadata cannot establish contents or value. "
    "Never judge use by dates."
)

# The quick answer is written from a name. On a folder called gstreamer it went
# on to describe what bin and lib held, which it could only have remembered.
# Without this the detailed answer picked the largest folder of an installed
# program and advised clearing it.
_WHOLE_PROGRAM = (
    "This is the folder of a program. Its parts work together, so never suggest "
    "clearing some of them. If it is not needed it goes as a whole, through its "
    "uninstaller or Windows' list of installed apps when it was installed."
)

_NOT_LOOKED_INSIDE = (
    "You know only the facts listed below and have not looked inside. Do not "
    "say what its files or subfolders contain, how large they are, or which "
    "versions there are."
)


# Written in the target language on purpose. A small local model follows
# "Antworte ausschließlich auf Deutsch." far more reliably than the same
# instruction phrased in English — the sentence itself is evidence of which
# language is wanted. Every language the picker offers needs an entry here;
# tests/test_ai_languages.py fails the build if one is missing.
_LANGUAGE_INSTRUCTIONS = {
    "english": "Answer only in English.",
    "ukrainian": "Відповідай лише українською мовою.",
    "spanish": "Responde únicamente en español.",
    "german": "Antworte ausschließlich auf Deutsch.",
    "french": "Réponds uniquement en français.",
    "polish": "Odpowiadaj wyłącznie po polsku.",
}


def _language_instruction(language: str) -> str:
    """Build strict language constraint for the prompt."""
    key = (language or "English").strip().lower()
    return _LANGUAGE_INSTRUCTIONS.get(key, f"Return explanation in {language} only. Do not use any other language.")


# ── What was actually measured ─────────────────────────────────
#
# The reported failure: the model calls a 40 GB folder empty. It was told to.
# A directory's own ``st_size`` is the size of its entry (4 KB on NTFS), and
# the scanner records folders as 0 bytes on purpose — the entity detector
# aggregates sizes afterwards, so re-summing children during the walk would be
# paid twice. Either way the prompt carried a bare "Size: 0 B", and that is the
# one hard number in it: a small model reads it as the fact it can be sure of
# and writes "this folder is empty".
#
# So a size is never sent as a bare number now. It is sent as measured or as
# unknown, and a facts line says which — in the imperative, last in the prompt,
# because that is the position a small model weights most.

# Size strings that mean "we did not look", not "there is nothing there".
_UNMEASURED_SIZE_TEXT = frozenset({"", "0", "0 b", "-", "—", "unknown"})


def _is_measured(size: str, size_bytes: int = -1, file_count: int = 0,
                 folder_count: int = 0) -> bool:
    """Whether we actually know how much is inside this item.

    *size_bytes* is authoritative when the caller has it; -1 means it was not
    supplied and the formatted string is all there is to go on. A count of
    files or folders settles it on its own — a folder with 12,000 files in it
    is not empty whatever its byte total says.
    """
    if file_count or folder_count:
        return True
    if size_bytes >= 0:
        return size_bytes > 0
    return (size or "").strip().lower() not in _UNMEASURED_SIZE_TEXT


def _size_text(size: str, measured: bool, is_dir: bool = True) -> str:
    """What goes after "Size:" — never a zero we did not measure.

    Only a folder's size can be unknown this way. A file's comes straight off
    its own stat entry, so a 0-byte file really is 0 bytes and a cloud
    placeholder keeps the marker the rest of the UI shows it with.
    """
    text = (size or "").strip()
    return text if (measured or not is_dir) else "not measured"


def _facts_line(*, is_dir: bool, measured: bool, size: str,
                file_count: int = 0, folder_count: int = 0) -> str:
    """The constraint that stops the model inventing an empty folder.

    Only for folders: a file's size comes straight off its own stat entry and
    was never in doubt.

    *measured* is passed in rather than re-derived, because by this point
    *size* is display text — "not measured" reads as a perfectly good size
    string to anything that only looks at the string.
    """
    if not is_dir:
        return ""
    if not measured:
        return (
            "Measured facts you must not contradict: the contents of this "
            "folder were not counted, so its size is unknown to you. Never "
            "say it is empty, small, or unused, and never guess a size — say "
            "what the folder is for instead."
        )
    held = []
    if file_count:
        held.append(f"{file_count:,} files")
    if folder_count:
        held.append(f"{folder_count:,} folders")
    inventory = " and ".join(held)
    holds = (f"{inventory}, {size} in total" if inventory
             else f"{size} of data")
    return (
        f"Measured facts you must not contradict: this folder holds {holds}. "
        "It is NOT empty — never say it is empty, unused, or that it contains "
        "nothing."
    )


# ── What Podbye already decided ────────────────────────────────
#
# Podbye shows its own rating and the reason for it beside every answer. The
# model was given neither, so it could call an item safe to remove next to a
# badge that says Review. It is told both now, as context: its advice is also
# compared with the rating (bottom_line.disagreement), which is worth something
# only while the model judges for itself. No dates: see _CARE.

_MAX_REASON = 160
_CONTEXT_RULE = (
    "Podbye's rating is context, not proof: judge for yourself, because an item "
    "rated Safe can still matter, and say what to check."
)


def _rating_line(risk: str, reason: str = "") -> str:
    """Podbye's rating and why, as one line of the prompt."""
    risk = (risk or "").strip()
    if not risk:
        return ""
    # Scans saved by beta.9 or earlier have the age in the reason.
    reason = _SAVED_AGE.sub("", " ".join(str(reason or "").split()))
    if len(reason) > _MAX_REASON:
        reason = reason[:_MAX_REASON - 1].rstrip() + "…"
    line = f"Podbye rating: {risk}" + (f" ({reason})" if reason else "")
    if risk.lower() == "protected":
        line += ". Podbye protects it and will not remove it; do not recommend removing it."
    return line + "\n"


def _truncate_path(path: str, max_len: int = 120) -> str:
    """Shorten very long paths to reduce prompt token count."""
    if len(path) <= max_len:
        return path
    parts = path.replace("\\", "/").split("/")
    if len(parts) <= 4:
        return path[:max_len]
    return "/".join(parts[:2]) + "/.../" + "/".join(parts[-3:])


def build_prompt(
    *,
    path: str,
    name: str,
    is_dir: bool,
    size: str,
    category: str,
    risk: str,
    source_rule: str,
    modified: str = "",
    accessed: str = "",
    tone: str = "neutral",
    length: str = "standard",
    language: str = "English",
    size_bytes: int = -1,
    file_count: int = 0,
    folder_count: int = 0,
    contents_sample: str = "",
    risk_reason: str = "",
) -> str:
    """Build a complete prompt for one finding.

    Parameters mirror the Finding model fields.
    *tone*, *length*, and *language* come from user settings.

    *risk* and *risk_reason* (or, without a reason, *source_rule*) are Podbye's
    own rating. *modified* and *accessed* are accepted but not sent.

    *size_bytes*, *file_count* and *folder_count* are what the caller actually
    measured, and they are deliberately separate from *size*: *size* is a
    display string, and a folder's is routinely "0 B" because nothing summed
    it, which is not the same statement as "this folder is empty". -1 means
    the caller has no byte count and the string is all there is to go on.
    """
    tone_key = tone.lower().strip()
    length_key = length.lower().strip()

    preamble = _TONE_PREAMBLE.get(tone_key, _TONE_PREAMBLE["neutral"])
    fmt = (f"{_CONTENTS_LENGTH.get(length_key, _CONTENTS_LENGTH['standard'])} "
           f"{_CONTENTS_FORMAT}" if contents_sample
           else _FORMAT_RULES.get(length_key, _FORMAT_RULES["standard"]))
    rules = _CARE if contents_sample else f"{_DIRECTNESS}{_CARE}"
    lang = _language_instruction(language)

    item_type = "folder" if is_dir else "file"
    display_path = _truncate_path(path)
    measured = _is_measured(size, size_bytes, file_count, folder_count)
    size_str = _size_text(size, measured, is_dir)
    facts = _facts_line(is_dir=is_dir, measured=measured, size=size_str,
                        file_count=file_count, folder_count=folder_count)
    # Ahead of the facts line, which has to stay last: see above.
    facts_block = (f"{contents_sample}\n" if contents_sample else "") + (
        f"{facts}\n" if facts else "")

    # Compact
    if length_key == "compact":
        return (
            f"{preamble} {fmt} {rules} {lang}\n\n"
            f"{item_type.capitalize()}: {name}\n"
            f"Path: {display_path}\n"
            f"Size: {size_str}\n"
            f"{_rating_line(risk)}"
            f"{facts_block}"
        )

    rating = _rating_line(risk, risk_reason or source_rule)

    # Standard
    if length_key == "standard":
        return (
            f"{preamble} {fmt} {rules} {_CONTEXT_RULE} {lang}\n\n"
            f"{item_type.capitalize()}: {name}\n"
            f"Path: {display_path}\n"
            f"Size: {size_str} | Category: {category}\n"
            f"{rating}"
            f"{facts_block}"
        )

    # Detailed
    return (
        f"{preamble} {fmt} {rules} {_CONTEXT_RULE} {lang}\n\n"
        f"{item_type.capitalize()}: {name}\n"
        f"Path: {display_path}\n"
        f"Size: {size_str} | Category: {category}\n"
        f"{rating}"
        f"{facts_block}"
    )


# ── Entity-level format (Smart mode) ─────────────────────────────
#
# Same prose-only rules as _FORMAT_RULES to ensure consistent output.

_ENTITY_FORMAT = {
    "compact": (
        "Write ONE sentence: what it is, then whether it is safe to remove. "
        "Example: 'npm Packages for MyProject — safe to remove if the project is no longer active.' "
        "No bullets, no numbers, no markdown."
    ),
    "standard": (
        "Write exactly 3 sentences as plain prose in this order: "
        "(1) what this entity is and its purpose, "
        "(2) what breaks or is lost if it is removed, "
        "(3) a direct recommendation — keep, remove, or review. "
        "Example: 'Adobe Photoshop stores user presets, workspaces and scratch disk files. "
        "Removing it will delete your custom Photoshop settings but will not affect Windows. "
        "Safe to remove if you have uninstalled Photoshop.' "
        "If you do not recognise the item, start with: 'Purpose unknown — limited information available.' "
        "No bullets, no numbers, no markdown."
    ),
    "detailed": (
        "Write exactly 4 sentences as plain prose in this order: "
        "(1) what it is — name and specific purpose, "
        "(2) who usually needs it and for what, "
        "(3) what breaks if removed — be specific, not generic, "
        "(4) a clear recommendation: keep, uninstall, safe to remove, or review first. "
        "Example: 'Discord is a chat and voice app popular with gamers. "
        "You need it to join voice calls and servers from this PC. "
        "Removing it signs you out here but does not affect Windows or your account. "
        "Uninstall it through Windows if you do not use it.' "
        "If you do not recognise the item, start with: 'Purpose unknown — limited information available.' "
        "No bullets, no numbers, no headings, no markdown."
    ),
}


# The detailed analysis asks a different question. With the quick one's format it
# spent another half a minute saying the same thing: the reader already knows
# what the folder is and wants to know what fills it and what of that can go.
# The length is the user's setting, for this analysis as for the quick one.
_CONTENTS_LENGTH = {
    "compact": "Write 2 short sentences, at most 50 words in all,",
    "standard": "Write 3 or 4 short sentences, at most 90 words in all,",
    "detailed": "Write 5 or 6 short sentences, at most 140 words in all,",
}
_CONTENTS_FORMAT = (
    "as plain prose. The reader already knows what this is and what it is for: "
    "do not say it again, and start with what takes up the space. Report only what the measurements below show, in "
    "this order: "
    "(1) what takes up the space: the two or three largest subfolders, with "
    "their sizes and what each one is for; name file types instead only if no "
    "subfolders are listed, "
    "(2) which of those can be downloaded or made again, and which may hold "
    "something that cannot, "
    "(3) what to do: name the subfolders worth clearing, or say that none are. "
    "Never suggest removing files by type. "
    "Use only names and sizes that appear below. If you do not recognise a part, "
    "say so instead of guessing. "
    "No bullets, no numbered list, no headings, no markdown."
)


def build_entity_prompt(
    *,
    path: str,
    name: str,
    entity_type: str,
    entity_type_label: str,
    size: str,
    file_count: int,
    folder_count: int,
    category: str,
    risk: str,
    children_sample: list[str],
    parent_app: str = "",
    is_internal: bool = False,
    app_version: str = "",
    app_publisher: str = "",
    tone: str = "neutral",
    length: str = "standard",
    language: str = "English",
    size_bytes: int = -1,
    contents_sample: str = "",
    risk_reason: str = "",
) -> str:
    """Build a prompt for a SmartEntity (grouped folder/content).

    Unlike build_prompt(), this reasons about a grouped entity rather than
    a single file. The AI should identify the application/content and give
    a high-level recommendation.
    """
    tone_key = tone.lower().strip()
    length_key = length.lower().strip()

    preamble = _TONE_PREAMBLE.get(tone_key, _TONE_PREAMBLE["neutral"])
    from app.services.ai_answer import ADVICE_RULE
    fmt = (f"{_CONTENTS_LENGTH.get(length_key, _CONTENTS_LENGTH['standard'])} "
           f"{_CONTENTS_FORMAT} {ADVICE_RULE}" if contents_sample
           else f"{_ENTITY_FORMAT.get(length_key, _ENTITY_FORMAT['standard'])} "
                f"{_NOT_LOOKED_INSIDE} {ADVICE_RULE}")
    rules = _CARE if contents_sample else f"{_DIRECTNESS}{_CARE}"
    from app.models.finding_case import PROGRAM_TYPES
    if entity_type in PROGRAM_TYPES:
        rules += " " + _WHOLE_PROGRAM
    lang = _language_instruction(language)
    display_path = _truncate_path(path)

    measured = _is_measured(size, size_bytes, file_count, folder_count)
    size_str = _size_text(size, measured)
    # An entity always stands for a folder, so it always gets the constraint.
    facts = _facts_line(is_dir=True, measured=measured, size=size_str,
                        file_count=file_count, folder_count=folder_count)
    # Ahead of the facts line, which has to stay last: see above.
    facts_block = (f"{contents_sample}\n" if contents_sample else "") + (
        f"{facts}\n" if facts else "")

    sample_str = ""
    if children_sample:
        sample_str = "Contents: " + ", ".join(children_sample[:8]) + "\n"
    
    # Build ownership context
    ownership_str = ""
    if parent_app:
        ownership_str = f"Part of: {parent_app}"
        if app_version:
            ownership_str += f" v{app_version}"
        if app_publisher:
            ownership_str += f" by {app_publisher}"
        ownership_str += "\n"
    elif is_internal:
        ownership_str = "Internal component of larger application\n"

    if length_key == "compact":
        return (
            f"{preamble} {fmt} {rules} {lang}\n\n"
            f"Entity: {name}\n"
            f"Path: {display_path}\n"
            f"Type: {entity_type_label} | Size: {size_str} | Files: {file_count}\n"
            f"{ownership_str}"
            f"{_rating_line(risk)}"
            f"{facts_block}"
        )

    rating = _rating_line(risk, risk_reason)

    if length_key == "standard":
        return (
            f"{preamble} {fmt} {rules} {_CONTEXT_RULE} {lang}\n\n"
            f"Entity: {name}\n"
            f"Path: {display_path}\n"
            f"Type: {entity_type_label} | Size: {size_str} | {file_count} files, {folder_count} folders\n"
            f"{ownership_str}"
            f"{rating}"
            f"{sample_str}"
            f"{facts_block}"
        )

    # Detailed
    return (
        f"{preamble} {fmt} {rules} {_CONTEXT_RULE} {lang}\n\n"
        f"Entity: {name}\n"
        f"Path: {display_path}\n"
        f"Type: {entity_type_label} | Size: {size_str} | Files: {file_count} | Folders: {folder_count}\n"
        f"{ownership_str}"
        f"{rating}"
        f"{sample_str}"
        f"{facts_block}"
    )
