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
from app.models.duplicate_copies import inspection_only
from app.models.python_env import PART_REASON, is_part_row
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
    entry points at a drive that is gone still has bin/Uninstall.exe. Found by
    its name only: Podbye runs it when own_uninstaller.recognise() can tell what
    it is, and otherwise shows where it is.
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


# What a program cannot run without. Scripts count: a folder with only those may
# still be a tool somebody uses.
_CODE = frozenset({
    ".exe", ".dll", ".sys", ".com", ".scr", ".cpl", ".ocx", ".drv", ".msi", ".msix",
    ".appx", ".bat", ".cmd", ".ps1", ".vbs", ".js", ".mjs", ".py", ".pyc", ".pyd",
    ".jar", ".class", ".node", ".asar", ".so", ".wasm", ".zip", ".7z", ".cab",
})
_LEFTOVER_LOOK = 2000      # entries; what an uninstaller leaves is small


def _in_program_files(path: str) -> bool:
    return any(_norm(path)[2:].startswith(root + "/") for root in _PROGRAM_FILES)


def holds_no_program(path: str) -> bool:
    """True when every file under *path* was seen and none of them can run.

    Only for a folder directly in Program Files or in a user's Programs, where
    nothing but an installer puts folders. That Windows lists no uninstaller
    proves nothing: FortiClient, .NET and PowerShell are listed under names
    their folders do not carry. Files that are not there cannot run, though.
    Anything unreadable, linked or too large to check counts as "not proven".
    """
    parent = _norm(path).rpartition("/")[0]
    if parent[2:] not in _PROGRAM_FILES and not parent.endswith("/appdata/local/programs"):
        return False
    queue, seen = [path], 0
    try:
        while queue:
            with os.scandir(queue.pop(0)) as entries:
                for entry in entries:
                    seen += 1
                    if (seen > _LEFTOVER_LOOK or entry.is_symlink() or entry.is_junction()
                            or os.path.splitext(entry.name)[1].lower() in _CODE):
                        return False
                    if entry.is_dir(follow_symlinks=False):
                        queue.append(entry.path)
    except (OSError, ValueError):
        return False
    return True


def _known_to_windows(path: str) -> bool:
    from app.services.app_presence import known_to_windows
    return known_to_windows(_norm(path).rpartition("/")[2])


def is_leftover(entity: dict) -> bool:
    """A program's folder with no program left in it; see with_uninstaller()."""
    return bool(entity.get("leftover")) and is_program(entity)


def runs_own_uninstaller(entity: dict) -> bool:
    """True for a program Windows does not list whose uninstaller was recognised."""
    return is_program(entity) and bool(entity.get("own_command"))


def folder_can_go(entity: dict) -> bool:
    """True for a program whose folder is the only way to remove it.

    A portable one: no uninstaller is registered, none lies in its folder, and
    it is not where only installers put things. A name Windows also lists is
    believed only where installers work; C:/ffmpeg may be a copy of what it
    lists, or not. A game belongs to its launcher.
    """
    from app.services.uninstaller import uninstaller_is_runnable
    path = entity.get("path", "")
    return bool(
        is_program(entity) and not is_leftover(entity) and entity.get("entity_type") != "game"
        and not entity.get("programs_inside") and not entity.get("own_uninstaller")
        and not uninstaller_is_runnable(entity.get("uninstall_string") or "")
        and not _in_program_files(path)
        and not (entity.get("listed_in_windows") and in_install_root(path)))


def folder_removal_note(entity: dict) -> str:
    """What removing a program's folder does and does not do."""
    if in_install_root(entity.get("path", "")) or entity.get("listed_in_windows"):
        return tr("This is not an uninstall. The program stops working, and its "
                  "settings, shortcuts and any entry in Windows' list stay behind.")
    return tr("Removes the program and everything saved in its folder. Settings "
              "it keeps elsewhere stay.")


def leaves_through_windows(entity: dict) -> bool:
    """True when Windows' list of installed apps is where this is removed.

    For a program with no uninstaller of its own to run. A portable one that
    the list does not mention is not removed there; its folder is all there is.
    An installed one stays with the list even then: the names may differ. So
    does a game, whose launcher is in that list if it is not.
    """
    if is_store_data(entity):
        return True
    if not is_program(entity) or is_leftover(entity) or runs_own_uninstaller(entity):
        return False
    listed = bool(entity.get("programs_inside") or entity.get("listed_in_windows"))
    if entity.get("entity_type") == "game":
        return not entity.get("own_uninstaller")
    if entity.get("entity_type") == "portable_app":
        return listed or _in_program_files(entity.get("path", ""))
    if entity.get("entity_type") == "application":
        return listed or in_install_root(entity.get("path", ""))
    return listed or _in_program_files(entity.get("path", ""))


