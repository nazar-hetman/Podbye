"""What a finding is, in the two sentences the detail panel leads with.

docs/ui-case-matrix.md is the table this implements. The panel used to choose
its text and its buttons in several places, by category, by type and by words
found in a label, so a browser cache was told to "use the application's own
uninstaller". One item is now one case, and the case decides.

The stored reason is evidence and is shown whenever it says something a person
can use. Many do not: "entity type: mixed_folder", "Content analysis" and
"Known monolith distribution: ffmpeg" name the rule that fired, not the thing.
Those are replaced by a sentence about the type.
"""
from __future__ import annotations

import os
import re

from app.i18n import tr
from app.models.reasons import translate_reason
from app.models.risk import normalize_risk
from app.models.smart_entity import ENTITY_TYPES, actionability_for_type

# ── where a thing lives ───────────────────────────────────────────


def _norm(path: str) -> str:
    return (path or "").replace("\\", "/").rstrip("/").lower()


# Direct children of Program Files that Windows puts there, or that many
# programs share. Detection files them as installed applications because of
# where they are.
_WINDOWS_COMPONENTS = frozenset({
    "common files", "internet explorer", "microsoft.net", "modifiablewindowsapps",
    "msbuild", "reference assemblies", "windows defender",
    "windows defender advanced threat protection", "windows mail",
    "windows media player", "windows multimedia platform", "windows nt",
    "windows photo viewer", "windows portable devices", "windows security",
    "windows sidebar", "windowsapps", "windowspowershell",
})
_PROGRAM_FILES = ("/program files", "/program files (x86)")


def is_windows_component(entity: dict) -> bool:
    """By place and name alone: WindowsPowerShell was filed as a dev project."""
    parent, _, leaf = _norm(entity.get("path", "")).rpartition("/")
    return (not entity.get("is_group")
            and leaf in _WINDOWS_COMPONENTS and parent[2:] in _PROGRAM_FILES)


def in_install_root(path: str) -> bool:
    """True where installers put programs, so "portable" is not to be believed."""
    norm = _norm(path)
    return (any(norm[2:].startswith(root + "/") for root in _PROGRAM_FILES)
            or "/appdata/local/" in norm + "/")


def is_misread_install(entity: dict) -> bool:
    """An installed program that was filed as somebody's project.

    A development kit is full of headers and scripts, so gstreamer in Program
    Files counted as source code, with "keep the source" for advice. What an
    installer put there is not a project. A .git folder is still believed:
    installers do not leave one.
    """
    if entity.get("entity_type") not in ("dev_project", "dev_workspace"):
        return False
    path = entity.get("path", "")
    parent = _norm(path).rpartition("/")[0]
    if parent[2:] not in _PROGRAM_FILES and not parent.endswith("/appdata/local/programs"):
        return False
    return not os.path.exists(os.path.join(path, ".git"))


def is_store_data(entity: dict) -> bool:
    return (entity.get("entity_type") == "application_data"
            and "/appdata/local/packages/" in _norm(entity.get("path", "")) + "/")


PROGRAM_TYPES = frozenset({
    "application", "portable_app", "game", "development_environment"})
UNIDENTIFIED_TYPES = frozenset({"unknown_folder", "mixed_folder", "loose_files"})


def is_program(entity: dict) -> bool:
    """A single program, which is the only thing an uninstaller can remove."""
    return not entity.get("is_group") and entity.get("entity_type") in PROGRAM_TYPES


_UNINSTALLER = re.compile(
    r"(unins\d{3}|uninst|uninstall.*|.*[ _-]?uninstall(er)?)\.exe", re.IGNORECASE)


def own_uninstaller(path: str) -> str:
    """The uninstaller lying in a program's own folder, or "".

    Windows does not list every program that has one: a PyCharm whose registry
    entry points at a drive that is gone still has bin/Uninstall.exe. Podbye
    does not run what it finds this way, it only shows where it is.
    """
    for folder in (path, os.path.join(path, "bin"), os.path.join(path, "uninstall")):
        try:
            with os.scandir(folder) as entries:
                for entry in entries:
                    if _UNINSTALLER.fullmatch(entry.name) and entry.is_file():
                        return entry.path
        except (OSError, ValueError):
            continue
    return ""


