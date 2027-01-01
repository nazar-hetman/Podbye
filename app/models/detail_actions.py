"""What the Findings inspector offers, decided from the verdict.

The panel used to give every removable finding the same headline button, so a
project it had just called "keep the source" carried a full-width Move to
Recycle Bin. The decisions live here, away from the widgets, so the rule that
a button may not contradict the verdict can be read and tested on its own.

Nothing here deletes anything or changes what cleanup accepts. The cleanup
engine makes its own checks at the moment of removal and stays the authority;
this only stops the panel promising something the engine would refuse.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field

from app.models.deletion_scope import deletion_scope_bytes, file_paths_of
from app.models.finding_case import PROGRAM_TYPES
from app.models.python_env import is_part_row
from app.models.risk import normalize_risk

# ── the headline action ───────────────────────────────────────────

PRIMARY_NONE = ""
PRIMARY_RECYCLE = "recycle"
PRIMARY_RECYCLE_PARTS = "recycle_parts"
PRIMARY_REVIEW_PARTS = "review_parts"
PRIMARY_UNINSTALL = "uninstall"
PRIMARY_WINDOWS_APPS = "windows_apps"
PRIMARY_OPEN_BIN = "open_bin"
PRIMARY_SHOW_UNINSTALLER = "show_uninstaller"


def primary_action(entity: dict, *, destructive: str, generated: int = 0,
                   bin_fit: str = "", through_windows: bool = False,
                   shows_uninstaller: bool = False,
                   files_chosen: bool = False) -> str:
    """The one button the verdict supports, or PRIMARY_NONE.

    *destructive* is what the panel is able to offer at all ("recycle",
    "uninstall", "parts", "folder", "whole" or ""). Moving something to the Recycle Bin is the
    headline only when Podbye itself says it is fine to remove.

    Where Podbye has nothing to recommend there is no headline. Opening the
    folder used to fill in, which made the least important button on the panel
    the largest and moved it out of the row people look for it in.

    Results that need a new scan change nothing here: the same button leads,
    and the panel disables the ones that remove something.
    """
    if destructive == "uninstall":
        return PRIMARY_UNINSTALL
    if destructive == "parts":
        return PRIMARY_RECYCLE_PARTS
    if through_windows:
        return PRIMARY_WINDOWS_APPS
    if shows_uninstaller:
        return PRIMARY_SHOW_UNINSTALLER
    if destructive != "recycle" or entity.get("entity_type") in PROGRAM_TYPES:
        # Never the Recycle Bin for a whole program, not even one marked
        # Optional: its folder may hold settings or work, and what the rest of
        # Windows knows about it stays behind.
        return PRIMARY_NONE
    if files_chosen and not bin_fit:
        # Ticking files in the list is the review, and it is an explicit choice.
        return PRIMARY_RECYCLE
    if entity.get("entity_type") == "dev_project":
        return PRIMARY_REVIEW_PARTS if generated else PRIMARY_NONE
    if (entity.get("confidence_label") or "").strip().lower() == "uncertain":
        return PRIMARY_NONE
    if normalize_risk(entity.get("risk", "Review")) not in ("Safe", "Optional"):
        return PRIMARY_NONE
    if bin_fit in (TOO_LARGE, FOLDER_TOO_LARGE, BIN_OFF, BIN_UNKNOWN):
        # Settled in the bin's own Properties, one click away from there.
        return PRIMARY_OPEN_BIN
    return PRIMARY_NONE if bin_fit else PRIMARY_RECYCLE


def parts_to_remove(parts: list, ticked: list, may_remove,
                    choice: str = "") -> tuple[list, bool]:
    """``(parts the group's button acts on, True when the user chose them)``.

    Ticked parts, exactly. Only while nobody has touched the ticks does it
    suggest the parts Podbye calls Safe and is sure about. *choice* is the
    model's answer to that: once the user has ticked anything, taking the last
    tick away means nothing is to be removed, not "go back to the suggestion".
    """
    if ticked or choice:
        return [part for part in ticked if may_remove(part)], True
    return [part for part in parts
            if may_remove(part)
            and normalize_risk(part.get("risk", "Review")) == "Safe"
            and (part.get("confidence_label") or "").lower() != "uncertain"], False


# ── will it fit in the Recycle Bin? ───────────────────────────────

FITS = ""
TOO_LARGE = "too_large"                 # one file, bigger than the bin
FOLDER_TOO_LARGE = "folder_too_large"   # a folder, which goes whole or not at all
TOGETHER_TOO_LARGE = "together_too_large"   # each fits, all of them do not: in turns
BIN_OFF = "bin_off"                     # the bin is switched off on this drive
BIN_UNKNOWN = "bin_unknown"             # its settings could not be read
NO_BIN = "no_bin"                       # Windows keeps none on this drive
UNSUPPORTED = "unsupported"             # a move there could not be confirmed

# Where permanent deletion is the only way to remove an item. A selection that is
# too large only together is not here: its items go one by one while there is room.
ONLY_PERMANENT = frozenset({TOO_LARGE, FOLDER_TOO_LARGE, BIN_OFF, NO_BIN})


@dataclass(frozen=True)
class BinOutlook:
    fit: str = FITS
    limit_bytes: int = 0

    @property
    def refused(self) -> bool:
        """True unless the bin takes it, at once or item by item."""
        return bool(self.fit) and self.fit != TOGETHER_TOO_LARGE


def _policy(path: str):
    from app.services.recycle_bin import recycle_bin_policy
    return recycle_bin_policy(path)


def _drive_refusal(path: str) -> str:
    from app.services.recycle_bin import filesystem_refusal
    return filesystem_refusal(path)


_REFUSALS = {"bin_disabled": BIN_OFF, "policy_unknown": BIN_UNKNOWN,
             "no_recycle_bin": NO_BIN, "filesystem_unsupported": UNSUPPORTED}


def _by_drive(entity: dict) -> dict:
    """``{drive: [a path on it, bytes that would go to its bin]}``.

    Only the copies of a duplicate can lie on several drives; everything else
    is in one folder.
    """
    if entity.get("entity_type") == "duplicate_group":
        wanted = {p for p in (entity.get("removable_duplicate_paths") or []) if p}
        drives: dict[str, list] = {}
        for copy in entity.get("duplicate_locations") or []:
            path = copy.get("path", "") if isinstance(copy, dict) else ""
            if path in wanted:
                drive = os.path.splitdrive(path)[0].lower()
                drives.setdefault(drive, [path, 0])[1] += int(copy.get("size_bytes", 0) or 0)
        if drives:
            return drives
    paths = file_paths_of(entity)
    path = paths[0] if paths else entity.get("path", "")
    return {os.path.splitdrive(path)[0].lower(): [path, deletion_scope_bytes(entity)]}


def bin_outlook(entity: dict) -> BinOutlook:
    """What the Recycle Bin would do with *entity*, as cleanup will decide it.

    Only a readable policy that has room is a fit. An unreadable one used to
    look the same as a fit, which promised a move cleanup would refuse.

    A list of files and a set of duplicate copies go one file at a time, so
    they are measured together: each may fit while the last pushes the first
    out. A group has no path of its own; its parts are asked about instead.
    """
    from app.services.keep_list import kept_inside
    path = entity.get("path", "")
    if not path or entity.get("is_group"):
        return BinOutlook()
    paths = (entity.get("removable_duplicate_paths") or []
             if entity.get("entity_type") == "duplicate_group" else file_paths_of(entity))
    single_file = entity.get("is_dir") is False or len(paths) == 1
    listed = not single_file and (
        bool(paths) or "cleanup_selected_paths" in entity
        or entity.get("entity_type") == "duplicate_group")
    for where, size in _by_drive(entity).values():
        try:
            if drive := _drive_refusal(where):
                return BinOutlook(_REFUSALS[drive])
            policy = _policy(where)
            refusal = policy.refuses(size)
        except Exception:
            return BinOutlook(BIN_UNKNOWN)
        if refusal in _REFUSALS:
            return BinOutlook(_REFUSALS[refusal])
        if refusal and not single_file and not listed and kept_inside(path):
            # Its size includes what the user keeps, and how much that is only
            # the check before the cleanup finds out.
            return BinOutlook()
        if refusal:
            return BinOutlook(TOO_LARGE if single_file else
                              TOGETHER_TOO_LARGE if listed else FOLDER_TOO_LARGE,
                              int(policy.max_bytes or 0))
    return BinOutlook()


@dataclass(frozen=True)
class RecycleForecast:
    count: int
    size: int
    sizes: dict
    left: dict
    why: dict = field(default_factory=dict)     # path -> why its bin refuses it, now or ever
    room: dict = field(default_factory=dict)    # folder too large as a whole -> the bin's
                                                # limit, when a file in it is within that

    @property
    def nothing_fits(self) -> bool:
        """No Recycle Bin would take any of it, so a move would do nothing."""
        return bool(self.left) and not self.count

    def headline(self):
        from app.i18n import tr, tr_count
        from app.models.finding import _format_size
        if self.nothing_fits:
            return tr("None of these files can go to the Recycle Bin right now.")
        return tr_count("Fits current bin limits · {n} files · {size}", self.count,
                        singular="Fits current bin limits · {n} file · {size}",
                        n=self.count, size=_format_size(self.size))

    def warning(self):
        from app.i18n import tr
        return tr("Outside current bin limits or unavailable: {n}. "
                  "Podbye checks again before moving each file.", n=len(self.left))


def recycle_forecast(capture, paths):
    """Estimate in submission order. Execution still checks live policy per file."""
    members, seen = {}, set()
    for key, group in capture.files.items():
        root = capture.origins.get(key, key)
        bucket = members.setdefault(root, [])
        for f in group:
            if f.path not in seen:
                bucket.append(f)
                seen.add(f.path)
    from app.services.cleanup_engine import protected_by_name
    count = total = 0
    sizes, left, policies, used = {}, {}, {}, {}
    why, room = {}, {}
    for path in dict.fromkeys(map(os.path.abspath, paths)):
        files = members.get(path)
        if not files:
            continue
        size = sizes[path] = sum(f.size for f in files)
        drive = os.path.splitdrive(path)[0].lower()
        if drive not in policies:
            try:
                refusal = _drive_refusal(path)
                policies[drive] = refusal or _policy(path)
            except Exception:
                policies[drive] = "policy_unknown"
        policy = policies[drive]
        proposed = used.get(drive, 0) + size
        if isinstance(policy, str) or policy.refuses(proposed):
            left[path] = size
            why[path] = policy if isinstance(policy, str) else policy.refuses(size) or "bin_full"
            if why[path] == "too_large" and any(
                    f.path != path and not policy.refuses(f.size)
                    and not protected_by_name(f.path) for f in files):
                room[path] = int(policy.max_bytes or 0)
            continue
        used[drive] = proposed
        total += size
        count += len(files)
    return RecycleForecast(count, total, sizes, left, why, room)


def together_outlook(items: list) -> BinOutlook:
    """Whether *items* fit their Recycle Bins when they go one after another.

    Each drive has a bin and a limit of its own. An item that is refused by
    itself is left out of the sum: cleanup keeps it on disk whatever goes with
    it. When every item is refused, the first refusal is the answer.
    """
    totals: dict[str, int] = {}
    first = BinOutlook()
    for item in items:
        alone = bin_outlook(item)
        if alone.refused:
            first = first if first.refused else alone
            continue
        for drive, (_path, size) in _by_drive(item).items():
            totals[drive] = totals.get(drive, 0) + size
    if not totals:
        return first
    for drive, total in totals.items():
        try:
            limit = int(_policy(drive + os.sep).max_bytes or 0)
        except Exception:
            return BinOutlook(BIN_UNKNOWN)
        if total > limit:
            return BinOutlook(TOGETHER_TOO_LARGE, limit)
    return BinOutlook()


def only_permanently(items: list) -> bool:
    """True when no Recycle Bin could take any of *items*, now or in turns.

    Never for what may not be ticked: a program, something kept or protected,
    a folder of projects outside its own button, or copies that are only shown.
    """
    from app.models.finding_case import can_tick
    return bool(items) and all(
        can_tick(item) and bin_outlook(item).fit in ONLY_PERMANENT for item in items)


def may_not_fit(item: dict) -> bool:
    """True when the bin refuses *item* at its full size. bin_outlook() leaves
    that open for a folder the user keeps something in."""
    try:
        return bool(_policy(item["path"]).refuses(deletion_scope_bytes(item)))
    except Exception:
        return False


def only_permanent_now(items: list, forecast) -> list[int]:
    """Which of *items* (by index) only permanent deletion could remove.

    only_permanently() for items the check before a cleanup has measured. That
    one cannot tell for a folder with something kept inside, whose size on the
    row includes what stays. Nothing in a cloud folder: it is never deleted for
    good, so the question would lead nowhere.
    """
    from app.models.finding_case import can_tick
    from app.services.cleanup_engine import NEVER_FITS
    found = []
    for index, item in enumerate(items):
        if item.get("cloud_sync_provider") or not can_tick(item):
            continue
        paths = (item.get("removable_duplicate_paths") or []
                 if item.get("entity_type") == "duplicate_group" else
                 file_paths_of(item) if "cleanup_selected_paths" in item else
                 file_paths_of(item) or [item.get("path", "")])
        why = [forecast.why[key] for key in map(os.path.abspath, filter(None, paths))
               if key in forecast.why]
        if why and all(reason in NEVER_FITS for reason in why):
            found.append(index)
    return found


def permanent_text(outlook: BinOutlook) -> str:
    """Why this can only be deleted for good. Shown under that button."""
    from app.i18n import tr
    from app.models.finding import _format_size
    why = {
        BIN_OFF: tr("The Recycle Bin is turned off for this drive."),
        NO_BIN: tr("This drive has no Recycle Bin."),
    }.get(outlook.fit) or tr("Larger than this drive's Recycle Bin can hold ({limit}).",
                             limit=_format_size(outlook.limit_bytes))
    return why + " " + tr("Podbye asks first. A permanent deletion can't be undone.")


def in_turns_text(outlook: BinOutlook) -> str:
    """What happens to items that fit one by one but not all together."""
    from app.i18n import tr
    from app.models.finding import _format_size
    return tr("Together these are larger than this drive's Recycle Bin can hold "
              "({limit}). Podbye moves them one by one as long as they fit. The "
              "rest stays on disk.", limit=_format_size(outlook.limit_bytes))


def refusal_text(outlook: BinOutlook) -> str:
    """Why this cannot go to the Recycle Bin, and what to try instead."""
    from app.i18n import tr
    from app.models.finding import _format_size
    too_large = tr(
        "Larger than this drive's Recycle Bin can hold ({limit}), so Podbye "
        "will not move it. You can raise the limit in the bin's Properties.",
        limit=_format_size(outlook.limit_bytes))
    return {
        TOO_LARGE: too_large,
        FOLDER_TOO_LARGE: too_large,
        BIN_OFF: tr(
            "The Recycle Bin is turned off for this drive, so Podbye will not "
            "remove anything from it. You can turn it on in the bin's Properties."),
        BIN_UNKNOWN: tr(
            "Podbye could not read this drive's Recycle Bin settings, so it will "
            "not move this. Set a custom size in the bin's Properties, then try "
            "again."),
        NO_BIN: tr("This drive has no Recycle Bin, so there is nowhere to move this."),
        UNSUPPORTED: tr(
            "Podbye cannot confirm a move to the Recycle Bin on this drive, so "
            "it will not move this."),
    }.get(outlook.fit, "")


# ── the generated parts of a project ──────────────────────────────

_GENERATED_TYPES = frozenset({
    "node_modules", "venv", "build_folder", "dev_artifacts", "cache_folder",
})


def _norm(path: str) -> str:
    return (path or "").replace("\\", "/").rstrip("/").lower()


def generated_parts(entity: dict, world: list) -> list:
    """Findings inside a project that tools produced, biggest first.

    Only separately listed findings Podbye rates Safe or Optional: each has a
    row, a verdict and a button of its own, so "review" has somewhere to go.
    A part nested in another listed part belongs to that one.
    """
    root = _norm(entity.get("path", ""))
    if entity.get("entity_type") != "dev_project" or entity.get("is_group") or not root:
        return []
    found = {}
    for other in world or []:
        path = _norm(other.get("path", ""))
        if (path.startswith(root + "/")
                and other.get("entity_type") in _GENERATED_TYPES
                and not other.get("removable_file_paths") and not is_part_row(other)
                and normalize_risk(other.get("risk", "Review")) in ("Safe", "Optional")):
            found.setdefault(path, other)
    outer = [part for path, part in found.items()
             if not any(path.startswith(p + "/") for p in found if p != path)]
    return sorted(outer, key=lambda e: -int(e.get("size_bytes", 0) or 0))


_PYTHON_MANIFESTS = frozenset({
    "requirements.txt", "pyproject.toml", "setup.py", "setup.cfg", "pipfile",
    "pipfile.lock", "poetry.lock", "pdm.lock", "uv.lock", "environment.yml",
    "environment.yaml",
})
_NODE_OUTPUT = frozenset({
    "node_modules", ".next", ".nuxt", ".svelte-kit", ".parcel-cache", ".turbo",
    ".angular", ".vite",
})
_GRADLE_MANIFESTS = frozenset({"build.gradle", "build.gradle.kts"})
_DOTNET_PROJECTS = (".csproj", ".vbproj", ".fsproj")


def _names_in(folder: str) -> frozenset:
    try:
        with os.scandir(folder) as entries:
            return frozenset(entry.name.lower() for entry in entries)
    except OSError:
        return frozenset()


def rebuild_confirmed(path: str, names_in=_names_in) -> bool:
    """True when what recreates this folder was found beside it.

    A type or a name is not enough: node_modules without a package.json is a
    folder nobody can reinstall. A "dist" or "build" beside a package.json is
    left out as well, because whether that project has a build script is not
    something a file name shows.
    """
    clean = (path or "").replace("\\", "/").rstrip("/")
    parent, _, leaf = clean.rpartition("/")
    if not parent:
        return False
    leaf = leaf.lower()
    beside = names_in(parent + "/")
    if leaf in _NODE_OUTPUT:
        return "package.json" in beside
    if leaf == "__pycache__":
        return any(name.endswith(".py") for name in beside)
    if leaf == "target":
        return bool(beside & {"cargo.toml", "pom.xml"})
    if leaf in ("bin", "obj"):
        return any(name.endswith(_DOTNET_PROJECTS) for name in beside)
    if leaf in ("build", ".gradle") and beside & _GRADLE_MANIFESTS:
        return True
    listed = bool(beside & _PYTHON_MANIFESTS) or any(
        name.startswith("requirements") and name.endswith(".txt") for name in beside)
    return listed and "pyvenv.cfg" in names_in(clean)


# ── can a closer look say more? ───────────────────────────────────

def can_look_deeper(entity: dict) -> bool:
    """True when there is one folder to sample for a detailed answer."""
    if (entity.get("is_group") or not entity.get("path") or entity.get("gone")
            or entity.get("is_dir") is False
            or entity.get("entity_type") == "duplicate_group"
            or file_paths_of(entity)):
        return False
    return (int(entity.get("file_count", 0) or 0) > 1
            or int(entity.get("folder_count", 0) or 0) > 0)