def _is_protected(entity: dict) -> bool:
    return (normalize_risk(entity.get("risk", "Review")) == "Protected"
            or entity.get("actionability") == "protected"
            or entity.get("entity_type") == "protected_system")


def apply_rules(entity: dict) -> dict:
    """*entity* with the corrections every part of the screen must share.

    Windows' own folders become Protected here, before the list, the filters
    and the panel read them, so all three agree. It only ever makes an item
    harder to remove: what the scan protected stays so, whatever its type
    turns out to be. Correcting the type first gave a protected folder back a
    Review verdict and an uninstall button.
    """
    if _is_protected(entity):
        return dict(entity, risk="Protected", actionability="protected",
                    reclaimable_bytes=0)
    if is_misread_install(entity):
        where = "Program Files" if "/program files" in _norm(entity["path"]) else "Programs"
        entity = dict(entity, stored_type=entity["entity_type"], entity_type="application",
                      entity_type_label=ENTITY_TYPES["application"], risk="Review",
                      actionability=actionability_for_type("application", "Review"),
                      reclaimable_bytes=0, reason_args={"where": where},
                      reason_key="Installed application in {where} — remove it through "
                                 "its own uninstaller, not by deleting the folder")
    if is_windows_component(entity):
        return dict(entity, risk="Protected", actionability="protected",
                    reclaimable_bytes=0, reason_args={},
                    reason_key="Part of Windows, or shared by many programs")
    if (entity.get("entity_type") == "portable_app"
            and in_install_root(entity.get("path", ""))):
        # Discord lives in AppData/Local. An installer put it there.
        return dict(entity, entity_type_label=ENTITY_TYPES["application"])
    if (is_program(entity) and entity.get("confidence_label") == "Verified"
            and _reason_key(entity).startswith("Known monolith distribution:")):
        # Only the folder's name matched. LLaMA-Factory/docker holds two config
        # files and was a "verified" Docker. Windows' list can still verify it.
        entity = dict(entity, confidence_label="Likely")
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
    elif (changed.get("confidence_label") == "Verified"
          and _reason_key(entity).startswith("Installed application from registry")):
        # The scan verified it by an entry this folder does not have now, or
        # by that of a program somewhere inside it.
        changed["confidence_label"] = "Likely"
    if not found and not match.listed and not match.inside:
        path = entity.get("path", "")
        from app.services.own_uninstaller import recognise
        lying = own_uninstaller(path)
        own = recognise(path, lying)
        changed["own_uninstaller"] = own.path if own else lying
        changed["own_command"] = own.command if own else ""
        if (not changed["own_uninstaller"]
                and (entity.get("uninstalled_at") or holds_no_program(path))
                and (entity.get("uninstalled_at") or not _known_to_windows(path))):
            changed["leftover"] = True
            changed["entity_type_label"] = "Program Leftovers"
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
    "Browser profile path:", "Database file:", "Portable application marker:",
    "Installed application", "Development environment", "Downloaded item",
    "Sandboxed app data for", "Application data stored in",
    "System or protected path detected", "name suggested media",
    "Name suggests build artifacts", "A name alone does not make this safe",
)


def _reason_key(entity: dict) -> str:
    return (entity.get("reason_key") or entity.get("risk_reason") or "").strip()


def identified_by(entity: dict) -> str:
    """What a finding was recognised by, in a few words, or "" when the scan did
    not record it. Shown with the grade, so it is read as being about that."""
    if is_leftover(entity):
        return tr("files inside")
    if is_program(entity) and (entity.get("uninstall_string")
                               or entity.get("programs_inside")):
        return tr("Windows app list")
    key = _reason_key(entity)
    if key.startswith("Contains .git"):
        return tr(".git folder")
    if key.startswith("Project/application marker:"):
        # A file name, the same in every language.
        marker = (entity.get("reason_args") or {}).get("name") or key.partition(":")[2]
        return str(marker).partition("·")[0].strip()
    if key.endswith("game installation"):
        return tr("its location")
    for starts, said in (
            (("Known directory:", "Cache folder", "Log/diagnostic folder name",
              "Name suggests build artifacts", "Project/workspace folder name",
              "Known monolith distribution:"), tr("folder name")),
            (("Content analysis", "Source code and configuration files",
              "Development project folder structure", "Development project file"),
             tr("files inside")),
            (("Portable application marker:",), tr("program file inside")),
            (("Database file:",), tr("file type")),
            (("Installed application", "Application support data path",
              "Application data stored in", "Sandboxed app data for",
              "Browser profile path:", "Downloaded item"),
             tr("its location"))):
        if key.startswith(starts):
            return said
    return ""