def leaves_through_windows(entity: dict) -> bool:
    """True when Windows' list of installed apps is where this is removed.

    For a program with no uninstaller of its own to run. A portable one that
    the list does not mention is not removed there; its folder is all there is.
    An installed one stays with the list even then: the names may differ.
    """
    if is_store_data(entity):
        return True
    if not is_program(entity):
        return False
    listed = bool(entity.get("programs_inside") or entity.get("listed_in_windows"))
    if entity.get("entity_type") == "portable_app":
        return listed
    if entity.get("entity_type") == "application":
        return listed or in_install_root(entity.get("path", ""))
    if entity.get("entity_type") == "development_environment":
        return (listed or any(root + "/" in _norm(entity.get("path", ""))
                       for root in _PROGRAM_FILES))
    return True


def apply_rules(entity: dict) -> dict:
    """*entity* with the corrections every part of the screen must share.

    Windows' own folders become Protected here, before the list, the filters
    and the panel read them, so all three agree. It only ever makes an item
    harder to remove.
    """
    if is_misread_install(entity):
        where = "Program Files" if "/program files" in _norm(entity["path"]) else "Programs"
        entity = dict(entity, stored_type=entity["entity_type"], entity_type="application",
                      entity_type_label=ENTITY_TYPES["application"], risk="Review",
                      actionability=actionability_for_type("application", "Review"),
                      reclaimable_bytes=0, reason_args={"where": where},
                      reason_key="Installed application in {where} — remove it through "
                                 "its own uninstaller, not by deleting the folder")
    if is_windows_component(entity) and entity.get("risk") != "Protected":
        return dict(entity, risk="Protected", actionability="protected",
                    reclaimable_bytes=0, reason_args={},
                    reason_key="Part of Windows, or shared by many programs")
    if (entity.get("entity_type") == "portable_app"
            and in_install_root(entity.get("path", ""))):
        # Discord lives in AppData/Local. An installer put it there.
        return dict(entity, entity_type_label=ENTITY_TYPES["application"])
    if (entity.get("entity_type") == "application"
            and entity.get("confidence_label") == "Uncertain"
            and in_install_root(entity.get("path", ""))):
        # The score is about what kind of files are in it. Where it lies says
        # that it is a program, and that is what the panel claims.
        return dict(entity, confidence_label="Likely")
    return entity


def prepare(entity: dict) -> dict:
    """*entity* as the Findings screen shows it."""
    return with_uninstaller(apply_rules(entity))


def with_uninstaller(entity: dict, find=None) -> dict:
    """*entity* with the uninstaller Windows lists for its folder, if one is."""
    if (not is_program(entity) or entity.get("risk") == "Protected"
            or entity.get("gone")):
        return entity
    if find is None:
        from app.services.uninstall_lookup import find_uninstaller as find
    match = find(entity.get("path", ""), entity.get("uninstall_string") or "")
    found = match.entry
    changed = dict(entity, programs_inside=match.inside,
                   listed_in_windows=match.listed,
                   uninstall_string=found.command if found else "",
                   uninstall_name=found.name if found else "")
    if found:
        changed["uninstall_scope"] = found.scope or entity.get("uninstall_scope", "")
        # Listed by Windows is what "verified" means for a program.
        changed["confidence_label"] = "Verified"
    elif not match.listed and not match.inside:
        changed["own_uninstaller"] = own_uninstaller(entity.get("path", ""))
    return changed


# ── what it is, and what removing it means ────────────────────────

# Stored reasons that name a rule instead of the thing it found. Matched as
# prefixes: some carry an age suffix.
_JARGON = (
    "entity type:", "Content analysis", "Name-based classification",
    "Ungrouped folder", "Application support data path", "Known directory:",
    "Cache folder", "Log/diagnostic folder name", "Development project folder structure",
    "Development project file", "Project/workspace folder name",
    "Source code and configuration files", "Project/application marker:",
    "Contains .git directory", "Known monolith distribution:",
    "Browser profile path:", "Portable application marker:",
    "Installed application", "Development environment", "Downloaded item",
    "Sandboxed app data for", "Application data stored in",
    "System or protected path detected", "name suggested media",
    "Name suggests build artifacts", "A name alone does not make this safe",
)


def stored_reason(entity: dict) -> str:
    """The detector's reason, or "" when it only names a rule."""
    key = (entity.get("reason_key") or entity.get("risk_reason") or "").strip()
    if not key or key.startswith(_JARGON):
        return ""
    return translate_reason(entity)


