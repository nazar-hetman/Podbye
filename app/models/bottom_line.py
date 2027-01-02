"""The one line under an item's name: what it is to you, and what to do next.

Everything below it on the panel is detail for whoever wants it. Someone who
only wants space back should be able to stop here.

It comes from Podbye's rules, never from the AI. The same item must say the
same thing on every PC and with no model running, and a model that is wrong
must not be able to write the most-read sentence on the page. An AI answer can
only make it more careful: then the line says that the two disagree.
"""
from __future__ import annotations

import os

from app.i18n import tr
from app.models import finding_case
from app.models.ai_answers import advice_of
from app.models.detail_actions import (
    PRIMARY_OPEN_BIN, PRIMARY_RECYCLE, PRIMARY_RECYCLE_PARTS,
    PRIMARY_REVIEW_PARTS, PRIMARY_SHOW_UNINSTALLER, PRIMARY_UNINSTALL,
    PRIMARY_WINDOWS_APPS)
from app.models.deletion_scope import excluded_paths
from app.models.duplicate_copies import (
    in_programs, incomplete, inspection_only, spans_volumes)
from app.models.python_env import is_part_row
from app.models.risk import normalize_risk
from app.services.ai_answer import KEEP, PARTS, REMOVE, UNINSTALL
from app.services.still_there import KEEPER_GONE, LAST_COPY, OFFLINE

# How an AI answer stands to Podbye's rule about the same item.
AGREES = ""
MORE_CAREFUL = "more_careful"
LESS_CAREFUL = "less_careful"

_PERSONAL = frozenset({
    "document_folder", "photo_collection", "video_collection",
    "audio_collection", "media_collection", "creative_project", "user_profile",
    "game_saves"})
_PROGRAM_DATA = frozenset({"application_data", "browser_profile", "database",
                           "vm_storage"})


def keep_advice(entity: dict, path: str = "") -> str:
    """Why Podbye advises keeping *entity*, or "" when it does not.

    Asked before something is deleted for good. Everything rated Review, and
    the user's own files and databases however they were rated. *path* is the
    file that would go: a video in Downloads is a download to the scanner. The
    extra copies of a duplicate are none of that, since one copy stays.
    """
    from app.models.finding import _DB_EXTS, _DOC_EXTS, _MEDIA_EXTS
    kind = entity.get("entity_type", "")
    risk = normalize_risk(entity.get("risk", "Review"))
    if kind == "duplicate_group" and risk != "Review":
        return ""
    if entity.get(finding_case.WHOLE_FOLDER):
        return tr("It holds source code, which no tool can make again.")
    if risk == "Review" or kind in _PERSONAL | _PROGRAM_DATA:
        return finding_case.type_reason(kind)
    ext = os.path.splitext(path)[1].lower()
    if risk == "Safe" or entity.get("is_dir") or not ext:
        return ""
    like = ("photo_collection" if ext in _MEDIA_EXTS | _DOC_EXTS else
            "database" if ext in _DB_EXTS else "")
    return finding_case.type_reason(like) if like else ""


def disagreement(entity: dict, lead: str, action: str = "") -> str:
    """AGREES, MORE_CAREFUL or LESS_CAREFUL for the AI's advice on *entity*.

    *lead* is the button Podbye's rules would make the main one, *action* the
    item's actionability. "I cannot tell" from a model contradicts nothing, and
    neither does an answer that came without a word of advice.
    """
    advice = advice_of(entity)
    if not advice:
        return AGREES
    if lead in (PRIMARY_RECYCLE, PRIMARY_OPEN_BIN):
        return MORE_CAREFUL if advice in (KEEP, UNINSTALL, PARTS) else AGREES
    if lead == PRIMARY_RECYCLE_PARTS:
        return MORE_CAREFUL if advice in (KEEP, UNINSTALL) else AGREES
    if lead == PRIMARY_REVIEW_PARTS and advice == UNINSTALL:
        return MORE_CAREFUL
    if advice == REMOVE and (
            action in ("protected", "kept") or inspection_only(entity) or lead in (
                PRIMARY_REVIEW_PARTS, PRIMARY_UNINSTALL, PRIMARY_WINDOWS_APPS,
                PRIMARY_SHOW_UNINSTALLER)):
        return LESS_CAREFUL
    return AGREES


def _ai_says(advice: str) -> str:
    return {
        KEEP: tr("The AI says to keep this, Podbye's rules say it can go."),
        UNINSTALL: tr("The AI takes this for an installed program, Podbye's "
                      "rules do not."),
        PARTS: tr("The AI says only parts of this can go, Podbye's rules say "
                  "all of it can."),
    }.get(advice, "")


def bottom_line(entity: dict, *, action: str, lead: str, blocked: bool = False,
                refused: bool = False, stance: str = AGREES) -> str:
    """The sentence, or two short ones, for *entity*."""
    if gone := entity.get("gone"):
        if gone == OFFLINE:
            return tr("Its drive is not connected, so there is nothing to decide now.")
        if gone == LAST_COPY:
            return tr("Only one copy is left. Keep it.")
        if gone == KEEPER_GONE:
            return tr("Some of the copies are gone. Keep the others until you have "
                      "scanned again.")
        return tr("This is already gone. Nothing to do.")
    if action == "protected":
        return (tr("This is Podbye itself. It will not remove itself.")
                if entity.get("is_self") else
                tr("Leave this alone. Windows or other programs may need it."))
    if action == "kept":
        return tr("You chose to keep this, so Podbye leaves it alone.")

    line, removes = _advice(entity, lead, refused)
    if stance == MORE_CAREFUL:
        line = (_ai_says(advice_of(entity)) + " "
                + tr("Look inside before you decide."))
    if blocked and removes:
        line += " " + tr("Scan this location again first.")
    return line