def stored_reason(entity: dict) -> str:
    """The detector's reason, or "" when it only names a rule."""
    key = _reason_key(entity)
    if not key or key.startswith(_JARGON) or key.endswith("game installation"):
        return ""
    return translate_reason(entity)


def single_file(entity: dict) -> bool:
    """True when the item is one file, not a folder or a list of files."""
    paths = [p for p in (entity.get("removable_file_paths") or []) if p]
    return len(paths) == 1 and _norm(paths[0]) == _norm(entity.get("path", ""))


def _personal() -> tuple[str, str]:
    return (tr("No program can make these files again."),
            tr("These may be your only copies, so look before removing anything."))


def _type_text(entity: dict) -> tuple[str, str]:
    """(why the verdict, what removing it means) for the type alone.

    Never the type itself: it is the small label under the name, and "Documents."
    beneath "Documents Folder" told nobody anything.
    """
    kind = entity.get("entity_type", "")
    key = _reason_key(entity)
    if kind in ("cache_folder", "temp_folder", "shader_cache"):
        return (tr("Temporary copies a program keeps to work faster."),
                tr("Programs make these files again when they need them, so their "
                   "next start can be slower."))
    if kind == "node_modules":
        return (tr("Packages downloaded for a JavaScript project."),
                tr("An install command brings them back, as long as the project "
                   "still lists them."))
    if kind == "venv":
        return (tr("A copy of Python with the packages one project or program needs."),
                tr("What uses it stops working without it. It can be made again "
                   "only from a list of its packages."))
    if kind in ("build_folder", "dev_artifacts"):
        return (tr("Files a development tool generated."),
                tr("The tool can usually make them again from the project's source."))
    if kind == "log_folder":
        return (tr("Programs write these for themselves and run without the old ones."),
                tr("Keep them only while you are tracking down a problem."))
    if kind in ("installer", "installer_group"):
        return (tr("Not needed once the program is installed."),
                tr("To install it again you would have to download them again."))
    if kind == "installer_cache":
        return (tr("Setup files a program keeps for updates and repairs."),
                tr("It may download them again when it updates or repairs itself."))
    if kind == "archive_group":
        return (tr("Podbye has not looked inside them."),
                tr("Make sure you no longer need what is packed in them."))
    if kind == "backup_group":
        return (tr("Podbye has not checked whether the originals still exist."),
                tr("Make sure they do before removing these."))
    if kind == "dev_project":
        return (tr("Its .git folder holds the project's history as well.")
                if key.startswith("Contains .git") else
                tr("It holds source code, which no tool can make again."),
                tr("Keep the source. Only parts that tools generated are worth clearing."))
    if kind == "dev_workspace":
        return (tr("A folder that holds several separate projects."),
                tr("It has no checkbox, because each project is a decision of its own. "
                   "Delete whole folder removes all of them at once."))
    if kind == "development_environment":
        return (tr("A toolkit that development tools and projects rely on."),
                tr("Projects that use it stop working without it."))
    if kind == "ai_models":
        return (tr("Programs that use them would have to download them again."),
                tr("A model you trained or converted yourself may exist only here."))
    if kind == "dataset":
        return tr("Podbye cannot tell whether another copy exists."), ""
    if kind == "database":
        return (tr("A program or project keeps its data here."),
                tr("Removing it deletes that data."))
    if is_store_data(entity):
        return (tr("The app came from the Microsoft Store or with Windows."),
                tr("Uninstall the app in Windows to remove it. Deleting this folder "
                   "only resets the app."))
    if kind == "application_data":
        return tr("Removing it can reset the program or lose what you made in it."), ""
    if kind == "browser_profile":
        return (tr("It holds your bookmarks, saved passwords, history and extensions."),
                tr("Removing it deletes all of that. The browser's cache is a "
                   "separate item and is the safe part to clear."))
    if kind == "vm_storage":
        return tr("Removing it deletes everything inside that machine."), ""
    if kind in ("document_folder", "photo_collection", "video_collection",
                "audio_collection", "media_collection", "creative_project",
                "user_profile", "game_saves"):
        return _personal()
    if kind == "download_item":
        return (tr("Podbye cannot tell whether you still need it."),
                tr("Remove it if you are done with it or can download it again."))
    if kind == "loose_files" and not single_file(entity):
        return (tr("Separate files that lie in one folder."),
                tr("Tick the ones you no longer need in the list below."))
    if single_file(entity):
        return tr("Podbye knows its type and where it is, not what it is for."), ""
    if key.startswith("A name alone does not make this safe"):
        return (tr("Its name suggests something disposable, but nothing inside "
                   "confirms it."), "")
    # What to do about it is in the line under the name.
    return tr("Nothing in its name, place or contents matches what Podbye knows."), ""