def single_file(entity: dict) -> bool:
    """True when the item is one file, not a folder or a list of files."""
    paths = [p for p in (entity.get("removable_file_paths") or []) if p]
    return len(paths) == 1 and _norm(paths[0]) == _norm(entity.get("path", ""))


def _personal(what: str) -> tuple[str, str]:
    return what, tr("These may be your only copies, so look before removing anything.")


def _type_text(entity: dict) -> tuple[str, str]:
    """(what it is, what removing it means) for the type alone."""
    kind = entity.get("entity_type", "")
    key = (entity.get("reason_key") or entity.get("risk_reason") or "").strip()
    if kind in ("cache_folder", "temp_folder", "shader_cache"):
        return (tr("Temporary copies a program keeps to work faster."),
                tr("The program makes them again when it needs them, so its next "
                   "start can be slower."))
    if kind == "node_modules":
        return (tr("Packages downloaded for a JavaScript project."),
                tr("An install command brings them back, as long as the project "
                   "still lists them."))
    if kind in ("build_folder", "dev_artifacts", "venv"):
        return (tr("Files a development tool generated."),
                tr("The tool can usually make them again from the project's source."))
    if kind == "log_folder":
        return (tr("Logs and crash reports programs leave behind."),
                tr("Programs run without old ones. Keep them only while you are "
                   "tracking down a problem."))
    if kind in ("installer", "installer_group"):
        return (tr("Setup files for programs."),
                tr("Not needed once the program is installed. To install it "
                   "again you would have to download them again."))
    if kind == "installer_cache":
        return (tr("Setup files a program keeps for updates and repairs."),
                tr("It may download them again when it updates or repairs itself."))
    if kind == "archive_group":
        return (tr("Compressed files. Podbye has not looked inside them."),
                tr("Make sure you no longer need what is packed in them."))
    if kind == "backup_group":
        return (tr("Backup or exported copies."),
                tr("Make sure the originals still exist before removing them."))
    if kind == "dev_project":
        return (tr("A project under version control (it has a .git folder).")
                if key.startswith("Contains .git") else
                tr("A project folder with source code in it."),
                tr("Keep the source. Only parts that tools generated are worth clearing."))
    if kind == "dev_workspace":
        return (tr("A folder that holds several separate projects."),
                tr("There is nothing here to remove as one piece. Open a project "
                   "inside and decide about it on its own."))
    if kind == "development_environment":
        return (tr("A toolkit that development tools and projects rely on."),
                tr("Projects that use it stop working without it."))
    if kind == "ai_models":
        return (tr("AI model files."),
                tr("Programs that use them would have to download them again."))
    if kind == "dataset":
        return (tr("A collection of data files."),
                tr("Podbye cannot tell whether another copy exists."))
    if kind == "database":
        return (tr("A database where a program or project keeps its data."),
                tr("Removing it deletes that data."))
    if is_store_data(entity):
        return (tr("Data of an app installed through the Microsoft Store or Windows."),
                tr("Uninstall the app in Windows to remove it. Deleting this folder "
                   "only resets the app."))
    if kind == "application_data":
        return (tr("Settings and data a program keeps for you."),
                tr("Removing it can reset the program or lose what you made in it."))
    if kind == "browser_profile":
        return (tr("Your browser profile: bookmarks, saved passwords, history and "
                   "extensions."),
                tr("Removing it deletes all of that. The browser's cache is a "
                   "separate item and is the safe part to clear."))
    if kind == "vm_storage":
        return (tr("The disk of a virtual machine."),
                tr("Removing it deletes everything inside that machine."))
    if kind == "document_folder":
        return _personal(tr("Documents."))
    if kind == "photo_collection":
        return _personal(tr("Photos and images."))
    if kind == "video_collection":
        return _personal(tr("Videos."))
    if kind == "audio_collection":
        return _personal(tr("Music and recordings."))
    if kind in ("media_collection", "creative_project", "user_profile", "game_saves"):
        return _personal(tr("Personal files: media, saves or your own work."))
    if kind == "download_item":
        return (tr("Something you downloaded, kept as one item."),
                tr("Remove it if you are done with it or can download it again."))
    if kind == "loose_files" and not single_file(entity):
        return (tr("Separate files that lie in one folder."),
                tr("Tick the ones you no longer need in the list below."))
    if single_file(entity):
        return (tr("A single file. Podbye knows its type and where it is, not what "
                   "it is for."),
                tr("Check where it came from before removing it."))
    if key.startswith("A name alone does not make this safe"):
        return (tr("Its name suggests something disposable, but nothing inside "
                   "confirms it."), "")
    # What to do about it is in the line under the name.
    return tr("Nothing in its name, place or contents matches what Podbye knows."), ""