def _advice(entity: dict, lead: str, refused: bool) -> tuple[str, bool]:
    """``(the line, does it suggest removing something here)``."""
    kind = entity.get("entity_type", "")
    risk = normalize_risk(entity.get("risk", "Review"))
    if in_programs(entity):
        return tr("Keep every copy. Programs and builds keep their own copies of files "
                  "like this, and removing one can stop a program from starting."), False
    if spans_volumes(entity):
        return tr("The same file on different drives. One copy may be your backup, "
                  "so Podbye suggests removing none of them."), False
    if incomplete(entity):
        return tr("Some copies of this file are missing from the list, so Podbye removes "
                  "none. Scan again to see all of them."), False
    if is_part_row(entity):
        return tr("Part of a Python environment. Leave it: the environment does not "
                  "work without it."), False
    if lead == PRIMARY_UNINSTALL:
        return tr("Installed software. If you don't need it, run its uninstaller."), True
    if lead == PRIMARY_WINDOWS_APPS and not (kind == "game" and not (
            entity.get("listed_in_windows") or entity.get("programs_inside"))):
        if finding_case.is_store_data(entity):
            return tr("Belongs to an installed app. If you don't need the app, "
                      "uninstall it through Installed apps."), False
        return tr("Looks like installed software. If you don't need it, remove "
                  "it through Installed apps."), False
    if lead == PRIMARY_SHOW_UNINSTALLER:
        return tr("Looks like installed software. If you don't need it, run the "
                  "uninstaller in its folder."), False
    if finding_case.is_leftover(entity) and entity.get("uninstalled_at"):
        return tr("Left behind by a program you uninstalled. Look inside, then remove "
                  "it if you don't need what is there."), True
    if finding_case.is_leftover(entity):
        return tr("No program is left in this folder. Look inside, then remove it "
                  "if you don't need what is there."), True
    if kind == "game":
        return tr("An installed game. If you don't play it any more, uninstall it "
                  "in its launcher."), False
    if finding_case.is_program(entity):
        if finding_case.in_install_root(entity.get("path", "")):
            return tr("Looks like installed software, but no registered "
                      "uninstaller was found. Look in Windows Settings > Apps, "
                      "then in its folder."), False
        return tr("No registered uninstaller found. If you don't need this "
                  "program, look in Windows Settings > Apps, then in its folder."), False
    if lead == PRIMARY_REVIEW_PARTS:
        return tr("Your project. Keep it, and clear only the parts tools made."), False
    # Several projects in one row go by their parts, below.
    if kind == "dev_project" and lead != PRIMARY_RECYCLE_PARTS:
        return tr("Your project. Keep it. This scan found no separate parts to "
                  "clear in it."), False
    if kind == "dev_workspace":
        if excluded_paths(entity):
            return tr("Several projects in one folder. Open one under “What's "
                      "inside” to decide about it, or delete the whole folder."), False
        return tr("Several projects in one folder. This scan listed none of them "
                  "separately, so look at them in Explorer first."), False
    if lead == PRIMARY_RECYCLE_PARTS:
        if entity.get("parts_review"):
            return tr("Tick what you no longer need. Your source files are not listed."), True
        if any(normalize_risk(p.get("risk", "Review")) == "Safe"
               and not p.get("gone") for p in entity.get("group_parts") or []):
            return tr("Several things from one place. The parts marked Safe can go."), True
        return tr("Several things from one place. None is marked Safe, so look "
                  "at each one first."), False
    if finding_case.single_file(entity) and finding_case.not_identified(entity):
        return tr("A single file Podbye cannot judge. Check where it came from "
                  "first."), False
    if kind == "loose_files":
        return tr("Separate files from one folder. Tick the ones you no longer "
                  "need."), True
    if finding_case.not_identified(entity):
        return tr("Podbye does not know what this is. Look inside before you "
                  "remove anything."), False
    if entity.get("entity_type") == "duplicate_group" and risk in ("Safe", "Optional"):
        return tr("The same files, more than once. The extra copies can go."), True
    if (entity.get("confidence_label") or "").lower() == "uncertain" and kind not in (
            _PERSONAL | _PROGRAM_DATA):
        return tr("Podbye is not sure what this is. Look inside before you "
                  "remove it."), False
    if risk == "Safe":
        return (tr("Safe to remove, but Podbye cannot put it in the Recycle Bin.")
                if refused else tr("Safe to remove if you want the space back.")), True
    if risk == "Optional":
        return (tr("You can do without this, but Podbye cannot put it in the "
                   "Recycle Bin.") if refused else
                tr("Your choice. Remove it if you no longer need it.")), True
    if kind in _PERSONAL:
        return tr("These look like your own files. Keep them unless you have "
                  "another copy."), False
    if kind in _PROGRAM_DATA:
        return tr("A program keeps your settings or data here. Keep it while you "
                  "use that program."), False
    if kind == "ai_models":
        return tr("AI models a program downloaded. Delete the ones you don't use "
                  "from that program."), False
    return tr("This may matter to you. Look inside before you remove it."), False


#: What each verdict on a badge means, for whoever has not met the word yet.
def verdict_help(badge: str) -> str:
    return {
        "Safe": tr("Safe: Podbye knows what this is, and nothing you made or "
                   "need is lost with it."),
        "Optional": tr("Optional: nothing breaks without it. Whether you still "
                       "want it is up to you."),
        "Review": tr("Review: look at it yourself first. Podbye cannot promise "
                     "that you do not need it."),
        "Protected": tr("Protected: Podbye will not remove this."),
        "Kept": tr("Kept: you told Podbye never to clean this up."),
    }.get(badge, "")
