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
from dataclasses import dataclass

from app.models.deletion_scope import excluded_paths, file_paths_of, own_bytes
from app.models.risk import normalize_risk

# ── the headline action ───────────────────────────────────────────

PRIMARY_NONE = ""
PRIMARY_RECYCLE = "recycle"
PRIMARY_RECYCLE_PARTS = "recycle_parts"
PRIMARY_REVIEW_PARTS = "review_parts"
PRIMARY_UNINSTALL = "uninstall"
PRIMARY_WINDOWS_APPS = "windows_apps"


def primary_action(entity: dict, *, destructive: str, generated: int = 0,
                   bin_fit: str = "", through_windows: bool = False,
                   files_chosen: bool = False) -> str:
    """The one button the verdict supports, or PRIMARY_NONE.

    *destructive* is what the panel is able to offer at all ("recycle",
    "uninstall", "parts" or ""). Moving something to the Recycle Bin is the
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
    if destructive != "recycle":
        return PRIMARY_NONE
    if files_chosen:
        # Ticking files in the list is the review, and it is an explicit choice.
        return PRIMARY_RECYCLE
    if entity.get("entity_type") == "dev_project":
        return PRIMARY_REVIEW_PARTS if generated else PRIMARY_NONE
    if bin_fit:
        return PRIMARY_NONE
    if (entity.get("confidence_label") or "").strip().lower() == "uncertain":
        return PRIMARY_NONE
    if normalize_risk(entity.get("risk", "Review")) in ("Safe", "Optional"):
        return PRIMARY_RECYCLE
    return PRIMARY_NONE


def parts_to_remove(parts: list, ticked: list, may_remove) -> tuple[list, bool]:
    """``(parts the group's button acts on, True when the user chose them)``.

    Ticked parts, exactly. With nothing ticked, the ones Podbye calls Safe and
    is sure about, which is what the group's own verdict already says; anything
    else has to be ticked by hand.
    """
    chosen = [part for part in ticked if may_remove(part)]
    if chosen:
        return chosen, True
    return [part for part in parts
            if may_remove(part)
            and normalize_risk(part.get("risk", "Review")) == "Safe"
            and (part.get("confidence_label") or "").lower() != "uncertain"], False


# ── will it fit in the Recycle Bin? ───────────────────────────────

FITS = ""
PERMANENT_TOO_LARGE = "permanent_too_large"   # one file, bigger than the bin
PERMANENT_BIN_OFF = "permanent_bin_off"       # the bin is switched off here
FOLDER_TOO_LARGE = "folder_too_large"         # cleanup refuses it as a group
REFUSED = "refused"                           # no bin, and never deleted for good

PERMANENT_FITS = frozenset({PERMANENT_TOO_LARGE, PERMANENT_BIN_OFF})


@dataclass(frozen=True)
class BinOutlook:
    fit: str = FITS
    limit_bytes: int = 0

    @property
    def permanent(self) -> bool:
        return self.fit in PERMANENT_FITS

    @property
    def refused(self) -> bool:
        return self.fit in (FOLDER_TOO_LARGE, REFUSED)


def _policy(path: str):
    from app.services.recycle_bin import recycle_bin_policy
    return recycle_bin_policy(path)


def _supported_filesystem(path: str) -> bool:
    from app.services.recycle_bin import filesystem_refusal
    return not filesystem_refusal(path)


def bin_outlook(entity: dict) -> BinOutlook:
    """What the Recycle Bin would do with *entity*, as cleanup will decide it.

    Mirrors the engine rather than Windows. A single file the bin cannot hold
    can only be deleted permanently, which cleanup offers after a separate
    approval. A *folder* over the limit is refused outright: its files would
    fit one by one and push each other out of the bin, so cleanup neither
    recycles it nor offers to delete it for good.

    Lists of files and duplicate groups are judged file by file during
    cleanup, so no single answer is given for them here. An unknown policy is
    not a verdict either; cleanup explains that case itself.
    """
    path = entity.get("path", "")
    if (not path or entity.get("is_group")
            or entity.get("entity_type") == "duplicate_group"):
        return BinOutlook()
    paths = file_paths_of(entity)
    single_file = (len(paths) == 1
                   and os.path.normcase(os.path.normpath(paths[0]))
                   == os.path.normcase(os.path.normpath(path)))
    if paths and not single_file:
        return BinOutlook()
    is_file = single_file or entity.get("is_dir") is False
    try:
        policy = _policy(path)
        refusal = policy.refuses(own_bytes(entity))
        if (refusal not in ("too_large", "bin_disabled")
                or not _supported_filesystem(path)):
            return BinOutlook()
    except Exception:
        return BinOutlook()
    limit = int(policy.max_bytes or 0)
    if refusal == "too_large" and not is_file:
        return BinOutlook(FOLDER_TOO_LARGE, limit)
    # Cleanup never deletes a cloud-synced item for good, nor a folder that
    # must leave nested findings behind.
    if (entity.get("cloud_sync_provider") or "").strip() or (
            not is_file and excluded_paths(entity)):
        return BinOutlook(REFUSED, limit)
    return BinOutlook(PERMANENT_BIN_OFF if refusal == "bin_disabled"
                      else PERMANENT_TOO_LARGE, limit)


def together_over_limit(parts: list) -> int:
    """The bin's limit when *parts* are bigger than it together, else 0.

    Each one fits, so Windows takes them all and then drops the first ones to
    make room for the last.
    """
    if not parts:
        return 0
    try:
        limit = int(_policy(parts[0].get("path", "")).max_bytes or 0)
    except Exception:
        return 0
    return limit if limit and sum(own_bytes(p) for p in parts) > limit else 0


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
                and not other.get("removable_file_paths")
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
    if (entity.get("is_group") or not entity.get("path")
            or entity.get("is_dir") is False
            or entity.get("entity_type") == "duplicate_group"
            or file_paths_of(entity)):
        return False
    return (int(entity.get("file_count", 0) or 0) > 1
            or int(entity.get("folder_count", 0) or 0) > 0)