def _program_text(entity: dict) -> tuple[str, str]:
    name = entity.get("uninstall_name") or ""
    inside = int(entity.get("programs_inside") or 0)
    kind = entity.get("entity_type")
    if entity.get("uninstall_string"):
        return (tr("Windows lists this as an installed program: {name}.", name=name)
                if name else tr("Windows lists this as an installed program."),
                tr("Use its uninstaller. Deleting the folder would leave its "
                   "settings and shortcuts behind."))
    if kind == "game":
        return (tr("An installed game."),
                tr("Uninstall it from its launcher, so the launcher knows it is gone."))
    if inside > 1:
        return (tr("Windows lists {n} installed programs inside this folder.", n=inside),
                tr("Uninstall the ones you do not need from Windows' list, one by one."))
    if kind in ("application", "portable_app") and not leaves_through_windows(entity):
        if entity.get("own_uninstaller"):
            return (tr("Windows does not list this program, but its folder has "
                       "an uninstaller."),
                    tr("The uninstaller also clears settings and shortcuts that "
                       "deleting the folder would leave behind."))
        return (tr("A program Windows does not list as installed.")
                if in_install_root(entity.get("path", "")) else
                tr("A program kept in its own folder."),
                tr("Podbye found no uninstaller for it. Removing the folder removes "
                   "the program and anything saved inside it."))
    if kind == "development_environment":
        return _type_text(entity)
    return (tr("A program's folder, recognised by where it is."),
            tr("Podbye found no uninstaller that belongs to it. Look for the "
               "program in Windows' list of installed apps."))


def _group_text(entity: dict) -> tuple[str, str]:
    """What a group's parts have in common. Never borrowed from one of them."""
    parts = entity.get("group_parts") or []
    if not parts:
        return _type_text(entity)
    texts = {_type_text(part) for part in parts}
    if len(texts) != 1:
        return (tr("Several items from one place, of different kinds."),
                tr("Each has its own verdict. Open one to see why."))
    what, meaning = texts.pop()
    reasons = {stored_reason(part) for part in parts}
    if len(reasons) == 1:
        return reasons.pop() or what, meaning
    largest = max(parts, key=lambda p: int(p.get("size_bytes", 0) or 0))
    detail = stored_reason(largest)
    if detail:
        # Named as one part's reason, so it is not read as being about all.
        meaning += " " + tr("The largest one: {reason}", reason=detail)
    return what, meaning


def describe(entity: dict) -> tuple[str, str]:
    """``(what it is and how Podbye knows, what removing it means)``."""
    if entity.get("is_group"):
        return _group_text(entity)
    if is_program(entity) and entity.get("risk") != "Protected":
        what, meaning = _program_text(entity)
        known = stored_reason(entity)
        return (what if entity.get("uninstall_string") else known or what), meaning
    what, meaning = _type_text(entity)
    return stored_reason(entity) or what, meaning


def not_identified(entity: dict) -> bool:
    """True when Podbye has no name for the thing.

    The stored score grades the rule that first matched. For "cache" inside a
    plugins folder that was 85%, a later check then refused the match, and the
    panel went on saying "Confidence: strong" about not knowing.
    """
    return (not entity.get("is_group")
            and entity.get("entity_type") in UNIDENTIFIED_TYPES)


def can_tick(entity: dict, kept: bool | None = None) -> bool:
    """True when this may go into a cleanup selection.

    Not what Podbye or the user protects, not a folder of several projects,
    and not a program that has an uninstaller: the panel offers no recycling
    for those, so a tick must not be a way around it. *kept* spares a second
    look at the keep list, which resolves the path on disk.
    """
    from app.services.keep_list import is_kept
    from app.services.uninstaller import uninstaller_is_runnable
    action = entity.get("actionability") or actionability_for_type(
        entity.get("entity_type", ""), normalize_risk(entity.get("risk", "Review")))
    if (entity.get("gone") or action in ("protected", "kept") or kept
            or entity.get("entity_type") == "dev_workspace"
            or is_program(entity)
            and uninstaller_is_runnable(entity.get("uninstall_string") or "")):
        return False
    return kept is False or not is_kept(entity.get("path", ""))