def type_reason(entity_type: str) -> str:
    """Why an item of this type matters, in the app's language. A reason the
    scan stored may exist in English only, and a warning must be readable."""
    return " ".join(filter(None, _type_text({"entity_type": entity_type})))


def _program_text(entity: dict) -> tuple[str, str]:
    name = entity.get("uninstall_name") or ""
    inside = int(entity.get("programs_inside") or 0)
    kind = entity.get("entity_type")
    if is_leftover(entity) and entity.get("uninstalled_at"):
        return (tr("The program was uninstalled. This is what it left in its folder."),
                tr("It may be settings, logs or licences, but also something you "
                   "saved there yourself."))
    if is_leftover(entity):
        return (tr("Windows lists no program for this folder either."),
                tr("Usually what an uninstaller left behind: settings, logs or "
                   "licences. It may still hold something you saved."))
    if entity.get("uninstall_string"):
        return (tr("In Windows' app list with its uninstaller, as “{name}”.", name=name)
                if name and name != entity.get("name") else
                tr("In Windows' app list with its uninstaller."),
                tr("Use its uninstaller. Deleting the folder would leave its "
                   "settings and shortcuts behind."))
    if runs_own_uninstaller(entity):
        return (tr("Windows does not list this program, but its folder has "
                   "an uninstaller."),
                tr("The uninstaller also clears settings and shortcuts that "
                   "deleting the folder would leave behind."))
    if kind == "game":
        return (tr("No registered uninstaller found. The launcher that installed "
                   "it keeps its own record of it."),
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
        return _no_uninstaller()
    if kind == "development_environment" and not leaves_through_windows(entity):
        return _no_uninstaller()
    if entity.get("listed_in_windows"):
        return (tr("Windows lists a program with this name, but Podbye found no "
                   "uninstaller registered for this folder."),
                tr("Look for the program in Windows Settings > Apps."))
    return (tr("It is where programs are installed, but Podbye found no "
               "uninstaller registered for it."),
            tr("Look for the program in Windows Settings > Apps, maybe under "
               "another name."))


def _no_uninstaller() -> tuple[str, str]:
    return (tr("No registered uninstaller found for this program."),
            tr("Check Windows Settings > Apps first: it may be listed under "
               "another name. If it is not there, save what is yours from its "
               "folder, then remove the folder."))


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
    """``(what Podbye found out about it, what removing it means)``."""
    if entity.get("is_group"):
        return _group_text(entity)
    if is_program(entity) and entity.get("risk") != "Protected":
        # How it can be removed, always: a reason the scan stored says what it
        # is, and used to take the place of "no uninstaller was found".
        return _program_text(entity)
    if is_part_row(entity):
        return tr(PART_REASON), tr("It goes together with the environment, never on its own.")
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


def goes_alone(entity: dict) -> bool:
    """True for a program: its folder never goes as one of several, and only
    where folder_can_go(), after a question about that one program."""
    return is_program(entity) and not is_leftover(entity)


# Marks the copy of a folder of projects that whole_folder.plan() made for its
# own button. No finding of a scan carries it.
WHOLE_FOLDER = "_whole_folder"


def can_tick(entity: dict, kept: bool | None = None) -> bool:
    """True when this may go into a cleanup selection.

    Not what Podbye or the user protects, not a folder of several projects
    unless all of it was asked for (see WHOLE_FOLDER), not
    copies on different drives, not a part of a Python environment, and no program, whether or not an uninstaller was found. The tick used to be
    refused only where there was one, so the programs Podbye knew least about
    were the ones that could be recycled in bulk. The exception is a folder with
    no program left in it. *kept* spares a second look at the keep list, which
    resolves the path on disk.
    """
    from app.services.keep_list import is_kept
    action = entity.get("actionability") or actionability_for_type(
        entity.get("entity_type", ""), normalize_risk(entity.get("risk", "Review")))
    if (entity.get("gone") or action in ("protected", "kept") or kept
            or _is_protected(entity)
            or entity.get("entity_type") == "dev_workspace" and not entity.get(WHOLE_FOLDER)
            or inspection_only(entity) or goes_alone(entity) or is_part_row(entity)):
        return False
    return kept is False or not is_kept(entity.get("path", ""))
