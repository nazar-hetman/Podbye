"""Findings Dashboard — Semantic Storage Overview

Transforms the Findings screen from a "giant raw filesystem table" into a
visual semantic storage dashboard with:

- Donut chart + category card list (overview)
- Drill-down navigation (category → entities → files)
- AI status visibility
- Viewed state tracking
- Back navigation

Architecture:
- Primary view: StorageOverviewWidget (donut + card list)
- Detail view: Existing table style (preserved)
- State machine: DASHBOARD → CATEGORY → ENTITY
"""
from __future__ import annotations

import sys
from dataclasses import replace
import os
import time
from typing import Callable, Optional

from PySide6.QtWidgets import (
    QApplication, QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton, QCheckBox,
    QLineEdit, QTextEdit, QFrame, QMessageBox,
    QScrollArea, QGridLayout, QAbstractItemView, QHeaderView,
    QSizePolicy, QSplitter, QStackedWidget, QTabWidget, QTreeWidget,
    QTreeWidgetItem, QMenu
)
from PySide6.QtCore import QEvent, QSize, Qt, QThread, QTimer, Signal, Slot
from PySide6.QtGui import QBrush, QColor, QFont, QFontMetrics, QPainter, QPen

from app.widgets.copy_rows import CopyRows
from app.widgets.duplicate_strip import DuplicateStrip
from app.widgets.pills import Badge
from app.models.finding import _format_size
from app.themes.theme_manager import get_category_colors, get_palette, theme_signaller
from app.screens.cleanup_dialog import CleanupConfirmDialog
from app.models.findings_table_model import (
    CLEARED, RESET, FindingsTableModel, FindingsFilterProxy, COL_CHECK, COL_NAME,
)
from app.models.risk import (
    RISK_ORDER, normalize_risk, risk_fg as _risk_fg, risk_variant as _risk_variant,  # noqa: E501
)
from app.models.smart_entity import actionability_for_type
from app.models.deletion_scope import (
    as_whole, deletion_scope_bytes, own_bytes, shown_bytes, shown_total)
from app.models.duplicate_copies import (
    drive_label, drives_of, in_programs, incomplete, inspection_only, spans_volumes)
from app.models.detail_actions import (
    PRIMARY_NONE, PRIMARY_OPEN_BIN, PRIMARY_SHOW_UNINSTALLER, PRIMARY_RECYCLE,
    PRIMARY_RECYCLE_PARTS, PRIMARY_REVIEW_PARTS, PRIMARY_WINDOWS_APPS,
    TOGETHER_TOO_LARGE, BinOutlook, bin_outlook, can_look_deeper, generated_parts,
    in_turns_text,
    only_permanently, parts_to_remove, permanent_text, primary_action,
    rebuild_confirmed, refusal_text, together_outlook)
from app.models import finding_case, whole_folder
from app.models.python_env import is_part_row
from app.models.item_key import answer_key, item_key
from app.models.ai_answers import DETAILED, answers_of
from app.models.entity_grouping import (group_entities, group_label,
                                        group_locations, location_label,
                                        owner_key)
from app.models.reasons import display_age, translate_reason
from app.models.stored_text import shown_name
from app.models.bottom_line import (
    AGREES, LESS_CAREFUL, MORE_CAREFUL, bottom_line, disagreement, verdict_help)
from app.services.still_there import KEEPER_GONE, LAST_COPY, MISSING, OFFLINE
from app.services import keep_list
from app.services.keep_list import (is_kept, kept_root_for, keep as keep_path,
                                    unkeep as unkeep_path, can_keep,
                                    display_name as keep_display_name)
from app.models.path_tree import PathNode, build_tree, collapse_single_child_chains
from app.widgets.tables import install_header_fit
from app.i18n import tr, tr_count
from app.widgets.panels import (
    apply_section_header, apply_tactical_label, meta_caption)
from app.widgets.detail import (
    ACTION_GAP, BLOCK_GAP, LINE_GAP, PANEL_MARGINS, ActionStep, AnswerBox,
    PANEL_MAX_WIDTH, DetailCard, FactsRow, FlowRow, VerdictLine, WrapLabel, style_button,
    text_qss)
from app.widgets.controls import (
    ElidedLabel, TacticalCheckBox, TacticalComboBox, ask_ai_button_qss,
    restyle_needed, style_container)


# ── Performance Constants ───────────────────────────────────────────

# Maximum number of blocks to render (prevent UI freeze with many categories)
MAX_BLOCKS = 20

# Debounce time for dashboard refresh (ms)
REFRESH_DEBOUNCE_MS = 100

# Minimum block size to show detailed info (pixels)
MIN_BLOCK_SIZE_DETAILED = 100
MIN_BLOCK_SIZE_COMPACT = 60
MIN_BLOCK_SIZE_TINY = 40

# Performance logging threshold (ms)
PERF_LOG_THRESHOLD_MS = 50


# Categories where selecting every item at once is genuinely useful — these
# hold regenerable / disposable data, so a bulk "Select all" saves real work.
# Deliberately excludes Applications (use Deep Uninstall), Duplicates (each
# copy may belong to a separate app), personal media/documents, and anything
# protected — there, picking items one by one is the safer default.
_BULK_SELECT_CATEGORIES = frozenset({
    "Cache & Temp",
    "System Logs",
    "Dev Artifacts",
    "Installers",
    "Archives",
    "Browser Data",
})


# New categories inherit a parent's theme color so they stay visually
# coherent with the existing palette without editing every theme.
_CATEGORY_COLOR_PARENT = {
    "Images": "Media",
    "Videos": "Media",
    "Audio": "Media",
    "Creative Projects": "Media",
    "Installers": "Applications",
    # Split out of the old "Databases & Saves"; both keep its slate blue.
    "Databases": "Databases & Saves",
    "Saves": "Databases & Saves",
    # Location categories — user content, so they read like the profile.
    "Downloads": "User Profile",
    "Desktop": "User Profile",
}


# Category strings reach the dashboard from several places — live findings,
# entities, restored session files — with inconsistent casing, so they are
# normalised before grouping. That normalisation used to be a plain .title(),
# which rewrites "AI / ML" to "Ai / Ml": a name that matches no colour key and
# no parent, so the category fell through to the "Other" swatch and its own
# colour was never drawn anywhere. Resolve through the registered spellings
# instead, and only fall back to .title() for a name nobody has registered.
_CANONICAL_CATEGORIES = {
    name.casefold(): name
    for name in (*get_category_colors("forest"), *_CATEGORY_COLOR_PARENT)
}


def canonical_category(name: str) -> str:
    """Return the registered spelling of *name*, else its title-case form."""
    cleaned = (name or "").strip()
    if not cleaned:
        return "Unknown"
    return _CANONICAL_CATEGORIES.get(cleaned.casefold(), cleaned.title())


def _get_category_color(category: str) -> str:
    """Return the theme-aware color for a category."""
    colors = get_category_colors()
    if category in colors:
        return colors[category]
    parent = _CATEGORY_COLOR_PARENT.get(category)
    if parent and parent in colors:
        return colors[parent]
    return colors.get("Other", "#252d2a")


def _status_color(risk: str) -> str:
    """Theme-aware accent color for a risk/status level (canonical)."""
    return _risk_fg(risk)


def _status_variant(risk: str) -> str:
    """Badge variant for a risk level (canonical)."""
    return _risk_variant(risk)


def _format_display_date(value: str) -> str:
    if not value or value == "—":
        return "—"
    return value


def _safe_duplicate_date(value) -> str:
    if isinstance(value, str) and value:
        return value
    try:
        ts = float(value or 0)
        if ts <= 0:
            return "—"
        return time.strftime("%Y-%m-%d", time.localtime(ts))
    except Exception:
        return "—"


def _duplicate_locations(entity: dict) -> list[dict]:
    locations = entity.get("duplicate_locations") or []
    normalized = []
    for idx, loc in enumerate(locations):
        if isinstance(loc, dict):
            path = loc.get("path", "")
            if not path:
                continue
            normalized.append({
                "path": path,
                "name": loc.get("name") or os.path.basename(str(path).replace("\\", "/")),
                "size": loc.get("size") or _format_size(loc.get("size_bytes", 0)),
                "size_bytes": loc.get("size_bytes", 0),
                "modified": loc.get("modified_display") or _safe_duplicate_date(loc.get("modified", "")),
                "role": loc.get("role") or ("keep candidate" if idx == 0 else "extra copy candidate"),
                "drive": drive_label(loc),
                "offline": bool(loc.get("offline")),
            })
        elif loc:
            normalized.append({
                "path": str(loc),
                "size": entity.get("size", "—"),
                "size_bytes": 0,
                "modified": "—",
                "role": "keep candidate" if idx == 0 else "extra copy candidate",
            })
    if normalized:
        return normalized

    for idx, path in enumerate(entity.get("children_sample") or []):
        if not path:
            continue
        normalized.append({
            "path": str(path),
            "name": os.path.basename(str(path).replace("\\", "/")),
            "size": entity.get("size", "—"),
            "size_bytes": 0,
            "modified": "—",
            "role": "keep candidate" if idx == 0 else "extra copy candidate",
        })
    return normalized


def _duplicate_extension(entity: dict) -> str:
    for loc in _duplicate_locations(entity):
        ext = os.path.splitext(loc.get("path", ""))[1].lower()
        if ext:
            return ext
    ext = os.path.splitext(entity.get("name", ""))[1].lower()
    return ext if ext else ""


def _duplicate_type_label(ext: str) -> str:
    if not ext:
        return "file"
    if ext in (".zip", ".rar", ".7z", ".tar", ".gz", ".iso", ".bz2", ".xz"):
        return "archive"
    if ext in (".jpg", ".jpeg", ".png", ".gif", ".webp", ".tif", ".tiff", ".raw"):
        return "image"
    if ext in (".mp4", ".mkv", ".mov", ".avi", ".webm", ".m4v"):
        return "video"
    if ext in (".mp3", ".wav", ".flac", ".aac", ".ogg", ".m4a"):
        return "audio"
    if ext in (".dll", ".sys", ".ocx", ".drv"):
        return "system file"
    if ext in (".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".txt"):
        return "document"
    return f"{ext} file"


def _useful_duplicate_name(name: str) -> str:
    name = str(name or "").strip()
    if "·" in name:
        name = name.split("·", 1)[0].strip()
    if not name:
        return ""
    if name.lower() in {"duplicate files", "duplicate file group", "duplicate group", "unknown", "—"}:
        return ""
    return name


def _duplicate_representative_name(entity: dict) -> str:
    for loc in _duplicate_locations(entity):
        name = _useful_duplicate_name(loc.get("name", ""))
        if name:
            return name
        name = _useful_duplicate_name(os.path.basename(loc.get("path", "").replace("\\", "/")))
        if name:
            return name
    name = _useful_duplicate_name(entity.get("name", ""))
    if name:
        return name
    ext = _duplicate_extension(entity)
    if ext:
        label = _duplicate_type_label(ext)
        if label == "archive":
            return tr("Duplicate archive files")
        return tr("Duplicate {ext} files", ext=ext)
    return tr("Duplicate Files")


def _duplicate_copy_count(entity: dict) -> int:
    return max(
        int(entity.get("file_count", 0) or 0),
        len(_duplicate_locations(entity)),
        1,
    )


def _duplicate_title(entity: dict) -> str:
    name = _duplicate_representative_name(entity)
    copies = _duplicate_copy_count(entity)
    if copies == 1:
        return name          # the others are gone
    return tr("{name} · {count} copies", name=name, count=copies)


def _short_parent(path: str, segments: int = 2) -> str:
    """Collapse a long absolute path to its drive and last few segments.

    e.g. ``E:/My Projects/client-odm-dev/lib/.../site-packages/cv2`` →
    ``E:/…/site-packages/cv2``. The drive stays: two copies that differ only
    there read as one place without it.
    """
    norm = str(path or "").replace("\\", "/").rstrip("/")
    if not norm:
        return ""
    drive, rest = os.path.splitdrive(norm)
    parts = [p for p in rest.split("/") if p]
    if len(parts) <= segments:
        return norm
    return f"{drive}/…/" + "/".join(parts[-segments:])


def _norm_path(path: str) -> str:
    """One slash style for display. Scanned paths mix both within one string.

    Shortening is ElidedLabel's job now — it fits the width the panel actually
    has, where the character budget this replaced always cut at 54 regardless
    of how wide the window was.
    """
    return str(path or "").replace("\\", "/")


def _duplicate_short_parents(entity: dict) -> list[str]:
    """The folders of a duplicate group, shortened where that keeps them apart."""
    parents: dict[str, str] = {}
    for loc in _duplicate_locations(entity):
        parent = _norm_path(loc.get("parent") or os.path.dirname(loc.get("path", "")))
        if parent:
            parents.setdefault(parent.lower(), parent)
    shorts = [_short_parent(parent) for parent in parents.values()]
    return [parent if shorts.count(short) > 1 else short
            for parent, short in zip(parents.values(), shorts)]


def _duplicate_subtitle(entity: dict) -> str:
    copies = _duplicate_copy_count(entity)
    if in_programs(entity):
        return tr("{count} copies inside apps and builds", count=copies)
    if spans_volumes(entity):
        return tr("{count} copies on different drives: {drives}", count=copies,
                  drives=", ".join(drives_of(entity)))
    if incomplete(entity):
        return tr("Some copies are not listed")
    reclaimable = entity.get("dup_reclaimable", 0) or entity.get("reclaimable_bytes", 0)
    shorts = _duplicate_short_parents(entity)
    used_by = ""
    if shorts:
        shown = shorts[:2]
        used_by = " · " + tr("Locations: {locations}", locations=" · ".join(shown))
        if len(shorts) > len(shown):
            used_by += f" · +{len(shorts) - len(shown)}"
    return tr("{count} copies · {size} reclaimable",
              count=copies, size=_format_size(reclaimable)) + used_by


def _duplicate_sizes_text(entity: dict) -> str:
    """"1.8 GB can be freed · 3.6 GB in all copies", each figure by name."""
    spare = int(entity.get("dup_reclaimable", 0) or 0)
    return " · ".join(filter(None, (
        tr("{size} can be freed", size=_format_size(spare)) if spare else "",
        tr("{size} in all copies", size=_format_size(own_bytes(entity))))))


def _duplicate_path_preview(entity: dict) -> str:
    """Primary copy path only.

    The full set of copies is shown once in the DUPLICATE COPIES block, so the
    PATH field no longer repeats the "also in / +N more" list.
    """
    locations = _duplicate_locations(entity)
    if locations:
        return locations[0]["path"]
    return entity.get("path", "—")


def _duplicate_recommendation(entity: dict) -> str:
    return tr("Recommendation: remove only obvious extra copies and keep the copy "
              "used by an app or active project.")


def _duplicate_copies(entity: dict) -> list[tuple]:
    """The copies for CopyRows: title, whole path, size and date, reachable."""
    rows = []
    for idx, loc in enumerate(_duplicate_locations(entity), 1):
        role = tr(loc.get("role") or "review before removing")
        title = f"{idx}. {loc.get('drive') or drive_label(loc)} · {role}"
        if loc.get("offline"):
            title += " · " + tr("drive not connected")
        rows.append((title, _norm_path(loc.get("path", "")),
                     f"{loc.get('size', '—')} · {loc.get('modified', '—')}",
                     not loc.get("offline")))
    return rows


def _duplicate_explanation(entity: dict) -> str:
    """Plain-language reasoning for a duplicate group.

    Replaces the old raw path dump with an actual explanation of what the group
    is and the safe way to act on it — including the warning that per-app
    binaries must not be deleted individually.
    """
    copies = _duplicate_copy_count(entity)
    reclaimable = entity.get("dup_reclaimable", 0) or entity.get("reclaimable_bytes", 0)
    shorts = _duplicate_short_parents(entity)
    where = ", ".join(shorts[:3]) if shorts else tr("several locations")
    saving = _format_size(reclaimable) if reclaimable else tr("space")

    if in_programs(entity):
        return tr("Each program expects its copy where it is. To free space, uninstall "
                  "a program you no longer use, or clear the build folder of a project.")
    if spans_volumes(entity):
        return tr("Nothing in identical files says which one is the original and "
                  "which the backup. Compare the places below, and remove a copy "
                  "yourself only if you are sure you don't need it there.")
    if incomplete(entity):
        return tr("Podbye removes extra copies only when it knows where all of them "
                  "are. One of the others may be a backup on another drive.")
    return tr(
        "{count} identical copies were found ({where}). The newest copy is kept as "
        "the original; the rest are extra and can be moved to the Recycle Bin to "
        "reclaim {size}. Make sure none of the copies is still in active use first.",
        count=copies, where=where, size=saving,
    )


def _entity_activity_text(entity: dict) -> str:
    if entity.get("entity_type") == "duplicate_group":
        locations = _duplicate_locations(entity)
        if locations and locations[0].get("modified") != "—":
            return tr("Newest copy {when}", when=locations[0]["modified"])
        return tr("Duplicate activity unknown")
    install_date = entity.get("install_date", "")
    if install_date:
        return tr("Installed {when}", when=install_date)
    modified = entity.get("first_seen", "")
    if modified and modified != "—":
        return tr("Updated {when}", when=modified)
    age = entity.get("age", "")
    if age and age != "—":
        return tr("Age {age}", age=display_age(age))
    return tr("Recent activity unknown")


def _entity_importance_text(entity: dict) -> str:
    if entity.get("entity_type") == "duplicate_group":
        if entity.get("risk") == "Protected":
            return tr("High — duplicate touches protected system locations")
        if entity.get("risk") == "Review":
            return tr("High — verify app/project ownership before removing copies")
        return tr("Medium — remove only clear extra copies")
    risk = entity.get("risk", "Review")
    if entity.get("cloud_sync_provider"):
        return tr("High — synced with cloud storage")
    if risk == "Protected":
        return tr("High — protected by system rules")
    if risk == "Review":
        return tr("High — may contain personal or app data")
    if risk == "Optional":
        return tr("Medium — likely removable if no longer needed")
    return tr("Low — generally safe to regenerate")


def _files_text(n: int) -> str:
    return tr_count("{n:,} files", n, singular="{n:,} file", n=n)


def _folders_text(n: int) -> str:
    return tr_count("{n:,} folders", n, singular="{n:,} folder", n=n)


def _entity_file_group_size(entity: dict) -> int:
    """How many individual files this entity stands for, if it is a group.

    Loose buckets ("Loose archives in Downloads"), archive groups and installer
    groups carry the exact file list they were built from, and each of those
    files can be kept or recycled on its own. A folder-backed entity — an app, a
    game, a download kept whole — carries no list, because its meaning is the
    folder rather than the files inside it, however many there are.

    Reading the stored list costs nothing; the alternative signal, counting the
    folder, would mean a disk walk per visible row.
    """
    return len([p for p in (entity.get("removable_file_paths") or []) if p])


def _group_contains_text(entity: dict) -> str:
    """Subtitle for a group header — the general line, not a per-folder one.

    "33,258 files · 12 items in this app" says how much without ever saying
    what or where, so the header read as a lid on the list rather than a
    summary of it. The locations are the group's own claim in a form the user
    can check at a glance.
    """
    parts = []
    count = int(entity.get("file_count", 0) or 0)
    if count:
        parts.append(_files_text(count))
    label = entity.get("entity_type_label") or ""
    if label:
        parts.append(label)
    locations = entity.get("group_locations") or []
    if locations:
        parts.append(tr("in {places}", places=", ".join(tr(l) for l in locations)))
    return " · ".join(parts) if parts else tr("Contents not summarized")


def _group_members_text(entity: dict) -> str:
    """One line per member: what it is called, how big it is, where it lives."""
    lines = []
    for member in (entity.get("group_members") or []):
        name = member.get("name", "")
        where = _location_of(member.get("path", ""))
        # Some member names already carry the location as a disambiguation
        # hint. "Microsoft (Roaming)  (Roaming)" says it twice. Matched as the
        # trailing hint and not as a word: "Microsoft SQL Server Local DB"
        # contains "Local" and still needs to be told where it lives.
        if where and name.lower().endswith(f"({where.lower()})"):
            where = ""
        size = member.get("size") or _format_size(member.get("size_bytes", 0))
        lines.append(f"{size:>10}  {shown_name(member)}" + (f"  ({where})" if where else ""))
    return "\n".join(lines)


_APPDATA_LOCATIONS = ("Roaming", "Local", "LocalLow")


def _appdata_location(path: str) -> str:
    """"Roaming" / "Local" / "LocalLow" for a path under AppData, else ""."""
    label = location_label(path)
    return label if label in _APPDATA_LOCATIONS else ""


def _location_of(path: str) -> str:
    """The Windows location a path sits in, translated, or ""."""
    label = location_label(path)
    return tr(label) if label else ""


def _entity_is_single_file(entity: dict) -> bool:
    """True when this row stands for exactly one file, not a folder."""
    paths = [p for p in (entity.get("removable_file_paths") or []) if p]
    if len(paths) != 1:
        return False
    return _norm_path(paths[0]) == _norm_path(entity.get("path", ""))


def _file_type_breakdown(paths: list, limit: int = 3) -> str:
    """"11 CSV · 3 PDF · 2 XLSX" for a list of file paths.

    A loose bucket's subtitle used to be its type label — "Loose documents in
    Downloads · 16 files · Documents Folder" — which repeats the row's own
    name, calls a list of files a folder, and still does not say what is in
    it. The user's report was blunt: it does not show what is proposed to
    delete. The extensions do, in the width a row has.
    """
    from app.models.file_grouping import extension_of, kind_of
    counts: dict[str, int] = {}
    for path in paths:
        ext = extension_of(path)
        label = ext[1:].upper() if ext else kind_of(path)
        counts[label] = counts.get(label, 0) + 1
    ranked = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
    shown = [tr("{n} {kind}", n=n, kind=label) for label, n in ranked[:limit]]
    rest = len(ranked) - limit
    if rest > 0:
        shown.append(tr("+{n} more kinds", n=rest))
    return " · ".join(shown)


def _size_split(entity: dict, world: list) -> str:
    """"33.2 GB total: 26.4 GB in projects inside, 6.7 GB other files".

    For a folder of several projects, "" for anything else. The row gives the
    whole folder, and "Delete whole folder" takes it; this says what it is made
    of. What is inside need not be a project: in one real folder 26.1 of
    26.4 GB were databases beside the projects, so the words follow *world*.
    """
    from app.models.entity_contents import child_entities

    if entity.get("entity_type") != "dev_workspace":
        return ""
    whole, own = shown_bytes(entity), own_bytes(entity)
    if not own or whole == own:
        return ""
    inside = [e for e in child_entities(entity, world, None)
              if e.get("entity_type") != "duplicate_group"]
    sizes = dict(total=_format_size(whole), inside=_format_size(whole - own),
                 other=_format_size(own))
    if inside and all(e.get("entity_type") == "dev_project" for e in inside):
        return tr("{total} total: {inside} in projects inside, {other} other files",
                  **sizes)
    return tr("{total} total: {inside} in projects and other items inside, "
              "{other} other files", **sizes)


def _entity_scale_text(entity: dict, sized: bool = True) -> str:
    """"160.1 GB · 40,349 files · 4,344 folders · updated Aug 22".

    When it last changed, and nothing about use. "Last active" used to appear
    where the access time was a week newer than the change. Windows does not
    keep that time by default, and a backup or a virus scan moves it too.

    *sized* False leaves the size to the line of _size_split.
    """
    if entity.get("gone") in (MISSING, OFFLINE):
        return ""            # every figure here describes something that is gone
    if entity.get("entity_type") == "duplicate_group":
        return _duplicate_sizes_text(entity)
    entity = as_whole(entity)
    bits = [(entity.get("size", "") or _format_size(entity.get("size_bytes", 0)))
            if sized else ""]
    files = int(entity.get("file_count", 0) or 0)
    folders = int(entity.get("folder_count", 0) or 0)
    # "412 MB · 1 files" on a row that *is* one file counts the thing the
    # reader is already looking at, and gets the plural wrong doing it.
    if files and not _entity_is_single_file(entity):
        bits.append(_files_text(files))
    if folders:
        bits.append(_folders_text(folders))
    if missing := int(entity.get("gone_files", 0) or 0):
        bits.append(tr_count("{n} files no longer there", missing,
                             singular="{n} file no longer there", n=missing))

    modified = entity.get("first_seen", "")
    if modified and modified != "—":
        bits.append(tr("updated {when}", when=modified))
    return " · ".join(b for b in bits if b)


def _entity_contains_text(entity: dict) -> str:
    if entity.get("gone"):
        return _gone_lines(entity)[0]
    if entity.get("is_group"):
        return _group_contains_text(entity)
    if entity.get("entity_type") == "duplicate_group":
        return _duplicate_subtitle(entity)
    # One file is not "1 files · Mixed Content Folder". Say what kind of file
    # it is and where it sits, because for a single-file row the folder is the
    # only thing the name does not already tell you.
    if _entity_is_single_file(entity):
        from app.models.file_grouping import kind_of
        where = os.path.dirname(entity.get("path", "")) or entity.get("path", "")
        return tr("{kind} · in {folder}", kind=kind_of(entity.get("path", "")),
                  folder=where)
    entity = as_whole(entity)
    file_count = entity.get("file_count", 0)
    folder_count = entity.get("folder_count", 0)
    parts = []
    if file_count:
        parts.append(_files_text(file_count))
    if folder_count:
        parts.append(_folders_text(folder_count))
    # Say so when the row stands for a list rather than a folder. Without this
    # "Loose archives in Downloads" looks like one indivisible thing, and the
    # per-file view — which is what a group row is for — goes unnoticed. The
    # kinds take the type label's place here: on a list of files the label
    # says "Documents Folder", which is neither.
    files = [p for p in (entity.get("removable_file_paths") or []) if p]
    if len(files) >= 2:
        breakdown = _file_type_breakdown(files)
        if breakdown:
            parts.append(breakdown)
        parts.append(tr("choose individual files"))
        return " · ".join(parts)
    # entity_type_label comes from the ENTITY_TYPES table, whose values are
    # translated — but only if someone calls tr() on them. This is the row
    # subtitle under every finding, so it was the most-repeated piece of
    # English in a translated build.
    label = entity.get("entity_type_label") or entity.get("semantic_label") or ""
    if label:
        parts.append(tr(label))
    # Roaming or Local? For app data that is the whole question, and the row
    # never answered it: the path is not on the row, and the "(Local)" hint is
    # only added when two rows happen to collide by name. Named here for the
    # three AppData containers only — "in Program Files" on 124 application
    # rows would be noise, not information.
    where = _appdata_location(entity.get("path", ""))
    if where:
        parts.append(tr("in {places}", places=tr(where)))
    return " · ".join(parts) if parts else tr("Contents not summarized")


def _row_meta_text(entity: dict) -> str:
    """The line under a name in the list: files, folders, and what they are.

    Nothing else. The rating has a column of its own, and places, savings and
    the kinds in a list of files took the room these three need. They are in
    the row's tooltip and in the panel.
    """
    if entity.get("gone"):
        return _gone_lines(entity)[0]
    from app.models.file_grouping import kind_of
    entity = as_whole(entity)
    files = int(entity.get("file_count", 0) or 0)
    folders = int(entity.get("folder_count", 0) or 0)
    listed = [p for p in (entity.get("removable_file_paths") or []) if p]
    if entity.get("entity_type") == "duplicate_group":
        copies = [loc["path"] for loc in _duplicate_locations(entity)]
        files = _duplicate_copy_count(entity)
        folders = len({os.path.dirname(_norm_path(path)).lower() for path in copies})
        kinds = {kind_of(path) for path in copies}
    elif listed:
        files = files or len(listed)
        kinds = {kind_of(path) for path in listed}
    else:
        kinds = {entity.get("kind_label") or entity.get("entity_type_label")
                 or entity.get("semantic_label") or ""}
    # Files of several kinds: the type label calls such a list a folder.
    kind = kinds.pop() if len(kinds) == 1 else entity.get("category", "")
    parts = [_files_text(files) if files else "", _folders_text(folders) if folders else "",
             tr(kind) if kind else ""]
    if entity.get("entity_type") == "duplicate_group" and not entity.get("gone"):
        # The column beside it gives one of these two without saying which. The
        # name says how many copies there are.
        parts[0] = _duplicate_sizes_text(entity)
    return " · ".join(part for part in parts if part) or tr("Contents not summarized")


def _entity_context_text(entity: dict) -> str:
    entity_type = entity.get("entity_type", "")
    if entity_type == "duplicate_group":
        return "Same content hash found in multiple locations"
    mapping = {
        "application": "Installed application files",
        "portable_app": "Portable application files",
        "installer": "Installer package",
        "installer_group": "Installer collection",
        "archive_group": "Archive collection",
        "backup_group": "Backup set",
        "duplicate_group": "Duplicate file match",
        "browser_profile": "Browser profile data",
        "database": "App or user database",
        "dev_project": "Development project",
        "dev_workspace": "Folder holding several projects",
        "dev_artifacts": "Generated development files",
        "cache_folder": "Temporary or cache data",
        "temp_folder": "Temporary files",
        "shader_cache": "Graphics cache",
        "log_folder": "Diagnostic log files",
        "protected_system": "Protected system location",
    }
    if entity_type in mapping:
        return mapping[entity_type]

    source_rule = entity.get("source_rule", "")
    if source_rule.startswith("entity detection: "):
        source_rule = source_rule.replace("entity detection: ", "")
    if source_rule and source_rule != "—":
        return source_rule.replace("_", " ").capitalize()
    return entity.get("category", "Unknown")


_APP_SMART_ACTION_TYPES = frozenset({
    "application",
    "portable_app",
    "installer",
    "installer_group",
})


def _entity_actionability(entity: dict) -> str:
    """kept | protected | uninstall | review_only | recycle for a finding dict.

    Reads the value baked in by SmartEntity.to_dict, falling back to deriving
    it from the entity type so findings restored from older saved sessions
    (which predate the field) are still gated correctly.

    "kept" outranks everything and is *not* baked in: the user can mark a path
    Keep long after the scan that produced this dict, and can unmark it just as
    easily, so it is read live from the keep list on every call.
    """
    if entity.get("gone"):
        return "missing"
    if is_kept(entity.get("path", "")):
        return "kept"
    return entity.get("actionability") or actionability_for_type(
        entity.get("entity_type", ""), normalize_risk(entity.get("risk", "Review"))
    )


def _part_reason_text(entity: dict) -> str:
    """The one line under a part's name: why it is what it is.

    A checkbox next to a name is not enough to decide on. The row carries the
    same evidence the inspector opens with, so arming something never requires
    a second click to find out what it is.
    """
    if entity.get("gone"):
        return _gone_lines(entity)[0]
    if is_kept(entity.get("path", "")):
        root = kept_root_for(entity.get("path", ""))
        leaf = keep_display_name(root)
        return (tr("You are keeping {name} — nothing inside it is offered",
                   name=leaf) if leaf else tr("You are keeping this"))
    reason = translate_reason(entity) or ""
    contains = _entity_contains_text(entity)
    if reason and contains:
        return f"{contains} · {reason}"
    return reason or contains


def _part_scale_text(entity: dict) -> str:
    """The short half of a part's subtitle: what differs from its siblings.

    Every part of one group carries the same kind and the same location — "Node
    .js Dependencies · in Local · Known directory: node_modules" four times
    down the pane — and the counts in front of it are the only words that are
    not a repeat. The full sentence is still on the row's tooltip, and it is
    said once, properly, in the inspector for whichever part is selected.

    A kept path keeps its own sentence: that one is not a repeat, and it is the
    reason the row offers no checkbox.
    """
    if entity.get("gone"):
        return _gone_lines(entity)[0]
    if is_kept(entity.get("path", "")):
        return _part_reason_text(entity)
    entity = as_whole(entity)
    file_count = int(entity.get("file_count", 0) or 0)
    folder_count = int(entity.get("folder_count", 0) or 0)
    bits = []
    if file_count:
        bits.append(_files_text(file_count))
    if folder_count:
        bits.append(_folders_text(folder_count))
    return " · ".join(bits) or _part_reason_text(entity)


def _finding_for_path(path: str, measured_bytes: int = 0):
    """Build a Finding for *path* from disk, or None if it is not there.

    "Ask AI" on a file used to look the path up in the scan's findings list and
    give up when it was missing — which is *every* file on a reopened session,
    because a large scan deliberately does not persist its 1.8M raw findings.
    Measured on a real 1,258-entity session: 79 of 79 buckets answered "This
    file is not part of the current scan results". The Files tab also lists
    files from a live folder listing, which were never findings in the first
    place.

    Nothing here needs the scan: the file is on disk, and its path, size and
    dates are the whole input to the prompt. A live object from the model is
    still preferred when there is one, so the answer lands on the instance the
    rest of the UI reads from.

    *measured_bytes* is what the Contents section already measured for a
    folder. Without it the folder's size here is ``os.stat().st_size``, which
    on NTFS is the 4 KB of its own directory entry however much is inside —
    a number the model reads as "this is empty" and says so.
    """
    if not path:
        return None
    try:
        st = os.stat(path)
    except FileNotFoundError:
        return None                     # genuinely not there
    except OSError:
        # There, but its metadata cannot be read - locked by the process using
        # it, or permission denied. Everything the prompt actually needs is the
        # path itself, so refusing here would turn "I cannot read the size" into
        # "this file does not exist", which is a different and untrue statement.
        st = None
    from app.models.finding import Finding, categorize
    name = os.path.basename(path) or path
    ext = os.path.splitext(name)[1].lower()
    is_dir = os.path.isdir(path)
    size = st.st_size if st else 0
    if is_dir:
        size = int(measured_bytes or 0)
    category, source_rule, semantic_label, confidence = categorize(
        path, name, ext, is_dir, size)
    return Finding(
        path=path, name=name, is_dir=is_dir, size_bytes=size,
        extension=ext,
        modified=st.st_mtime if st else 0.0,
        accessed=st.st_atime if st else 0.0,
        parent=os.path.dirname(path), category=category,
        source_rule=source_rule, semantic_label=semantic_label,
        owner_confidence=confidence,
    )


def _path_key(path: str) -> str:
    """Comparison form for a path: forward slashes, no trailing one, folded.

    Deliberately not _norm_path, which is the *display* form a few hundred
    lines up and keeps the case a person needs to read.
    """
    return (path or "").replace("\\", "/").rstrip("/").lower()


def _entity_facts(entity: dict) -> dict:
    """The measured scale of an entity, for the prompt. {} when unmeasured."""
    facts = {
        "size_bytes": int(entity.get("size_bytes", 0) or 0),
        "file_count": int(entity.get("file_count", 0) or 0),
        "folder_count": int(entity.get("folder_count", 0) or 0),
    }
    return facts if any(facts.values()) else {}


def _is_content_container(entity: dict) -> bool:
    """True for personal / mixed / ambiguous folders that must not be bulk-deleted."""
    return _entity_actionability(entity) == "review_only"


def _is_application_action_target(entity: dict) -> bool:
    """True when a finding should expose system-level app actions."""
    entity_type = str(entity.get("entity_type", "")).lower()
    if entity_type in _APP_SMART_ACTION_TYPES:
        return True
    if str(entity.get("category", "")).lower() == "applications":
        return True
    if any(entity.get(k) for k in ("app_version", "app_publisher", "install_date")):
        return True

    label_text = " ".join(
        str(entity.get(k, ""))
        for k in ("entity_type_label", "semantic_label", "source_rule", "why")
    ).lower()
    return any(term in label_text for term in (
        "installed application",
        "portable application",
        "application binary",
        "software package",
        "installer package",
        "installer collection",
        "package manager",
    ))


# The inspector's field labels. They reach tr() through _mk_key(), so the
# static scan over tr("literal") calls cannot see them — listed here so the
# translation-coverage test can. Every one of them stayed English in
# translated builds until they were wrapped.
INSPECTOR_FIELD_LABELS = (
    "CATEGORY:", "TYPE:", "PATH:", "SIZE:",
    "CONTAINS:", "LAST ACTIVE:", "IMPORTANCE:",
)


def _has_uninstaller(entity: dict) -> bool:
    """True when the app exposes an uninstaller that can actually be run.

    Not merely "the registry mentions one": 19 of 475 uninstall commands on a
    real machine pointed at an executable that no longer existed, so the
    button promised something Podbye could never deliver.
    """
    from app.services.uninstaller import uninstaller_is_runnable
    return uninstaller_is_runnable(entity.get("uninstall_string") or "")


def _finding_rgba(hex_color: str, alpha: int) -> str:
    color = QColor(hex_color)
    return f"rgba({color.red()}, {color.green()}, {color.blue()}, {alpha})"


def _detected_as_text(entity: dict) -> str:
    """What Podbye believes this is — the type, in the user's language.

    A single loose file says what kind of file it is rather than which bucket
    it came out of: a promoted .docx is a document, not a "Documents Folder".
    """
    if _entity_is_single_file(entity):
        from app.models.file_grouping import kind_of
        if os.path.basename(entity.get("path", "")).lower() in (
                "pagefile.sys", "swapfile.sys", "hiberfil.sys"):
            return tr("Windows system file")
        return tr(kind_of(entity.get("path", "")))
    label = (entity.get("entity_type_label") or entity.get("semantic_label")
             or entity.get("entity_type") or "")
    return tr(label) if label else tr("Unclassified")


def _detection_confidence_text(entity: dict) -> str:
    """Verified / Strong / Likely / Uncertain — the existing grading.

    SmartEntity.confidence_label already buckets confidence_score; this is the
    first place it reaches the screen on its own rather than being folded into
    a recommendation sentence.
    """
    label = (entity.get("confidence_label") or "").strip()
    return tr(label).upper() if label else ""


def _gone_lines(entity: dict) -> tuple[str, str]:
    """What the Why block says about something that is not there any more."""
    state = entity.get("gone")
    if state == LAST_COPY:
        return (tr("Only one copy is left"),
                tr("The other copies are no longer where this scan found them, "
                   "so there is no extra copy to remove."))
    if state == KEEPER_GONE:
        return (tr("The copy to keep is no longer there") if not spans_volumes(entity)
                else tr("The copies on the other drives are no longer there"),
                tr("Which copy to keep was decided when all of them were there. "
                   "Another scan decides it again from the ones that are left."))
    if state == OFFLINE:
        return (tr("This drive is not connected"),
                tr("Podbye cannot tell whether this is still there. Connect the "
                   "drive and open these results again."))
    size = entity.get("saved_size", "")
    return (tr("No longer found at this path"),
            tr("It took {size} when this scan was made. It takes up no space "
               "now, so there is nothing to remove.", size=size)
            if size and size != "—" else
            tr("It takes up no space now, so there is nothing to remove."))


def _why_lines(entity: dict) -> tuple[str, str]:
    """``(first line, second line)`` of the Why block.

    What Podbye found out, then what removing it means. Never the type, the
    verdict or the advice: the label, the badge and the line under the name have
    said those already.
    """
    if entity.get("gone"):
        return _gone_lines(entity)
    if entity.get("parts_review"):
        return tr(
            "Tools created these folders. Tick the ones you no longer "
            "need, then remove them with the button below the list."), ""
    if entity.get("entity_type") == "duplicate_group":
        return _duplicate_subtitle(entity), _duplicate_explanation(entity)
    if entity.get("is_self"):
        _status, advice, evidence, _accent = _finding_recommendation(entity)
        return evidence, advice
    what, meaning = finding_case.describe(entity)
    action = _entity_actionability(entity)
    if action == "protected":
        return (finding_case.stored_reason(entity)
                or tr("A protection rule covers this location or this kind of item.")), ""
    if (action == "recycle"
            and (entity.get("confidence_label") or "").lower() == "uncertain"):
        # Said only where the rest would read as a go-ahead. The badge line
        # says "uncertain" for the others, and their text already says to look.
        return tr("Podbye has little to go by here."), what
    return what, meaning


def _verdict_caption(entity: dict) -> str:
    """The words beside the badge: how sure Podbye is of what this is.

    Named as that, with what it goes by. "Confidence: verified" beside REVIEW
    read as being sure of the verdict.
    """
    if entity.get("gone"):
        return ""
    if entity.get("is_group"):
        counts, gone = {}, 0
        for part in entity.get("group_parts") or []:
            if part.get("gone"):
                gone += 1
                continue
            risk = normalize_risk(part.get("risk", "Review"))
            counts[risk] = counts.get(risk, 0) + 1
        said = [f"{counts[risk]} {tr(risk).lower()}"
                for risk in RISK_ORDER if risk in counts]
        return " · ".join(said + ([tr("{n} not found", n=gone)] if gone else []))
    # Kept is the user's own mark, not a verdict Podbye could be sure of. And
    # the score is about what kind of thing this is: beside Protected it read
    # "Confidence: uncertain", as if the protection were in doubt.
    if (normalize_risk(entity.get("risk", "Review")) == "Protected"
            or is_kept(entity.get("path", ""))):
        return ""
    if finding_case.not_identified(entity):
        return ""            # the line under the name says so in words
    grade = _detection_confidence_text(entity)
    if not grade:
        return ""
    return " · ".join(filter(None, (
        tr("Identified: {level}", level=grade.lower()),
        finding_case.identified_by(entity))))


def _finding_recommendation(entity: dict) -> tuple[str, str, str, str]:
    """Return (status, recommendation, evidence, accent_color)."""
    p = get_palette()
    risk = normalize_risk(entity.get("risk", "Review"))
    is_duplicate = entity.get("entity_type") == "duplicate_group"
    is_app = _is_application_action_target(entity)
    category = entity.get("category", "Unknown")
    size = as_whole(entity).get("size", "—")
    accent_safe = p.get("safe", "#7cc596")
    accent_review = p.get("review", "#d8b46a")
    accent_risk = p.get("risk", "#d68a78")
    accent_info = p.get("accent", "#7ab8d4")

    if entity.get("is_self"):
        return (
            tr("THAT'S ME"),
            # No trailing smiley: U+1F642 has no glyph in the bundled fonts or
            # in Segoe UI Symbol, so it drew as a .notdef box mid-sentence.
            tr("Recommendation: this is Podbye — the app doing the cleaning. You can "
               "remove it whenever you like, but it would be good to let it finish "
               "the job first."),
            tr("Podbye's own files: the app, your settings, and the scan history "
               "this screen is showing. Podbye will not clean itself up."),
            accent_info,
        )
    if risk == "Protected":
        return (
            tr("PROTECTED"),
            tr("Recommendation: keep this item. It is marked protected and should not be cleaned from Findings."),
            translate_reason(entity) or tr("A protection rule covers this location or this kind of item."),
            accent_risk,
        )
    if is_duplicate and in_programs(entity):
        return (
            tr("KEEP COPIES"),
            tr("Recommendation: keep every copy. Programs and builds need their own. To free space, uninstall an app you no longer use instead of deleting this file."),
            translate_reason(entity) or _duplicate_subtitle(entity),
            accent_review,
        )
    if not is_duplicate and not is_app and _is_content_container(entity):
        return (
            tr("REVIEW INSIDE"),
            tr("Recommendation: Podbye won't delete this whole folder — it holds personal or mixed content. Open it to review, or reclaim space from specific items inside (duplicates, very old large files)."),
            translate_reason(entity) or tr("Personal or mixed content — deleting everything here is rarely what you want."),
            accent_review,
        )
    if is_app:
        return (
            tr("SYSTEM-LEVEL"),
            tr("Recommendation: remove applications with their own uninstaller (Uninstall); recycle only leftover files you recognize."),
            translate_reason(entity) or tr("Application metadata or installer/package signals were detected."),
            accent_review,
        )
    if is_duplicate:
        return (
            tr("DUPLICATE"),
            tr("Recommendation: remove only obvious extra copies and keep the copy used by an app or active project."),
            _duplicate_subtitle(entity),
            accent_info,
        )
    if risk == "Safe":
        return (
            tr("LOW CONCERN"),
            tr("Recommendation: safe to move to the Recycle Bin if you do not need this cache or generated data."),
            translate_reason(entity) or tr("{category} · {size} · usually recoverable from the Recycle Bin.").format(category=tr(category), size=size),
            accent_safe,
        )
    if risk == "Optional":
        return (
            tr("OPTIONAL"),
            tr("Recommendation: clean this only if the path and contents are familiar."),
            # ``recommendation`` is legacy, rendered English prose stored in
            # old snapshots.  It is not evidence and has no template/locale
            # metadata, so reusing it here freezes a current-language UI in
            # the language of the original scan.  The canonical rule reason
            # can be rendered now; otherwise use the current UI fallback.
            translate_reason(entity) or tr("This is likely removable but may still be useful."),
            accent_info,
        )
    return (
        tr("NEEDS REVIEW"),
        tr("Recommendation: inspect the path, owner, and AI reasoning before cleanup."),
        translate_reason(entity) or tr("Podbye does not have enough confidence to mark this as safe."),
        accent_review,
    )

# Sort options for detail view
# The dropdown is built from the proxy's own key list, not a second copy of
# it. The copy that used to live here had drifted: it advertised "Safe
# cleanup" and "Last accessed", which lessThan() had no branch for, so both
# silently sorted by size and were indistinguishable from "Largest first".
SORT_OPTIONS = FindingsFilterProxy.SORT_KEYS


def get_contrast_color(bg_color_hex: str) -> str:
    """Return black or white text color based on background brightness."""
    try:
        h = bg_color_hex.lstrip('#')
        if len(h) < 6:
            return "#ffffff"
        r = int(h[0:2], 16) / 255.0
        g = int(h[2:4], 16) / 255.0
        b = int(h[4:6], 16) / 255.0
        luminance = 0.2126 * r + 0.7152 * g + 0.0722 * b
        return "#ffffff" if luminance < 0.5 else "#1a1a1a"
    except (ValueError, IndexError):
        return "#ffffff"


# ── Donut chart custom widget ─────────────────────────────────────

class DonutChartWidget(QWidget):
    """Custom QPainter donut chart — proportional sectors per category.

    Emits sector_clicked(category: str) when a sector is clicked or hovered.
    """

    sector_clicked = Signal(str)
    sector_hovered = Signal(str)   # emits category name or "" on leave

    def __init__(self, parent=None):
        super().__init__(parent)
        self._segments: list[dict] = []   # {cat, pct, color, angle_start, angle_span}
        self._category_count: int = 0     # all categories, not just the wedges
        self._total_bytes: int = 0
        self._scan_label: str = ""
        self._selected: str = ""
        self._hovered: str = ""
        self.setMinimumSize(220, 220)
        self.setMaximumSize(300, 300)
        self.setCursor(Qt.PointingHandCursor)
        self.setMouseTracking(True)

    # Above this, the remaining categories are pooled into one "Other" wedge.
    # A real scan finds 19, and the tail of that list is a fringe of sub-degree
    # slivers: unreadable, unclickable, and indistinguishable from each other.
    # The category list beside the chart still shows every one of them — the
    # donut answers "what is taking the space", not "what exists".
    MAX_SLICES = 8

    def set_data(self, sorted_cats: list[tuple], total_bytes: int, scan_label: str = ""):
        """sorted_cats: list of (category, data_dict) sorted by size desc."""
        self._total_bytes = total_bytes
        self._scan_label = scan_label
        self._segments.clear()

        cats = list(sorted_cats)
        # The real figure, not the number of wedges — pooling must not make the
        # centre under-report how many categories the scan actually found.
        self._category_count = len(cats)
        head, tail = cats[:self.MAX_SLICES], cats[self.MAX_SLICES:]

        total = sum(d["size_bytes"] for _, d in cats) or 1
        angle = 0.0

        def _add(cat, size_bytes, pct, color_key, is_other=False, pooled=0):
            nonlocal angle
            span = 360.0 * size_bytes / total
            self._segments.append({
                "cat": cat,
                "pct": pct,
                "size_bytes": size_bytes,
                # The category to resolve a colour FROM, which is not always
                # what the wedge is labelled: the pooled wedge is labelled in
                # the user's language and would never match a palette key.
                # Resolved at paint time, never cached — a cached hex survives
                # a theme switch and leaves the chart wearing the old palette.
                "color_key": color_key,
                "angle_start": angle,
                "angle_span": span,
                "is_other": is_other,
                "pooled": pooled,
            })
            angle += span

        for cat, data in head:
            _add(cat, data["size_bytes"], data.get("percentage", 0), cat)

        if tail:
            pooled_bytes = sum(d["size_bytes"] for _, d in tail)
            _add(tr("Other"), pooled_bytes,
                 sum(d.get("percentage", 0) for _, d in tail),
                 "Other", is_other=True, pooled=len(tail))
        self.update()

    # Angular separator carved between neighbouring wedges.
    GAP_DEG = 1.4
    # No wedge is drawn thinner than this, so a category with a real share
    # never vanishes entirely into its own separator.
    MIN_SPAN_DEG = 0.25

    @classmethod
    def _drawn_span(cls, angle_span: float) -> float:
        """Sweep actually painted for a wedge of *angle_span* degrees.

        The gap is carved out of the wedge, so it can never exceed it. A slice
        narrower than the gap used to yield a negative sweep, and Qt draws a
        negative sweep counter-clockwise — the sliver was painted backwards
        across its neighbours, which is the speckled band the ring showed.
        """
        gap = min(cls.GAP_DEG, angle_span * 0.4)
        return max(angle_span - gap, cls.MIN_SPAN_DEG)

    def set_selected(self, category: str):
        self._selected = category
        self.update()

    def paintEvent(self, event):
        from PySide6.QtCore import QRectF
        import math

        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)

        W, H = self.width(), self.height()
        margin = 14
        diameter = min(W, H) - margin * 2
        cx = W // 2
        cy = H // 2
        rect = QRectF(cx - diameter / 2, cy - diameter / 2, diameter, diameter)

        # Thin ring — large hole fraction keeps the chart supportive,
        # not a dominant solid disc.
        HOLE_FRAC = 0.70
        half = HOLE_FRAC / 2.0
        hole_rect = QRectF(
            cx - diameter * half,
            cy - diameter * half,
            diameter * HOLE_FRAC,
            diameter * HOLE_FRAC,
        )

        for seg in self._segments:
            a_start = seg["angle_start"]
            a_span  = seg["angle_span"]

            is_sel = seg["cat"] == self._selected
            is_hov = seg["cat"] == self._hovered

            color = QColor(_get_category_color(seg["color_key"]))
            if is_sel:
                color = color.lighter(138)
            elif is_hov:
                color = color.lighter(118)

            painter.setBrush(color)
            # Hairline separator between sectors, drawn in the panel bg.
            painter.setPen(QPen(QColor(get_palette().get("bg_deep", "#0a100c")), 1))

            # Qt: angles are 1/16th degree, start=top (90°), CCW positive.
            # We map: 0° = top, CW, so Qt angle = (90 - a_start) * 16.
            qt_start = int((90.0 - a_start) * 16)
            qt_span = int(-self._drawn_span(a_span) * 16)

            # Explode selected/hovered sector outward — restrained nudge
            draw_rect = rect
            if is_sel or is_hov:
                mid_angle_rad = math.radians(a_start + a_span / 2 - 90)
                offset = 4 if is_sel else 2
                dx = offset * math.cos(mid_angle_rad)
                dy = offset * math.sin(mid_angle_rad)
                draw_rect = QRectF(rect.x() + dx, rect.y() + dy, rect.width(), rect.height())

            painter.drawPie(draw_rect, qt_start, qt_span)

        # ── Donut hole ──────────────────────────────────────────────
        # panel_alt, not bg_deep: the donut sits inside a PanelAlt, and
        # bg_deep is far darker than that on every dark theme (#070c09 against
        # #19231c on forest), so the hole read as a black puck stuck in the
        # middle of the chart. On the light theme the two happen to be close,
        # which is why it looked right there and wrong everywhere else.
        hole_color = QColor(get_palette().get("panel_alt", "#19231c"))
        painter.setBrush(hole_color)
        painter.setPen(QPen(hole_color, 1))
        painter.drawEllipse(hole_rect)

        # ── Center text ─────────────────────────────────────────────
        # Priority: hovering > selected > default
        active = self._hovered or self._selected
        if active and self._segments:
            seg = next((s for s in self._segments if s["cat"] == active), None)
            if seg:
                label = (tr("{n} smaller categories", n=seg["pooled"])
                         if seg.get("is_other") else tr(seg["cat"]))
                self._draw_center_text(painter, cx, cy,
                    f"{seg['pct']:.1f}%",
                    label,
                    _format_size(seg["size_bytes"]),
                )
                return

        # Default: total size + category count (no percentage)
        self._draw_center_text(painter, cx, cy,
            _format_size(self._total_bytes),
            tr_count("{n} categories", self._category_count, singular="{n} category", n=self._category_count),
            self._scan_label,
        )

    def _draw_center_text(self, painter, cx, cy, line1: str, line2: str, line3: str):
        from PySide6.QtCore import QRectF, Qt as _Qt

        def _txt(text, font_family, size_px, bold, color_hex, y_offset):
            f = QFont(font_family, size_px)
            f.setBold(bold)
            painter.setFont(f)
            painter.setPen(QColor(color_hex))
            painter.drawText(
                QRectF(cx - 80, cy + y_offset - size_px, 160, size_px * 2),
                _Qt.AlignCenter | _Qt.AlignVCenter,
                text,
            )

        p = get_palette()
        _txt(line1, "JetBrains Mono", 15, True,  p.get("text",       "#c8d5c9"), -13)
        _txt(line2, "Silkscreen",      7, False, p.get("text_dim",   "#8a9b8f"),   5)
        _txt(line3, "JetBrains Mono",  8, False, p.get("text_faint", "#57685e"),  18)

    def _seg_at(self, pos) -> str:
        """Return category name for the sector under pos, or ''."""
        import math
        cx, cy = self.width() / 2, self.height() / 2
        dx, dy = pos.x() - cx, pos.y() - cy
        dist = math.sqrt(dx * dx + dy * dy)

        margin = 14
        diameter = min(self.width(), self.height()) - margin * 2
        outer_r = diameter / 2
        inner_r = outer_r * 0.70

        if dist < inner_r or dist > outer_r:
            return ""

        # Angle from top, clockwise (matches our angle_start convention)
        angle = math.degrees(math.atan2(dx, -dy)) % 360

        for seg in self._segments:
            a0 = seg["angle_start"]
            a1 = a0 + seg["angle_span"]
            if a0 <= angle < a1:
                return seg["cat"]
        return ""

    def mouseMoveEvent(self, event):
        cat = self._seg_at(event.position())
        if cat != self._hovered:
            self._hovered = cat
            self.update()
            self.sector_hovered.emit(cat)

    def leaveEvent(self, event):
        if self._hovered:
            self._hovered = ""
            self.update()
            self.sector_hovered.emit("")

    def set_hovered(self, category: str):
        """Called externally (e.g. from card hover) to highlight a segment."""
        if category != self._hovered:
            self._hovered = category
            self.update()

    def mousePressEvent(self, event):
        cat = self._seg_at(event.position())
        if not cat:
            return
        self._selected = cat
        self.update()
        # The pooled wedge stands for several categories, so there is no single
        # view to open. It still highlights and reports itself in the centre.
        if not self._is_other(cat):
            self.sector_clicked.emit(cat)

    def _is_other(self, category: str) -> bool:
        return any(s["cat"] == category and s.get("is_other") for s in self._segments)


# ── Category card for the overview list ──────────────────────────

class CategoryCardWidget(QFrame):
    """Single row in the overview category list.

    The column geometry is public because StorageOverviewWidget builds the
    header row from it — the two drifted apart once and the headers ended up
    labelling nothing.
    """

    clicked  = Signal(str)
    hovered  = Signal(str)   # emits category name or "" on leave

    MARGIN_L = 10
    MARGIN_R = 14
    SPACING  = 8
    SWATCH_W = 4
    NAME_W   = 142
    COUNT_W  = 80
    SIZE_W   = 72
    PCT_W    = 52

    def __init__(self, category: str, data: dict, parent=None):
        super().__init__(parent)
        self._category = category
        self._in_style_change = False  # re-entrancy guard
        self._is_selected = False
        self._is_hovered  = False
        self.setObjectName("CategoryCard")
        self.setCursor(Qt.PointingHandCursor)
        self.setFixedHeight(58)
        self._color = _get_category_color(category)
        self._build(category, data)
        self._apply_style()

    def _build(self, category: str, data: dict):
        row = QHBoxLayout(self)
        row.setContentsMargins(self.MARGIN_L, 0, self.MARGIN_R, 0)
        row.setSpacing(self.SPACING)

        # Color swatch
        swatch = QFrame()
        swatch.setFixedSize(self.SWATCH_W, 34)
        swatch.setStyleSheet(f"background: {self._color}; border: none; border-radius: 2px;")
        row.addWidget(swatch)

        # Category name
        name_wrap = QWidget()
        style_container(name_wrap, "background: transparent; border: none;")
        name_row = QHBoxLayout(name_wrap)
        name_row.setContentsMargins(0, 0, 0, 0)
        name_row.setSpacing(0)
        self._name_lbl = QLabel(tr(category).upper())
        self._name_lbl.setFixedWidth(self.NAME_W)
        name_row.addWidget(self._name_lbl)
        row.addWidget(name_wrap)

        row.addStretch()

        p = get_palette()

        # Item count — bare number, because the column header says ITEMS. The
        # unit used to be repeated in every cell, and untranslated with it.
        self._count_lbl = QLabel(f"{data.get('count', 0):,}")
        self._count_lbl.setFixedWidth(self.COUNT_W)
        self._count_lbl.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        row.addWidget(self._count_lbl)

        # Size
        self._size_lbl = QLabel(_format_size(data.get("size_bytes", 0)))
        self._size_lbl.setFixedWidth(self.SIZE_W)
        self._size_lbl.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        row.addWidget(self._size_lbl)

        # Percentage label
        pct = data.get("percentage")
        self._pct_lbl = QLabel("—" if pct is None else f"{pct:.1f}%")
        self._pct_lbl.setFixedWidth(self.PCT_W)
        self._pct_lbl.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        row.addWidget(self._pct_lbl)

        self._apply_label_colors(p)

    def _apply_label_colors(self, p: dict = None):
        if p is None:
            p = get_palette()
        faint = p.get("text_faint", "#57685e")
        dim   = p.get("text_dim",   "#8a9b8f")
        text  = p.get("text",       "#d6e2da")
        self._name_lbl.setStyleSheet(
            f"font-family: 'Silkscreen', 'JetBrains Mono'; font-size: 9px; letter-spacing: 1px; color: {text};"
        )
        self._count_lbl.setStyleSheet(f"font-family: 'JetBrains Mono'; font-size: 9px; color: {faint};")
        self._size_lbl.setStyleSheet(f"font-family: 'JetBrains Mono'; font-size: 10px; color: {dim};")
        self._pct_lbl.setStyleSheet(f"font-family: 'JetBrains Mono'; font-size: 11px; font-weight: bold; color: {text};")

    def set_selected(self, selected: bool):
        self._is_selected = selected
        self._apply_style()

    def set_hovered(self, hovered: bool):
        """Called externally (from donut hover) to mirror highlight."""
        if hovered != self._is_hovered:
            self._is_hovered = hovered
            self._apply_style()

    def _apply_style(self):
        p = get_palette()
        border = p.get("border", "#213028")
        hover = p.get("panel_hover", "#1d2c25")
        panel = p.get("panel", "#141d18")
        if self._is_selected:
            # The selected card is tinted and outlined in its own category
            # colour — the same value the donut segment is filled with, which
            # is what ties the two together. It was written as an eight-digit
            # hex ("#086798" + "18"), and Qt reads those as #AARRGGBB, so both
            # the tint and the outline came out as rotated channels: a colour
            # belonging to no category, on the one card meant to match a slice.
            self.setStyleSheet(
                f"QFrame#CategoryCard {{ background: {_finding_rgba(self._color, 24)}; "
                f"border: 1px solid {_finding_rgba(self._color, 136)}; "
                "border-radius: 2px; }"
            )
        elif self._is_hovered:
            self.setStyleSheet(
                f"QFrame#CategoryCard {{ background: {hover}; "
                f"border: 1px solid {p.get('border_hover', '#3a5648')}; border-radius: 2px; }}"
            )
        else:
            self.setStyleSheet(
                f"QFrame#CategoryCard {{ background: {panel}; "
                f"border: 1px solid {border}; border-radius: 2px; }}"
            )

    def enterEvent(self, event):
        self._is_hovered = True
        self._apply_style()
        self.hovered.emit(self._category)

    def leaveEvent(self, event):
        self._is_hovered = False
        self._apply_style()
        self.hovered.emit("")

    def changeEvent(self, event):
        from PySide6.QtCore import QEvent
        if event.type() == QEvent.StyleChange and not self._in_style_change:
            self._in_style_change = True
            try:
                self._color = _get_category_color(self._category)
                self._apply_style()
                self._apply_label_colors()
            finally:
                self._in_style_change = False
        super().changeEvent(event)

    def mousePressEvent(self, event):
        self.clicked.emit(self._category)


# ── Storage Overview Widget (donut + card list) ───────────────────

class StorageOverviewWidget(QFrame):
    """Donut chart + synchronized category card list.

    Left: DonutChartWidget — proportional sectors
    Right: Scrollable list of CategoryCardWidgets

    Clicking either a sector or a card:
      1. highlights both the sector and the card
      2. calls on_category_click(category)
    """

    browse_by_folder = Signal()

    def __init__(self, parent=None, on_category_click: Callable = None):
        super().__init__(parent)
        self.on_category_click = on_category_click
        self._cards: dict[str, CategoryCardWidget] = {}
        self._selected: str = ""
        self._sorted_cats: list = []
        self._total_bytes: int = 0
        self._in_style_change = False
        self.setObjectName("StorageOverviewRoot")
        self.setFrameShape(QFrame.NoFrame)
        self._build_ui()

    def _build_ui(self):
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(10)

        # ── Header ──────────────────────────────────────────────────
        header = QHBoxLayout()
        title = QLabel(tr("STORAGE OVERVIEW"))
        apply_tactical_label(title, font_size=12, letter_spacing=3)
        header.addWidget(title)
        self._total_lbl = QLabel(tr("// analyzing..."))
        self._total_lbl.setObjectName("Muted")
        self._total_lbl.setStyleSheet("font-family: 'JetBrains Mono'; font-size: 10px;")
        header.addWidget(self._total_lbl)
        header.addStretch()

        # The way out when a category is wrong: browse by location instead.
        self._btn_by_folder = QPushButton(tr("Browse by folder"))
        self._btn_by_folder.setObjectName("Subtle")
        self._btn_by_folder.setStyleSheet("font-size: 11px; padding: 6px 12px;")
        self._btn_by_folder.setCursor(Qt.PointingHandCursor)
        self._btn_by_folder.setToolTip(
            tr("See everything by where it lives on disk, not by what Podbye "
               "thinks it is."))
        self._btn_by_folder.clicked.connect(
            lambda: self.browse_by_folder.emit())
        header.addWidget(self._btn_by_folder)
        outer.addLayout(header)

        # ── Body: category list LEFT (primary), summary RIGHT ────────
        body = QHBoxLayout()
        body.setSpacing(14)
        body.setAlignment(Qt.AlignTop)

        # LEFT — category list panel (primary operational surface)
        self._list_panel = QFrame()
        self._list_panel.setObjectName("PanelAlt")
        self._list_panel.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        list_outer = QVBoxLayout(self._list_panel)
        list_outer.setContentsMargins(0, 0, 0, 0)
        list_outer.setSpacing(0)

        # The header must mirror CategoryCardWidget._build exactly, or it
        # labels nothing: the cards push their figures right with a stretch
        # after the name, while this row used to pack every header hard left
        # and end with the stretch — so CATEGORY/ITEMS/SIZE/% sat bunched on
        # the left edge with the columns they name a thousand pixels away.
        list_hdr = QHBoxLayout()
        list_hdr.setContentsMargins(CategoryCardWidget.MARGIN_L, 10,
                                    CategoryCardWidget.MARGIN_R, 8)
        list_hdr.setSpacing(CategoryCardWidget.SPACING)
        # swatch column + the gap that follows it
        list_hdr.addSpacing(CategoryCardWidget.SWATCH_W)
        self._hdr_labels = []
        columns = [
            (tr("CATEGORY"), CategoryCardWidget.NAME_W, Qt.AlignLeft),
            (tr("ITEMS"),    CategoryCardWidget.COUNT_W, Qt.AlignRight),
            (tr("SIZE"),     CategoryCardWidget.SIZE_W,  Qt.AlignRight),
            ("%",            CategoryCardWidget.PCT_W,   Qt.AlignRight),
        ]
        for idx, (txt, w, align) in enumerate(columns):
            h = QLabel(txt)
            h.setFixedWidth(w)
            h.setAlignment(align | Qt.AlignVCenter)
            list_hdr.addWidget(h)
            self._hdr_labels.append(h)
            if idx == 0:
                list_hdr.addStretch()   # same place the cards put theirs
        list_outer.addLayout(list_hdr)

        self._list_sep = QFrame()
        self._list_sep.setFrameShape(QFrame.HLine)
        list_outer.addWidget(self._list_sep)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        scroll.setFrameShape(QFrame.NoFrame)

        self._cards_container = QWidget()
        self._cards_layout = QVBoxLayout(self._cards_container)
        self._cards_layout.setContentsMargins(0, 0, 0, 0)
        self._cards_layout.setSpacing(0)
        self._cards_layout.addStretch()

        scroll.setWidget(self._cards_container)
        list_outer.addWidget(scroll, 1)
        body.addWidget(self._list_panel, stretch=1)

        # RIGHT — storage summary: donut as a supporting visual + metrics
        self._summary_panel = QFrame()
        self._summary_panel.setObjectName("PanelAlt")
        self._summary_panel.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Maximum)
        self._summary_panel.setMinimumWidth(300)
        self._summary_panel.setMaximumWidth(340)
        sp = QVBoxLayout(self._summary_panel)
        sp.setContentsMargins(16, 14, 16, 16)
        sp.setSpacing(10)

        self._summary_hdr = QLabel(tr("SUMMARY"))
        sp.addWidget(self._summary_hdr)

        self._metric_keys: list = []
        self._metric_rows: dict = {}
        for key, label in [
            ("total", tr("TOTAL SIZE")),
            ("top",   tr("TOP CATEGORY")),
            ("count", tr("CATEGORIES")),
        ]:
            row = QHBoxLayout()
            row.setSpacing(8)
            # The summary panel is capped at 340px, and the value is the
            # payload — TOP CATEGORY carries a name plus a size. So the
            # eyebrow yields (elides) and the value keeps its natural width;
            # sharing the squeeze cut "Applications · 12.0 GB" in French.
            k = ElidedLabel(label)
            row.addWidget(k, stretch=1)
            v = QLabel("—")
            v.setStyleSheet("font-family: 'JetBrains Mono'; font-size: 12px;")
            v.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
            v.setSizePolicy(QSizePolicy.Minimum, QSizePolicy.Preferred)
            row.addWidget(v)
            sp.addLayout(row)
            self._metric_keys.append(k)
            self._metric_rows[key] = v

        self._summary_sep = QFrame()
        self._summary_sep.setFrameShape(QFrame.HLine)
        sp.addWidget(self._summary_sep)

        self._donut = DonutChartWidget()
        self._donut.setFixedSize(248, 248)
        self._donut.sector_clicked.connect(self._on_sector_click)
        self._donut.sector_hovered.connect(self._on_sector_hover)
        sp.addWidget(self._donut, alignment=Qt.AlignCenter)

        body.addWidget(self._summary_panel, 0, Qt.AlignTop)

        outer.addLayout(body, stretch=1)
        self._apply_panel_colors()

    def _apply_panel_colors(self):
        p = get_palette()
        bg    = p.get("panel_alt", "#18241e")
        brd   = p.get("border",  "#213028")
        faint = p.get("text_faint", "#57685e")
        panel_qss = f"QFrame#PanelAlt {{ background: {bg}; border: 1px solid {brd}; }}"
        self._summary_panel.setStyleSheet(panel_qss)
        self._list_panel.setStyleSheet(panel_qss)
        hdr_style = f"font-family: 'Silkscreen', 'JetBrains Mono'; font-size: 7px; letter-spacing: 1px; color: {p.get('text_dim', '#8a9b8f')};"
        for lbl in self._hdr_labels:
            lbl.setStyleSheet(hdr_style)
        self._list_sep.setStyleSheet(f"background: {brd}; max-height: 1px; border: none;")
        self._summary_sep.setStyleSheet(f"background: {brd}; max-height: 1px; border: none;")
        self._summary_hdr.setStyleSheet(
            f"font-family: 'Silkscreen', 'JetBrains Mono'; font-size: 8px; letter-spacing: 2px; color: {faint};"
        )
        for idx, k in enumerate(self._metric_keys):
            k.setStyleSheet(
                f"font-family: 'Silkscreen', 'JetBrains Mono'; font-size: {9 if idx == 0 else 8}px; "
                f"letter-spacing: {2 if idx == 0 else 1}px; color: {faint};"
            )
        if "total" in self._metric_rows:
            self._metric_rows["total"].setStyleSheet(
                f"font-family: 'JetBrains Mono'; font-size: 28px; font-weight: bold; color: {p.get('text', '#d6e2da')};"
            )
        if "top" in self._metric_rows:
            self._metric_rows["top"].setStyleSheet(
                f"font-family: 'JetBrains Mono'; font-size: 13px; color: {p.get('text_dim', '#8a9b8f')};"
            )
        if "count" in self._metric_rows:
            self._metric_rows["count"].setStyleSheet(
                f"font-family: 'JetBrains Mono'; font-size: 13px; color: {p.get('text_dim', '#8a9b8f')};"
            )

    def changeEvent(self, event):
        from PySide6.QtCore import QEvent
        if event.type() == QEvent.StyleChange:
            self._apply_panel_colors()
        super().changeEvent(event)

    # ── public API ────────────────────────────────────────────────

    def update_categories(self, category_data: dict):
        """Rebuild from fresh category data dict."""
        # Duplicate groups are a second view of files already counted by
        # storage category. Keep their card available without adding a share.
        storage = [(cat, data) for cat, data in category_data.items()
                   if cat != "Duplicates" and data["size_bytes"] > 0]
        total_bytes = sum(data["size_bytes"] for _, data in storage)
        self._total_bytes = total_bytes
        self._total_lbl.setText(tr("// {size} total", size=_format_size(total_bytes)))

        sorted_cats = [
            (category, dict(data, percentage=100.0 * data["size_bytes"] / total_bytes))
            for category, data in storage
        ]
        sorted_cats.sort(key=lambda x: x[1]["size_bytes"], reverse=True)
        self._sorted_cats = sorted_cats

        # Cap to MAX_BLOCKS same as map view
        if len(sorted_cats) > MAX_BLOCKS:
            other_size  = sum(d["size_bytes"]        for _, d in sorted_cats[MAX_BLOCKS - 1:])
            other_count = sum(d["count"]             for _, d in sorted_cats[MAX_BLOCKS - 1:])
            other_recl  = sum(d.get("reclaimable_bytes", 0) for _, d in sorted_cats[MAX_BLOCKS - 1:])
            sorted_cats = sorted_cats[:MAX_BLOCKS - 1]
            sorted_cats.append(("Other", {
                "size_bytes": other_size, "reclaimable_bytes": other_recl,
                "count": other_count, "ai_analyzed": 0, "ai_pending": 0, "ai_failed": 0,
                "percentage": 100.0 * other_size / total_bytes,
            }))

        # Build scan label from first non-empty scan path
        scan_label = ""
        if self._donut.parent():
            scan_label = ""  # can be extended later

        self._donut.set_data(sorted_cats, total_bytes, scan_label)
        duplicates = category_data.get("Duplicates")
        cards = sorted_cats + [("Duplicates", duplicates)] if duplicates else sorted_cats
        self._rebuild_cards(cards)
        self._update_summary_metrics(sorted_cats, total_bytes)

    def _update_summary_metrics(self, sorted_cats: list, total_bytes: int):
        """Refresh the right-panel summary metrics."""
        self._metric_rows["total"].setText(_format_size(total_bytes))
        if sorted_cats:
            top_cat, top_data = sorted_cats[0]
            self._metric_rows["top"].setText(
                f"{tr(top_cat)} · {_format_size(top_data['size_bytes'])}"
            )
        else:
            self._metric_rows["top"].setText("—")
        self._metric_rows["count"].setText(str(len(sorted_cats)))

    def update_skipped(self, entries: list[dict]):
        pass   # overview doesn't show protected block separately

    def mark_viewed(self, category: str):
        pass

    # ── internal ─────────────────────────────────────────────────

    def _rebuild_cards(self, sorted_cats: list):
        # Drop every old card. hide() before deleteLater() is what matters:
        # removeWidget() only takes the card out of the layout, and the widget
        # stays a visible child of the container — parked at its pre-layout
        # 100x58 default in the top-left corner, painting over the new list
        # until the event loop gets round to the deferred delete. Hiding and
        # not unparenting, because setParent(None) promotes the widget to a
        # top-level window and those surface as blank frames over the app.
        self._cards.clear()
        while self._cards_layout.count():
            item = self._cards_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.hide()
                widget.deleteLater()

        for cat, data in sorted_cats:
            card = CategoryCardWidget(cat, data, parent=self._cards_container)
            card.clicked.connect(self._on_card_click)
            card.hovered.connect(self._on_card_hover)
            self._cards_layout.addWidget(card)
            self._cards[cat] = card

        self._cards_layout.addStretch()

        # Restore selection highlight
        if self._selected in self._cards:
            self._cards[self._selected].set_selected(True)

    def _on_sector_click(self, category: str):
        self._set_selected(category)
        if self.on_category_click:
            self.on_category_click(category)

    def _on_sector_hover(self, category: str):
        """Donut hover → highlight matching card."""
        for cat, card in self._cards.items():
            card.set_hovered(cat == category and bool(category))

    def _on_card_hover(self, category: str):
        """Card hover → highlight matching donut segment."""
        self._donut.set_hovered(category)

    def _on_card_click(self, category: str):
        self._set_selected(category)
        if self.on_category_click:
            self.on_category_click(category)

    def _set_selected(self, category: str):
        if self._selected and self._selected in self._cards:
            self._cards[self._selected].set_selected(False)
        self._selected = category
        self._donut.set_selected(category)
        if category in self._cards:
            self._cards[category].set_selected(True)




# Contents walks in flight. A QThread needs a live Python reference and no
# widget parent; see _start_contents_walk.
_LIVE_CONTENT_WALKS: list = []


def begin_contents_shutdown(window):
    # Include hidden inspectors awaiting deferred deletion after a shell rebuild.
    for panel in window.findChildren(_PreallocDetailPanel):
        panel._contents_shutting_down = True


def drain_contents_walks():
    """Keep every parentless walk alive until its native thread has returned."""
    workers = tuple(_LIVE_CONTENT_WALKS)
    for worker in workers:
        worker.cancel()
    for worker in workers:
        while not worker.wait(50):
            QApplication.processEvents()


class ContentsWalkWorker(QThread):
    """Measures what is inside a folder, off the UI thread.

    Measured on the reporting machine: the median entity takes 2 ms, the 90th
    percentile 338 ms, and Steam's 40,349 files ~640 ms. So this cannot run on
    the UI thread, and it cannot run without a budget \u2014 E:/My Projects does not
    finish at all. It stops on request too, because the user clicks through
    rows faster than the biggest of them can be measured.
    """

    measured = Signal(object, str, object)  # worker, path, Contents

    def __init__(self, path: str, file_paths=None, exclude=None,
                 budget_ms: int = 0):
        super().__init__()
        self._path = path
        self._file_paths = list(file_paths or [])
        # Nested findings are owned by their own rows and stay put, so the
        # section must not measure them into this one's total.
        self._exclude = list(exclude or [])
        # 0 keeps entity_contents' own default — the budget the list is tuned
        # for. Only the inspector's second look raises it, and only for the
        # one folder the user is actually reading.
        self._budget_ms = int(budget_ms or 0)
        self._stop = False

    def cancel(self):
        self._stop = True

    def run(self):
        from app.models.entity_contents import measure_files, walk_contents
        try:
            if self._file_paths:
                contents = measure_files(self._file_paths,
                                         should_stop=lambda: self._stop)
            else:
                kwargs = {"should_stop": lambda: self._stop,
                          "exclude": self._exclude}
                if self._budget_ms:
                    kwargs["budget_ms"] = self._budget_ms
                contents = walk_contents(self._path, **kwargs)
        except Exception:
            return
        if not self._stop:
            self.measured.emit(self, self._path, contents)


class ContentRowWidget(QFrame):
    """One line of the contents section: a name, a size, sometimes a box.

    The box appears only for a collection of independently removable files.
    For the components of one indivisible folder there is nothing to tick \u2014
    they go when it goes, and offering a checkbox would say otherwise.
    """

    toggled = Signal(str, bool)         # path, checked
    clicked = Signal(str)               # item key — drilling in, nothing else
    ask_requested = Signal(str)         # path — the AI, and only on request

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("ContentRow")
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        row = QHBoxLayout(self)
        row.setContentsMargins(2, 1, 2, 1)
        row.setSpacing(8)

        self._check = _FindingSelectionCheckBox()
        self._check.clicked.connect(
            lambda checked: self.toggled.emit(self._path, checked))
        row.addWidget(self._check, alignment=Qt.AlignVCenter)

        self._name = ElidedLabel("")
        self._name.setStyleSheet("font-size: 12px;")
        row.addWidget(self._name, stretch=1)

        self._size = QLabel("")
        self._size.setStyleSheet(
            "font-family: 'JetBrains Mono'; font-size: 11px;")
        self._size.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self._size.setMinimumWidth(72)
        row.addWidget(self._size)

        # Only an item gets this. A row that opens something has to look
        # different from a row that merely lists something, or the first
        # click is an accident.
        self._chevron = QLabel("›")
        self._chevron.setStyleSheet("font-size: 13px;")
        self._chevron.setFixedWidth(10)
        self._chevron.setVisible(False)

        # Clicking a row used to run the model, on a row drawn with an arrow
        # cursor, no chevron and a tooltip that only named the path — the file
        # already had the whole vocabulary for "this is clickable" and withheld
        # every part of it in the one case where the click did something
        # surprising. The action is a button now, and the row is inert.
        #
        # A button on every row at rest is what the previous design rejected,
        # and rightly: it made the list loud. Revealed on hover and on keyboard
        # focus, it is quiet at rest and present when reached for.
        self._btn_ask = QPushButton(tr("Ask AI"))
        self._btn_ask.setCursor(Qt.PointingHandCursor)
        self._btn_ask.setVisible(False)
        self._btn_ask.clicked.connect(self._on_ask_clicked)
        # Keeps its space while hidden, so a row does not reflow under the
        # pointer as it arrives.
        policy = self._btn_ask.sizePolicy()
        policy.setRetainSizeWhenHidden(True)
        self._btn_ask.setSizePolicy(policy)
        # The action lives in a slot of its own, and the slot is a fixed width
        # the row keeps whatever state it is in. "View result" is six
        # characters wider than "Ask AI", so a button that sized itself dragged
        # the size column left the moment a row acquired an answer — the one
        # column a person reads down was the one that would not stay still.
        # Reserved from the widest label rather than a guessed constant, so it
        # survives translation and a font change.
        self._btn_ask.setStyleSheet(ask_ai_button_qss())
        self._action_slot = QWidget()
        self._action_slot.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Preferred)
        slot = QHBoxLayout(self._action_slot)
        slot.setContentsMargins(0, 0, 0, 0)
        slot.setSpacing(0)
        slot.addStretch()
        slot.addWidget(self._chevron, alignment=Qt.AlignVCenter)
        slot.addWidget(self._btn_ask, alignment=Qt.AlignVCenter)
        row.addWidget(self._action_slot)

        # Reachable without a pointer: a hover-only affordance is a different
        # kind of hidden.
        self.setFocusPolicy(Qt.StrongFocus)

        self._path = self._key = ""
        self._drillable = False
        self._askable = False
        self._offers_ask = True
        self._analysed = False
        self._reserve_action_slot(drillable=False)

    # Every label the slot has to be able to hold without moving anything.
    # Both states of the same button, so the widest of them is the width.
    def _action_labels(self) -> tuple:
        return (tr("Ask AI"), tr("View result"))

    def _reserve_action_slot(self, *, drillable: bool):
        """Fix the slot to the widest thing this row could put in it.

        Measured through the button's own sizeHint, with its stylesheet already
        applied, because the padding in that stylesheet is most of the width.

        A drillable row reserves only its chevron: the two kinds never share a
        list — a section is items or it is contents — so the column still lines
        up down the section, and a list of items keeps its width for names.
        """
        if drillable or not self._offers_ask:
            self._action_slot.setFixedWidth(self._chevron.width())
            return
        restore = self._btn_ask.text()
        widest = 0
        for label in self._action_labels():
            self._btn_ask.setText(label)
            widest = max(widest, self._btn_ask.sizeHint().width())
        self._btn_ask.setText(restore)
        self._action_slot.setFixedWidth(widest)

    def bind(self, content_row, *, selectable: bool, checked: bool = False,
             provisional: bool = False, drillable: bool = False,
             analysed: bool = False, indent: int = 0, strong: bool = False,
             askable: bool = True):
        """*askable* False drops the row's own Ask AI: the inspector has one
        Ask AI, in the Why block. *indent* nests this row under the one above; *strong* marks the
        root — the finding the whole section is about, which reads as a
        heading with a size rather than as one more child."""
        from app.models.finding import _format_size
        self._path = content_row.path
        self._key = content_row.key
        label = content_row.label or tr("Other data")
        self._name.setText(f"{label} · {content_row.note}" if content_row.note
                           else label)
        self._name.setToolTip(content_row.path or label)
        self._size.setText("" if provisional and not content_row.size_bytes
                           else _format_size(content_row.size_bytes))
        self._check.setVisible(selectable)
        self._check.blockSignals(True)
        self._check.setChecked(bool(checked))
        self._check.blockSignals(False)
        self._drillable = bool(drillable)
        self._offers_ask = bool(askable)
        self._reserve_action_slot(drillable=self._drillable)
        # Exactly one of the two: a row either navigates or offers the model.
        # Reusing the chevron for both would put two rows side by side that
        # look identical and do entirely different things.
        self._askable = (bool(content_row.path) and not self._drillable
                         and self._offers_ask)
        self._chevron.setVisible(self._drillable)
        self.setCursor(Qt.PointingHandCursor if self._drillable
                       else Qt.ArrowCursor)
        self._btn_ask.setVisible(False)
        ask_policy = self._btn_ask.sizePolicy()
        # Space is held open only where the button can appear, so a list of
        # drillable items keeps its full width for names.
        ask_policy.setRetainSizeWhenHidden(self._askable)
        self._btn_ask.setSizePolicy(ask_policy)
        self._analysed = bool(analysed)
        if self._askable:
            # A row that has already been explained is not offering to spend a
            # model run - it is offering to show the answer it has. Saying
            # "Ask AI" there invites the user to pay twice for the same text.
            self._btn_ask.setText(tr("View result") if self._analysed
                                  else tr("Ask AI"))
            self._btn_ask.setToolTip(
                tr("Show the saved explanation for {name}", name=label)
                if self._analysed else
                tr("Ask the local AI what {name} is", name=label))
        if self._drillable:
            self._name.setToolTip(
                tr("Inspect {name}", name=label) + "\n" + (content_row.path or ""))
        self._indent = int(indent)
        self._strong = bool(strong)
        self.apply_style(named=content_row.named)

    def apply_style(self, named: bool = False):
        p = get_palette()
        indent = getattr(self, "_indent", 0)
        strong = getattr(self, "_strong", False)
        if not restyle_needed(self, (bool(named), self._drillable, id(p),
                                     indent, strong)):
            return
        # The eye should read ACTION -> OBJECT + TOTAL -> WHAT IS INSIDE IT.
        # The root gets a little more air and a hairline under it, so the rows
        # beneath read as *its* contents rather than its peers; the children
        # are indented and a step quieter. Weight, spacing and one rule do the
        # work — a second accent colour or a filled box here would compete
        # with the button directly below.
        row_layout = self.layout()
        if row_layout is not None:
            row_layout.setContentsMargins(2 + indent * 18, 5 if strong else 1,
                                          2, 5 if strong else 1)
        colour = p.get("text" if (named or strong) else "text_dim", "#d6e2da")
        weight = "600" if strong else "normal"
        self._name.setStyleSheet(
            f"font-size: {13 if strong else 12}px; font-weight: {weight}; "
            f"color: {colour};")
        self._chevron.setStyleSheet(
            f"font-size: 13px; color: {p.get('text_faint', '#57685e')};")
        self._size.setStyleSheet(
            f"font-family: 'JetBrains Mono'; font-size: {12 if strong else 11}px; "
            f"font-weight: {weight}; "
            f"color: {colour if strong else p.get('text_dim', '#8a9b8f')};")
        # The same button the Entity inspector and Startups use, so the action
        # is recognisable as the one action it is wherever it appears.
        self._btn_ask.setStyleSheet(ask_ai_button_qss())
        # Padding, font and language all live in what was just applied, and all
        # three decide how wide the slot has to be.
        self._reserve_action_slot(drillable=self._drillable)
        if strong:
            self.setStyleSheet(
                "QFrame#ContentRow { background: transparent; border: none; "
                f"border-bottom: 1px solid {p.get('border', '#213028')}; }}")
        else:
            self.setStyleSheet("QFrame#ContentRow { background: transparent; "
                               "border: none; }")

    def _reveal_action(self, shown: bool):
        self._btn_ask.setVisible(bool(shown) and self._askable)

    def showEvent(self, event):
        # Re-asserted here because setVisible(False) on a child does not
        # survive the parent's show(): Qt shows the children with it, and the
        # button would arrive already on screen on every row.
        super().showEvent(event)
        self._reveal_action(self.underMouse() or self.hasFocus())

    def enterEvent(self, event):
        self._reveal_action(True)
        super().enterEvent(event)

    def leaveEvent(self, event):
        # Keyboard focus outranks the pointer leaving: someone who tabbed here
        # must not lose the control by brushing past it with the mouse.
        self._reveal_action(self.hasFocus() or self._btn_ask.hasFocus())
        super().leaveEvent(event)

    def focusInEvent(self, event):
        self._reveal_action(True)
        super().focusInEvent(event)

    def focusOutEvent(self, event):
        self._reveal_action(self.underMouse() or self._btn_ask.hasFocus())
        super().focusOutEvent(event)

    def keyPressEvent(self, event):
        # Enter does whatever the row offers, so the keyboard path matches
        # what the pointer sees.
        if event.key() in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Space):
            if self._drillable and self._key:
                self.clicked.emit(self._key)
                return
            if self._askable:
                self._on_ask_clicked()
                return
        super().keyPressEvent(event)

    def _on_ask_clicked(self):
        # Guarded, not merely hidden: a drillable row never shows this button,
        # and a row that navigates must not also be able to start a model run.
        if self._path and self._askable:
            self.ask_requested.emit(self._path)

    def mousePressEvent(self, event):
        # Only navigation. Running a model is the button's job now.
        if event.button() == Qt.LeftButton and self._key and self._drillable:
            self.clicked.emit(self._key)
        super().mousePressEvent(event)


class _PreallocDetailPanel(QWidget):
    """Pre-allocated detail panel — all widgets built once, updated in place.

    Avoids the ~15-20 widget create/destroy cycle that happened on every row
    click in the old _clear_detail_panel() + _build_detail_content() approach.
    """

    part_clicked = Signal(int)          # source row — open that part
    part_toggled = Signal(int, bool)    # source row, checked — arm it
    parts_select_all = Signal()
    file_selection_changed = Signal(object, object)  # entity, explicit file paths

    # How many parts the section draws before folding the rest away. More than
    # CONTENTS shows, because each of these is an armable decision rather than
    # a line of evidence.
    # Few enough that the button under them is on screen at the usual height.
    _PART_ROWS_SHOWN = 5

    # Never let the key column swallow the panel, however long a translation
    # gets — the value is what the user came to read.
    _KEY_COLUMN_MAX = 190

    def showEvent(self, event):
        super().showEvent(event)
        self._sync_key_column()

    def changeEvent(self, event):
        from PySide6.QtCore import QEvent as _QEvent
        super().changeEvent(event)
        if event.type() in (_QEvent.StyleChange, _QEvent.FontChange,
                            _QEvent.LanguageChange):
            self._sync_key_column()

    def _sync_key_column(self):
        """No-op since the property table went.

        Kept because showEvent and changeEvent call it, and because the
        problem it solved will come back the moment anything reintroduces a
        two-column label layout: "LAST ACTIVE:" becomes
        "ОСТАННЯ АКТИВНІСТЬ:" and wants 135px against a hard-coded 88.
        """
        return

    def __init__(
        self,
        open_cb: Callable,
        copy_cb: Callable,
        recycle_cb: Callable | None = None,
        uninstall_cb: Callable | None = None,
        ask_ai_cb: Callable | None = None,
        ask_ai_file_cb: Callable | None = None,
        analysed_cb: Callable | None = None,
        keep_cb: Callable | None = None,
        arm_cb: Callable | None = None,
        entities_cb: Callable | None = None,
        drill_cb: Callable | None = None,
        back_cb: Callable | None = None,
        review_parts_cb: Callable | None = None,
        recycle_parts_cb: Callable | None = None,
        windows_apps_cb: Callable | None = None,
        open_bin_cb: Callable | None = None,
        whole_scan_cb: Callable | None = None,
        blocked_cb: Callable | None = None,
        parent=None,
        compact: bool = False,
    ):
        super().__init__(parent)
        self._open_cb = open_cb
        self._copy_cb = copy_cb
        self._recycle_cb = recycle_cb
        self._uninstall_cb = uninstall_cb
        self._ask_ai_cb = ask_ai_cb
        self._ask_ai_file_cb = ask_ai_file_cb
        # "Has this path already been explained?" - the row needs it to know
        # whether its button offers a model run or the answer from the last one.
        self._analysed_cb = analysed_cb
        self._keep_cb = keep_cb
        self._arm_cb = arm_cb
        self._entities_cb = entities_cb
        self._drill_cb = drill_cb
        self._back_cb = back_cb
        # Opens a project's generated parts; removes nothing.
        self._review_parts_cb = review_parts_cb
        # Recycles a list of parts, after the usual confirmation.
        self._recycle_parts_cb = recycle_parts_cb
        # Opens Windows' own list of installed apps.
        self._windows_apps_cb = windows_apps_cb
        self._open_bin_cb = open_bin_cb
        # Every finding of the scan, not only those of the open category.
        self._whole_scan_cb = whole_scan_cb
        # "" when these results may be cleaned from, else one line saying why not.
        self._blocked_cb = blocked_cb
        self._compact = compact
        self._primary = ""
        self._stance = AGREES
        self._generated: list = []
        self._bin_outlook = BinOutlook()
        self._for_good = False      # only permanent deletion could remove this
        self._current_path: str = ""
        self._current_entity: dict = {}
        self._current_signature: tuple = ()
        # (path, bytes) once a folder measured far below what the scan found.
        self._there_now = ("", 0)
        self._current_risk: str = "Review"
        self._current_recommendation: str = ""
        # Contents state: what was measured, whether the tail is unfolded,
        # which files of a collection are ticked, and the walk in flight.
        self._contents = None
        self._contents_pages = self._contents_hidden = 0
        self._checked_files: set = set()
        self._file_selection_active = False
        self._contents_worker = None
        # Per-selection state for the inspector's one deeper walk.
        self._contents_inputs_seen: tuple = ()
        self._deep_walk_for = ""
        self._contents_shutting_down = False
        self._measuring_more = False
        # Two lists, what goes and what stays: the one listing that is itself
        # the result of the action.
        self._shows_split = False
        self._contents_file_paths: list = []
        self._contents_exclude: list = []
        self._activity_lbl_text = ""

        # One page. There used to be a second tab holding the file list, which
        # meant the contents of a 160 GB folder sat one click away from a
        # delete button — and a click nobody makes is a click that does not
        # happen. Everything the decision needs is on this page, in the order
        # the decision needs it: what is this, what will go, what happens.
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        self._info_page = QWidget()
        outer.addWidget(self._info_page)
        root = QVBoxLayout(self._info_page)
        root.setContentsMargins(*PANEL_MARGINS)
        root.setSpacing(BLOCK_GAP)

        # ── Identity ───────────────────────────────────────
        # Four lines instead of a seven-row CATEGORY:/TYPE:/PATH:/SIZE: table.
        # The table gave every field the same weight and repeated the column
        # heading on each row; a person reading it wants the name, then what
        # kind of thing it is, then where, then how big.
        # Where you are, when you have drilled into something. Hidden at the
        # top level, which is almost always.
        self._crumb_btn = QPushButton("")
        self._crumb_btn.setCursor(Qt.PointingHandCursor)
        self._crumb_btn.clicked.connect(self._on_crumb_clicked)
        self._crumb_btn.setVisible(False)
        root.addWidget(self._crumb_btn, alignment=Qt.AlignLeft)

        hdr = QHBoxLayout()
        hdr.setSpacing(10)
        # Only for something with no row of its own in the list on the left: a
        # part, or an item opened from inside another. Everything else is
        # ticked on its row. See RightSidebar.populate.
        self._tickable = False
        self._check_btn = _FindingSelectionCheckBox()
        self._check_btn.clicked.connect(self._on_arm_clicked)
        self._check_btn.setToolTip(tr("Include this in the cleanup selection"))
        hdr.addWidget(self._check_btn, alignment=Qt.AlignVCenter)

        # Elided, not wrapped. A wrapping QLabel reports its longest
        # unbreakable word as its *minimum* width, and an entity name is often
        # one token — "OneDrive Startup Task-S-1-5-21-1111111111-…" asks for
        # 405px. The panel's minimum went to 567px inside a 533px viewport with
        # horizontal scrolling off, so every line in the inspector was cut at
        # the right edge. Elided in the middle keeps the head and the tail,
        # which is what identifies these names, and the whole string is on the
        # tooltip.
        self._name_lbl = ElidedLabel("", mode=Qt.ElideMiddle)
        hdr.addWidget(self._name_lbl, stretch=1)

        facts = QVBoxLayout()
        facts.setSpacing(LINE_GAP)
        facts.addLayout(hdr)
        # What this is to the reader and what to do next, in words. The rest of
        # the panel is why. See app/models/bottom_line.py.
        self._bottom_lbl = QLabel("")
        self._bottom_lbl.setWordWrap(True)
        facts.addWidget(self._bottom_lbl)
        # The type is one small label among the facts. On a line of its own it
        # sat under "Installed software" and said the same again.
        self._facts_row = FactsRow()
        self._kind_lbl = self._facts_row.kind
        self._scale_lbl = self._facts_row.figures
        facts.addWidget(self._facts_row)
        # What a folder of several projects is made of. It wraps: cut short, the
        # part that belongs to none of them would be the one to go.
        self._split_lbl = QLabel("")
        self._split_lbl.setWordWrap(True)
        self._split_lbl.setVisible(False)
        facts.addWidget(self._split_lbl)
        # Elided in the middle so the drive and the leaf both survive; the
        # whole path is the tooltip.
        self._path_lbl = ElidedLabel("", mode=Qt.ElideMiddle)
        facts.addWidget(self._path_lbl)
        root.addLayout(facts)

        # ── Is it safe? One verdict, said once ────────────────
        # The badge is the verdict and the words beside it are how sure Podbye
        # is of what it found. They stay two things: an Uncertain detection
        # with a calm-looking badge must still read as uncertain.
        self._verdict_line = VerdictLine()
        self._risk_badge = self._verdict_line.badge
        self._rec_status_lbl = self._verdict_line.caption
        root.addWidget(self._verdict_line)

        # ── Contents ─────────────────────────────────────
        # What will actually go. Named components where Podbye has a rule for
        # them ("Installed games"), the biggest folders where it does not, and
        # one "Other" row for the tail — never the raw directory tree, and
        # never at all for something with no inside worth describing.
        self._contents_section = QFrame()
        self._contents_section.setObjectName("ContentsBlock")
        contents_l = QVBoxLayout(self._contents_section)
        contents_l.setContentsMargins(0, 0, 0, 0)
        contents_l.setSpacing(5)

        contents_hdr = QHBoxLayout()
        contents_hdr.setSpacing(8)
        self._contents_title = QLabel(tr("CONTENTS"))
        contents_hdr.addWidget(self._contents_title)
        self._contents_meta = ElidedLabel("")
        self._contents_meta.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Preferred)
        self._contents_meta.setMinimumWidth(24)
        self._contents_meta.setObjectName("Muted")
        self._contents_meta.setStyleSheet(
            "font-family: 'JetBrains Mono'; font-size: 10px;")
        contents_hdr.addWidget(self._contents_meta)
        contents_hdr.addStretch()
        # Secondary by design: the default view already answers the question,
        # and this only widens the tail.
        self._btn_contents_more = QPushButton("")
        self._btn_contents_more.setCursor(Qt.PointingHandCursor)
        self._btn_contents_more.clicked.connect(self._on_contents_more)
        self._btn_contents_more.setVisible(False)
        contents_hdr.addWidget(self._btn_contents_more)
        contents_l.addLayout(contents_hdr)

        self._contents_rows_host = QWidget()
        self._contents_rows = QVBoxLayout(self._contents_rows_host)
        self._contents_rows.setContentsMargins(0, 0, 0, 0)
        self._contents_rows.setSpacing(2)
        contents_l.addWidget(self._contents_rows_host)
        self._content_row_pool: list = []

        # The second branch of the split: what a separately listed finding
        # keeps. Built once and hidden, like everything else on this panel —
        # it appears only where something material is genuinely preserved,
        # which on a real scan is 4% of findings.
        remain_hdr = QHBoxLayout()
        remain_hdr.setContentsMargins(0, 6, 0, 0)
        remain_hdr.setSpacing(8)
        self._remain_title = QLabel("")
        remain_hdr.addWidget(self._remain_title)
        self._remain_meta = ElidedLabel("")
        self._remain_meta.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Preferred)
        self._remain_meta.setMinimumWidth(24)
        self._remain_meta.setObjectName("Muted")
        self._remain_meta.setStyleSheet(
            "font-family: 'JetBrains Mono'; font-size: 10px;")
        remain_hdr.addWidget(self._remain_meta)
        remain_hdr.addStretch()
        self._remain_hdr_host = QWidget()
        self._remain_hdr_host.setLayout(remain_hdr)
        contents_l.addWidget(self._remain_hdr_host)
        self._remain_hdr_host.setVisible(False)

        self._remain_rows_host = QWidget()
        self._remain_rows = QVBoxLayout(self._remain_rows_host)
        self._remain_rows.setContentsMargins(0, 0, 0, 0)
        self._remain_rows.setSpacing(2)
        contents_l.addWidget(self._remain_rows_host)
        self._remain_rows_host.setVisible(False)
        self._remain_row_pool: list = []

        # Said out loud, computed, and never behind a model that may not have
        # run: this is the line that stops a deletion someone would regret.
        self._consequence_lbl = QLabel("")
        self._consequence_lbl.setWordWrap(True)
        self._consequence_lbl.setStyleSheet(
            "font-family: 'JetBrains Mono'; font-size: 11px;")
        self._contents_section.setVisible(False)

        # ── Parts: what this thing is made of, each its own decision ──
        #
        # A section of the page rather than a pane beside it. The weight is
        # deliberately between the two lists it sits between: heavier than a
        # CONTENTS row, because every one of these is separately armable and
        # carries its own risk; lighter than a row in the findings list on the
        # left, because it is not a place to navigate to — it is a thing to
        # tick, or to open by clicking.
        self._parts_section = QFrame()
        self._parts_section.setObjectName("PartsBlock")
        parts_l = QVBoxLayout(self._parts_section)
        parts_l.setContentsMargins(0, 0, 0, 0)
        parts_l.setSpacing(5)

        parts_hdr = QHBoxLayout()
        parts_hdr.setSpacing(8)
        self._parts_title = QLabel(tr("PARTS"))
        parts_hdr.addWidget(self._parts_title)
        self._parts_meta = ElidedLabel("")
        self._parts_meta.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Preferred)
        self._parts_meta.setMinimumWidth(24)
        self._parts_meta.setObjectName("Muted")
        self._parts_meta.setStyleSheet(
            "font-family: 'JetBrains Mono'; font-size: 10px;")
        parts_hdr.addWidget(self._parts_meta)
        parts_hdr.addStretch()
        # Scoped, and it says its scope. The old "Select all visible" armed
        # every entity behind every collapsed header without showing it.
        self._btn_select_parts = QPushButton(tr("Select all parts"))
        self._btn_select_parts.setCursor(Qt.PointingHandCursor)
        self._btn_select_parts.clicked.connect(self.parts_select_all.emit)
        parts_hdr.addWidget(self._btn_select_parts)
        # Same tail-folding CONTENTS uses. NVIDIA Corporation has 57 parts, and
        # 57 rows between the identity and the classification would bury both.
        self._btn_parts_more = QPushButton("")
        self._btn_parts_more.setCursor(Qt.PointingHandCursor)
        self._btn_parts_more.clicked.connect(self._on_parts_more)
        self._btn_parts_more.setVisible(False)
        parts_hdr.addWidget(self._btn_parts_more)
        parts_l.addLayout(parts_hdr)

        self._parts_rows_host = QWidget()
        self._parts_rows = QVBoxLayout(self._parts_rows_host)
        self._parts_rows.setContentsMargins(0, 0, 0, 0)
        self._parts_rows.setSpacing(2)
        parts_l.addWidget(self._parts_rows_host)
        self._part_row_pool: list = []
        self._parts: list = []
        self._parts_expanded = False
        self._parts_checked_cb = None
        self._part_scope_cb = None
        self._selected_part_key = ""
        self._parts_section.setVisible(False)

        # ── Duplicate locations block ────────────────────────────────
        self._dup_section = QFrame()
        self._dup_section.setObjectName("DuplicateLocationsBlock")
        dup_l = QVBoxLayout(self._dup_section)
        dup_l.setContentsMargins(0, 0, 0, 0)
        dup_l.setSpacing(5)

        dup_hdr = QHBoxLayout()
        dup_hdr.setSpacing(8)
        self._dup_meta = QLabel()
        self._dup_meta.setStyleSheet("font-family: 'JetBrains Mono'; font-size: 11px;")
        dup_hdr.addWidget(self._dup_meta)
        dup_hdr.addStretch()
        dup_l.addLayout(dup_hdr)

        self._dup_rows = CopyRows(self._open_cb, self._copy_cb)
        dup_l.addWidget(self._dup_rows)
        self._dup_section.setVisible(False)

        # ── Contextual reasoning block (full width, below) ────────────
        # Both items in this header row can give way, each with a floor. Making
        # only one shrinkable pinned the other at its minimum: with the caption
        # fixed the badge sat permanently truncated, and with the caption on an
        # Ignored policy it lost every pixel to the row's stretch and vanished.
        # "WHY", not "AI": the first line under it is Podbye's own reason and
        # stands whether or not a model ever runs. The label beside it says who
        # wrote the longer text below.
        self._ai_title = ElidedLabel(tr("WHY"))
        self._ai_title.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Preferred)
        apply_section_header(self._ai_title)
        # Its own natural width, measured after the style is on: 94px in
        # Ukrainian, 155px in Spanish. A single hard-coded floor is either too
        # small for one language or too wide for another.
        self._ai_title.setMinimumWidth(self._ai_title.sizeHint().width())

        self._ai_frame = DetailCard()
        ai_frame_layout = self._ai_frame.body

        # Podbye's own words are always on top, signed; the AI's half follows
        # under its own heading and never replaces them.
        self._why_author = ElidedLabel(tr("Podbye's own rules, no AI"))
        self._why_author.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Preferred)
        self._why_author.setMinimumWidth(24)
        self._ai_frame.add_header(self._ai_title, self._why_author)

        self._rec_text_lbl = QLabel("")
        self._rec_text_lbl.setWordWrap(True)
        ai_frame_layout.addWidget(self._rec_text_lbl)
        self._rec_evidence_lbl = QLabel("")
        self._rec_evidence_lbl.setWordWrap(True)
        ai_frame_layout.addWidget(self._rec_evidence_lbl)

        # It shows itself when made, which without a parent is a window of its own.
        self._answers = AnswerBox(self)
        self._answers.asked.connect(self._on_ask_ai)
        self._ai_ask_btn = self._answers.button
        self._ai_state_badge = self._answers.caption
        self._ai_content_lbl = self._answers.note
        self._ai_text = self._answers.text
        ai_frame_layout.addWidget(self._answers)

        self._ai_section = QWidget()
        ai_sec_l = QVBoxLayout(self._ai_section)
        ai_sec_l.setContentsMargins(0, 0, 0, 0)
        ai_sec_l.setSpacing(0)
        ai_sec_l.addWidget(self._ai_frame)
        root.addWidget(self._ai_section)

        # ── What will happen, and what makes it happen ────────────────
        self._action_card = DetailCard()
        root.addWidget(self._action_card)
        card = self._action_card.body
        self._preview_title = QLabel("")
        apply_section_header(self._preview_title)
        self._action_card.add_header(self._preview_title)
        card.addWidget(self._parts_section)
        self._choose_files = QPushButton(tr("Choose files…"))
        self._choose_files.setObjectName("Subtle")
        self._choose_files.hide()
        card.addWidget(self._choose_files)
        card.addWidget(self._contents_section)
        card.addWidget(self._dup_section)

        action_stack = QVBoxLayout()
        action_stack.setContentsMargins(0, 5, 0, 0)
        action_stack.setSpacing(ACTION_GAP)
        card.addLayout(action_stack)

        # The headline action whenever that is not removal: open Windows' list
        # of apps, or a project's generated parts.
        self._btn_primary = QPushButton("")
        self._btn_primary.setCursor(Qt.PointingHandCursor)
        self._btn_primary.clicked.connect(self._on_primary)

        # A program leaves through its own uninstaller, so where there is one
        # this is the main action. "Deep" promised a leftover sweep this never
        # did: it launches that uninstaller, and the label says exactly that.
        self._btn_uninstall = QPushButton(tr("Uninstall…"))
        self._btn_uninstall.setCursor(Qt.PointingHandCursor)
        self._btn_uninstall.clicked.connect(self._on_uninstall)

        self._btn_recycle = QPushButton(tr("Move to Recycle Bin"))
        self._btn_recycle.setCursor(Qt.PointingHandCursor)
        self._btn_recycle.clicked.connect(self._on_recycle)

        # Each with its own line: where it goes and whether it can come back,
        # or why it cannot be pressed now.
        self._primary_step = ActionStep(self._btn_primary)
        self._uninstall_step = ActionStep(self._btn_uninstall)
        self._recycle_step = ActionStep(self._btn_recycle)
        for step in self._steps()[:-1]:
            action_stack.addWidget(step)
        removal = QVBoxLayout()
        removal.setSpacing(4)
        action_stack.addLayout(removal)
        removal.addWidget(self._recycle_step)

        # What the button removes, stated where the button is. The row's
        # figure is this entity's *exclusive* share — correct for totals,
        # and not what recycling a folder takes.
        self._scope_lbl = QLabel("")
        self._scope_lbl.setWordWrap(True)
        self._scope_lbl.setVisible(False)
        removal.addWidget(self._scope_lbl)
        # What else removing it does: a cloud account, files that go while
        # their folder stays. It stood among the contents, above the button.
        removal.addWidget(self._consequence_lbl)

        # ── Everything that does not depend on the verdict ────────────
        self._btn_open = QPushButton(tr("Open in Explorer"))
        self._btn_open.setCursor(Qt.PointingHandCursor)
        self._btn_open.clicked.connect(self._on_open)

        self._btn_copy = QPushButton(tr("Copy path"))
        self._btn_copy.setCursor(Qt.PointingHandCursor)
        self._btn_copy.clicked.connect(self._on_copy)

        # Keep — the user's own standing instruction about this path. Sits
        # with the utility actions rather than the destructive ones: it is
        # the opposite of a delete, and it must be reachable on a row whose
        # delete button is hidden precisely because it is kept.
        #
        # The label says what it does. It hides nothing: the row stays in the
        # list, marked, and no cleanup will select or delete it.
        self._btn_keep = QPushButton(tr("Keep · never clean up"))
        self._btn_keep.setCursor(Qt.PointingHandCursor)
        self._btn_keep.clicked.connect(self._on_keep)
        utility_row = FlowRow()
        utility_row.add(self._btn_open, self._btn_copy, self._btn_keep)
        root.addWidget(utility_row)

        # Last, so the column stays packed from the top whatever it holds.
        root.addStretch(1)

        self._apply_block_styles()

    def _steps(self) -> tuple:
        return self._primary_step, self._uninstall_step, self._recycle_step

    # ── Files tab (paginated per-file browser) ────────────────────────

    _FILES_PER_PAGE = 50

    # ── Slot helpers ──────────────────────────────────────────────────

    def _shown_path(self) -> str:
        """The path on screen. For duplicates that is a copy still there, and
        the group's own path may be the one that is gone."""
        entity = self._current_entity or {}
        if entity.get("entity_type") == "duplicate_group" and entity.get("gone_files"):
            return _duplicate_path_preview(entity)
        return self._current_path

    def _on_open(self):
        if self._current_path:
            self._open_cb(self._shown_path())

    def _on_arm_clicked(self, checked: bool):
        if self._arm_cb and self._current_path:
            self._arm_cb(item_key(self._current_entity), checked)

    def set_armed(self, armed: bool):
        """Reflect the selection state without re-running populate()."""
        self._check_btn.blockSignals(True)
        self._check_btn.setChecked(bool(armed) and self._check_btn.isEnabled())
        self._check_btn.blockSignals(False)
        self._check_btn.update()

    def _on_keep(self):
        if self._keep_cb and self._current_path:
            self._keep_cb(self._current_path)

    def _on_copy(self):
        if self._current_path:
            self._copy_cb(self._shown_path())

    def _state_scope(self, entity: dict, allow_recycle: bool):
        """Say what the button takes, whenever that is more than the row says.

        Silent in the ordinary case — a folder with no nested rows removes
        exactly its own figure and a second number would be noise. It speaks
        only where the two diverge, which is the case that was destroying
        more than it advertised.
        """
        from app.models.deletion_scope import (
            contained_bytes, excluded_paths, keeps_something_inside)
        from app.models.entity_contents import findings_kept

        lbl = getattr(self, "_scope_lbl", None)
        if lbl is None:
            return
        if not allow_recycle or not keeps_something_inside(entity):
            lbl.setVisible(False)
            return
        # Reassurance, not a warning. The figure on the button is the figure
        # on the row; this says what stays behind and why, so a folder that
        # survives the removal is expected rather than alarming.
        lbl.setText(tr(
            "{n} finding(s) inside are listed separately and will be kept "
            "({size}).",
            n=findings_kept(excluded_paths(entity),
                            self._entities_cb() if self._entities_cb else []),
            size=_format_size(contained_bytes(entity))))
        lbl.setVisible(True)

    def _on_primary(self):
        if self._primary == PRIMARY_REVIEW_PARTS and self._review_parts_cb:
            self._review_parts_cb(self._current_entity, list(self._generated))
        elif self._primary == PRIMARY_RECYCLE_PARTS and self._recycle_parts_cb:
            self._recycle_parts_cb(self._parts_scope()[0])
        elif self._primary == PRIMARY_WINDOWS_APPS and self._windows_apps_cb:
            self._windows_apps_cb()
        elif self._primary == PRIMARY_OPEN_BIN and self._open_bin_cb:
            self._open_bin_cb()
        elif self._primary == PRIMARY_SHOW_UNINSTALLER:
            self._open_cb(self._current_entity.get("own_uninstaller", ""))

    def _blocked_reason(self) -> str:
        return (self._blocked_cb() if self._blocked_cb else "") or ""

    def _decide_primary(self, entity: dict) -> str:
        """The headline action for *entity*. Read by the preview and the
        buttons, so the two cannot describe different things.

        The rules decide which buttons there are. An AI answer that is more
        careful than they are can only stop removal from being the suggestion.
        """
        lead = self._rules_lead(entity)
        self._stance = disagreement(entity, lead, _entity_actionability(entity))
        if self._stance == MORE_CAREFUL and lead in (PRIMARY_RECYCLE, PRIMARY_OPEN_BIN):
            return PRIMARY_NONE
        return lead

    def _rules_lead(self, entity: dict) -> str:
        removable = _entity_actionability(entity) not in ("protected", "kept", "missing")
        return primary_action(
            entity, destructive=self._destructive_action(entity),
            generated=len(self._generated),
            bin_fit=self._bin_outlook.fit if self._bin_outlook.refused else "",
            through_windows=(
                self._windows_apps_cb is not None and removable
                and finding_case.leaves_through_windows(entity)),
            shows_uninstaller=removable and bool(entity.get("own_uninstaller")),
            files_chosen=bool(self._file_selection_active and self._checked_files))

    def _as_ticked(self, entity: dict) -> dict:
        """*entity*, narrowed to the files ticked in its list, if any are."""
        if not (self._file_selection_active and self._checked_files):
            return entity
        return {**entity, "cleanup_selected_paths": sorted(self._checked_files)}

    def _parts_scope(self) -> tuple[list, bool]:
        """(the parts the group's button would remove, chosen by hand?)"""
        ticked = [self._as_cleaned(row, part) for row, part in self._parts
                  if self._parts_checked_cb and self._parts_checked_cb(row)]
        return parts_to_remove([part for _row, part in self._parts], ticked,
                               finding_case.can_tick, self._parts_choice())

    def _parts_choice(self) -> str:
        """What the user has decided about these parts; see the table model."""
        if getattr(self, "_parts_choice_cb", None) is None:
            return ""
        return self._parts_choice_cb([row for row, _part in self._parts])

    def _sync_actions(self):
        """Put the buttons, their order and the text above them in step."""
        entity = self._current_entity or {}
        destructive = self._destructive_action(entity)
        offered = destructive in ("recycle", "folder", "whole")
        # What the button would take: the row itself, or all that is in it.
        taken = (whole_folder.at_a_glance(entity) if destructive == "whole"
                 else self._as_ticked(entity))
        blocked = self._blocked_reason() if destructive else ""
        parts, chosen = (self._parts_scope() if destructive == "parts" else ([], False))
        if destructive == "parts":
            self._bin_outlook = together_outlook(parts)
        elif offered:
            self._bin_outlook = bin_outlook(taken)
        outlook = self._bin_outlook
        # What no Recycle Bin can take is offered as what it is.
        self._for_good = outlook.refused and only_permanently(
            parts if destructive == "parts" else [taken]
            if destructive in ("recycle", "whole") else [])
        from app.models.deletion_scope import is_folder_backed
        from app.models.detail_actions import FOLDER_TOO_LARGE
        folder = (destructive == "recycle" and is_folder_backed(entity)
                  and entity.get("is_dir", True) and not entity.get("is_group")
                  and finding_case.can_tick(entity))
        self._choose_files.setVisible(folder)
        self._choose_files.setEnabled(not blocked)
        if folder:
            title = (tr("Choose files that fit…") if outlook.fit == FOLDER_TOO_LARGE
                     else tr("Choose files…"))
            if self._file_selection_active:
                title += " · " + tr("{n} selected", n=len(self._checked_files))
            self._choose_files.setToolTip("\n".join(sorted(self._checked_files)[:20]))
            self._choose_files.setText(title)
        self._primary = primary = self._decide_primary(entity)

        parts_size = _format_size(sum(deletion_scope_bytes(p) for p in parts))
        label = {
            PRIMARY_WINDOWS_APPS: tr("Uninstall in Settings…"),
            PRIMARY_OPEN_BIN: tr("Open Recycle Bin"),
            PRIMARY_SHOW_UNINSTALLER: tr("Show its uninstaller"),
            PRIMARY_RECYCLE_PARTS: (
                tr("Move parts to Recycle Bin") if not parts else
                tr("Delete permanently…") + f" · {parts_size}" if self._for_good else
                tr_count("Move {n} ticked parts to Recycle Bin · {size}", len(parts),
                         singular="Move {n} ticked part to Recycle Bin · {size}",
                         n=len(parts), size=parts_size) if chosen else
                tr_count("Move {n} safe parts to Recycle Bin · {size}", len(parts),
                         singular="Move {n} safe part to Recycle Bin · {size}",
                         n=len(parts), size=parts_size)),
            PRIMARY_REVIEW_PARTS: tr_count(
                "Review {n} generated parts", len(self._generated),
                singular="Review {n} generated part", n=len(self._generated)),
        }.get(primary, "")
        self._btn_primary.setText(label)
        refused = outlook.refused and not self._for_good
        self._btn_primary.setEnabled(primary != PRIMARY_RECYCLE_PARTS
                                     or bool(parts) and not blocked and not refused)

        size = deletion_scope_bytes(taken)
        if self._there_now[0] and self._there_now[0] == entity.get("path", ""):
            size = min(size, self._there_now[1])
        text = (tr("Delete whole folder…") if destructive == "whole"
                else tr("Remove program folder…") if destructive == "folder"
                else tr("Delete permanently…") if self._for_good
                else tr("Move to Recycle Bin"))
        self._btn_recycle.setText(
            f"{text} · {_format_size(size)}" if size > 0 else text)
        nothing_ticked = self._file_selection_active and not self._checked_files
        self._btn_recycle.setEnabled(
            offered and not blocked and not refused and not nothing_ticked)
        lead = primary == PRIMARY_RECYCLE
        style_button(self._btn_recycle, "main" if lead else "danger")
        style_button(self._btn_primary, "danger" if primary == PRIMARY_RECYCLE_PARTS
                     and (self._for_good or self._stance == MORE_CAREFUL) else "main")
        self._answers.set_stance(
            tr("More careful than Podbye's own rules, so removing this is not "
               "the suggested step any more.") if self._stance == MORE_CAREFUL else
            tr("Less careful than Podbye's own rules. Podbye goes by its rules.")
            if self._stance == LESS_CAREFUL else "")
        self._bottom_lbl.setText(bottom_line(
            entity, action=_entity_actionability(entity),
            lead=self._rules_lead(entity), blocked=bool(blocked),
            refused=outlook.refused, stance=self._stance) if entity else "")
        self._offer_steps(entity, destructive, blocked, parts, nothing_ticked)

        # The card's heading says what the list under it is. What a button does
        # is said under that button.
        previewing = not all(section.isHidden() for section in (
            self._parts_section, self._contents_section, self._dup_section))
        # What stays, for a group: its folder usually holds more than its parts.
        if destructive == "parts" and not entity.get("parts_review"):
            self._scope_lbl.setText(tr(
                "Only these parts are removed. Everything else in the folder stays."))
            self._scope_lbl.setVisible(True)
        copies = not self._dup_section.isHidden()
        self._preview_title.setText(
            tr("DUPLICATE COPIES") if copies else
            tr("WHAT'S INSIDE") if previewing and not (self._shows_split and lead
                                                       and not blocked)
            else tr("WHAT WILL HAPPEN"))
        self._action_card.setVisible(previewing or not all(
            step.isHidden() for step in self._steps()))

    def _offer_steps(self, entity: dict, destructive: str, blocked: str,
                     parts: list, nothing_ticked: bool):
        """Show each button that applies, with its own line under it."""
        primary, outlook = self._primary, self._bin_outlook
        offered = destructive in ("recycle", "folder", "whole")
        off = blocked or (refusal_text(outlook)
                          if outlook.refused and not self._for_good else "")
        in_bin = permanent_text(outlook) if self._for_good else in_turns_text(
            outlook) if outlook.fit == TOGETHER_TOO_LARGE else tr(
            "Moves to the Recycle Bin. You can usually restore it from "
            "there, but Windows may remove old items when the bin is full.")
        warn = "review" if self._for_good else "text_dim"

        if primary == PRIMARY_RECYCLE_PARTS:
            choice = self._parts_choice()
            does = off if blocked else (
                tr("Podbye took your ticks away because these items changed. "
                   "Tick what you still want to remove.")
                if not parts and choice == RESET else
                tr("Nothing is ticked, so nothing would be removed.")
                if not parts and choice == CLEARED else
                tr("Tick the parts you want to remove.") if not parts else
                off or in_bin)
        else:
            does = {
                PRIMARY_WINDOWS_APPS: tr(
                    "Opens Windows' own list of installed apps. If the game is not "
                    "there, uninstall it in its launcher.")
                if entity.get("entity_type") == "game" else tr(
                    "Opens Windows' own list of installed apps. Podbye "
                    "removes nothing there."),
                PRIMARY_SHOW_UNINSTALLER: tr(
                    "Opens its folder with the uninstaller selected. Podbye "
                    "does not run it."),
                PRIMARY_REVIEW_PARTS: tr(
                    "Opens the generated parts, each with its own checkbox. "
                    "Nothing is removed yet."),
                PRIMARY_OPEN_BIN: tr(
                    "Opens the Recycle Bin. Its size limit is in its Properties."),
            }.get(primary, "")
        about_parts = bool(off) and primary == PRIMARY_RECYCLE_PARTS
        self._primary_step.offer(
            bool(self._btn_primary.text()), does,
            "review" if about_parts else
            warn if primary == PRIMARY_RECYCLE_PARTS else "text_dim", shrink=about_parts)

        self._btn_uninstall.setEnabled(destructive == "uninstall" and not blocked)
        self._uninstall_step.offer(
            destructive == "uninstall",
            blocked or tr("Starts the program's own uninstaller, which decides "
                          "what is removed."),
            "review" if blocked else "text_dim", shrink=bool(blocked))

        if destructive == "folder":
            does = finding_case.folder_removal_note(entity) + " " + tr(
                "Only files go to the Recycle Bin, and each is checked first. Folders stay in place.")
        elif destructive == "whole":
            does = tr("Removes every project in it. Podbye lists them and asks "
                      "twice first.") + " " + in_bin
        elif entity.get("_folder_members") and self._checked_files:
            does = tr("Only these files are removed — the folder they are in stays.") + " " + in_bin
        elif finding_case.is_store_data(entity):
            does = tr("Only resets the app, which stays installed.") + " " + in_bin
        else:
            does = tr("Tick the files you want to remove.") if nothing_ticked else in_bin
        self._recycle_step.offer(
            offered, off or does,
            "review" if off else warn, shrink=bool(off))

    def _on_recycle(self):
        if self._current_entity and self._recycle_cb:
            entity = dict(self._current_entity)
            if self._file_selection_active:
                if not self._checked_files:
                    return
                entity["cleanup_selected_paths"] = sorted(self._checked_files)
            self._recycle_cb(entity)

    def _on_uninstall(self):
        if self._current_entity and self._uninstall_cb:
            self._uninstall_cb(self._current_entity)

    def _on_ask_ai(self, depth: str, replace: bool):
        """Ask for the answer the box is showing. *replace* overwrites one."""
        if not (self._current_entity and self._ask_ai_cb):
            return
        detailed = depth == DETAILED
        reason = (self._ask_ai_cb(self._current_entity, replace, True) if detailed
                  else self._ask_ai_cb(self._current_entity, replace))
        if reason:
            return  # couldn't queue (handled/announced by the callback)
        # Shown at once, where the click was. Forgotten as a state, so the
        # result is drawn even when it is word for word the previous one.
        self._current_signature = ()
        if detailed:
            self._current_entity["ai_detailed"] = dict(
                self._current_entity.get("ai_detailed") or {}, status="analyzing")
        else:
            self._current_entity["ai_status"] = "analyzing"
        self._show_answers()

    def _show_answers(self):
        entity = self._current_entity
        is_group = bool(entity.get("is_group"))
        self._answers.set_answers(
            item_key(entity), answers_of(entity),
            deep=can_look_deeper(entity),
            # A group is a way of listing things. Unless one of them is the
            # folder itself there is nothing an answer could be kept with.
            can_ask=(self._ask_ai_cb is not None and not entity.get("gone")
                     and not entity.get("parts_review")
                     and (not is_group or bool(entity.get("has_root", True)))))

    # ── Contained-files list ──────────────────────────────────────────

    # How many files of a folder the list will draw, and how many entries it
    # will look at to choose them. The scan cap is generous because reading a
    # directory entry is cheap — 1,639 of them with sizes measured 3 ms — while
    # the draw cap exists so the panel does not build thousands of rows.

    # ── Contents ──────────────────────────────────────

    _CONTENT_ROWS_SHOWN = 5
    # How many more each click adds. A folder of projects can hold thousands.
    _CONTENT_PAGE = 50

    def _contents_inputs(self, entity: dict, mode: str) -> tuple:
        """Everything that can change what a walk of this entity would find.

        The path it walks, the mode that decides *how*, the nested findings it
        must not measure, and the file list it measures instead. An AI status,
        an explanation, a risk label — none of them move a byte on disk, so
        none of them belong here.

        Path alone does not identify an entity. A group's path is the folder
        its parts happen to share, so a group and one of its members can carry
        the same one — and they must not be treated as the same question: a
        group's section deliberately omits the parts listed above it, while
        the member's page lists its own children because nothing else does.
        is_group and the parts already on the page are what tell them apart.
        """
        from app.models.deletion_scope import excluded_paths
        from app.models.entity_contents import file_paths_of

        return (entity.get("path", ""), mode,
                tuple(part.get("path", "") for part in self._generated),
                bool(entity.get("is_group")), entity.get("name", ""),
                self._shown_as_parts(), entity.get("gone", ""),
                tuple(excluded_paths(entity)), tuple(file_paths_of(entity)))

    def _populate_contents(self, entity: dict):
        """Show what is inside, immediately, then better once measured."""
        from app.models.entity_contents import (
            MODE_CONTENTS, MODE_FILES, MODE_NONE, items_summary, mode_for,
            quick_summary,
        )
        mode = mode_for(entity)

        # A metadata-only refresh must not throw the measurement away.
        #
        # AIExplainer.finding_updated -> _on_ai_finding_updated ->
        # update_entity -> _show_detail_sidebar -> populate() lands here every
        # time a model answers about the inspected row. Each arrival used to
        # cancel the walk in flight, clear the escalation and start again from
        # the fast budget — so miniconda3, whose deeper walk needs ~3 s, never
        # got 3 s and sat on a 700 ms shape: pkgs 2.1 GB and 22 GB of "Rest of
        # this folder". The walk was never the problem; being restarted was.
        #
        # Rows are still rebound, because a content row's own Ask AI / View
        # result button does depend on AI state.
        inputs = self._contents_inputs(entity, mode)
        unchanged = (inputs == self._contents_inputs_seen
                     and (self._contents is not None
                          or self._contents_worker is not None))
        if unchanged:
            self._render_contents()
            return

        self._contents_inputs_seen = inputs
        self._stop_contents_walk()
        self._contents_pages = 0
        # Per-selection state for the deeper walk. Cleared here so moving to
        # another row cannot inherit the previous one's escalation.
        self._deep_walk_for = ""
        self._measuring_more = False
        self._contents_file_paths = []
        self._contents_exclude = []

        if entity.get("gone"):
            self._hide_contents()
            return
        if entity.get("is_group") and self._parts:
            # A group is the parts listed above and nothing else. Measuring the
            # folder they share put a second, larger total under the first:
            # Google read 4.5 GB in 31 parts, then "Chrome 6.7 GB", which is
            # mostly the browser profile, a finding of its own elsewhere.
            self._hide_contents()
            return

        # Everything the scan found, for a folder of projects: what is inside it
        # is filed under other categories too, and each of those has to open.
        workspace = entity.get("entity_type") == "dev_workspace"
        source = self._whole_scan_cb if workspace else None
        source = source or self._entities_cb
        world = source() if source else []
        # Things that live inside win over parts that explain: if real
        # entities sit within this one, they are what a person needs to see,
        # and each is its own decision rather than a component of this.
        #
        # Minus whatever the parts panel is already showing. An entity's
        # children are usually members of the same group as the entity itself,
        # so selecting a container listed the same rows twice on one screen —
        # the parts list above, and this section 200px below it, same names and
        # same sizes. When they are all up there, this falls through to the
        # components view, which says something the panel above does not.
        # Restricted to the findings that survive this one, so the section's
        # count and the line under the button are the same number by
        # construction rather than by two calculations agreeing.
        from app.models.deletion_scope import contained_bytes, excluded_paths

        kept = excluded_paths(entity)
        items = (items_summary(entity, world, exclude=self._shown_as_parts(),
                               restrict_to=kept or None,
                               total_bytes=contained_bytes(entity) if kept else None,
                               **({"max_depth": None} if workspace else {}))
                 if world else None)
        if mode == MODE_NONE and not items:
            # A single file, or a folder with nothing inside worth naming.
            # "Steam contains Steam" is the redundancy this removes.
            self._hide_contents()
            return

        if self._generated:
            from app.models.entity_contents import (
                MODE_ITEMS, ContentRow, Contents)
            rows = [ContentRow(
                        label=shown_name(part), path=part.get("path", ""),
                        size_bytes=int(part.get("size_bytes", 0) or 0), named=True,
                        key=item_key(part),
                        file_count=int(part.get("file_count", 0) or 0),
                        note=(tr("Can be rebuilt")
                              if rebuild_confirmed(part.get("path", "")) else ""))
                    for part in self._generated]
            items = Contents(mode=MODE_ITEMS, rows=rows,
                             total_bytes=sum(r.size_bytes for r in rows),
                             total_files=sum(r.file_count for r in rows))
        if items:
            self._contents = items
            self._render_contents()
            return

        self._contents = quick_summary(entity)
        self._render_contents()
        if mode == MODE_FILES:
            from app.models.entity_contents import file_paths_of
            self._contents_file_paths = file_paths_of(entity)
            self._start_contents_walk(entity.get("path", ""),
                                      self._contents_file_paths)
        elif entity.get("path"):
            from app.models.deletion_scope import excluded_paths
            self._contents_exclude = excluded_paths(entity)
            self._start_contents_walk(entity["path"],
                                      exclude=self._contents_exclude)

    # ── Parts ─────────────────────────────────────────────────────────

    def _as_cleaned(self, row: int, part: dict) -> dict:
        """*part* as cleanup would receive it, chosen files included."""
        return self._part_scope_cb(row) if self._part_scope_cb else part

    def set_parts(self, parts: list, checked_cb=None, selected_key: str = "",
                  scope_cb=None, choice_cb=None):
        """The entities inside this one, or [] when it has none.

        *parts* is [(source row, entity)] — the row index travels with the
        entity because arming happens against the model, and the section is a
        view of it rather than an owner of it.
        """
        self._parts = list(parts or [])
        self._parts_checked_cb = checked_cb
        self._part_scope_cb = scope_cb
        self._parts_choice_cb = choice_cb
        self._selected_part_key = selected_key or ""
        self._parts_expanded = False
        self._render_parts()

    def part_rows(self) -> dict:
        """item key -> row, for the callers that update one row in place."""
        rows = {}
        for row in self._part_row_pool:
            if not row.isHidden():
                rows[item_key(row.entity()) or f"row:{row.source_row()}"] = row
        return rows

    def _set_parts_meta(self):
        """Scale, count, and how much of it is armed — the line that has to
        stay true while someone ticks their way down the list."""
        total_bytes = shown_total([e for _sr, e in self._parts])
        bits = [_format_size(total_bytes),
                tr("{n} parts", n=len(self._parts)) if len(self._parts) != 1
                else tr("1 part")]
        kept = sum(1 for _sr, e in self._parts
                   if _entity_actionability(e) == "kept")
        if kept:
            # Said here because it is why those rows offer no checkbox, and
            # why Select all parts will not reach them.
            bits.append(tr("{n} kept", n=kept))
        armed = sum(1 for source_row, _e in self._parts
                    if self._parts_checked_cb and self._parts_checked_cb(source_row))
        if armed:
            bits.append(tr("{n} selected", n=armed))
        self._parts_meta.setText(" · ".join(bits))

    def refresh_parts_state(self):
        """Re-read every box from the model, and restate the count.

        Arming happens against the model — from these rows, from the row the
        inspector is showing, from Select all parts — and each of those has to
        leave the section saying the same thing.
        """
        for row in self._part_row_pool:
            if row.isHidden():
                continue
            row.set_checked(bool(self._parts_checked_cb
                                 and self._parts_checked_cb(row.source_row())))
        if self._parts:
            self._set_parts_meta()
            if self._current_entity.get("is_group"):
                self._sync_actions()

    def _on_parts_more(self):
        self._parts_expanded = not self._parts_expanded
        self._render_parts()

    def _render_parts(self):
        if not self._parts:
            for spare in self._part_row_pool:
                spare.setVisible(False)
            self._parts_section.setVisible(False)
            return

        shown = (self._parts if self._parts_expanded
                 else self._parts[:self._PART_ROWS_SHOWN])
        hidden = len(self._parts) - len(shown)
        self._set_parts_meta()

        for index, (source_row, entity) in enumerate(shown):
            checked = bool(self._parts_checked_cb
                           and self._parts_checked_cb(source_row))
            if index < len(self._part_row_pool):
                row = self._part_row_pool[index]
                row.bind(source_row, entity, checked)
            else:
                row = PartRow(source_row, entity, checked)
                row.clicked.connect(self.part_clicked.emit)
                row.check_toggled.connect(self.part_toggled.emit)
                self._part_row_pool.append(row)
                self._parts_rows.addWidget(row)
            row.set_selected(bool(self._selected_part_key)
                             and item_key(entity) == self._selected_part_key)
            row.setVisible(True)
        for spare in self._part_row_pool[len(shown):]:
            spare.setVisible(False)

        self._btn_parts_more.setVisible(bool(hidden) or self._parts_expanded)
        self._btn_parts_more.setText(
            tr("Show less") if self._parts_expanded else tr("+{n} more", n=hidden))
        # Nothing to arm in bulk when there is one row, and the row has its own
        # box either way.
        self._btn_select_parts.setVisible(len(self._parts) > 1)
        self._parts_section.setVisible(True)
        self._apply_block_styles()

    def _shown_as_parts(self) -> tuple:
        """The paths this page is already listing as parts.

        Read by the contents section so it does not repeat them a second time
        further down the same page.
        """
        return tuple(e.get("path", "") for _sr, e in self._parts if e.get("path"))

    # One longer look, for the item the user has open. The list's budget is
    # untouched: DEFAULT_BUDGET_MS is tuned so a category of 250 rows still
    # opens promptly, and raising it there would slow every row to help one.
    # Here exactly one folder is on screen and the walk is already off the UI
    # thread, so a few seconds costs nothing the user can feel.
    #
    # Bounded on purpose. C:/Windows does not finish at any budget worth
    # waiting for, so truncation stays a legitimate final answer and the
    # "Rest of this folder" row stays with it.
    _DEEP_CONTENTS_BUDGET_MS = 6000

    def _start_contents_walk(self, path: str, file_paths=None, exclude=None,
                             budget_ms: int = 0):
        """Start measuring, with the thread deliberately unparented.

        Parenting it to this panel is the obvious thing and it crashes: Qt
        destroys a child QThread with its parent, and destroying a *running*
        one calls std::terminate \u2014 0xC0000409, no traceback. The panel is a
        widget the garbage collector can take at any moment (a test that lets
        its sidebar fall out of scope did exactly that, and took the whole
        suite with it). Parentless, the thread outlives the widget harmlessly
        and Qt drops the signal connection when the receiver goes.
        """
        if self._contents_shutting_down:
            return
        worker = ContentsWalkWorker(path, file_paths, exclude, budget_ms)
        worker.measured.connect(self._deliver_contents_measurement)
        # Python has to hold it too: drop the last reference and PySide
        # destroys the C++ QThread, which is the same crash by another route.
        _LIVE_CONTENT_WALKS.append(worker)
        worker.finished.connect(
            lambda w=worker: _LIVE_CONTENT_WALKS.remove(w)
            if w in _LIVE_CONTENT_WALKS else None)
        self._contents_worker = worker
        worker.start()

    def _stop_contents_walk(self, timeout_ms: int = 1500):
        """Cancel any walk in flight.

        The user clicks through rows faster than the biggest folder can be
        measured, so this runs on every populate. A walk that will not stop in
        time is left to finish on its own \u2014 it holds no widget.
        """
        worker = getattr(self, "_contents_worker", None)
        self._contents_worker = None
        if worker is None:
            return
        try:
            worker.measured.disconnect(self._deliver_contents_measurement)
        except (RuntimeError, TypeError):
            pass
        from app.services.workers import stop_worker
        stop_worker(worker, timeout_ms)

    @Slot(object, str, object)
    def _deliver_contents_measurement(self, worker, path: str, contents):
        # Disconnecting leaves already queued signals in the event queue.
        if worker is self._contents_worker and not worker._stop and not self._contents_shutting_down:
            self._on_contents_measured(path, contents)

    def _on_contents_measured(self, path: str, contents):
        if path != self._current_path:
            return                      # the user moved on
        # A walk that was asked to stop measured nothing it can be held to.
        # Committing it would put a partial figure on screen and, worse, spend
        # the one escalation this selection gets on an answer nobody waited
        # for. The worker already declines to emit a cancelled result; this is
        # the guard that does not depend on that timing.
        if getattr(contents, "cancelled", False):
            return
        self._contents = contents

        # A truncated fast walk earns one longer look — once per selection,
        # folders only, and only while this row is still the one on screen.
        # measure_files() answers about a fixed list and has nothing more to
        # find, so it never escalates.
        deepen = (contents.truncated
                  and not self._contents_file_paths
                  and self._deep_walk_for != path)
        self._measuring_more = deepen
        self._render_contents()
        self._sync_actions()
        if deepen:
            self._deep_walk_for = path
            self._start_contents_walk(
                path, exclude=self._contents_exclude,
                budget_ms=self._DEEP_CONTENTS_BUDGET_MS)

    def _hide_remain(self):
        self._remain_hdr_host.setVisible(False)
        self._remain_rows_host.setVisible(False)
        for spare in self._remain_row_pool:
            spare.setVisible(False)

    def _hide_contents(self):
        """Put the section away and unbind what it was showing.

        isHidden() is a widget's own flag, not its ancestors'. Rows left bound
        inside a hidden section stay "not hidden" — invisible for now, but
        ready to flash the previous entity's contents the moment the section
        comes back. Drilling from a folder that has items into one that has
        none is exactly that sequence.
        """
        self._contents = None
        self._shows_split = False
        # _contents_inputs_seen is deliberately kept. It records what is being
        # *measured*, not what is on screen, and _render_contents calls this
        # whenever the provisional summary has nothing worth showing yet — so
        # clearing it here wiped the memory a moment after it was set and the
        # next refresh restarted the walk anyway.
        self._contents_section.setVisible(False)
        self._hide_remain()
        for spare in self._content_row_pool:
            spare.setVisible(False)
        self._contents_title.setText("")
        self._contents_meta.setText("")
        self._consequence_lbl.setText("")
        self._consequence_lbl.setVisible(False)

    def _destructive_action(self, entity: dict) -> str:
        """What this panel offers: "recycle", "uninstall", "parts", "folder",
        "whole" or "".

        The single source for both the button and the wording above the
        contents. They were computed separately for one release and
        immediately disagreed: a dev_workspace has its recycle button
        suppressed on purpose — "a folder that holds several separate
        projects" is not one thing to delete — and the contents section still
        announced WILL BE REMOVED over 255 GB of source code that no button
        would have touched. A panel may claim only what it can do, so there is
        one function and two callers.
        """
        path = entity.get("path", "")
        if entity.get("is_group"):
            # Its path is the folder its parts happen to share, so nothing
            # here may act on that path. Its parts can still go.
            return ("parts" if self._recycle_parts_cb is not None
                    and any(finding_case.can_tick(p) for _row, p in self._parts)
                    else "")
        # Not gated on "review_only", and that is deliberate: it says deleting
        # the whole thing is rarely what the user wants, which is about what
        # Quick Cleanup may select in bulk, not about whether a person may
        # remove one folder they are looking at.
        if (not path or path == "—"
                or _entity_actionability(entity) in ("protected", "kept", "missing")):
            return ""
        # A program's own uninstaller, and only that: recycling the install
        # tree leaves its registry entries behind. Only a program can have one;
        # this used to match any item in the Applications category, protected
        # Windows components included.
        if finding_case.is_program(entity) and (
                _has_uninstaller(entity) or finding_case.runs_own_uninstaller(entity)):
            return "uninstall" if self._uninstall_cb is not None else ""
        if self._recycle_cb is None:
            return ""
        # A folder of several projects is not one thing to tick or recycle. All
        # of it can go through a question of its own, which names the projects.
        if entity.get("entity_type") == "dev_workspace":
            return "whole" if whole_folder.may_go(entity) else ""
        # Copies on different drives, inside programs, or not all accounted
        # for: shown only.
        if inspection_only(entity) or is_part_row(entity):
            return ""
        # Nor is an installed program: without its folder it is broken, not
        # gone. A portable one is its folder, which may go after a question of
        # its own.
        if finding_case.goes_alone(entity):
            return "folder" if finding_case.folder_can_go(entity) else ""
        return "recycle"

    def _action_header(self, action: str) -> str:
        """What the section is about to do, in the words of the button.

        No size: the authoritative figure belongs on the root row, beside the
        name of the thing it is the size of.
        """
        if action == "recycle":
            return tr("WILL BE MOVED TO RECYCLE BIN")
        if action == "uninstall":
            return tr("WILL BE UNINSTALLED")
        return ""

    def _removal_split(self, contents):
        """The split for the current entity, or None when it does not apply.

        Only a folder-backed finding that keeps something material can have
        two branches — keeps_something_inside() is the same predicate that
        decides whether the sentence under the button is worth saying, so the
        two can never disagree about whether anything is preserved.

        FILES and FINDINGS INSIDE modes are excluded: a file list already
        names exactly what goes, and FINDINGS INSIDE *is* the preserved side
        with nothing to put opposite it.
        """
        from app.models.entity_contents import (
            MODE_CONTENTS, removal_split)

        entity = self._current_entity
        if not entity or not contents or contents.mode != MODE_CONTENTS:
            return None
        # Nothing is removed here, so nothing "will remain" either. A
        # workspace, a protected item and a kept one all reach this.
        if self._destructive_action(entity) != "recycle":
            return None
        # Computed for every recycle-able folder, not only the ones that keep
        # something: the removed branch is where "Rest of this folder — not
        # itemised" comes from, and a truncated walk needs that row whether or
        # not anything is preserved. Without it Miniconda showed a 24.3 GB
        # root above 7.1 GB of children and left 17 GB unexplained — the same
        # defect this work exists to remove.
        #
        # _render_remain decides whether the second branch is worth drawing;
        # its total stays exact either way.
        # Nothing is final while the deeper walk is still running, and this
        # is where both halves of a final answer come from: the residual row
        # that accounts for what the walk did not reach, and the WILL REMAIN
        # branch. Publishing either against a measurement we have already
        # decided to redo is what made Podbye look like it changed its mind.
        if getattr(self, "_measuring_more", False):
            return None
        # Nor before the first walk has said anything. quick_summary is a
        # sample, not a measurement, and a WILL REMAIN branch computed against
        # it would be published and then withdrawn.
        if contents.provisional:
            return None
        world = self._entities_cb() if self._entities_cb else []
        if not world:
            return None
        return removal_split(entity, contents, world)

    def _render_remain(self, split):
        """The branch that says what stays behind, or nothing at all.

        Silent when the preserved amount would not change what anyone does —
        27 KB of __pycache__ inside 24.3 GB is true and is noise. The model
        still counts those bytes on the remain side; only the line is withheld.
        """
        from app.models.deletion_scope import keeps_something_inside

        entity = self._current_entity or {}
        if self._generated and self._contents:
            split = self._project_remainder(entity)
        elif split is not None and not keeps_something_inside(entity):
            split = None
        if split is None or not split.remain.rows:
            self._remain_hdr_host.setVisible(False)
            self._remain_rows_host.setVisible(False)
            for spare in self._remain_row_pool:
                spare.setVisible(False)
            return

        self._remain_title.setText(
            tr("STAYS IN PLACE") if self._generated
            else tr("WILL REMAIN") if self._decide_primary(entity) == PRIMARY_RECYCLE
            else tr("FINDINGS INSIDE"))
        meta = [_format_size(split.remain.total_bytes)]
        if split.remain.hidden:
            # The cap hides rows, never bytes: the total above is every
            # preserved finding, including the ones this list does not name.
            meta.append(tr("+{n} more", n=split.remain.hidden))
        self._remain_meta.setText(" · ".join(meta))
        self._remain_hdr_host.setVisible(True)

        for index, row in enumerate(split.remain.rows):
            if index < len(self._remain_row_pool):
                widget = self._remain_row_pool[index]
            else:
                widget = ContentRowWidget()
                widget.clicked.connect(self._on_content_clicked)
                self._remain_row_pool.append(widget)
                self._remain_rows.addWidget(widget)
            # Never selectable: each of these is a finding with its own row
            # and its own button, and it is not part of this action.
            widget.bind(row, selectable=False, checked=False,
                        provisional=False, drillable=bool(row.path),
                        askable=False)
            widget.setVisible(True)
        for spare in self._remain_row_pool[len(split.remain.rows):]:
            spare.setVisible(False)
        self._remain_rows_host.setVisible(True)

    def _project_remainder(self, entity: dict):
        """What a project keeps when its generated parts are reviewed.

        The project's own figure is everything that is not a separate finding,
        so it is the source and whatever else nobody listed. Other findings
        inside are named beside it rather than folded into it.
        """
        from app.models.entity_contents import (
            REMAIN_ROWS_SHOWN, Branch, ContentRow, RemovalSplit, child_entities)

        shown = {p.get("path", "") for p in self._generated}
        world = self._entities_cb() if self._entities_cb else []
        rows = [ContentRow(label=tr("Source and other project files"),
                           size_bytes=own_bytes(entity), named=True)]
        rows += [ContentRow(label=shown_name(child), named=True,
                            path=child.get("path", ""), key=item_key(child),
                            size_bytes=shown_bytes(child))
                 for child in child_entities(entity, world)
                 if child.get("path", "") not in shown]
        return RemovalSplit(remain=Branch(
            total_bytes=sum(r.size_bytes for r in rows),
            rows=rows[:REMAIN_ROWS_SHOWN],
            hidden=max(0, len(rows) - REMAIN_ROWS_SHOWN)))

    def _render_contents(self):
        from app.models.deletion_scope import keeps_something_inside
        from app.models.entity_contents import (
            MODE_FILES, MODE_ITEMS, ContentRow, Contents, removal_consequence,
        )
        entity = self._current_entity or {}
        contents = self._contents
        picked = entity.get("_folder_members") if self._file_selection_active else None
        if picked:
            # The summary of a whole folder can group several files into one
            # row. Once narrowed, show exactly the chosen files instead.
            rows = [ContentRow(os.path.relpath(path, entity["path"]), size, path, file_count=1)
                    for path, size in picked.items()]
            contents = Contents(mode=MODE_FILES, rows=rows,
                                total_bytes=sum(picked.values()), total_files=len(rows))
        if not contents or (not picked and self._repeats_what_is_above(contents)):
            self._hide_contents()
            return

        # The split. Present only where a separately listed finding keeps a
        # material amount — 4% of findings on a real scan. Everywhere else
        # this stays None and the section renders exactly as it always has.
        split = None if picked else self._removal_split(contents)
        if split is not None:
            contents = replace(contents, rows=split.removed.rows)

        is_files = contents.mode == MODE_FILES
        is_items = contents.mode == MODE_ITEMS
        # "ITEMS" read as a breakdown of the entity, and it is not one: these
        # are separate findings that happen to live inside, so their total is
        # unrelated to the header's figure. Reported as Projects showing
        # 255.4 GB above an ITEMS list of 8.7 GB. The gap is now stated by the
        # scope line on the button; this says what the list actually is.
        # What pressing the button does, in the button's own words — or the
        # neutral heading when there is no button to describe.
        # Only what the headline button would do. Offered underneath, removal is
        # a possibility and not something the preview may announce.
        action = self._destructive_action(entity)
        if (action in ("recycle", "folder", "whole")
                and self._decide_primary(entity) != PRIMARY_RECYCLE
                or action and self._blocked_reason()):
            action = ""
        # Never over FINDINGS INSIDE. Those rows are separate findings that
        # this cleanup leaves alone — they are the *remain* side — so naming
        # the action above them would say the exact opposite of what happens.
        # And only where the list is that result: something named in a second
        # list stays behind. Everywhere else it is what is inside, whatever
        # button is under it, and the button's own line says what that does.
        self._shows_split = bool(action and split is not None
                                 and split.remain.rows
                                 and keeps_something_inside(entity))
        action_header = self._action_header(action) if self._shows_split else ""
        self._contents_title.setText(
            action_header if action_header else
            tr("POTENTIALLY RECLAIMABLE") if is_items and self._generated else
            tr("FINDINGS INSIDE") if is_items else
            tr("FILES") if is_files else tr("CONTENTS"))

        # The thing being acted on, as the root of what sits under it. Without
        # it the rows float under a heading and the reader has to infer which
        # object they belong to.
        #
        # Never in FILES mode: a bucket removes the files it lists and the
        # folder they are in stays, so a root row would say the opposite of
        # what happens. removal_consequence() says as much in words.
        root_row = None
        if self._shows_split and entity.get("path"):
            root_row = ContentRow(
                label=shown_name(entity) or os.path.basename(
                    str(entity.get("path", "")).rstrip("/\\")),
                size_bytes=own_bytes(entity),
                path=entity.get("path", ""), named=True)

        # A breakdown Podbye has already decided to redo is not an answer.
        # miniconda3 showed pkgs 2.3 GB, Other data 54 MB and 21.9 GB of
        # "Rest of this folder" for four seconds, then replaced all three
        # with the real figures — so the panel appeared to change its mind
        # about a folder it was about to offer to delete. The header and the
        # root row are already authoritative and stay put; only the part that
        # is still being measured says so.
        # Two moments are "not an answer yet", and they are the same moment
        # to a reader: before the first walk returns, and while the deeper one
        # runs. quick_summary marks the first — it is the only thing that sets
        # provisional, and what it offers for a folder is up to eight names
        # out of children_sample, in scandir order, with no sizes. For
        # miniconda3 that was ".condarc, .nonadmin,
        # api-ms-win-core-console-l1-1-0.dll…" presented where the breakdown
        # goes, replaced a moment later by the placeholder and again by the
        # real figures. Three answers to one question.
        #
        # A file list is exempt: there, quick_summary's rows *are* the answer
        # — the actual files, awaiting only their sizes — so showing them
        # immediately is right and measurement only fills in the numbers.
        measuring = (getattr(self, "_measuring_more", False)
                     or (contents.provisional and not is_files)) and not is_items
        if measuring:
            shown = [ContentRow(label=tr("Measuring contents…"))]
            hidden = 0
        else:
            shown = contents.rows[:self._CONTENT_ROWS_SHOWN
                                  + self._contents_pages * self._CONTENT_PAGE]
            hidden = len(contents.rows) - len(shown)
            # The residual is appended last and the cap takes from the end, so
            # the one row that closes the accounting is the first one dropped.
            # Seen on a slow run of miniconda3: the deeper walk also ran out
            # of budget, six rows came back, five were shown, and 4.85 GB of
            # "Rest of this folder" sat behind a "+1 more" button under a root
            # reading 24.3 GB.
            #
            # An ordinary measured row gives up its place instead. It is a
            # detail; this is the arithmetic. The hidden count is unchanged —
            # the same number of rows is still hidden, just a different one.
            if hidden and shown:
                residual = next((r for r in contents.rows
                                 if getattr(r, "residual", False)), None)
                if residual is not None and residual not in shown:
                    shown = shown[:-1] + [residual]

        # A truncated walk must never print a bare total. Reported from a real
        # screen: miniconda3 showed "CONTENTS 2.3 GB · PARTIAL" under a row
        # reading 24.3 GB — the folder really is 24.3 GB, the walk ran out of
        # budget at 2.3, and the two numbers were formatted identically. A
        # tenfold discrepancy was left to a four-letter chip to explain.
        #
        # Said as coverage instead, against the row's own figure, which is
        # the number this section sits underneath and is now trustworthy.
        # PARTIAL goes with it: the sentence carries what the chip was
        # carrying alone.
        known = own_bytes(entity)
        shrunk = (not is_files and not is_items and not contents.truncated
                  and not contents.provisional and not measuring and known > 0
                  and contents.total_bytes < known / 2)
        # The button said 15.5 GB beside "133 MB there now".
        self._there_now = ((entity.get("path", ""), contents.total_bytes)
                           if shrunk else ("", 0))
        self._sync_actions()
        if shrunk:
            if root_row is not None:
                root_row.size_bytes = contents.total_bytes
            meta = [tr("{size} there now, less than when scanned",
                       size=_format_size(contents.total_bytes))]
        elif root_row is not None and not is_items:
            # The size moved to the root row, beside the name of the thing it
            # is the size of. Repeating it here said one number twice and
            # still left the reader to work out what it was the size *of*.
            #
            meta = []
        elif measuring:
            # The placeholder row sits exactly where the breakdown will
            # appear and says it once.
            meta = []
        elif contents.truncated and known > 0:
            meta = [tr("{measured} of {total} measured so far",
                       measured=_format_size(contents.total_bytes),
                       total=_format_size(known))]
        else:
            # Said only where it differs from the figure in the facts above.
            total = _format_size(contents.total_bytes)
            meta = ([total] if is_files or is_items or contents.truncated
                    or total != _format_size(known) else [])
            if contents.truncated:
                meta.append(tr("PARTIAL"))
        if contents.inside and not measuring:
            # "1.0" alone was the whole list for gstreamer. The rows are from
            # the folder that holds (nearly) everything, named here.
            meta.append(tr("in {folder}", folder=contents.inside.replace("/", os.sep)))
        if is_files or is_items:
            listed = contents.deeper + sum(not r.residual for r in contents.rows)
            meta.insert(0, tr_count("{n} items", listed, singular="1 item", n=listed))
        if is_files and self._file_selection_active:
            scope = {**entity, "cleanup_selected_paths": sorted(self._checked_files)}
            meta = [tr("{n} selected", n=len(self._checked_files)),
                    _format_size(deletion_scope_bytes(scope))]
        self._contents_meta.setText(" · ".join(meta))
        self._contents_meta.setVisible(bool(meta))
        self._contents_meta.setToolTip(
            tr("Only part of this folder was measured, so the breakdown "
               "covers what was reached.") if contents.truncated else
            contents.inside.replace("/", os.sep))

        # The files of a protected or kept item are listed, not offered.
        tickable = is_files and not picked and finding_case.can_tick(entity)
        drawn = ([(root_row, 0)] if root_row is not None else []) +                 [(row, 1 if root_row is not None else 0) for row in shown]
        for index, (row, depth) in enumerate(drawn):
            if index < len(self._content_row_pool):
                widget = self._content_row_pool[index]
            else:
                widget = ContentRowWidget()
                widget.toggled.connect(self._on_content_toggled)
                widget.clicked.connect(self._on_content_clicked)
                widget.ask_requested.connect(self._on_content_ask)
                self._content_row_pool.append(widget)
                self._contents_rows.addWidget(widget)
            is_root = row is root_row
            is_placeholder = measuring and not is_root
            checked = (row.path in self._checked_files
                       if tickable and not is_root and not is_placeholder
                       else False)
            # No checkbox on an item: it is a finding in its own right, with
            # its own row and its own buttons one click away. Two ways to arm
            # one thing is how a screen starts disagreeing with itself. The
            # root is the row already selected, so it is not armable here
            # either.
            widget.bind(row, selectable=(tickable and not is_root
                                         and not is_placeholder),
                        checked=checked,
                        # provisional blanks a zero size, which is what keeps
                        # the placeholder from reading as "0 B".
                        provisional=((contents.provisional or is_placeholder)
                                     and not is_root),
                        drillable=(is_items and not is_root and not is_placeholder
                                   and not row.residual),
                        askable=False, analysed=bool(self._analysed_cb
                                      and row.key
                                      and self._analysed_cb(row.key)),
                        indent=depth, strong=is_root)
            widget.setVisible(True)
        for spare in self._content_row_pool[len(drawn):]:
            spare.setVisible(False)

        self._render_remain(split)
        # The card's own heading already says "What will happen" or "What's
        # inside". This one speaks only where it adds something: which list
        # this is, or which of two branches.
        self._contents_title.setVisible(is_items or is_files or bool(action_header))

        # As drawn: a row may have been added to those that were measured.
        self._contents_hidden = hidden
        self._btn_contents_more.setVisible(bool(hidden or self._contents_pages))
        self._btn_contents_more.setText(
            tr("+{n} more", n=hidden) if hidden else tr("Show less"))

        consequence = (removal_consequence(entity, self._contents)
                       if picked and self._contents and entity.get("cloud_sync_provider")
                       else "" if is_files and not tickable
                       else removal_consequence(entity, contents))
        if (is_items and entity.get("entity_type") == "dev_workspace"
                and own_bytes(entity) > 0):
            # Real: 381 GB in the header above a list of 38 GB.
            consequence = tr(
                "{size} more is in files that belong to none of these. Open the "
                "folder in Explorer to see them.", size=_format_size(own_bytes(entity)))
        self._consequence_lbl.setText(consequence)
        self._consequence_lbl.setVisible(bool(consequence))
        self._apply_contents_style()
        self._contents_section.setVisible(True)

    def _repeats_what_is_above(self, contents) -> bool:
        """True when every row here is already a row in the panel above.

        Excluding the child entities from the ITEMS list is not enough on its
        own: a folder whose children are entities falls through to the measured
        breakdown, and that breakdown buckets by top-level child — so the same
        two projects came back a second time as components, under a different
        heading, with the same names and the same sizes.

        Dropping the individual rows instead would be worse than repeating
        them. They are usually the biggest thing in the folder, and a CONTENTS
        block that quietly omits 400 of a folder's 405 MB is not a breakdown,
        it is a wrong one. So it is all or nothing: when the section adds a
        single row of its own it is shown whole and honest, and when it adds
        nothing it does not appear. Nothing is lost either way — the rows are
        still above, with the checkbox and the risk chip this list never had.

        The unnamed remainder row is ignored on purpose: "Other data, 5 KB" is
        not a reason to keep a section that otherwise only repeats itself.
        """
        above = {_path_key(path) for path in self._shown_as_parts()}
        if not above:
            return False
        named = [row for row in contents.rows if row.path]
        if not named:
            return False
        return all(_path_key(row.path) in above for row in named)

    def _apply_contents_style(self):
        self._contents_meta.setStyleSheet(text_qss("sub"))
        self._consequence_lbl.setStyleSheet(text_qss("note"))
        for widget in self._content_row_pool:
            if not widget.isHidden():
                widget.apply_style()

    def stop_background_work(self, timeout_ms: int = 3000) -> bool:
        """Stop the contents walk. Named for the hook the app already uses.

        Destroying a widget that owns a *running* QThread aborts the process
        with 0xC0000409 and no traceback, which is how a language switch used
        to take the app down. Both the shell teardown and the test suite look
        for a method by this name, so the walk is stopped by the same
        machinery as every other background job.
        """
        self._stop_contents_walk(timeout_ms)
        return True

    def closeEvent(self, event):
        self._stop_contents_walk()
        super().closeEvent(event)

    def _on_contents_more(self):
        """A page more, or back to the first few once everything is listed."""
        self._contents_pages = self._contents_pages + 1 if self._contents_hidden else 0
        self._render_contents()

    def _on_content_toggled(self, path: str, checked: bool):
        """Tick one file of a collection.

        Only a collection of independently removable files gets boxes; the
        components of one folder go with it whether or not anyone ticks them.
        """
        if (path not in (self._current_entity.get("removable_file_paths") or [])
                or not finding_case.can_tick(self._current_entity)):
            return
        self._file_selection_active = True
        if checked:
            self._checked_files.add(path)
        else:
            self._checked_files.discard(path)
        self.file_selection_changed.emit(self._current_entity, sorted(self._checked_files))
        self._render_contents()
        self._sync_actions()

    def set_file_selection(self, paths):
        """Mirror model selection without turning an empty subset into a folder."""
        self._file_selection_active = paths is not None
        self._checked_files = set(paths or [])
        self._render_contents()
        self._sync_actions()

    def _on_content_clicked(self, key: str):
        """Drilling into an item. Nothing else - see _on_content_ask.

        Only findings have a key, so a measured folder can never get here, and
        a finding named under one opens like any other.
        """
        if key and self._drill_cb:
            self._drill_cb(key)

    def _on_content_ask(self, path: str):
        """The row's Ask AI button. Never a bare click on the row.

        A click used to do this, on a row drawn with an arrow cursor and no
        chevron - the model started because you touched a list. The original
        objection to a button on every row was that it made the list loud, and
        that still holds; it is answered by revealing the button on hover and
        on focus rather than by hiding the action inside the row.
        """
        if not (path and self._ask_ai_file_cb):
            return
        # The section has already measured this folder, off the UI thread, and
        # the figures are on screen next to the button. Handing them to the
        # request is what stops the answer disagreeing with the row above it.
        self._ask_ai_file_cb(path, self._measured_facts_for(path))

    def _measured_facts_for(self, path: str) -> dict:
        """What the Contents walk knows about *path*, or {} if it knows nothing.

        Empty for a provisional section: a row drawn before the walk finished
        carries no measurement, and inventing one is the failure this exists to
        prevent.
        """
        contents = self._contents
        if contents is None or contents.provisional:
            return {}
        wanted = _path_key(path)
        for row in contents.rows:
            if _path_key(row.path) != wanted:
                continue
            if not (row.size_bytes or row.file_count):
                return {}
            return {"size_bytes": int(row.size_bytes),
                    "file_count": int(row.file_count)}
        return {}

    def _on_crumb_clicked(self):
        if self._back_cb:
            self._back_cb()

    def set_trail(self, names: list):
        """Show where the inspector has been drilled to, or hide the crumb."""
        if not names:
            self._crumb_btn.setVisible(False)
            return
        self._crumb_btn.setText("‹  " + " / ".join(names))
        self._crumb_btn.setToolTip(tr("Back to {name}", name=names[-1]))
        self._crumb_btn.setVisible(True)

    def _apply_block_styles(self):
        """Dress every part from the shared set in app.widgets.detail."""
        for card in (self._ai_frame, self._action_card):
            card.restyle()
        for label, role in (
                (self._name_lbl, "title"), (self._bottom_lbl, "bottom"),
                (self._kind_lbl, "kind"),
                (self._path_lbl, "path"), (self._scale_lbl, "caption"),
                (self._split_lbl, "caption"),
                (self._rec_text_lbl, "reason"), (self._rec_evidence_lbl, "advice"),
                (self._scope_lbl, "note"),
                (self._contents_title, "sub"), (self._remain_title, "sub"),
                (self._parts_title, "sub"),
                (self._parts_meta, "sub"), (self._remain_meta, "sub"),
                (self._dup_meta, "sub"), (self._why_author, "caption")):
            label.setStyleSheet(text_qss(role))
        self._verdict_line.restyle()
        self._dup_rows.restyle()
        self._apply_contents_style()
        self._answers.restyle()
        style_button(self._btn_primary, "main")
        style_button(self._btn_uninstall, "main")
        style_button(self._btn_recycle,
                     "main" if self._primary == PRIMARY_RECYCLE else "danger")
        for button in (self._btn_open, self._btn_copy, self._btn_keep,
                       self._crumb_btn, self._btn_contents_more,
                       self._btn_parts_more, self._btn_select_parts):
            style_button(button, "small")

    def changeEvent(self, event):
        from PySide6.QtCore import QEvent
        if event.type() == QEvent.StyleChange:
            self._apply_block_styles()
            self._apply_contents_style()
        super().changeEvent(event)

    # ── Public API ────────────────────────────────────────────────────

    def populate(self, entity: dict):
        """Update all widgets in-place for the given entity dict."""
        path = entity.get("path", "")
        generated = (generated_parts(entity, self._entities_cb())
                     if entity.get("entity_type") == "dev_project"
                     and self._entities_cb else [])
        signature = (
            item_key(entity),
            bool(entity.get("parts_review")),
            tuple(part.get("path", "") for part in generated),
            self._blocked_reason(),
            normalize_risk(entity.get("risk", "Review")),
            entity.get("ai_status", "none"),
            entity.get("ai_explanation", ""),
            entity.get("ai_advice", ""),
            entity.get("ai_error", ""),
            str(entity.get("ai_detailed") or ""),
            entity.get("uninstall_string", ""), entity.get("own_command", ""),
            # A group is its parts, so it has changed when they have.
            tuple((p.get("path", ""), p.get("risk", ""), _entity_actionability(p))
                  for p in entity.get("group_parts") or []),
            entity.get("recommendation", ""),
            entity.get("dup_reclaimable", 0),
            tuple(entity.get("removable_duplicate_paths") or []),
            entity.get("category", ""),
            entity.get("entity_type", ""),
            entity.get("entity_type_label", ""),
            entity.get("semantic_label", ""),
            entity.get("app_version", ""),
            entity.get("app_publisher", ""),
            entity.get("install_date", ""),
            # Keep is read live from the whitelist rather than baked into the
            # dict, so marking a path changes nothing else in this tuple. Left
            # out, the inspector short-circuits on an unchanged signature and
            # goes on showing "Keep" over a path that is now kept — which is
            # why the state only appeared after closing and reopening the item.
            _entity_actionability(entity),
        )
        if path and signature == self._current_signature:
            return
        if item_key(entity) != item_key(self._current_entity):
            self._checked_files.clear()
            self._file_selection_active = False
        self._current_path = path
        self._current_entity = dict(entity)
        self._current_signature = signature
        # Read before the contents, whose heading depends on both.
        self._generated = generated
        self._bin_outlook = (bin_outlook(entity)
                             if self._destructive_action(entity) in ("recycle", "folder")
                             else BinOutlook())

        name = shown_name(entity) or tr("Unknown")
        risk = normalize_risk(entity.get("risk", "Review"))
        self._current_risk = risk
        self._activity_lbl_text = _entity_activity_text(entity)
        is_duplicate = entity.get("entity_type") == "duplicate_group"
        self._current_recommendation = (_duplicate_recommendation(entity) if is_duplicate
                                        else entity.get("recommendation", ""))

        # Header
        self._name_lbl.setText(_duplicate_title(entity) if is_duplicate else name)

        # KEPT, not KEEP. The badge reports a state and the button beside it
        # performs an action; sharing one word made the indicator read as a
        # second button and the button read as a label. The row above the
        # inspector says the same thing, because two badges disagreeing about
        # one path is what makes a screen untrustworthy.
        if entity.get("gone"):
            self._risk_badge.set_badge(_gone_badge(entity).upper(), "locked")
        elif is_kept(path):
            self._risk_badge.set_badge(tr("Kept").upper(), "locked")
        else:
            self._risk_badge.set_badge(tr(risk).upper(), _status_variant(risk))

        self._risk_badge.setToolTip(
            "" if entity.get("gone") else
            verdict_help("Kept" if is_kept(path) else risk))

        # ── Identity: what is this? ──────────────────────────────
        # The one place the type is named.
        kind = _detected_as_text(entity)
        self._kind_lbl.setText(kind)
        self._kind_lbl.setVisible(bool(kind))

        self._path_lbl.setText(
            _norm_path(_duplicate_path_preview(entity)) if is_duplicate
            else (_norm_path(path) if path else "—"))

        source = self._whole_scan_cb or self._entities_cb
        split = (_size_split(entity, source() if source else [])
                 if entity.get("entity_type") == "dev_workspace" else "")
        self._split_lbl.setText(split)
        self._split_lbl.setVisible(bool(split))
        scale = _entity_scale_text(entity, sized=not split)
        self._scale_lbl.setText(scale)
        self._scale_lbl.setVisible(bool(scale))

        caption = _verdict_caption(entity)
        self._rec_status_lbl.setText(caption)
        self._rec_status_lbl.setVisible(bool(caption))
        why, meaning = _why_lines(entity)
        self._rec_text_lbl.setText(why)
        self._rec_evidence_lbl.setText(meaning)
        self._rec_evidence_lbl.setVisible(bool(meaning))

        # ── Contents: what exactly will be removed? ────────────────
        self._populate_contents(entity)
        self._show_answers()

        if is_duplicate:
            locations = _duplicate_locations(entity)
            self._dup_meta.setText(tr("// {n} copies",
                                      n=len(locations) or _duplicate_copy_count(entity)))
            self._dup_rows.set_copies(_duplicate_copies(entity))
            self._dup_section.setVisible(True)
        else:
            self._dup_section.setVisible(False)

        # Re-apply compact local styling after badge text/state updates.
        self._apply_block_styles()

        # Buttons — actionability decides which destructive action is even
        # offered; _sync_actions decides which button leads.
        has_path = bool(path and path != "—")
        actionability = _entity_actionability(entity)
        is_group = bool(entity.get("is_group"))
        destructive = self._destructive_action(entity)
        self._state_scope(entity, destructive in ("recycle", "folder"))
        # Every copy has these two of its own.
        self._btn_open.setVisible(not is_duplicate)
        self._btn_copy.setVisible(not is_duplicate)
        self._btn_open.setEnabled(has_path and entity.get("gone") not in (MISSING, OFFLINE))
        self._btn_copy.setEnabled(has_path)

        # The checked state itself comes from the model, through set_armed().
        self._tickable = has_path and not is_group and finding_case.can_tick(entity)
        self._check_btn.setEnabled(self._tickable)
        self._check_btn.setVisible(self._tickable)

        # Keep: offered on anything with a real path that is not already
        # protected by Podbye, and never on a group, whose path names one of
        # several folders. On something already kept the button is the way
        # back out, so it says so.
        kept_now = actionability == "kept"
        can_offer = (self._keep_cb is not None and has_path and not is_group
                     and actionability not in ("protected", "missing")
                     and (kept_now or can_keep(path)))
        self._btn_keep.setVisible(can_offer)
        # "Remove from Keep" names the list it acts on. "Stop keeping" read as
        # an instruction to the user rather than a description of the button.
        self._btn_keep.setText(tr("Remove from Keep") if kept_now
                               else tr("Keep · never clean up"))
        self._btn_keep.setToolTip(
            tr("Podbye will offer this for cleanup again")
            if kept_now else
            tr("Never select or delete this, in this or any later scan"))
        self._sync_actions()


class RightSidebar(QFrame):
    """Persistent right-side inspector for selected finding details."""

    def __init__(
        self,
        open_cb: Callable,
        copy_cb: Callable,
        recycle_cb: Callable | None = None,
        uninstall_cb: Callable | None = None,
        ask_ai_cb: Callable | None = None,
        ask_ai_file_cb: Callable | None = None,
        analysed_cb: Callable | None = None,
        keep_cb: Callable | None = None,
        arm_cb: Callable | None = None,
        entities_cb: Callable | None = None,
        drill_cb: Callable | None = None,
        back_cb: Callable | None = None,
        review_parts_cb: Callable | None = None,
        recycle_parts_cb: Callable | None = None,
        windows_apps_cb: Callable | None = None,
        open_bin_cb: Callable | None = None,
        whole_scan_cb: Callable | None = None,
        blocked_cb: Callable | None = None,
        scrolls: bool = True,
        parent=None,
    ):
        super().__init__(parent)
        self.setObjectName("RightSidebar")
        self.setMinimumWidth(280)
        # *scrolls* False means something outside is the scroller and this grows
        # to its content instead — the entity-first arrangement, where the whole
        # right pane is one scroll and a viewport of its own here would be the
        # nested scrolling that arrangement exists to remove.
        self._scrolls = bool(scrolls)
        self.setSizePolicy(QSizePolicy.Expanding,
                           QSizePolicy.Expanding if scrolls else QSizePolicy.Minimum)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 10, 12, 12)
        layout.setSpacing(8)

        hdr = QHBoxLayout()
        hdr.setSpacing(8)
        # The same style as the list's title beside it: they are one level.
        # Not "selected": in this screen that word means ticked for cleanup, and
        # what is merely open is not.
        title = QLabel(tr("DETAILS"))
        apply_tactical_label(title, font_size=9, letter_spacing=2)
        hdr.addWidget(title)
        self._meta = ElidedLabel("")
        self._meta.setObjectName("Muted")
        self._meta.setStyleSheet("font-family: 'JetBrains Mono'; font-size: 9px;")
        hdr.addWidget(self._meta, stretch=1)
        self._jump = QPushButton(tr("Actions") + " ↓")
        self._jump.setObjectName("Subtle")
        self._jump.setStyleSheet("font-size: 11px; padding: 2px 6px;")
        self._jump.clicked.connect(self._show_actions)
        self._jump.hide()
        hdr.addWidget(self._jump)
        layout.addLayout(hdr)

        self._sep = QFrame()
        self._sep.setFixedHeight(1)
        layout.addWidget(self._sep)

        self._stack = QStackedWidget()
        self._stack.setSizePolicy(
            QSizePolicy.Expanding,
            QSizePolicy.Expanding if scrolls else QSizePolicy.Minimum)

        self._empty = QLabel(tr("Select a finding to inspect its metadata, risk, and AI reasoning."))
        self._empty.setAlignment(Qt.AlignCenter)
        self._empty.setWordWrap(True)
        self._empty.setObjectName("Muted")
        self._empty.setStyleSheet("font-family: 'JetBrains Mono'; font-size: 12px; padding: 22px;")
        self._stack.addWidget(self._empty)

        self._scroll = None
        if self._scrolls:
            self._scroll = QScrollArea()
            self._scroll.setWidgetResizable(True)
            self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
            self._scroll.setFrameShape(QFrame.NoFrame)
            style_container(self._scroll, "border: none; background: transparent;")

        self.detail_widget = _PreallocDetailPanel(
            open_cb=open_cb,
            copy_cb=copy_cb,
            recycle_cb=recycle_cb,
            uninstall_cb=uninstall_cb,
            ask_ai_cb=ask_ai_cb,
            ask_ai_file_cb=ask_ai_file_cb,
            analysed_cb=analysed_cb,
            keep_cb=keep_cb,
            arm_cb=arm_cb,
            entities_cb=entities_cb,
            drill_cb=drill_cb,
            back_cb=back_cb,
            review_parts_cb=review_parts_cb,
            recycle_parts_cb=recycle_parts_cb,
            windows_apps_cb=windows_apps_cb,
            open_bin_cb=open_bin_cb,
            whole_scan_cb=whole_scan_cb,
            blocked_cb=blocked_cb,
            compact=True,
        )
        style_container(self.detail_widget, "background: transparent; border: none;")
        # Preferred inside a scroll area, so it is as tall as its text needs at
        # this width. Minimum took the size hint instead, which measures wrapped
        # text at a narrow width: 815px for 741px of content.
        self.detail_widget.setSizePolicy(
            QSizePolicy.Expanding,
            QSizePolicy.Preferred if scrolls else QSizePolicy.Minimum)
        # The page the stack shows when there is something to inspect: the
        # scroll area, or the panel itself when the scrolling is somebody
        # else's job.
        if self._scroll is not None:
            self._scroll.setWidget(self.detail_widget)
            self._content_page = self._scroll
        else:
            self._content_page = self.detail_widget
        self._stack.addWidget(self._content_page)

        layout.addWidget(self._stack, stretch=1)
        if self._scroll is not None:
            bar = self._scroll.verticalScrollBar()
            bar.valueChanged.connect(self._sync_jump)
            bar.rangeChanged.connect(self._sync_jump)
        self.apply_style()
        self.clear()

    def apply_style(self):
        p = get_palette()
        detail_bg = p.get("panel_alt", "#18241e")
        faint = p.get("text_faint", "#57685e")
        line = QColor(p.get("border", "#213028"))
        line.setAlpha(58)
        line_rgba = f"rgba({line.red()}, {line.green()}, {line.blue()}, {line.alpha()})"
        # The card is back here, because there is only one pane to draw it
        # around: the parts, the thing they belong to and the part currently
        # open are all sections of this one page now.
        self.setStyleSheet(
            f"QFrame#RightSidebar {{ background: {detail_bg}; "
            f"border: 1px solid {p.get('border_alt', '#2b3d33')}; "
            f"border-radius: 2px; }}"
        )
        self._sep.setStyleSheet(f"background: {line_rgba}; border: none;")
        self._empty.setStyleSheet(
            f"font-family: 'JetBrains Mono'; font-size: 12px; "
            f"color: {faint}; padding: 22px;"
        )
        style_container(self.detail_widget, f"background: {detail_bg}; border: none;")
        self.detail_widget._apply_block_styles()

    def populate(self, entity: dict, trail: list | None = None,
                 parent_name: str = ""):
        self.detail_widget.populate(entity)
        self.detail_widget.set_trail(trail or [])
        # An item with a row in the list is ticked on that row. Two boxes for
        # one thing is one too many.
        self.detail_widget._check_btn.setVisible(
            self.detail_widget._tickable and bool(trail or parent_name))
        # Name the parent when there is one: "// part of Discord".
        if parent_name:
            # Set only when this is a part of something and nothing has been
            # drilled into, so it outranks the generic "inside".
            self._meta.setText(tr("// part of {name}", name=parent_name))
        elif trail:
            self._meta.setText(tr("// inside"))
        else:
            self._meta.setText("")
        self._stack.setCurrentWidget(self._content_page)
        self._sync_jump()
        QTimer.singleShot(0, self, self._sync_jump)     # once it is laid out

    def _first_action(self):
        """The first button that does something about the item, or None."""
        panel = self.detail_widget
        return next((button for button in (
            panel._btn_primary, panel._btn_uninstall, panel._choose_files,
            panel._btn_recycle, panel._btn_keep) if button.isVisibleTo(panel)), None)

    def _sync_jump(self, *_):
        """"Actions ↓" is there only while the buttons are further down."""
        target = self._first_action() if (
            self._scroll is not None and self._stack.currentWidget() is self._content_page
        ) else None
        below = False
        if target is not None:
            bottom = target.mapTo(self.detail_widget, target.rect().bottomLeft()).y()
            seen = self._scroll.verticalScrollBar().value() + self._scroll.viewport().height()
            below = bottom > seen
        self._jump.setVisible(below)

    def _show_actions(self):
        target = self._first_action()
        if target is not None:
            self._scroll.verticalScrollBar().setValue(
                target.mapTo(self.detail_widget, target.rect().topLeft()).y())

    def clear(self):
        self._jump.hide()
        self.detail_widget._current_path = ""
        self.detail_widget._current_entity = {}
        self.detail_widget._current_signature = ()
        self._meta.setText("")
        self._stack.setCurrentWidget(self._empty)


# Was a byte-identical copy of Quick Cleanup's; both now share one widget.
_FindingSelectionCheckBox = TacticalCheckBox


class _ProgramCopiesHeader(QFrame):
    """Opens the copies inside programs, and says why they have no checkbox."""

    toggled = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(2, 10, 2, 4)
        lay.setSpacing(4)
        self.button = QPushButton()
        self.button.setCursor(Qt.PointingHandCursor)
        self.button.clicked.connect(lambda _checked=False: self.toggled.emit())
        lay.addWidget(self.button, alignment=Qt.AlignLeft)
        self.count = WrapLabel()
        self.note = WrapLabel(tr("Programs keep their own copies of libraries. Removing "
                                 "one can stop a program from starting."))
        lay.addWidget(self.count)
        lay.addWidget(self.note)
        theme_signaller().theme_changed.connect(self._restyle)
        self._restyle()

    def _restyle(self, *_):
        style_button(self.button, "small")
        self.count.setStyleSheet(text_qss("note"))
        self.note.setStyleSheet(text_qss("note"))

    def show_group(self, things: list, opened: bool, cap: int):
        self.button.setText(("▾ " if opened else "▸ ")
                            + tr("Copies inside apps and builds"))
        n = sum(len(thing["parts"]) for thing in things)
        text = tr_count("{n:,} groups · {size}", n, singular="{n} group · {size}", n=n,
                        size=_format_size(sum(thing["size_bytes"] for thing in things)))
        if opened and len(things) > cap:
            text += " " + tr("// first {shown:,} shown — search or filter for the rest",
                             shown=cap)
        self.count.setText(text)


class ThingRow(QFrame):
    """One *thing* in the left pane: an app, a folder, a group of both.

    Two states, drawn differently: *highlighted* is the one open on the right,
    *ticked* is what cleanup would take. For a while the row had no box and
    selecting meant opening each item and finding one beside its title, so the
    list could not say how to select anything.

    An earlier box was removed because a collapsed group could not say how much
    of what was under it was ticked. This one can: it shows a dash for some and
    a tick for all, "2 of 31 selected" stands beside it, and ticking a group
    opens it, so what was just selected is on screen.
    """

    clicked = Signal(str)          # thing key
    tick_requested = Signal(str)   # thing key; the list decides what it means

    def __init__(self, thing: dict, parent=None):
        super().__init__(parent)
        self.setObjectName("ThingRow")
        self.setCursor(Qt.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Minimum)

        self._thing: dict = thing
        self._selected = False
        self._hovered = False

        outer = QHBoxLayout(self)
        outer.setContentsMargins(12, 8, 12, 8)
        outer.setSpacing(10)

        self._check = _FindingSelectionCheckBox()
        # Rows without one keep the space, so the names stay in one column.
        policy = self._check.sizePolicy()
        policy.setRetainSizeWhenHidden(True)
        self._check.setSizePolicy(policy)
        self._check.clicked.connect(self._on_ticked)
        outer.addWidget(self._check, alignment=Qt.AlignVCenter)

        # Two lines. The name shares the first with the rating and the size,
        # each in a column of its own; what is under it has the second.
        lines = QVBoxLayout()
        lines.setSpacing(3)

        title_row = QHBoxLayout()
        title_row.setSpacing(6)
        self._name_lbl = ElidedLabel("")
        self._name_lbl.setStyleSheet("font-size: 13px; font-weight: 700;")
        title_row.addWidget(self._name_lbl, stretch=1)

        # A padlock beside the name, where a state belongs. This used to be the
        # words "1 kept" in the metrics slot on the right, which read as a
        # count of something rather than a mark on the thing itself - and sat
        # in the same place as "3 selected", so a user's standing instruction
        # and a transient selection took turns in one label.
        self._lock_lbl = QLabel()
        self._lock_lbl.setVisible(False)
        self._lock_lbl.setFixedWidth(14)
        title_row.addWidget(self._lock_lbl, alignment=Qt.AlignVCenter)
        self._risk_badge = Badge(tr("Review"), "review")
        # As wide as its word, like the badges in Startups. The column is as
        # wide as the list's widest, see set_badge_width().
        self._badge_col = QWidget()
        badge_lay = QHBoxLayout(self._badge_col)
        badge_lay.setContentsMargins(4, 0, 0, 0)
        badge_lay.addWidget(self._risk_badge)
        badge_lay.addStretch()
        title_row.addWidget(self._badge_col, alignment=Qt.AlignVCenter)
        self._size_lbl = QLabel("")
        self._size_lbl.setStyleSheet(
            "font-family: 'JetBrains Mono'; font-size: 12px; font-weight: 600;")
        self._size_lbl.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self._size_lbl.setMinimumWidth(66)
        title_row.addWidget(self._size_lbl)
        lines.addLayout(title_row)

        self._meta_lbl = ElidedLabel("")
        self._meta_lbl.setObjectName("Muted")
        self._meta_lbl.setStyleSheet(
            "font-family: 'JetBrains Mono'; font-size: 10px;")
        details = QHBoxLayout()
        details.setSpacing(8)
        details.addWidget(self._meta_lbl, stretch=1)

        # The armed count. Never hidden once anything in the thing is armed —
        # a thing that is partly selected has to say so on its own row.
        self._armed_lbl = QLabel("")
        self._armed_lbl.setStyleSheet(
            "font-family: 'JetBrains Mono'; font-size: 10px;")
        self._armed_lbl.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        details.addWidget(self._armed_lbl)
        lines.addLayout(details)
        outer.addLayout(lines, stretch=1)

        self.bind(thing)

    def minimumSizeHint(self) -> QSize:
        """At least 54 px, and never less than what is in the row needs.

        setMinimumHeight(54) said only the first half: Qt takes a height set by
        hand over the contents' own, so a list that scrolled cut the badges."""
        return super().minimumSizeHint().expandedTo(QSize(0, 54))

    def set_badge_width(self, width: int):
        """Every row of a list gives the ratings the same room."""
        self._badge_col.setFixedWidth(width + 4)

    # ── binding ───────────────────────────────────────────────────

    def bind(self, thing: dict):
        """Repoint a pooled row at another thing."""
        self._thing = thing
        self._name_lbl.setText(thing.get("name") or tr("Unknown"))
        risk = normalize_risk(thing.get("risk", "Review"))
        parts = thing.get("parts") or []
        if parts and all(part.get("gone") for part in parts):
            self._risk_badge.set_badge(_gone_badge(parts[0]), "locked")
        else:
            self._risk_badge.set_badge(tr(risk), _status_variant(risk))
            self._risk_badge.setToolTip(verdict_help(risk))
        self._meta_lbl.setText(thing.get("meta", ""))
        self._meta_lbl.setToolTip(thing.get("more") or thing.get("meta", ""))
        self._size_lbl.setText(_format_size(thing.get("size_bytes", 0)))
        self.refresh_armed()
        self._apply_style()

    def key(self) -> str:
        return self._thing.get("key", "")

    def thing(self) -> dict:
        return self._thing

    def _on_ticked(self, _checked: bool = False):
        # Qt steps a three-state box through its states. What a click means
        # here is decided by the list, and the box is then redrawn from it.
        self.refresh_armed()
        self.tick_requested.emit(self.key())

    def _refresh_check(self, armed: int, tickable: int):
        self._check.setVisible(tickable > 0)
        partial = armed and (armed < tickable or self._thing.get("some_files"))
        state = (Qt.Unchecked if not armed
                 else Qt.PartiallyChecked if partial else Qt.Checked)
        self._check.blockSignals(True)
        self._check.setTristate(False)
        self._check.setCheckState(state)
        self._check.blockSignals(False)
        name = self._thing.get("name", "")
        self._check.setAccessibleName(name)
        self._check.setToolTip(
            tr("Include this in the cleanup selection") if tickable == 1 else
            tr("Select every part that can be removed ({n})", n=tickable))
        self._check.update()

    def refresh_armed(self):
        armed = int(self._thing.get("armed", 0) or 0)
        total = len(self._thing.get("parts") or [])
        self._refresh_check(armed, len(self._thing.get("tickable") or []))
        kept = int(self._thing.get("kept", 0) or 0)
        p = get_palette()
        if armed and armed == total:
            # "all 1 selected" on a thing with one part is noise; it is just
            # selected.
            self._armed_lbl.setText(tr("selected") if total == 1
                                    else tr("all {n} selected", n=total))
            colour = p.get("accent", "#7cc596")
        elif armed:
            self._armed_lbl.setText(tr("{n} of {total} selected",
                                       n=armed, total=total))
            colour = p.get("accent", "#7cc596")
        elif kept:
            # The lock carries this now; repeating it as text would say the
            # same thing twice in one row.
            self._armed_lbl.setText("")
            colour = p.get("text_faint", "#57685e")
        else:
            self._armed_lbl.setText("")
            colour = p.get("text_faint", "#57685e")
        self._armed_lbl.setStyleSheet(
            f"font-family: 'JetBrains Mono'; font-size: 10px; color: {colour};")

        # Drawn in the palette, at the row's own scale, so it reads as part of
        # the interface rather than as a sticker on top of it.
        if kept:
            from app.widgets.logo import lock_pixmap
            ratio = self.devicePixelRatioF() or 1.0
            self._lock_lbl.setPixmap(
                lock_pixmap(p.get("text_dim", "#8a9b8f"), 12, ratio))
            self._lock_lbl.setToolTip(
                tr("You are keeping this — Podbye will never select or delete it"))
        self._lock_lbl.setVisible(bool(kept))

    # ── interaction / paint ───────────────────────────────────────

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.clicked.emit(self.key())
        super().mousePressEvent(event)

    def enterEvent(self, event):
        self._hovered = True
        self._apply_style()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hovered = False
        self._apply_style()
        super().leaveEvent(event)

    def set_selected(self, selected: bool):
        self._selected = selected
        self._apply_style()

    def _apply_style(self):
        p = get_palette()
        # The armed count below is text and must always be refreshed; the
        # sheets above it are the expensive part, and only change with these.
        if not restyle_needed(self, (self._selected, self._hovered, id(p))):
            self.refresh_armed()
            return
        primary = p.get("text", "#d6e2da")
        if self._selected:
            accent = p.get("accent", "#7cc596")
            self.setStyleSheet(
                f"QFrame#ThingRow {{ background: {p.get('accent_soft', '#1b2e22')}; "
                f"border-left: 3px solid {accent}; "
                f"border-top: 1px solid {p.get('border_hover', '#3a5648')}; "
                f"border-bottom: 1px solid {p.get('border_hover', '#3a5648')}; "
                f"border-right: 1px solid {p.get('border_hover', '#3a5648')}; }}")
        elif self._hovered:
            self.setStyleSheet(
                f"QFrame#ThingRow {{ background: {p.get('panel_hover', '#1d2c25')}; "
                f"border: 1px solid {p.get('border', '#213028')}; }}")
        else:
            # As thick as the other two, so no row grows when it is pointed at.
            self.setStyleSheet(
                "QFrame#ThingRow { background: transparent; "
                "border: 1px solid transparent; }")
        self._name_lbl.setStyleSheet(
            f"font-size: 13px; font-weight: 700; color: {primary};")
        self._meta_lbl.setStyleSheet(
            f"font-family: 'JetBrains Mono'; font-size: 10px; "
            f"color: {p.get('text_dim', '#8a9b8f')};")
        self._size_lbl.setStyleSheet(
            f"font-family: 'JetBrains Mono'; font-size: 12px; "
            f"font-weight: 600; color: {primary};")
        self.refresh_armed()


def _gone_badge(entity: dict) -> str:
    return (tr("One copy") if entity.get("gone") == LAST_COPY
            else tr("Copies missing") if entity.get("gone") == KEEPER_GONE
            else tr("Offline") if entity.get("gone") == OFFLINE else tr("Not found"))


class PartRow(QFrame):
    """One selectable part in the right pane — the only place arming happens.

    A part is a concrete thing on disk: a cache folder, an app's data folder, a
    bucket of loose files. Its row states its own risk and its own reason, so
    the checkbox is never a click on something the user has not read.
    """

    clicked = Signal(int)            # source row
    check_toggled = Signal(int, bool)
    keep_toggled = Signal(str)       # path

    def __init__(self, source_row: int, entity: dict, checked: bool = False,
                 parent=None):
        super().__init__(parent)
        self.setObjectName("PartRow")
        self.setCursor(Qt.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Minimum)
        # One line. It was two, and the second carried the whole reason —
        # "617 files · 31 folders · Node.js Dependencies · in Local · Known
        # directory: node_modules" — of which only the counts differ between
        # the siblings in a list. The rest is the same sentence repeated down
        # the pane, and it is said properly in the inspector below, on the part
        # you actually picked. The tooltip keeps it for the pointer.
        self.setMinimumHeight(34)

        self._source_row = source_row
        self._entity = entity
        self._selected = False
        self._hovered = False

        outer = QHBoxLayout(self)
        outer.setContentsMargins(12, 4, 12, 4)
        outer.setSpacing(10)

        self._check_btn = _FindingSelectionCheckBox()
        self._check_btn.clicked.connect(
            lambda checked_: self.check_toggled.emit(self._source_row, checked_))
        outer.addWidget(self._check_btn, alignment=Qt.AlignVCenter)

        self._name_lbl = ElidedLabel("")
        self._name_lbl.setStyleSheet("font-size: 13px; font-weight: 650;")
        outer.addWidget(self._name_lbl, stretch=3)

        # What differs between one part and the next, on the same line as the
        # name: how much is in it. Everything the siblings share went to the
        # tooltip and to the inspector.
        self._why_lbl = ElidedLabel("")
        self._why_lbl.setObjectName("Muted")
        self._why_lbl.setStyleSheet(
            "font-family: 'JetBrains Mono'; font-size: 10px;")
        outer.addWidget(self._why_lbl, stretch=2)

        self._risk_badge = Badge(tr("Review"), "review")
        outer.addWidget(self._risk_badge, alignment=Qt.AlignVCenter)

        self._size_lbl = QLabel("")
        self._size_lbl.setStyleSheet(
            "font-family: 'JetBrains Mono'; font-size: 12px; font-weight: 600;")
        self._size_lbl.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self._size_lbl.setMinimumWidth(78)
        outer.addWidget(self._size_lbl)

        self.bind(source_row, entity, checked)

    def bind(self, source_row: int, entity: dict, checked: bool):
        self._source_row = source_row
        self._entity = entity
        is_duplicate = entity.get("entity_type") == "duplicate_group"
        self._name_lbl.setText(_duplicate_title(entity) if is_duplicate
                               else shown_name(entity) or tr("Unknown"))
        self._size_lbl.setText(as_whole(entity).get("size", "\u2014"))
        self._why_lbl.setText(_part_scale_text(entity))
        self.setToolTip(_part_reason_text(entity))

        action = _entity_actionability(entity)
        if action == "missing":
            self._risk_badge.set_badge(_gone_badge(entity), "locked")
        elif action == "kept":
            # "locked", not a risk colour: Keep is the user's own decision,
            # not a warning about the files. "Kept" because this reports what
            # is true of the path, not what pressing something would do.
            self._risk_badge.set_badge(tr("Kept"), "locked")
        else:
            risk = normalize_risk(entity.get("risk", "Review"))
            self._risk_badge.set_badge(tr(risk), _status_variant(risk))

        selectable = finding_case.can_tick(entity)
        policy = self._check_btn.sizePolicy()
        policy.setRetainSizeWhenHidden(True)
        self._check_btn.setSizePolicy(policy)
        self._check_btn.setVisible(selectable)
        self._check_btn.setEnabled(selectable)
        self._check_btn.blockSignals(True)
        self._check_btn.setChecked(bool(checked) and selectable)
        self._check_btn.blockSignals(False)
        self._apply_style()

    def source_row(self) -> int:
        return self._source_row

    def entity(self) -> dict:
        return self._entity

    def set_checked(self, checked: bool):
        self._check_btn.blockSignals(True)
        self._check_btn.setChecked(checked and self._check_btn.isEnabled())
        self._check_btn.blockSignals(False)
        self._check_btn.update()

    def set_selected(self, selected: bool):
        self._selected = selected
        self._apply_style()

    def mousePressEvent(self, event):
        if (event.button() == Qt.LeftButton
                and not self._check_btn.geometry().contains(
                    event.position().toPoint())):
            self.clicked.emit(self._source_row)
        super().mousePressEvent(event)

    def enterEvent(self, event):
        self._hovered = True
        self._apply_style()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hovered = False
        self._apply_style()
        super().leaveEvent(event)

    def _apply_style(self):
        p = get_palette()
        if not restyle_needed(self, (self._selected, self._hovered, id(p))):
            self._check_btn.update()
            return
        primary = p.get("text", "#d6e2da")
        if self._selected:
            self.setStyleSheet(
                f"QFrame#PartRow {{ background: {p.get('accent_soft', '#1b2e22')}; "
                f"border-left: 3px solid {p.get('accent', '#7cc596')}; }}")
        elif self._hovered:
            self.setStyleSheet(
                f"QFrame#PartRow {{ background: {p.get('panel_hover', '#1d2c25')}; "
                f"border: none; }}")
        else:
            self.setStyleSheet(
                "QFrame#PartRow { background: transparent; border: none; }")
        # transparent, explicitly. A label carrying its own stylesheet fills
        # its rect with the inherited window colour, and that colour is the
        # panel's — so a row highlight showed only in the gaps between the
        # labels, which is the partial band that was reported. Measured on a
        # hovered row: the gaps painted #1f2c24 while every label area stayed
        # #19231c.
        self._name_lbl.setStyleSheet(
            f"background: transparent; font-size: 13px; font-weight: 650; "
            f"color: {primary};")
        self._why_lbl.setStyleSheet(
            f"background: transparent; font-family: 'JetBrains Mono'; "
            f"font-size: 10px; color: {p.get('text_dim', '#8a9b8f')};")
        self._size_lbl.setStyleSheet(
            f"background: transparent; font-family: 'JetBrains Mono'; "
            f"font-size: 12px; font-weight: 600; color: {primary};")
        self._check_btn.update()


def _group_risk(group: dict) -> str:
    """The most cautious risk in a group — a header must never look safer
    than the least safe thing folded under it."""
    entities = list(group.get("members") or [])
    if group.get("root") is not None:
        entities.append(group["root"])
    # What is gone cannot make the rest any riskier.
    entities = [e for e in entities if not e.get("gone")] or entities
    worst, worst_idx = "Safe", -1
    for e in entities:
        risk = normalize_risk(e.get("risk", "Review"))
        idx = _GROUP_RISK_ORDER.get(risk, 0)
        if idx > worst_idx:
            worst, worst_idx = risk, idx
    return worst


# Protected outranks everything: a group holding one protected item must say so.
_GROUP_RISK_ORDER = {"Safe": 0, "Optional": 1, "Review": 2, "Protected": 3}


class FolderTreeView(QFrame):
    """Browse the scan by folder instead of by classification.

    Every other view answers "what is this?", which is a judgement and can be
    wrong: WSL was filed under Virtual Machines because two .vhdx images
    outweighed 619 DLLs, and Discord under Media. This answers "where is it?",
    which is never a judgement — so when a label is wrong the user is not
    stuck. It is also the view that makes "what is eating my disk" answerable
    by following the biggest number down, the way every disk tool works.
    """

    entity_activated = Signal(dict)     # user picked a folder that is a finding

    def __init__(self, parent=None, on_back: Callable = None):
        super().__init__(parent)
        self.on_back = on_back
        self.setObjectName("Panel")
        self._root: PathNode | None = None
        self._build_ui()

    def _build_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 16, 20, 16)
        layout.setSpacing(12)

        nav = QHBoxLayout()
        nav.setSpacing(12)
        back = QPushButton(tr("← Back to Overview"))
        back.setObjectName("Subtle")
        back.setStyleSheet("font-size: 11px; padding: 6px 12px;")
        back.setCursor(Qt.PointingHandCursor)
        back.clicked.connect(lambda: self.on_back() if self.on_back else None)
        nav.addWidget(back)

        title = QLabel(tr("BY FOLDER"))
        apply_tactical_label(title, font_size=14, letter_spacing=3)
        nav.addWidget(title)

        self._summary_lbl = QLabel("")
        self._summary_lbl.setObjectName("Muted")
        self._summary_lbl.setStyleSheet(
            "font-family: 'JetBrains Mono'; font-size: 11px;")
        nav.addWidget(self._summary_lbl)
        nav.addStretch()
        layout.addLayout(nav)

        hint = QLabel(tr("Sizes include everything inside a folder. "
                         "Largest first, so the space is always the top row."))
        hint.setObjectName("Dim")
        hint.setStyleSheet("font-size: 11px;")
        hint.setWordWrap(True)
        layout.addWidget(hint)

        self._tree = QTreeWidget()
        self._tree.setObjectName("FolderTree")
        self._tree.setColumnCount(3)
        self._tree.setHeaderLabels([tr("FOLDER"), tr("SIZE"), tr("ITEMS")])
        self._tree.setRootIsDecorated(True)
        self._tree.setUniformRowHeights(True)
        self._tree.setAlternatingRowColors(False)
        self._tree.setSelectionMode(QAbstractItemView.SingleSelection)
        self._tree.setColumnWidth(0, 620)
        self._tree.header().setStretchLastSection(False)
        self._tree.header().setSectionResizeMode(0, QHeaderView.Stretch)
        self._tree.header().setSectionResizeMode(1, QHeaderView.Fixed)
        self._tree.header().setSectionResizeMode(2, QHeaderView.Fixed)
        self._tree.setColumnWidth(1, 110)
        self._tree.setColumnWidth(2, 90)
        for col, align in ((1, Qt.AlignRight), (2, Qt.AlignRight)):
            item = self._tree.headerItem()
            item.setTextAlignment(col, align | Qt.AlignVCenter)
        self._tree.itemExpanded.connect(self._on_expanded)
        self._tree.itemActivated.connect(self._on_activated)
        self._tree.itemClicked.connect(self._on_activated)
        install_header_fit(self._tree)
        layout.addWidget(self._tree, stretch=1)
        self._apply_style()

    def _apply_style(self):
        p = get_palette()
        self._tree.setStyleSheet(
            f"QTreeWidget#FolderTree {{ background: {p.get('panel_alt', '#18241e')}; "
            f"border: 1px solid {p.get('border', '#213028')}; "
            f"font-family: 'JetBrains Mono'; font-size: 11px; "
            f"selection-background-color: {p.get('accent_soft', '#1b2e22')}; "
            f"selection-color: {p.get('text', '#d6e2da')}; }} "
            f"QTreeWidget#FolderTree::item {{ padding: 5px 4px; border: none; }} "
            f"QHeaderView::section {{ background: {p.get('panel', '#141d18')}; "
            f"color: {p.get('text_faint', '#57685e')}; border: none; "
            f"border-bottom: 1px solid {p.get('border', '#213028')}; "
            f"padding: 8px 6px; font-family: 'Silkscreen', 'JetBrains Mono'; "
            f"font-size: 8px; letter-spacing: 1px; }}"
        )

    # ── population ────────────────────────────────────────────────

    def set_entities(self, entities: list):
        """Rebuild the tree. Only the top level is materialised up front —
        a full C:/ scan is ~1,200 entities and several thousand folders, and
        building every QTreeWidgetItem eagerly stalls the screen."""
        self._root = collapse_single_child_chains(build_tree(entities))
        self._tree.clear()
        self._summary_lbl.setText(
            tr("// {size} across {n:,} items",
               size=_format_size(self._root.size_bytes),
               n=self._root.entity_count))
        for node in self._root.sorted_children():
            self._tree.addTopLevelItem(self._make_item(node))

    def _make_item(self, node: PathNode) -> QTreeWidgetItem:
        item = QTreeWidgetItem([node.name,
                                _format_size(node.size_bytes),
                                f"{node.entity_count:,}"])
        item.setTextAlignment(1, Qt.AlignRight | Qt.AlignVCenter)
        item.setTextAlignment(2, Qt.AlignRight | Qt.AlignVCenter)
        item.setData(0, Qt.UserRole, node)
        item.setToolTip(0, node.path)
        if node.entity is not None:
            risk = normalize_risk(node.entity.get("risk", "Review"))
            item.setForeground(0, QBrush(QColor(_risk_fg(risk))))
        if node.children:
            # A placeholder child gives the expand arrow without building the
            # subtree; _on_expanded swaps it for the real rows on first open.
            item.addChild(QTreeWidgetItem(["…"]))
        return item

    def _on_expanded(self, item: QTreeWidgetItem):
        node = item.data(0, Qt.UserRole)
        if node is None:
            return
        if item.childCount() == 1 and item.child(0).data(0, Qt.UserRole) is None:
            item.takeChildren()
            for child in node.sorted_children():
                item.addChild(self._make_item(child))

    def _on_activated(self, item: QTreeWidgetItem, _column: int = 0):
        node = item.data(0, Qt.UserRole)
        if node is not None and node.entity is not None:
            self.entity_activated.emit(node.entity)


# The list beside the panel: the least it gets, and what it leaves the panel.
_LIST_MIN_WIDTH = 300
_PANEL_NEEDS = 430


class CategoryDetailView(QFrame):
    """Category drill-down using a calmer list with right-side inspection."""

    #: Raised by the Ask AI dialog when no model is configured. Forwarded to
    #: the dashboard and on to the shell, which is the only object that knows
    #: where Settings is.
    ai_settings_requested = Signal()
    #: "Scan again" in the inspector, over results cleanup will not act on.
    #: The way out of a program was opened: its uninstaller, or Windows' list.
    leaving = Signal(object)

    def __init__(self, parent=None, on_back: Callable = None):
        super().__init__(parent)
        self.on_back = on_back
        self.category: Optional[str] = None
        self.entities: list = []
        self._scan_state = None
        self._session_context = None
        # Item keys, not paths: one folder can be listed as several items.
        self._selected_key: str = ""
        # What the inspector is showing, and how it got there. Equal to
        # the selection until someone drills into an item.
        self._inspected_key: str = ""
        self._inspect_trail: list = []
        # [(source row, entity)] while a project's generated parts are open.
        self._review_rows: list = []
        # Left pane: one pooled row per thing. Right pane: one per part, and
        # _row_widgets maps a part's key to its row so a single entity update
        # can find it without a rebuild.
        self._row_pool: list[ThingRow] = []
        self._resolved: dict = {}       # keep_list.remember(), for this category
        self._row_widgets: dict[str, PartRow] = {}
        self._things_by_key: dict[str, dict] = {}
        self._selected_thing_key: str = ""
        self._app_index_cache: dict | None = None

        self.setObjectName("Panel")
        self._build_ui()

    def _build_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 16, 20, 16)
        layout.setSpacing(12)

        # Navigation header
        nav = QHBoxLayout()
        nav.setSpacing(12)

        back_btn = QPushButton(tr("← Back to Overview"))
        back_btn.setObjectName("Subtle")
        back_btn.setStyleSheet("font-size: 11px; padding: 6px 12px;")
        back_btn.setCursor(Qt.PointingHandCursor)
        back_btn.clicked.connect(lambda: self.on_back() if self.on_back else None)
        nav.addWidget(back_btn)

        self._title_lbl = QLabel(tr("CATEGORY"))
        self._title_lbl.setStyleSheet(
            "font-family: 'Silkscreen', 'JetBrains Mono'; font-size: 14px; letter-spacing: 3px;"
        )
        nav.addWidget(self._title_lbl)

        self._stats_lbl = QLabel(tr("// 0 items"))
        self._stats_lbl.setObjectName("Muted")
        self._stats_lbl.setStyleSheet("font-family: 'JetBrains Mono'; font-size: 10px;")
        nav.addWidget(self._stats_lbl)

        nav.addStretch()

        # Sort dropdown
        sort_lbl = QLabel(tr("SORT:"))
        sort_lbl.setObjectName("Muted")
        sort_lbl.setStyleSheet("font-family: 'Silkscreen', 'JetBrains Mono'; font-size: 9px;")
        nav.addWidget(sort_lbl)

        # A dropdown (not a cycling button) so the user can see every sort
        # option and what they're choosing.
        self._sort_combo = TacticalComboBox()
        for key, label in FindingsFilterProxy.SORT_KEYS:
            self._sort_combo.addItem(tr(label), key)
        self._sort_combo.setCurrentIndex(0)
        self._sort_combo.apply_reference_style(get_palette(), compact=True)
        self._sort_combo.currentIndexChanged.connect(self._on_sort_changed)
        nav.addWidget(self._sort_combo)

        layout.addLayout(nav)

        # Duplicates only: what they are, and what the comparison did not read.
        self._dup_header = QWidget()
        self._dup_header_lay = QVBoxLayout(self._dup_header)
        self._dup_header_lay.setContentsMargins(0, 0, 0, 0)
        self._dup_header_lay.setSpacing(8)
        self._dup_intro = WrapLabel(tr(
            "A duplicate is a file with exactly the same contents as another one, "
            "whatever its name. “Keep one copy, select the rest” ticks the extra copies "
            "and leaves the newest of each. Nothing is removed until you confirm."))
        self._dup_header_lay.addWidget(self._dup_intro)
        self._dup_header.setVisible(False)
        layout.addWidget(self._dup_header)
        self._comparison: DuplicateStrip | None = None

        # AI status bar
        ai_bar = QHBoxLayout()
        ai_bar.setSpacing(16)

        self._ai_summary_lbl = QLabel("")
        self._ai_summary_lbl.setVisible(False)
        self._ai_summary_lbl.setStyleSheet(
            f"font-family: 'JetBrains Mono'; font-size: 11px; color: {get_palette().get('text_faint', '#57685e')};"
        )
        ai_bar.addWidget(self._ai_summary_lbl)
        ai_bar.addStretch()

        layout.addLayout(ai_bar)

        # Filter/search
        filter_row = QHBoxLayout()
        self._search = QLineEdit()
        self._search.setPlaceholderText(tr("Search…"))
        self._search.setFixedWidth(280)
        self._search.setStyleSheet(
            "QLineEdit { padding: 6px 10px; border-radius: 2px; }"
        )
        filter_row.addWidget(self._search)

        filter_row.addSpacing(4)

        # Risk filter chips — uniform tactical labels, theme-aware accents.
        # "All" is a reset rather than a fifth risk: it turns every chip back
        # on. Startups had this chip and Findings did not, so an identical row
        # of chips answered a click differently depending on the screen.
        self._all_risks_btn = QPushButton(tr("All"))
        self._all_risks_btn.setCheckable(True)
        self._all_risks_btn.setChecked(True)
        self._all_risks_btn.setObjectName("Subtle")
        self._all_risks_btn.setCursor(Qt.PointingHandCursor)
        self._all_risks_btn.clicked.connect(self._on_all_risks_clicked)
        filter_row.addWidget(self._all_risks_btn)

        self._risk_btns: dict[str, QPushButton] = {}
        for risk in RISK_ORDER:
            # tr(): the chip labels were the only risk names left in English.
            btn = QPushButton(tr(risk))
            btn.setCheckable(True)
            btn.setChecked(True)
            btn.setObjectName("Subtle")
            btn.setCursor(Qt.PointingHandCursor)
            btn.clicked.connect(self._apply_risk_filter)
            filter_row.addWidget(btn)
            self._risk_btns[risk] = btn

        filter_row.addStretch()
        layout.addLayout(filter_row)
        self._refresh_risk_chip_styles()

        # Selection bar
        sel_bar = QHBoxLayout()
        sel_bar.setSpacing(10)

        self._sel_count_lbl = QLabel(tr("0 selected"))
        self._sel_count_lbl.setObjectName("Dim")
        self._sel_count_lbl.setStyleSheet("font-family: 'JetBrains Mono'; font-size: 11px;")
        sel_bar.addWidget(self._sel_count_lbl)

        self._sel_size_lbl = QLabel("")
        self._sel_size_lbl.setObjectName("Dim")
        self._sel_size_lbl.setStyleSheet("font-family: 'JetBrains Mono'; font-size: 11px;")
        sel_bar.addWidget(self._sel_size_lbl)

        sel_bar.addStretch()

        # Bulk select, both buttons — shown only for disposable-data categories
        # (see _BULK_SELECT_CATEGORIES). They select items passing the current
        # filters, skipping anything Protected.
        self._btn_select_all = QPushButton(tr("Select all"))
        self._btn_select_all.setObjectName("Subtle")
        self._btn_select_all.setStyleSheet("font-size: 10px; padding: 2px 8px;")
        self._btn_select_all.setCursor(Qt.PointingHandCursor)
        self._btn_select_all.clicked.connect(self._select_all_visible)
        self._btn_select_all.setVisible(False)
        sel_bar.addWidget(self._btn_select_all)
        self._select_by_risk = QPushButton(tr("Select by risk…"))
        self._select_by_risk.setObjectName("Subtle")
        self._select_by_risk.setStyleSheet("font-size: 10px; padding: 2px 8px;")
        menu = QMenu(self._select_by_risk)
        menu.setObjectName("SelectByRisk")
        self._risk_actions = {}
        for risk in ("Safe", "Optional", "Review"):
            action = menu.addAction(tr(risk))
            action.triggered.connect(lambda checked=False, tier=risk: self._select_risk(tier))
            self._risk_actions[risk] = action
        menu.aboutToShow.connect(self._refresh_select_all_label)
        self._select_by_risk.setMenu(menu)
        self._select_by_risk.setVisible(False)
        sel_bar.addWidget(self._select_by_risk)

        # Duplicates only, where a tick means the extra copies of a group.
        self._btn_keep_one = QPushButton(tr("Keep one copy, select the rest"))
        self._btn_keep_one.setObjectName("Subtle")
        self._btn_keep_one.setStyleSheet("font-size: 10px; padding: 2px 8px;")
        self._btn_keep_one.setCursor(Qt.PointingHandCursor)
        self._btn_keep_one.setToolTip(tr(
            "Selects the extra copies of every listed group and leaves the newest. "
            "Groups with a copy marked Keep are left out."))
        self._btn_keep_one.clicked.connect(self._select_extra_copies)
        self._btn_keep_one.setVisible(False)
        sel_bar.addWidget(self._btn_keep_one)

        self._btn_clear_sel = QPushButton(tr("Clear"))
        self._btn_clear_sel.setObjectName("Subtle")
        self._btn_clear_sel.setStyleSheet("font-size: 10px; padding: 2px 8px;")
        self._btn_clear_sel.setCursor(Qt.PointingHandCursor)
        self._btn_clear_sel.clicked.connect(self._clear_selection_state)
        self._btn_clear_sel.setVisible(False)
        sel_bar.addWidget(self._btn_clear_sel)

        self._btn_clean = QPushButton(tr("Review selection…"))
        self._btn_clean.setObjectName("Primary")
        self._btn_clean.setStyleSheet("font-size: 11px; padding: 4px 14px;")
        self._btn_clean.setCursor(Qt.PointingHandCursor)
        self._btn_clean.setEnabled(False)
        self._btn_clean.clicked.connect(self._show_cleanup)
        sel_bar.addWidget(self._btn_clean)

        layout.addLayout(sel_bar)

        # Model / proxy
        self._model = FindingsTableModel(self)
        self._proxy = FindingsFilterProxy(self)
        self._proxy.setSourceModel(self._model)
        self._proxy.set_sort_key("largest")
        self._proxy.setDynamicSortFilter(True)
        self._proxy.sort(COL_NAME, Qt.AscendingOrder)
        self._model.dataChanged.connect(self._on_model_data_changed)

        # Wire search to proxy via 200ms debounce (avoid O(n) filter on every keystroke)
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(200)
        self._search_timer.timeout.connect(self._apply_search_now)

        # The rows of a long list still to be built, see _populate_rows().
        self._rows_waiting: list = []
        self._own_rows = 0
        self._rows_timer = QTimer(self)
        self._rows_timer.setSingleShot(True)
        self._rows_timer.setInterval(0)
        self._rows_timer.timeout.connect(self._build_more_rows)
        self._search.textChanged.connect(self._on_search_text_changed)

        self._results_shell = QWidget()
        results_shell_layout = QHBoxLayout(self._results_shell)
        results_shell_layout.setContentsMargins(0, 0, 0, 0)
        results_shell_layout.setSpacing(12)

        self._results_stack = QWidget()
        self._results_stack.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self._results_stack_layout = QVBoxLayout(self._results_stack)
        self._results_stack_layout.setContentsMargins(0, 0, 0, 0)
        self._results_stack_layout.setSpacing(0)
        results_shell_layout.addWidget(self._results_stack, stretch=4)

        # ── Left pane: the things ────────────────────────────────
        # Apps and folders. Clicking a row opens it on the right; its box adds
        # it to the cleanup selection.
        self._list_panel = QFrame()
        self._list_panel.setObjectName("PanelAlt")
        self._list_panel.setMinimumHeight(320)
        self._list_panel.setMinimumWidth(_LIST_MIN_WIDTH)
        # A name keeps its room beside the rating in a small window too. The
        # words for the ratings are up to twice as long in some languages.
        self._list_wanted = _LIST_MIN_WIDTH + 4 + max(
            Badge(tr(risk)).sizeHint().width()
            for risk in ("Safe", "Optional", "Review", "Protected"))
        self._list_panel.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        list_outer = QVBoxLayout(self._list_panel)
        list_outer.setContentsMargins(0, 0, 0, 0)
        list_outer.setSpacing(0)

        list_hdr = QHBoxLayout()
        list_hdr.setContentsMargins(14, 12, 14, 10)
        list_hdr.setSpacing(8)
        self._list_title_lbl = QLabel(tr("APPS & FOLDERS"))
        apply_tactical_label(self._list_title_lbl, font_size=9, letter_spacing=2)
        list_hdr.addWidget(self._list_title_lbl)
        self._list_count_lbl = meta_caption(tr("// 0 visible"))
        list_hdr.addWidget(self._list_count_lbl)
        list_hdr.addStretch()
        list_outer.addLayout(list_hdr)
        # A missing checkbox reads as a fault unless somebody says why.
        self._no_box_lbl = QLabel("")
        self._no_box_lbl.setWordWrap(True)
        self._no_box_lbl.setContentsMargins(14, 0, 14, 10)
        self._no_box_lbl.setVisible(False)
        list_outer.addWidget(self._no_box_lbl)

        self._list_sep = QFrame()
        self._list_sep.setFixedHeight(1)
        list_outer.addWidget(self._list_sep)

        self._list_scroll = QScrollArea()
        self._list_scroll.setWidgetResizable(True)
        self._list_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._list_scroll.setFrameShape(QFrame.NoFrame)
        style_container(self._list_scroll, "border: none; background: transparent;")

        self._list_host = QWidget()
        self._list_layout = QVBoxLayout(self._list_host)
        self._list_layout.setContentsMargins(10, 8, 22, 8)
        self._list_layout.setSpacing(6)
        # Persistent empty-state label + trailing stretch. Pooled rows are
        # inserted between them, so neither is recreated on every filter pass.
        self._list_empty_lbl = QLabel(tr("No findings match the current search or status filters."))
        self._list_empty_lbl.setAlignment(Qt.AlignCenter)
        self._list_empty_lbl.setObjectName("Muted")
        self._list_empty_lbl.setStyleSheet("font-size: 13px; padding: 24px 0px;")
        self._list_empty_lbl.setWordWrap(True)
        self._list_empty_lbl.setVisible(False)
        self._list_layout.addWidget(self._list_empty_lbl)
        # Duplicates only, under the user's own files.
        self._apps_open = False
        self._apps_header = _ProgramCopiesHeader()
        self._apps_header.toggled.connect(self._toggle_program_copies)
        self._apps_header.setVisible(False)
        self._list_layout.addWidget(self._apps_header)
        self._list_layout.addStretch()
        self._list_scroll.setWidget(self._list_host)
        list_outer.addWidget(self._list_scroll, stretch=1)
        self._results_stack_layout.addWidget(self._list_panel, stretch=1)

        # ── Right pane: one inspector, one scrollbar ────────────
        self._right_sidebar = RightSidebar(
            open_cb=self._open_in_explorer,
            copy_cb=self._copy_path,
            recycle_cb=self._show_selected_cleanup,
            uninstall_cb=self._handle_deep_uninstall,
            ask_ai_cb=self._on_ask_ai,
            ask_ai_file_cb=self._on_ask_ai_file,
            analysed_cb=self._has_explanation,
            keep_cb=self._toggle_keep,
            arm_cb=self._arm_item,
            entities_cb=self._all_entities,
            drill_cb=self._drill_into,
            back_cb=self._drill_back,
            review_parts_cb=self._review_generated_parts,
            recycle_parts_cb=self._clean_parts,
            windows_apps_cb=self._open_windows_apps,
            open_bin_cb=self._open_recycle_bin,
            whole_scan_cb=self._whole_scan,
            blocked_cb=self._cleanup_blocked_reason,
        )
        self._detail_widget = self._right_sidebar.detail_widget
        # Arming and opening both come from rows the inspector owns now, so
        # they arrive as signals from it rather than from a pane of our own.
        self._detail_widget.part_clicked.connect(self._select_source_row)
        self._detail_widget.part_toggled.connect(self._set_checked_state)
        self._detail_widget.parts_select_all.connect(self._select_all_parts)
        self._detail_widget.file_selection_changed.connect(self._on_file_selection_changed)
        self._detail_widget._choose_files.clicked.connect(self._choose_folder_files)
        # The panel has its share up to a readable width; the list has the rest.
        self._right_sidebar.setMaximumWidth(PANEL_MAX_WIDTH)
        results_shell_layout.addWidget(self._right_sidebar, stretch=7)

        soft_line = QColor(get_palette().get("border", "#213028"))
        soft_line.setAlpha(58)
        line_rgba = (
            f"rgba({soft_line.red()}, {soft_line.green()}, "
            f"{soft_line.blue()}, {soft_line.alpha()})"
        )
        self._list_sep.setStyleSheet(f"background: {line_rgba}; border: none;")
        self._right_sidebar.apply_style()

        layout.addWidget(self._results_shell, stretch=1)

        # Cap notice — hidden unless the result was truncated
        self._cap_lbl = QLabel("")
        self._cap_lbl.setObjectName("Dim")
        self._cap_lbl.setStyleSheet(
            f"font-family: 'JetBrains Mono'; font-size: 10px; "
            f"color: {get_palette().get('review', '#d8b46a')};"
        )
        self._cap_lbl.setVisible(False)
        layout.addWidget(self._cap_lbl)

        # Footer — must be created before proxy signals are connected,
        # because setSourceModel fires modelReset immediately.
        footer = QHBoxLayout()
        self._footer_lbl = QLabel(tr("Showing 0 of 0 items"))
        self._footer_lbl.setObjectName("Muted")
        self._footer_lbl.setStyleSheet("font-family: 'JetBrains Mono'; font-size: 10px;")
        self._footer_lbl.setVisible(False)
        footer.addWidget(self._footer_lbl)
        footer.addStretch()
        layout.addLayout(footer)

        # Connect proxy reset/insert/remove signals only after _footer_lbl exists
        self._proxy.modelReset.connect(self._update_footer)
        self._proxy.rowsInserted.connect(self._update_footer)
        self._proxy.rowsRemoved.connect(self._update_footer)

    def _apply_title_color(self):
        """Re-tint the category title from the live palette.

        Separate from set_category so a theme switch can call it: the colour is
        baked into a stylesheet, and nothing re-applied it, so the drill-down
        heading kept the previous theme's hue until you navigated away.
        """
        color = _get_category_color(self.category)
        self._title_lbl.setStyleSheet(
            f"font-family: 'Silkscreen', 'JetBrains Mono'; font-size: 14px; "
            f"letter-spacing: 3px; color: {color};"
        )

    def _show_total(self):
        total_size = sum(e.get("size_bytes", 0) for e in self.entities)
        n = getattr(self, "_found", 0) or len(self.entities)
        if self.category == "Duplicates":
            spare = sum(e.get("dup_reclaimable", 0) or 0 for e in self.entities)
            self._stats_lbl.setText(tr_count(
                "// {n:,} groups · {spare} can be freed · {size} in all copies", n,
                singular="// {n} group · {spare} can be freed · {size} in all copies",
                n=n, spare=_format_size(spare), size=_format_size(total_size)))
            return
        # The size of what was loaded: the largest ones, so nearly all of it.
        self._stats_lbl.setText(tr_count(
            "// {n:,} items · {size}", n, singular="// {n} item · {size}",
            n=n, size=_format_size(total_size)))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        # As much as the ratings ask for, while the panel keeps what it needs.
        spare = self._results_shell.width() - 12 - _PANEL_NEEDS
        self._list_panel.setMinimumWidth(
            max(_LIST_MIN_WIDTH, min(self._list_wanted, spare)))

    def set_category(self, category: str, entities: list, total: int = 0):
        """Set the category and entities to display."""
        if category != self.category:
            self._apps_open = False
        self._resolved = {}
        self._session_context = getattr(self._scan_state, "session_context", None)
        if self._session_context is not None:
            entities = [dict(entity, _session_context=self._session_context) for entity in entities]
        # Before anything reads them, so the list, the filters, Select all and
        # the panel hold the same verdict and the same uninstaller.
        entities = [finding_case.prepare(entity) for entity in entities]
        self.category = category
        self.entities = entities
        # How many the scan found, where that is more than were loaded.
        self._found = max(total, len(entities))
        self._selected_key = ""
        self._update_selection_display()
        self._clear_detail_sidebar()
        self._btn_select_all.setVisible(category in _BULK_SELECT_CATEGORIES)
        self._btn_keep_one.setVisible(category == "Duplicates")
        self._dup_header.setVisible(category == "Duplicates")
        self._dup_intro.setStyleSheet(text_qss("advice"))
        self._list_title_lbl.setText(tr("YOUR FILES") if category == "Duplicates"
                                     else tr("APPS & FOLDERS"))

        self._title_lbl.setText(tr(category).upper())
        self._apply_title_color()

        self._show_total()

        ai_analyzed = sum(1 for e in entities if e.get("ai_status") in ("ready", "done"))
        ai_pending = sum(1 for e in entities if e.get("ai_status") in ("pending", "analyzing", "stopping"))
        ai_failed = sum(1 for e in entities if e.get("ai_status") in ("failed", "error"))

        if ai_pending:
            msg = tr("AI analyzing · {count} queued/waiting", count=ai_pending)
            if ai_failed:
                msg += " · " + tr("{count} unavailable", count=ai_failed)
        elif ai_failed:
            msg = tr("AI reviewed {count} item(s) · {failed} unavailable",
                     count=ai_analyzed, failed=ai_failed)
        elif ai_analyzed:
            msg = tr("AI reviewed {count} item(s)", count=ai_analyzed)
        else:
            msg = ""        # nothing asked, nothing running: nothing to say
        self._ai_summary_lbl.setText(msg)
        self._ai_summary_lbl.setVisible(bool(msg))

        self._no_box_lbl.setStyleSheet(text_qss("note"))
        self._no_box_lbl.setText(self._why_no_box(entities))
        self._no_box_lbl.setVisible(bool(self._no_box_lbl.text()))
        self._model.set_entities(entities)
        self._rebuild_entity_rows()
        left_out = self._found - len(entities)
        self._cap_lbl.setText(tr(
            "The {n:,} smallest items are not listed or searched here.", n=left_out))
        self._cap_lbl.setVisible(left_out > 0)
        self._update_footer()

    @staticmethod
    def _why_no_box(entities: list) -> str:
        """Why some rows here have no checkbox, and what to do with them."""
        open_to = [e for e in entities
                   if normalize_risk(e.get("risk", "Review")) != "Protected"]
        lines = []
        if any(map(finding_case.goes_alone, open_to)):
            lines.append(tr("Programs have no checkbox. Open one to see how to "
                            "remove it."))
        if any(e.get("entity_type") == "dev_workspace" for e in open_to):
            lines.append(tr("Folders that hold several projects have no checkbox. "
                            "Open one to decide about each project, or to delete "
                            "the whole folder."))
        if any(map(is_part_row, open_to)):
            lines.append(tr("Parts of a Python environment have no checkbox. It does "
                            "not work without them."))
        return "\n".join(lines)

    def _on_model_data_changed(self, top_left, bottom_right, roles):
        if roles and Qt.CheckStateRole not in roles:
            return
        # Only refresh the checkbox visual of the rows that actually changed —
        # never re-render the whole list. This is what keeps toggling (and
        # bulk select-all) responsive.
        self._update_selection_display()
        # Only the rows that changed, and only if any are on screen — but the
        # counters below run either way. That guard used to cover them too, so
        # whether the left pane could state what was armed depended on whether
        # the *right* pane happened to be listing parts: select-all on a
        # single-part thing left every count at zero.
        for src in range(top_left.row(), bottom_right.row() + 1):
            entity = self._model.get_entity(src)
            if not entity:
                continue
            row = self._row_widgets.get(item_key(entity) or f"row:{src}")
            if row is not None and row.source_row() == src:
                row.set_checked(self._model.is_checked(src))
        # The left pane states how much of each thing is armed. It used to be
        # updated only by a full rebuild, so "select all" left every group
        # header showing an empty box over 77 armed items.
        self._refresh_thing_counters()
        self._sync_inspector_arm()
        thing = self._current_thing()
        if thing is not None:
            self._count_armed(thing)
        self._detail_widget.refresh_parts_state()

    def _on_search_text_changed(self, text: str):
        if not text:
            self._search_timer.stop()
            self._apply_search_now()
        else:
            self._search_timer.start()

    def _apply_search_now(self):
        self._proxy.set_search(self._search.text())
        self._rebuild_entity_rows()
        self._update_footer()

    def _on_all_risks_clicked(self):
        """'All' means no filter — turn every risk chip back on."""
        for btn in self._risk_btns.values():
            btn.setChecked(True)
        self._apply_risk_filter()

    def _apply_risk_filter(self):
        active = {r for r, btn in self._risk_btns.items() if btn.isChecked()}
        showing_everything = len(active) == len(self._risk_btns)
        self._proxy.set_risk_filter(None if showing_everything else active)
        self._all_risks_btn.setChecked(showing_everything)
        self._refresh_risk_chip_styles()
        self._rebuild_entity_rows()
        self._update_footer()

    def _selection_identity(self, rows):
        return self._session_context, tuple(item_key(self._model.get_entity(i)) for i in sorted(rows))

    def _select_risk(self, risk: str):
        if self.category not in _BULK_SELECT_CATEGORIES:
            return              # no menu leads here
        rows = self._eligible_rows(risk)
        if rows and (risk == "Safe" or self._agreed(
                tr("Select by risk…"),
                tr("Add {n} matching items rated {risk}? Check the selection before cleanup.",
                   n=len(rows), risk=tr(risk)),
                rows, lambda: self._eligible_rows(risk))):
            self._model.set_checked_rows(rows, True)

    def _agreed(self, title: str, text: str, rows: set, again) -> bool:
        """Ask before *rows* are ticked. False too when, by the time of the
        answer, they are not the rows that were asked about."""
        identity = self._selection_identity(rows)
        return (QMessageBox.question(
                    self, title, text,
                    QMessageBox.Yes | QMessageBox.No, QMessageBox.No) == QMessageBox.Yes
                and rows == again() and identity == self._selection_identity(rows))

    def _extra_copy_rows(self):
        """Yield the listed groups whose extra copies may be ticked together.

        A tick on a group never covers the copy that stays: can_tick() refuses
        one whose rows do not establish which copy that is. A group holding a
        copy the user keeps is left to be ticked by hand.
        """
        for proxy_row in range(self._proxy.rowCount()):
            src = self._proxy.mapToSource(self._proxy.index(proxy_row, COL_NAME)).row()
            entity = self._model.get_entity(src) or {}
            extras = [p for p in entity.get("removable_duplicate_paths") or [] if p]
            if (extras and entity.get("entity_type") == "duplicate_group"
                    and not self._model.is_checked(src)
                    and finding_case.can_tick(entity)
                    and not any(map(is_kept, extras))):
                yield src

    def _refresh_keep_one_button(self):
        if self.category == "Duplicates":
            self._btn_keep_one.setEnabled(next(self._extra_copy_rows(), None) is not None)

    def _select_extra_copies(self):
        if self.category != "Duplicates":
            return              # no button leads here
        rows = set(self._extra_copy_rows())
        if not rows:
            return
        text = tr_count(
            "Select the extra copies in {n} groups? The newest copy in each stays. "
            "Check the selection before cleanup.", len(rows),
            singular="Select the extra copies in {n} group? The newest copy stays. "
                     "Check the selection before cleanup.", n=len(rows))
        review = sum(normalize_risk(self._model.get_entity(src).get("risk", "Review")) == "Review"
                     for src in rows)
        if review:
            text += "\n\n" + tr("Groups rated {risk}: {n}. Their copies may belong to "
                                "different programs.", risk=tr("Review"), n=review)
        if self._agreed(tr("Keep one copy, select the rest"), text, rows,
                        lambda: set(self._extra_copy_rows())):
            self._model.set_checked_rows(rows, True)

    def _eligible_rows(self, risk="Safe") -> set:
        """Keep one-click selection Safe. Never widen a hand-picked subset."""
        with keep_list.remember(self._resolved):
            return self._bulk_rows(risk)

    def _bulk_rows(self, risk) -> set:
        rows: set[int] = set()
        for proxy_row in range(self._proxy.rowCount()):
            src = self._proxy.mapToSource(
                self._proxy.index(proxy_row, COL_NAME)).row()
            entity = self._model.get_entity(src)
            if not entity:
                continue
            if ((risk and normalize_risk(entity.get("risk", "Review")) != risk)
                    or (risk in ("Optional", "Review") and self._model.is_checked(src))
                    or self._model.file_selection(src) is not None
                    or not finding_case.can_tick(entity)):
                continue
            rows.add(src)
        return rows

    def _select_all_visible(self):
        """Arm every filtered item that a bulk action may touch.

        It arms entities, not rows — which is what it always did, and what
        made the old list dishonest: 77 of the 384 it armed were folded inside
        collapsed group headers that went on showing an empty checkbox. Here
        every thing on the left states how much of itself is armed, so the
        count on the button and the state on screen cannot disagree.
        """
        rows = self._eligible_rows()
        if rows:
            self._model.set_checked_rows(rows, True)

    def _refresh_select_all_label(self):
        """Say how many the button will arm, before it is pressed."""
        counts = dict.fromkeys(self._risk_actions, 0)
        for src in self._eligible_rows(None):
            risk = normalize_risk(self._model.get_entity(src).get("risk", "Review"))
            if risk in counts and (risk == "Safe" or not self._model.is_checked(src)):
                counts[risk] += 1
        for risk, action in self._risk_actions.items():
            count = counts[risk]
            action.setText(f"{tr(risk)} ({count:,})")
            action.setEnabled(bool(count))
        self._select_by_risk.setVisible(
            self.category in _BULK_SELECT_CATEGORIES and self._proxy.rowCount() > 0)
        self._refresh_keep_one_button()
        n = counts["Safe"]
        self._btn_select_all.setText(
            tr_count("Select {n:,} safe items", n, singular="Select {n} safe item", n=n)
            if n else tr("No safe items to select"))
        self._btn_select_all.setEnabled(bool(n))

    def _on_sort_changed(self, index: int):
        key = self._sort_combo.itemData(index)
        if not key:
            return
        self._proxy.set_sort_key(key)
        self._proxy.sort(COL_NAME, Qt.AscendingOrder)
        self._rebuild_entity_rows()

    def _narrowed(self) -> bool:
        """True while a search or a rating chip hides something."""
        return (bool(self._search.text().strip())
                or any(not btn.isChecked() for btn in self._risk_btns.values()))

    def _update_footer(self, *args):
        visible = self._proxy.rowCount()
        total = self._model.rowCount()
        show_footer = self._narrowed() or visible != total
        self._footer_lbl.setVisible(show_footer)
        if show_footer:
            self._footer_lbl.setText(tr("{visible:,} match your search and filters",
                                        visible=visible))

    def _refresh_risk_chip_styles(self):
        """Uniform industrial chips — active shows the muted status accent,
        inactive recedes to a quiet faint label. No glow, no competing fills."""
        p = get_palette()
        panel  = p.get("panel_alt",  "#18241e")
        border = p.get("border_alt", "#2b3d33")
        quiet  = p.get("border",     "#213028")
        faint  = p.get("text_faint", "#57685e")

        def _chip_qss(active: bool, color: str) -> str:
            if active:
                return (f"font-size: 10px; padding: 5px 12px; color: {color}; "
                        f"background: {panel}; border: 1px solid {border}; "
                        f"border-radius: 2px;")
            return (f"font-size: 10px; padding: 5px 12px; color: {faint}; "
                    f"background: transparent; border: 1px solid {quiet}; "
                    f"border-radius: 2px;")

        for risk, btn in self._risk_btns.items():
            btn.setStyleSheet(_chip_qss(btn.isChecked(), _status_color(risk)))
        # "All" carries no risk colour of its own — it reads as active only
        # while nothing is filtered out.
        self._all_risks_btn.setStyleSheet(
            _chip_qss(self._all_risks_btn.isChecked(), p.get("text", "#d6e2da")))

    def changeEvent(self, event):
        from PySide6.QtCore import QEvent
        if event.type() == QEvent.StyleChange:
            self._refresh_risk_chip_styles()
            self._sync_row_check_states()
            soft_line = QColor(get_palette().get("border", "#213028"))
            soft_line.setAlpha(58)
            line_rgba = (
                f"rgba({soft_line.red()}, {soft_line.green()}, "
                f"{soft_line.blue()}, {soft_line.alpha()})"
            )
            self._list_sep.setStyleSheet(f"background: {line_rgba}; border: none;")
            self._right_sidebar.apply_style()
        super().changeEvent(event)

    def stop_background_work(self, timeout_ms: int = 3000) -> bool:
        """Chain to the inspector, which owns the contents walk."""
        panel = getattr(self._right_sidebar, "detail_widget", None)
        if panel is not None:
            panel.stop_background_work(timeout_ms)
        return True

    def _sync_inspector_arm(self):
        """Mirror the model's tick onto the inspector's own checkbox."""
        panel = getattr(self._right_sidebar, "detail_widget", None)
        # Drilled in, the inspector is showing an item rather than the row
        # that is selected in the list, and its tick belongs to that item.
        key = self._inspected_key or self._selected_key
        if panel is None or not key:
            return
        row = self._model.row_for_key(key)
        if row < 0:
            panel._check_btn.setVisible(False)    # no row here to tick
        panel.set_armed(row >= 0 and self._model.is_checked(row))
        if row >= 0:
            panel._current_entity["_folder_members"] = self._model.cleanup_entity(row).get("_folder_members")
            panel.set_file_selection(self._model.file_selection(row))

    def _all_entities(self) -> list:
        """Every entity the model holds, for working out what lives inside what."""
        return [e for e in (self._model.get_entity(row)
                            for row in range(self._model.rowCount())) if e]

    def _entity_by_key(self, key: str) -> dict | None:
        row = self._model.row_for_key(key) if key else -1
        return self._model.get_entity(row) if row >= 0 else None

    def _whole_scan(self) -> list:
        """Every entity of the scan, whatever its category."""
        if getattr(self._scan_state, "has_entities", False):
            return self._scan_state.display_items()
        return self._all_entities()

    def _finding_by_key(self, key: str) -> dict | None:
        """The finding with this key, listed on this page or not.

        What is inside a folder of projects is filed under other categories
        too, and a long category lists only its largest.
        """
        entity = self._entity_by_key(key)
        if entity is not None or not key:
            return entity
        found = next((e for e in self._whole_scan() if item_key(e) == key), None)
        if found is None:
            return None
        return finding_case.prepare(dict(found, _session_context=self._session_context))

    def _drill_into(self, key: str):
        """Inspect an item that lives inside whatever is on screen now.

        Only ever an entity: the ITEMS list is built from findings, so there
        is no key here that is not already something Podbye has a verdict
        about. That is what keeps this from turning into a file browser.
        """
        entity = self._finding_by_key(key)
        if entity is None:
            return
        if self._inspected_key:
            self._inspect_trail.append(self._inspected_key)
        self._show_detail_sidebar(entity, keep_trail=True)

    def _review_generated_parts(self, project: dict, parts: list):
        """Open a project's generated parts, each with its own checkbox.

        Opens them and nothing else: ticking arms a part exactly as its row in
        the list would, and removal still goes through the footer button and
        its confirmation.
        """
        if len(parts) == 1:
            self._drill_into(item_key(parts[0]))
            return
        rows = []
        for part in parts:
            row = self._model.row_for_key(item_key(part))
            if row >= 0:
                rows.append((row, self._model.get_entity(row)))
        if not rows:
            return
        if self._inspected_key and self._inspect_trail[-1:] != [self._inspected_key]:
            self._inspect_trail.append(self._inspected_key)
        self._show_detail_sidebar({
            "name": tr("Generated parts"),
            "path": project.get("path", ""),
            "size_bytes": sum(int(e.get("size_bytes", 0) or 0) for _r, e in rows),
            "size": _format_size(sum(int(e.get("size_bytes", 0) or 0)
                                     for _r, e in rows)),
            "file_count": sum(int(e.get("file_count", 0) or 0) for _r, e in rows),
            "category": project.get("category", ""),
            "risk": _group_risk({"members": [e for _r, e in rows]}),
            "entity_type": "dev_artifacts",
            "entity_type_label": "Dev Artifacts",
            "is_group": True,
            "parts_review": True,
        }, keep_trail=True, review_rows=rows)

    def _cleanup_blocked_reason(self) -> str:
        """Why nothing may be removed from these results, in one line, or ""."""
        from app.state.result_freshness import cleanup_block_reason
        return cleanup_block_reason(self._scan_state)

    def _drill_back(self):
        """Up one level, to whatever we drilled in from."""
        if not self._inspect_trail:
            # Not drilled into anything, so the crumb is the one over a part:
            # it points at the thing the part belongs to.
            if self._opened_thing_name():
                self._selected_key = ""
                self._sync_row_selection()
                self._inspect_parent()
            return
        entity = self._finding_by_key(self._inspect_trail.pop())
        if entity is not None:
            self._show_detail_sidebar(entity, keep_trail=True)
            return
        # The row it came from is gone — deleted, or filtered away. Land on
        # the selection rather than on nothing.
        self._inspect_trail = []
        if self._selected_key:
            self._select_key(self._selected_key)

    def _trail_names(self) -> list:
        return [shown_name(entity) or entity.get("path", "")
                for key in self._inspect_trail
                if (entity := self._finding_by_key(key)) is not None]

    def _show_detail_sidebar(self, entity: dict, keep_trail: bool = False,
                             review_rows: list | None = None):
        """Populate the persistent right-side inspector."""
        if not keep_trail:
            # A fresh click in either pane leaves wherever you had drilled to.
            self._inspect_trail = []
        self._inspected_key = item_key(entity)
        self._review_rows = list(review_rows or [])
        # Two different crumbs, and only one at a time. Drilling into contents
        # keeps its own trail; a part with no trail gets a crumb back to the
        # thing it belongs to, which is what makes the parts a way *into*
        # something rather than a list beside it. A group is nobody's part, so
        # it gets neither.
        drill = self._trail_names()
        parent = ("" if drill or entity.get("is_group")
                  else self._opened_thing_name())
        trail = drill or ([parent] if parent else [])
        # A page shows the parts of the thing it is about. The thing has them;
        # a part of it does not, and its own contents take that place instead.
        thing = self._current_thing()
        parts = self._review_rows
        if not parts and entity.get("is_group") and thing is not None and len(thing["parts"]) > 1:
            parts = list(zip(thing["rows"], thing["parts"]))
        try:
            # Parts first: the contents section asks the page what it is
            # already listing, so it has to be listing it by then. Populated
            # the other way round, a group repeated its own parts underneath
            # itself — the duplication this order exists to prevent.
            self._detail_widget.set_parts(
                parts, checked_cb=lambda row: row >= 0 and self._model.is_checked(row),
                selected_key=self._selected_key,
                scope_cb=self._model.cleanup_entity,
                choice_cb=self._model.choice_state)
            self._row_widgets = self._detail_widget.part_rows()
            self._right_sidebar.populate(entity, trail, parent_name=parent)
            self._sync_inspector_arm()
            QTimer.singleShot(0, self, self._ensure_selected_row_visible)
        except Exception as exc:
            import traceback
            print(f"[findings] detail sidebar error: {exc}\n{traceback.format_exc()}")
            self._right_sidebar.clear()

    def _ensure_selected_row_visible(self):
        if not self._selected_key:
            return
        row = self._row_widgets.get(self._selected_key)
        if row:
            self._list_scroll.ensureWidgetVisible(row, 0, 28)

    def _clear_detail_sidebar(self):
        self._inspect_trail = []
        self._inspected_key = ""
        # Row numbers, which mean something else once cleaned rows are gone.
        self._review_rows = []
        self._right_sidebar.clear()

    def _open_in_explorer(self, path: str):
        """Open the entity path in file explorer."""
        import os
        import subprocess

        try:
            if not path:
                return
            target = os.path.abspath(os.path.normpath(path))
            if not os.path.exists(target):
                self._show_toast(tr("This is already gone. Nothing to do."))
                return
            if os.name == 'nt':
                if os.path.isdir(target):
                    subprocess.Popen(['explorer', target])
                else:
                    # Quoted by hand: Explorer wants the quotes around the path
                    # alone, and opens another folder when they hold /select too.
                    subprocess.Popen(f'explorer /select,"{target}"')
            elif os.name == 'posix':
                if not os.path.isdir(target):
                    target = os.path.dirname(target)
                subprocess.Popen(['open' if sys.platform == 'darwin' else 'xdg-open', target])
        except Exception:
            pass

    def _copy_path(self, path: str):
        """Copy entity path to clipboard."""
        from PySide6.QtWidgets import QApplication
        QApplication.clipboard().setText(path)

    def set_scan_state(self, scan_state):
        self._scan_state = scan_state

    def set_comparison(self, analyze):
        """*analyze* runs the duplicate comparison and knows what it left out."""
        self._comparison = DuplicateStrip(analyze)
        self._dup_header_lay.addWidget(self._comparison)

    def refresh_comparison(self):
        if self._comparison is not None:
            self._comparison.refresh()

    def _find_live_item(self, entity: dict):
        """Map a displayed entity/finding back to its live object so the
        AI explainer can mutate the same instance the UI reads from.

        Uses ScanState's indexed lookup — a linear scan over a large findings
        list would stall the UI on every click.
        """
        if not self._scan_state:
            return None
        return self._scan_state.find_by_key(answer_key(entity))

    def _on_ask_ai(self, entity: dict, regenerate: bool = False,
                   detailed: bool = False):
        """On-demand 'Ask AI' for a single item — works even when the bulk AI
        pass was never run. The explanation streams back via ai_finding_updated,
        which refreshes the inspector in place.

        *regenerate* is "Ask again": step over the stored answer and write the
        new one in its place. *detailed* asks for the other answer, for which
        the folder itself is sampled first.
        """
        if not self._scan_state:
            return "unavailable"
        ai = getattr(self._scan_state, "ai_explainer", None)
        if not ai:
            return "unavailable"
        live = self._find_live_item(entity)
        if live is None:
            return "unavailable"
        # Stamp the current session so the streamed result isn't discarded as
        # stale by ScanState._on_ai_finding_updated.
        ai._session_id = getattr(self._scan_state, "_session_id", "")
        # The row already knows how big this is and how much is in it. A
        # SmartEntity carries those figures itself, but a plain Finding does
        # not — the scanner records every directory as 0 bytes — so they are
        # sent with the request rather than left for the model to guess.
        facts = _entity_facts(entity)
        if detailed:
            facts = {**facts, "detailed": True}
        reason = ai.explain_item(live, force_refresh=regenerate, facts=facts)
        if reason == "no-model":
            from PySide6.QtWidgets import QMessageBox
            QMessageBox.information(
                self,
                tr("AI model needed"),
                tr("Select an AI model in Settings to use Ask AI."),
            )
        return reason

    def _has_explanation(self, key: str) -> bool:
        """True when this item already carries an answer worth reopening.

        Read from the live item rather than a cache probe: the cache is keyed
        on model, tone, length and language, so asking it whether *some* answer
        exists would say yes for a reading the user can no longer get back.
        """
        live = self._scan_state.find_by_key(key) if self._scan_state else None
        if live is None:
            return False
        return (getattr(live, "ai_status", "") in ("ready", "done")
                and bool(getattr(live, "ai_explanation", "")))

    def _on_ask_ai_file(self, path: str, facts: dict | None = None):
        """On-demand AI for a single *file* inside an entity (Files tab).

        Opens a dialog that issues the request and fills in the answer when it
        arrives. Works with the bulk AI pass switched off.
        """
        if not self._scan_state:
            return
        ai = getattr(self._scan_state, "ai_explainer", None)
        if not ai:
            return
        facts = dict(facts or {})
        live = (self._scan_state.find_by_path(path)
                or _finding_for_path(path, facts.get("size_bytes", 0)))
        if live is None:
            from PySide6.QtWidgets import QMessageBox
            QMessageBox.information(
                self,
                tr("File not available"),
                tr("This file is no longer on disk, so there is nothing to "
                   "explain."),
            )
            return
        # Stamp the session so the streamed result isn't discarded as stale.
        ai._session_id = getattr(self._scan_state, "_session_id", "")
        from app.widgets.ask_ai_dialog import AskAIDialog
        dialog = AskAIDialog(live, ai, parent=self, facts=facts)
        dialog.ai_settings_requested.connect(self.ai_settings_requested)
        dialog.exec()

    # ── Selection & cleanup ───────────────────────────────────────

    def _update_selection_display(self):
        self._refresh_keep_one_button()
        checked = self._model.checked_entities()
        count = sum(len(e["cleanup_selected_paths"])
                    if "cleanup_selected_paths" in e else 1 for e in checked)
        if count == 0:
            self._sel_count_lbl.setText(tr("0 selected"))
            self._sel_size_lbl.setText("")
            self._btn_clear_sel.setVisible(False)
            self._btn_clean.setEnabled(False)
            self._btn_clean.setToolTip("")
        else:
            total_size = self._model.checked_size()
            self._sel_count_lbl.setText(tr("{n} selected", n=count))
            self._sel_size_lbl.setText(f"· {_format_size(total_size)}")
            self._btn_clear_sel.setVisible(True)
            # The same two questions the panel's button answers. The keep list
            # is asked at the click: it resolves every path on disk.
            blocked = self._cleanup_blocked_reason()
            self._btn_clean.setEnabled(not blocked and all(
                finding_case.can_tick(e, kept=False) for e in checked))
            self._btn_clean.setToolTip(blocked)

    def _clear_selection_state(self):
        self._model.clear_checked()
        self._update_selection_display()

    def _show_cleanup(self):
        checked = self._model.checked_entities()
        if not all(map(finding_case.can_tick, checked)):
            return              # no box leads here
        if self._run_cleanup(checked, review=True):
            self._clear_selection_state()

    def _fits_the_bin(self, items: list[dict]) -> bool:
        """Say why nothing was moved when the Recycle Bin takes none of *items*.

        Read again at the click: the bin's size is a Windows setting and may
        have changed since the panel was drawn. Items that fit one by one but
        not all together pass: cleanup leaves what no longer fits.
        """
        outlook = together_outlook(items)
        if not outlook.refused or only_permanently(items):
            return True
        QMessageBox.information(
            self, tr("Nothing was moved"),
            tr("Nothing was moved.") + "\n\n" + refusal_text(outlook))
        return False

    def _show_selected_cleanup(self, entity: dict):
        if entity.get("entity_type") == "dev_workspace":
            removed = self._delete_whole_folder(entity)
        elif finding_case.goes_alone(entity) and not self._confirm_program_folder(entity):
            return
        else:
            removed = self._run_cleanup([entity])
        if removed:
            if item_key(entity) == self._selected_key:
                self._selected_key = ""
                self._sync_row_selection()
                self._clear_detail_sidebar()

    def _delete_whole_folder(self, entity: dict) -> bool:
        """All of a folder of projects, after two questions: what is inside, here,
        and the usual one once every file has been checked."""
        if self._cleanup_blocked_reason():
            return False
        context = self._session_context
        whole = whole_folder.plan(entity, self._whole_scan())
        if whole is None:
            return False
        outlook = bin_outlook(whole.item)
        if outlook.refused and not only_permanently([whole.item]):
            QMessageBox.information(
                self, tr("Nothing was moved"),
                tr("Nothing was moved.") + "\n\n" + refusal_text(outlook))
            return False
        from app.screens.whole_folder_dialog import WholeFolderDialog
        dialog = WholeFolderDialog(whole, getattr(self._scan_state, "findings", None) or (),
                                   parent=self)
        try:
            agreed = bool(dialog.exec())
            whole = dialog.whole
        finally:
            dialog.deleteLater()
        if not agreed or self._session_context != context:
            return False
        return self._run_cleanup([whole.item], review=True, also=whole.history)

    def _confirm_program_folder(self, entity: dict) -> bool:
        """Name the folder, its size and what removing it does not undo."""
        return QMessageBox.question(
            self, tr("Remove program folder"),
            tr("Move the files in {path} ({size}) to the Recycle Bin? The folder stays.",
               path=os.path.normpath(entity.get("path", "")),
               size=_format_size(deletion_scope_bytes(entity)))
            + "\n\n" + finding_case.folder_removal_note(entity),
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No) == QMessageBox.Yes

    def _clean_parts(self, parts: list):
        """Recycle several parts of one group, as its button says."""
        if any(map(finding_case.goes_alone, parts)):
            return
        if parts and self._run_cleanup(parts):
            self._clear_selection_state()

    def _open_recycle_bin(self):
        """The Recycle Bin's own window, where its Properties are."""
        try:
            os.startfile("shell:RecycleBinFolder")
        except (AttributeError, OSError):
            self._show_toast(tr("Windows did not open the Recycle Bin."))

    def _open_windows_apps(self):
        """Windows' list of installed apps. Opens it; changes nothing."""
        try:
            os.startfile("ms-settings:appsfeatures")
        except (AttributeError, OSError):
            self._show_toast(tr("Windows Settings did not open."))
            return
        self.leaving.emit(self._detail_widget._current_entity or {})

    def program_removed(self, row: dict):
        """A program was uninstalled: its row goes, or shows what was left."""
        left, path, rest = row["left"], row["path"], row["rest"]
        if rest is not None:
            self.update_entity(self._scan_state.as_shown(rest))
            self.entities = [self._model.get_entity(n)
                             for n in range(self._model.rowCount())]
            self._show_total()
        else:
            self._drop_rows([path], {path: row["freed"]})
        self._show_toast(
            tr("Program removed · {name} · {size} freed", name=row["name"],
               size=_format_size(row["freed"]))
            + (" · " + tr("{size} left in its folder", size=_format_size(left.size))
               if left.files else ""), 9000)

    def _choose_folder_files(self):
        self._pick_files(self._inspected_key)

    def _pick_files(self, key: str, *, fit=False):
        """Choose files of one folder: a listed row, or the one drilled into."""
        from app.screens.folder_files import FolderFileDialog
        from app.models.deletion_scope import is_folder_backed
        context = self._session_context
        inspected = self._inspected_key
        row = self._model.row_for_key(key)
        # Drilling into another category has no bulk row. The inspector
        # owns that file selection until the user opens a different item.
        panel = self._detail_widget
        item = self._model.get_entity(row) if row >= 0 else panel._current_entity
        if (not item or item_key(item) != key or not context or not self._scan_state or self._cleanup_blocked_reason()
                or context != self._scan_state.session_context or not is_folder_backed(item)
                or not finding_case.can_tick(item)):
            return
        previous = self._model.file_selection(row) if row >= 0 else panel._checked_files
        dialog = FolderFileDialog(item, self._scan_state.findings or (), previous, self, fit=fit)
        try:
            if (dialog.exec() and dialog.files and context == self._scan_state.session_context
                    and self._inspected_key == inspected and finding_case.can_tick(item)
                    and not self._cleanup_blocked_reason()):
                # Only selected members travel to the model. The folder itself
                # remains a folder for a later, explicit whole-row selection.
                chosen = {p: dialog.files.sizes[p] for p in dialog.files.paths
                          if p in dialog.files.checked}
                if row >= 0 and self._model.get_entity(row) is item:
                    self._model.set_file_selection(row, list(chosen), folder_sizes=chosen)
                elif row < 0 and panel._current_entity is item:
                    item["_folder_members"] = chosen
                    panel.set_file_selection(list(chosen))
        finally:
            dialog.deleteLater()

    def _on_file_selection_changed(self, entity: dict, paths: list[str]):
        if entity.get("_session_context") != self._session_context:
            return
        row = self._model.row_for_key(item_key(entity))
        if row >= 0 and finding_case.can_tick(self._model.get_entity(row)):
            self._model.set_file_selection(row, paths)

    def _run_cleanup(self, items: list[dict], *, review=False, also=()) -> bool:
        """*also* are checked files the scan measured without listing them."""
        if not items or not self._scan_state:
            return False
        # Recycling into a bin that is midway through being emptied races the
        # shell for the same files and leaves the counts on two screens
        # disagreeing about what is in there.
        from app.services import bin_emptier
        if bin_emptier.is_emptying():
            QMessageBox.information(
                self, tr("Move to Recycle Bin"),
                tr("The Recycle Bin is being emptied. Wait for that to finish, "
                   "then try again."))
            return False
        if any(map(finding_case.goes_alone, items)) and (
                len(items) > 1 or not finding_case.folder_can_go(items[0])):
            return False        # no button or tick leads here
        projects = [item for item in items if item.get("entity_type") == "dev_workspace"]
        if projects and (len(items) > 1 or not finding_case.can_tick(items[0])):
            return False        # only as a whole, from _delete_whole_folder
        context = self._session_context
        if (context is None or context != self._scan_state.session_context
                or any(item.get("_session_context") != context for item in items)):
            return False
        # Results reopened from History carry the verdicts they were saved
        # with. From an older classifier they are not trusted to delete from;
        # from more than a day ago the folders may have changed. The cleanup
        # dialog and the worker hold their own guards - this one is about the
        # age and provenance of the plan itself.
        from app.state.result_freshness import (
            OUTDATED, STALE, cleanup_block_reason, cleanup_gate,
            outdated_results_message)
        gate = cleanup_gate(self._scan_state)
        if gate == OUTDATED:
            QMessageBox.information(
                self, tr("Scan again before cleaning up"),
                outdated_results_message())
            return False
        if blocked := cleanup_block_reason(self._scan_state):
            QMessageBox.information(
                self, tr("Scan again before cleaning up"), blocked)
            return False
        if gate == STALE:
            answer = QMessageBox.question(
                self, tr("These results are more than a day old"),
                tr("Files may have changed since this scan. Scanning again is "
                   "safer. Clean up from these results anyway?"),
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
            if answer != QMessageBox.Yes:
                return False
        if (not self._fits_the_bin(items)
                or self._scan_state.session_context != context):
            return False
        if together_outlook(items).refused:
            return self._delete_for_good(items, context, also)
        def _log(msg: str):
            if hasattr(self._scan_state, "log_line"):
                self._scan_state.log_line.emit(msg)
        # With confirmation turned off ("Don't ask again"), the dialog still
        # opens for progress and result, and auto-starts only a selection of
        # Safe and Optional items outside any cloud folder; anything else is
        # asked about. The dialog decides that, not this call.
        store = getattr(self._scan_state, "_settings_store", None)
        confirm = store.get("confirm_risky_cleanup", True) if store else True
        outlook = together_outlook(items)
        dlg = CleanupConfirmDialog(
            items=items,
            scan_state=self._scan_state,
            session_id=context[0],
            session_context=context,
            log_fn=_log,
            auto_confirm=(not review and not confirm and not outlook.fit
                          and not any("cleanup_selected_paths" in item for item in items)),
            capacity_note=(in_turns_text(outlook)
                           if outlook.fit == TOGETHER_TOO_LARGE else ""),
            also=also,
            parent=self,
        )
        dlg.exec()
        # Only after it has closed: each way on is a question of its own.
        if self._scan_state.session_context == context:
            if dlg.pick_files is not None:
                self._pick_files(item_key(items[dlg.pick_files]), fit=True)
                return False
            if dlg.for_good:
                return self._delete_for_good([items[i] for i in dlg.for_good], context, also)
        return self._show_cleaned(dlg.cleanup_result(), context)

    def _delete_for_good(self, items: list[dict], context, also=()) -> bool:
        """Ask about, and then delete, what no Recycle Bin can take."""
        from app.screens.permanent_cleanup import PermanentCleanupDialog
        from app.services.folder_look import Seen
        state = self._scan_state
        dlg = PermanentCleanupDialog.for_findings(
            items, session_id=context[0],
            observations=(Seen(getattr(state, "findings", None), also) if also
                          else getattr(state, "findings", None)),
            session_is_current=lambda: (state.session_context == context
                                        and not getattr(state, "is_running", False)),
            parent=self, afterwards=getattr(state, "prepare_removal", None))
        dlg.exec()
        result, prepared = dlg.result, dlg.follow_up
        dlg.deleteLater()
        if result and result.succeeded and state.session_context == context:
            state.remove_entities_by_path(
                set(result.succeeded), bytes_by_path=result.bytes_by_path, prepared=prepared)
        return self._show_cleaned(result, context)

    def _show_cleaned(self, result, context) -> bool:
        """Take what *result* removed off this view and say how much it was."""
        if result and result.succeeded and self._scan_state.session_context == context:
            # Remove the cleaned rows from THIS category view immediately so the
            # user can't re-click cleanup on items that are already gone.
            self._drop_rows(result.succeeded, result.bytes_by_path)
            permanently_deleted = set(getattr(result, "not_recycled", ()))
            recycled = [path for path in result.succeeded if path not in permanently_deleted]
            freed = _format_size(sum(result.bytes_by_path.get(path, 0) for path in recycled)
                                 if permanently_deleted else result.total_bytes_freed)
            n = len(recycled)
            # The same sentence the cleanup dialog reports, and the locale
            # already carried it — this copy was an f-string, so the one
            # place a user reads the outcome after the dialog closes stayed
            # English in every language.
            if permanently_deleted:
                self._show_toast(tr(
                    "{recycled} recycled · {deleted} permanently deleted",
                    recycled=n, deleted=len(permanently_deleted)))
            else:
                self._show_toast(tr(
                    "✓  {count} item(s) · {freed} moved to the Recycle Bin",
                    count=n, freed=freed))
            return True
        return False

    def _drop_rows(self, paths, bytes_by_path: dict):
        """Take the rows of *paths* out of this list and out of its figures."""
        self._found -= self._model.remove_cleaned(paths, bytes_by_path=bytes_by_path)
        self._sync_shrunk_rows(paths)
        self.entities = [self._model.get_entity(row)
                         for row in range(self._model.rowCount())]
        self._show_total()
        self._rebuild_entity_rows()
        self._update_footer()
        self._update_selection_display()
        self._clear_detail_sidebar()

    def _sync_shrunk_rows(self, succeeded):
        """Rows that lost files but stay take their size and count from the scan.

        The scan has already taken the recycled files out. Without this a folder
        kept showing them, ticked, until its category was opened again.
        """
        from app.models.item_key import AMBIGUOUS, index_by_key

        def norm(path):
            return (path or "").replace("\\", "/").rstrip("/").lower()

        gone = set(map(norm, succeeded))
        touched = set(gone)
        for path in gone:
            while (path := path.rpartition("/")[0]) and path not in touched:
                touched.add(path)
        live = index_by_key(getattr(self._scan_state, "entities", None) or ())
        as_shown = getattr(self._scan_state, "as_shown", None)
        changed = {}
        for row in range(self._model.rowCount()):
            entity = self._model.get_entity(row)
            if (norm(entity.get("path")) not in touched and gone.isdisjoint(
                    map(norm, entity.get("removable_duplicate_paths") or ()))):
                continue
            item = live.get(item_key(entity))
            if item is None or item is AMBIGUOUS:
                continue
            shown = dict(as_shown(item) if callable(as_shown) else item.to_dict(),
                         _session_context=self._session_context)
            changed[item_key(entity)] = finding_case.prepare(shown)
        rows = self._model.replace_entities(changed)
        for row in rows:
            self._model.forget_recycled(row, gone)
        self._model.reset_rows([row for row in rows if not finding_case.can_tick(
            self._model.get_entity(row))])
        self._proxy.invalidate()

    def _handle_deep_uninstall(self, entity: dict):
        # As Windows lists it: that is what the uninstaller removes, and it is
        # not always the name of the folder.
        name = (entity.get("uninstall_name") or shown_name(entity)
                or entity.get("path") or tr("this application"))
        uninstall_cmd = (entity.get("uninstall_string") or "").strip()

        if not uninstall_cmd and finding_case.runs_own_uninstaller(entity):
            self._run_own_uninstaller(entity, name)
            return
        if not uninstall_cmd:
            QMessageBox.information(
                self, tr("No uninstaller found"),
                tr("Windows has no registered uninstaller for {name}.").format(name=name),
            )
            return

        from app.services.uninstaller import uninstaller_is_runnable

        # A registry entry outlives the program it describes. Say so plainly
        # rather than launching nothing and reporting success.
        if not uninstaller_is_runnable(uninstall_cmd):
            QMessageBox.information(
                self, tr("Uninstaller is missing"),
                tr("Windows still lists an uninstaller for {name}, but the file "
                   "it points to is gone — the entry is left over from a "
                   "program that was already removed or moved.").format(name=name),
            )
            return

        # The list is read again here: since these results were shown, the
        # program may have been removed, moved or replaced by another version.
        from app.services import uninstall_lookup
        uninstall_lookup.reset_cache()
        entry = uninstall_lookup.find_uninstaller(
            entity.get("path", ""), uninstall_cmd).entry
        if entry is None or entry.command != uninstall_cmd:
            QMessageBox.information(
                self, tr("Nothing was started"),
                tr("Windows' app list has changed: this uninstaller is no longer "
                   "registered for this folder. Look for {name} in Installed "
                   "apps.").format(name=name))
            self.update_entity(entity)
            return
        name = entry.name or name

        # Installed for this account only (HKCU): no administrator needed,
        # and elevating would run it as whoever approves the prompt.
        per_user = entry.scope == "user"
        if per_user:
            question = tr("Run the official uninstaller for {name}?\n\n"
                          "This launches the application's own uninstaller. It "
                          "was installed for your Windows account only, so "
                          "Windows asks for permission only if the uninstaller "
                          "itself requires it.").format(name=name)
        else:
            question = tr("Run the official uninstaller for {name}?\n\n"
                          "This launches the application's own uninstaller. Windows will "
                          "ask for permission first, because uninstalling needs "
                          "administrator rights.").format(name=name)
        self._start_uninstaller(entity, name, question, uninstall_cmd, not per_user)

    def _run_own_uninstaller(self, entity: dict, name: str):
        """The uninstaller in the folder of a program Windows does not list."""
        from app.services import own_uninstaller as own
        path = entity.get("path", "")
        # Looked at again now, not as it was when the list was filled: what is
        # started must be what was recognised.
        found = own.recognise_now(path, finding_case.own_uninstaller(path))
        if found is None or found.command != entity.get("own_command"):
            QMessageBox.information(
                self, tr("Nothing was started"),
                tr("The uninstaller in the folder of {name} has changed or is gone.",
                   name=name))
            self.update_entity(entity)
            return
        what = {
            own.INNO: tr("It was made with Inno Setup."),
            own.NSIS: tr("It was made with NSIS."),
            own.MSI: tr("It is a Windows Installer package, and Windows has it "
                        "recorded as installed."),
            own.SIGNED: tr("It is signed by {publisher}, like the program itself.",
                           publisher=found.publisher),
        }[found.kind]
        question = "\n\n".join((
            tr("Run the uninstaller of {name}?", name=name),
            os.path.normpath(found.path),
            tr("Windows does not list this program, so Podbye looked at the "
               "uninstaller in its folder.") + " " + what))
        self._start_uninstaller(entity, name, question, found.command,
                                own.needs_administrator(path))

    def _start_uninstaller(self, entity: dict, name: str, question: str,
                           command: str, elevate: bool):
        """Ask once, then start *command* and wait for what it does."""
        from app.services.own_uninstaller import user_data_in
        from app.services.uninstaller import CANCELLED, LAUNCHED, launch_uninstaller
        if yours := user_data_in(entity.get("path", "")):
            question += "\n\n" + tr(
                "Careful: this folder seems to hold things of your own, and the "
                "uninstaller may delete them: {names}. Copy what you need first.",
                names=", ".join(yours))
        reply = QMessageBox.question(
            self, tr("Run uninstaller"), question,
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        )
        if reply != QMessageBox.Yes:
            return

        outcome, message = launch_uninstaller(command, elevate=elevate)
        if self._scan_state and hasattr(self._scan_state, "log_line"):
            self._scan_state.log_line.emit(f"[uninstall] {name}: {message}")
        if outcome == CANCELLED:
            return          # the user declined UAC; nothing to report
        if outcome == LAUNCHED:
            from app.state.program_watch import forget_programs
            forget_programs()
            self.leaving.emit(entity)
            self._show_toast(tr(
                "Uninstaller started · {name}. Podbye will check what it freed when "
                "it has finished.", name=name))
        else:
            QMessageBox.warning(self, tr("The uninstaller did not start"), message)

    def _show_toast(self, message: str, ms: int = 5000):
        self._sel_size_lbl.setText(message)
        self._sel_size_lbl.setStyleSheet(
            "font-family: 'JetBrains Mono'; font-size: 11px; "
            f"color: {get_palette().get('safe', '#7aa88a')};"
        )
        QTimer.singleShot(ms, self, self._clear_toast)

    def _clear_toast(self):
        self._sel_size_lbl.setText("")
        self._sel_size_lbl.setStyleSheet(
            "font-family: 'JetBrains Mono'; font-size: 11px;"
        )

    def clear_selection(self):
        """Clear selection and reset the inspector. Called when navigating back."""
        self._model.forget_choices()
        self._selected_key = ""
        for row in self._row_widgets.values():
            row.set_selected(False)
        self._refresh_thing_counters()
        self._clear_detail_sidebar()

    def select_by_path(self, path: str) -> bool:
        """Open the item at *path*; the first one when it holds several."""
        rows = self._model.rows_for_path(path)
        return bool(rows) and self.select_item(self._model.get_entity(rows[0]))

    def select_item(self, entity: dict) -> bool:
        """Open the thing that owns *entity* and highlight that part.

        Used when the by-folder view hands an entity back: the user found it
        by location, so both panes have to land on it rather than merely open
        in the vicinity.
        """
        return self._select_key(item_key(entity))

    def _select_key(self, key: str) -> bool:
        entity = self._entity_by_key(key)
        if entity is None:
            return False
        self._selected_key = key
        self._apps_open = self._apps_open or in_programs(entity)
        self._rebuild_entity_rows()
        for thing in self._things_by_key.values():
            if any(item_key(e) == key for e in thing["parts"]):
                self._select_thing(thing["key"])
                break
        self._show_detail_sidebar(entity)
        return True

    # ── grouping ──────────────────────────────────────────────────

    # ── Things: the left pane ─────────────────────────────────────

    def _app_index(self):
        """Registry install-location -> display name, read once per screen."""
        if getattr(self, "_app_index_cache", None) is None:
            from app.models.entity_grouping import build_app_index
            self._app_index_cache = build_app_index()
        return self._app_index_cache

    def _things(self) -> list[dict]:
        """One row per app, folder or group, in the order the proxy gives.

        A *thing* is a place to look; a *part* is something you can act on. A
        group's parts are its members, and a standalone entity is a thing with
        exactly one part — itself. That is what makes the left pane one list
        with one rhythm, instead of the old mix of rolled-up headers and bare
        rows where only some carried a chevron.
        """
        with keep_list.remember(self._resolved):
            return self._list_things()

    def _list_things(self) -> list[dict]:
        ordered = []
        for proxy_row in range(self._proxy.rowCount()):
            sr = self._proxy.mapToSource(
                self._proxy.index(proxy_row, COL_NAME)).row()
            entity = self._model.get_entity(sr)
            if entity:
                ordered.append((sr, entity))

        row_of = {id(e): sr for sr, e in ordered}
        # The user's duplicates first, never in one row with those of programs.
        theirs = [e for _sr, e in ordered if in_programs(e)]
        things = self._things_of(
            [e for _sr, e in ordered if not in_programs(e)] if theirs
            else [e for _sr, e in ordered], row_of)
        if theirs:
            things += [dict(thing, key="apps:" + thing["key"], in_programs=True)
                       for thing in self._things_of(theirs, row_of)]
        return things

    def _things_of(self, entities: list, row_of: dict) -> list[dict]:
        groups = group_entities(entities, self._app_index())
        for group in groups:
            group["size_bytes"] = shown_total(
                ([group["root"]] if group["root"] else []) + group["members"])

        # A thing's row shows the whole thing's total, so it has to be RANKED
        # by that total. Left in first-appearance order it was positioned by
        # its largest single member instead.
        sort_key = self._proxy.sort_key()
        if sort_key in ("largest", "smallest", "reclaimable"):
            field = ("reclaimable_bytes" if sort_key == "reclaimable"
                     else "size_bytes")
            groups.sort(key=lambda g: g.get(field, 0),
                        reverse=(sort_key != "smallest"))

        things: list[dict] = []
        for group in groups:
            root = group.get("root")
            parts = ([root] if root else []) + list(group.get("members") or [])
            if not parts:
                continue
            parts.sort(key=lambda e: -shown_bytes(e))
            rows = [row_of.get(id(e), -1) for e in parts]
            solo = parts[0] if len(parts) == 1 else None
            if solo is not None:
                key = f"row:{rows[0]}"
                name = (_duplicate_title(solo) if solo.get("entity_type") == "duplicate_group"
                        else shown_name(solo))
                meta, more = _row_meta_text(solo), _entity_contains_text(solo)
                risk = normalize_risk(solo.get("risk", "Review"))
                size_bytes = shown_bytes(solo)
            else:
                key = "group:" + (group.get("owner") or "").lower()
                header = self._group_header_entity(group, len(parts))
                name = shown_name(header)
                meta, more = _row_meta_text(header), _entity_contains_text(header)
                risk = header["risk"]
                size_bytes = header["size_bytes"]
            kept = [is_kept(e.get("path", "")) for e in parts]
            thing = {
                "key": key,
                "name": name,
                "meta": meta,
                "more": more,
                "risk": risk,
                "size_bytes": size_bytes,
                "parts": parts,
                "rows": rows,
                "group": None if solo is not None else group,
                "tickable": [r for r, e, k in zip(rows, parts, kept)
                             if r >= 0 and finding_case.can_tick(e, k)],
                "kept": sum(kept),
            }
            self._count_armed(thing)
            things.append(thing)
        return things

    def _group_header_entity(self, group: dict, total: int) -> dict:
        """A display-only dict describing a group as a whole.

        The thing's name without the (Roaming)/(Local) hint one of its members
        carries, the whole thing's size, and — the part that was missing —
        *where* those items are.
        """
        root = group.get("root") or {}
        members = ([root] if root else []) + list(group.get("members") or [])
        owner = group.get("owner", "")
        representative = next((e for e in members
                               if _path_key(e.get("path", "")) == _path_key(owner)), {})
        for row in self._model.rows_for_path(owner):
            candidate = self._model.get_entity(row)
            if not representative or candidate.get("entity_type") == representative.get("entity_type"):
                representative = candidate
                break
        # What most of it is. It used to fall back to "application", so all 36
        # groups in Cache & Temp explained themselves as installed programs.
        weight: dict = {}
        for member in members:
            kind = member.get("entity_type", "")
            weight[kind] = weight.get(kind, 0) + int(member.get("size_bytes", 0) or 0)
        main_type = root.get("entity_type") or max(weight, key=weight.get, default="")
        kind_label = next((e.get("entity_type_label") or e.get("semantic_label") or ""
                           for e in members if e.get("entity_type") == main_type), "")
        count = tr_count("{n} parts", total, singular="1 part", n=total)
        return {
            "name": group_label(group),
            "path": group.get("owner", ""),
            "size": _format_size(group.get("size_bytes", 0)),
            "size_bytes": group.get("size_bytes", 0),
            "reclaimable_bytes": sum(
                int(e.get("reclaimable_bytes", 0) or 0) for e in members),
            "file_count": group.get("file_count", 0),
            "folder_count": sum(int(e.get("folder_count", 0) or 0)
                                for e in members),
            "category": root.get("category", "") or next(
                (e.get("category", "") for e in members if e.get("category")), ""),
            "risk": _group_risk(group),
            "entity_type": main_type,
            # The count first: the row is narrow and cuts from the end.
            "entity_type_label": f"{count} · {tr(kind_label)}" if kind_label else count,
            "kind_label": kind_label,
            "group_parts": members,
            # Whether the folder is itself one of the findings, which is what
            # an AI answer needs to be kept with.
            "has_root": bool(representative),
            "answer_key": item_key(representative) if representative else "",
            "group_locations": group_locations(group),
            "is_group": True,
            **{key: representative.get(key, "none" if key == "ai_status" else "")
               for key in ("ai_status", "ai_explanation", "ai_error", "ai_language", "ai_model",
                           "ai_advice")},
            "ai_detailed": representative.get("ai_detailed") or {},
        }

    # Every row is a real widget in one QVBoxLayout, and each one's
    # setVisible() posts a layout request for the whole list — so the build
    # cost grows faster than the row count. Measured on this machine:
    #
    #     100 rows  0.37 s      1,000 rows   3.6 s
    #     400 rows  2.02 s      3,000 rows  15.5 s
    #     800 rows  4.74 s      5,000 rows  33.5 s   <- _ENTITY_CAP allows this
    #
    # Opening the biggest category on a real drive froze the app for half a
    # minute. Suspending updates during the loop was tried and measured
    # *worse* (52.6 s at 5,000): Qt defers the layout requests and the flush
    # costs more than the incremental passes.
    #
    # So the list renders a window of the sorted, filtered result instead of
    # all of it. Nothing is hidden from the user's reach — the model still
    # holds every row, search and the risk chips filter the whole set, and
    # bulk selection acts on everything filtered rather than on what is
    # painted. The count label says plainly that it is showing a subset.
    _ROW_RENDER_CAP = 250
    # Building a row takes about 2 ms, binding one that exists a quarter of it.
    _FIRST_ROWS = 40        # more than fit on a screen
    _ROWS_PER_STEP = 10

    def _rebuild_entity_rows(self):
        """Repopulate the left pane, reusing pooled row widgets."""
        everything = self._things()
        things = [t for t in everything if not t.get("in_programs")]
        theirs = everything[len(things):]
        visible = self._proxy.rowCount() - sum(len(t["parts"]) for t in theirs)
        total_things = len(things)
        if total_things > self._ROW_RENDER_CAP:
            things = things[:self._ROW_RENDER_CAP]
        own = len(things)
        if self._apps_open:
            things = things + theirs[:self._ROW_RENDER_CAP]
        self._things_by_key = {t["key"]: t for t in things}
        shown = own
        if total_things > shown:
            self._list_count_lbl.setText(tr(
                "// first {shown:,} shown — search or filter for the rest",
                shown=shown))
        else:
            self._list_count_lbl.setText(
                tr("// {n:,} visible", n=shown) if shown == visible
                else tr_count("// {shown:,} rows · {total:,} items", shown,
                              singular="// {shown:,} row · {total:,} items",
                              shown=shown, total=visible))

        self._apps_header.setVisible(bool(theirs))
        self._apps_header.show_group(theirs, self._apps_open, self._ROW_RENDER_CAP)
        self._list_empty_lbl.setText(
            tr("No duplicates among your files.") if theirs and not self._narrowed()
            else tr("No findings match the current search or status filters."))
        self._list_empty_lbl.setVisible(not own)
        self._own_rows = own
        if not things:
            self._rows_waiting = []
            for row in self._row_pool:
                row.setVisible(False)
            self._selected_thing_key = ""
            self._selected_key = ""
            self._rebuild_parts()
            self._refresh_select_all_label()
            self._update_footer()
            return

        self._populate_rows(things)
        self._place_apps_header()

        if self._selected_thing_key not in self._things_by_key:
            self._select_thing(things[0]["key"])
        else:
            self._rebuild_parts()
        self._refresh_select_all_label()
        self._update_footer()

    def _toggle_program_copies(self):
        self._apps_open = not self._apps_open
        self._rebuild_entity_rows()

    def _populate_rows(self, things: list):
        """Bind or build one row per thing, then hide the unused tail.

        Split out so the caller can suspend layout updates around exactly this
        loop and nothing else — the selection and footer work that follows
        needs a live layout.

        A long list opened for the first time gets the rows a screen can show
        at once and the others in steps. Rows that exist are all bound here,
        so a list that is only refreshed never gets shorter under the mouse.
        """
        now = max(self._FIRST_ROWS, len(self._row_pool))
        self._rows_waiting = things[now:]
        self._show_rows(things[:now], 0)
        for row in self._row_pool[len(things):]:
            row.setVisible(False)
        if self._rows_waiting:
            self._rows_timer.start()

    def _build_more_rows(self):
        step = self._rows_waiting[:self._ROWS_PER_STEP]
        if not step:
            return
        del self._rows_waiting[:len(step)]
        for thing in step:
            self._count_armed(thing)    # may have been ticked meanwhile
        self._show_rows(step, len(self._row_pool))
        self._place_apps_header()
        if self._rows_waiting:
            self._rows_timer.start()

    def _place_apps_header(self):
        """After the user's own rows; the pooled ones keep their order."""
        self._list_layout.removeWidget(self._apps_header)
        self._list_layout.insertWidget(
            1 + min(self._own_rows, len(self._row_pool)), self._apps_header)

    def _show_rows(self, things: list, start: int):
        for idx, thing in enumerate(things, start):
            if idx < len(self._row_pool):
                row = self._row_pool[idx]
                row.bind(thing)
                row.setVisible(True)
            else:
                row = ThingRow(thing)
                row.clicked.connect(self._select_thing)
                row.tick_requested.connect(self._toggle_thing)
                self._row_pool.append(row)
                # Insert before the trailing stretch so order stays stable.
                self._list_layout.insertWidget(
                    self._list_layout.count() - 1, row)
                # Adding a parentless widget to a layout reparents it, and a
                # reparented widget is hidden until it is shown. Pooled rows
                # created after the first paint stayed invisible without this
                # — 27 of a 28-part list simply were not there.
                row.setVisible(True)
            row.set_selected(thing["key"] == self._selected_thing_key)
        shown = self._row_pool[:start + len(things)]
        width = max((row._risk_badge.sizeHint().width() for row in shown), default=0)
        for row in shown:
            row.set_badge_width(width)

    def _select_thing(self, key: str):
        """Open a thing in the right pane."""
        self._selected_thing_key = key
        for row in self._row_pool:
            # isHidden(), not isVisible(): a row whose window has not been
            # shown yet is not "visible", and skipping those left every
            # pooled row unbound until the first paint.
            if not row.isHidden():
                row.set_selected(row.key() == key)
        self._rebuild_parts()

    def _refresh_thing_counters(self):
        """Re-read how much of each thing is armed, without a full rebuild."""
        for row in self._row_pool:
            if row.isHidden():
                continue
            thing = self._things_by_key.get(row.key())
            if thing is None:
                continue
            self._count_armed(thing)
            row.refresh_armed()

    def _count_armed(self, thing: dict):
        armed = [r for r in thing["rows"] if r >= 0 and self._model.is_checked(r)]
        thing["armed"] = len(armed)
        # A bucket of files with only some of them ticked is not all of it.
        thing["some_files"] = any(
            (chosen := self._model.file_selection(r)) is not None
            and len(chosen) < (_entity_file_group_size(self._model.get_entity(r))
                               or self._model.get_entity(r).get("file_count", 0))
            for r in armed)

    def _toggle_thing(self, key: str):
        """The box on a row: all of it, or none of it once all of it is on."""
        thing = self._things_by_key.get(key)
        if thing is None:
            return
        rows = set(thing["tickable"])
        every = (all(self._model.is_checked(r) for r in rows)
                 and not thing.get("some_files"))
        self._model.set_checked_rows(rows, not every)
        # A group is opened, so what was ticked is on screen.
        if not every and len(thing["parts"]) > 1:
            self._select_thing(key)

    # ── Parts: the right pane ─────────────────────────────────────

    def _current_thing(self) -> dict | None:
        return self._things_by_key.get(self._selected_thing_key)

    def _inspect_parent(self, thing: dict | None = None):
        """Show the thing itself in the inspector.

        A group is described by the same display dict the left-hand row is
        drawn from — name, where it lives, its total size, how many files and
        folders, its category and risk — which was assembled for that row and
        never shown anywhere a person could read it properly.
        """
        thing = thing or self._current_thing()
        if thing is None:
            return
        group = thing.get("group")
        entity = (self._group_header_entity(group, len(thing["parts"]))
                  if group else thing["parts"][0])
        self._show_detail_sidebar(entity)

    def _opened_thing_name(self) -> str:
        """The thing whose parts the inspector is listing, or "".

        Said in the crumb and the caption over a part, so a part reads as part
        of what you opened rather than as an unrelated selection.
        """
        thing = self._current_thing()
        if thing is None or len(thing["parts"]) <= 1:
            return ""
        return thing.get("name", "")

    def _rebuild_parts(self):
        """Hand the selected thing's parts to the inspector.

        They are a section of the page now, not a pane above it. The list, the
        thing it belongs to and the part currently open are one column with one
        scrollbar, which is what stops the right side reading as two tables
        that happen to be stacked.
        """
        thing = self._current_thing()
        self._row_widgets.clear()
        if thing is None:
            self._detail_widget.set_parts([])
            self._clear_detail_sidebar()
            return

        # Open on the thing itself, not on the biggest piece of it. Opening
        # Discord used to select discord_spellcheck and describe that, so
        # Discord's own location, scale and risk appeared nowhere. The thing
        # you opened is the subject; its parts are how you go deeper, and
        # picking one puts a crumb back to here.
        entity = next((e for e in thing["parts"]
                       if item_key(e) == self._selected_key), None)
        if entity is None:
            self._selected_key = ""
            self._inspect_parent(thing)
        else:
            self._show_detail_sidebar(entity)

    def _thing_summary(self, thing: dict) -> str:
        """The line under a thing's name: its size, its parts, its state."""
        bits = [_format_size(thing["size_bytes"])]
        total = len(thing["parts"])
        bits.append(tr("{n} parts", n=total) if total != 1
                    else tr("1 part"))
        if thing.get("kept"):
            bits.append(tr("{n} kept", n=thing["kept"]))
        armed = thing.get("armed", 0)
        if armed:
            bits.append(tr("{n} selected", n=armed))
        return " · ".join(bits)

    def _select_all_parts(self):
        """Arm every part of the thing on screen — and only those."""
        thing = self._current_thing()
        if thing is None and not self._review_rows:
            return
        listed = self._review_rows or list(zip(thing["rows"], thing["parts"]))
        rows = {r for r, e in listed
                if r >= 0 and finding_case.can_tick(e)}
        if rows:
            self._model.set_checked_rows(rows, True)

    def _arm_item(self, key: str, checked: bool):
        """Tick the entity the inspector is showing."""
        row = self._model.row_for_key(key)
        self._apply_check(row, checked)

    def _toggle_keep(self, path: str):
        """Start or stop keeping *path*, and re-read every row that shows it."""
        if not path:
            return
        if is_kept(path):
            root = kept_root_for(path)
            saved = unkeep_path(root or path)
        elif not can_keep(path):
            self._show_toast(tr("This path is too broad to keep."))
            return
        else:
            saved = keep_path(path)
        if not saved:
            self._show_toast(tr("Could not save Keep preferences. Nothing changed. Check disk space and permissions."))
            return
        # A Keep mark can un-arm something that was already ticked.
        self._model.reset_rows([
            row for row in range(self._model.rowCount())
            if self._model.is_checked(row)
            and is_kept(self._model.get_entity(row).get("path", ""))])
        inspected = self._inspected_key
        self._rebuild_entity_rows()
        entity = self._finding_by_key(inspected)
        if entity is not None:
            self._show_detail_sidebar(entity, keep_trail=True)

    def _sync_row_selection(self):
        for key, row in self._row_widgets.items():
            row.set_selected(key == self._selected_key)

    def _sync_row_check_states(self):
        # Called on theme change: restyle each visible row and re-tint its
        # badge, which Badge only does when explicitly asked.
        for key, row in self._row_widgets.items():
            row.set_checked(self._model.is_checked(row.source_row()))
            row.set_selected(key == self._selected_key)
            row._risk_badge.refresh_style()
        for row in self._row_pool:
            row._risk_badge.refresh_style()
            row._apply_style()

    def update_entity(self, entity: dict):
        """Update a single entity in-place without resetting filters/checks."""
        if self._session_context is not None:
            entity = dict(entity, _session_context=self._session_context)
        entity = finding_case.prepare(entity)
        row_idx = self._model.update_entity_by_path(entity)
        key = item_key(entity)
        if row_idx < 0:
            if key == self._inspected_key and not self._review_rows:
                self._show_detail_sidebar(entity, keep_trail=True)
            return
        row = self._row_widgets.get(key)
        if row:
            checked = self._model.is_checked(row_idx)
            row.bind(row_idx, entity, checked)
            row.set_selected(key == self._selected_key)
        if self._review_rows:
            return    # the project's own answer; it is shown on the way back
        shown = self._detail_widget._current_entity
        if shown.get("is_group") and self._inspected_key == item_key(shown):
            if answer_key(shown) == key:
                self._inspect_parent()
        elif key == self._inspected_key:
            self._show_detail_sidebar(entity, keep_trail=True)

    def update_presence(self, keys, entities: list):
        """Rebind the rows in *keys* from *entities*, keeping place and ticks.

        A tick on something that may no longer go is taken away by the model as
        Podbye's own doing, so it does not read as the user's choice.
        """
        changed = {}
        for entity in entities:
            if item_key(entity) in keys:
                if self._session_context is not None:
                    entity = dict(entity, _session_context=self._session_context)
                entity = finding_case.prepare(entity)
                changed[item_key(entity)] = entity
        if not changed:
            if self._inspected_key in keys and not self._review_rows:
                # Opened from a folder of projects; it has no row here.
                entity = self._finding_by_key(self._inspected_key)
                if entity is not None:
                    self._show_detail_sidebar(entity, keep_trail=True)
            return
        self.entities = [changed.get(item_key(e), e) for e in self.entities]
        rows = self._model.replace_entities(changed)
        self._model.reset_rows([row for row in rows if not finding_case.can_tick(
            self._model.get_entity(row))])
        self._proxy.invalidate()
        self._show_total()
        self._refresh_select_all_label()
        self._rebuild_entity_rows()
        self._update_selection_display()
        shown = self._detail_widget._current_entity or {}
        if self._review_rows or not self._inspected_key:
            return
        if shown.get("is_group"):
            self._inspect_parent()
        elif self._inspected_key in changed:
            self._show_detail_sidebar(changed[self._inspected_key], keep_trail=True)

    def _part_trail(self) -> list:
        """The crumb over a selected part: the thing it belongs to.

        Reuses the trail the contents drill-down already draws, because it is
        the same statement — you are one level inside something, and here is
        the way back to it.
        """
        name = self._opened_thing_name()
        return [name] if name else []

    def _select_source_row(self, source_row: int):
        entity = self._model.get_entity(source_row)
        if not entity:
            return
        if self._review_rows:
            # Opened from a project's generated parts: the crumb leads back to
            # the project, so the row selected in the list stays selected.
            self._show_detail_sidebar(entity, keep_trail=True)
            return
        self._selected_key = item_key(entity)
        self._sync_row_selection()
        self._show_detail_sidebar(entity)

    def _set_checked_state(self, source_row: int, checked: bool):
        self._apply_check(source_row, checked)

    def _apply_check(self, source_row: int, checked: bool):
        if source_row < 0 or checked and not finding_case.can_tick(
                self._model.get_entity(source_row)):
            return
        self._model.setData(
            self._model.index(source_row, COL_CHECK),
            Qt.Checked if checked else Qt.Unchecked,
            Qt.CheckStateRole,
        )


class EmptyStateWidget(QFrame):
    """Empty state shown when no scan has been performed."""

    def __init__(self, parent=None, on_start_scan: Callable = None):
        super().__init__(parent)
        self.on_start_scan = on_start_scan

        self.setObjectName("Panel")
        self._build_ui()

    def _build_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(40, 60, 40, 60)
        layout.setSpacing(20)
        layout.setAlignment(Qt.AlignCenter)

        p = get_palette()

        # Icon/illustration placeholder
        icon_lbl = QLabel("◈")
        icon_lbl.setStyleSheet(f"font-size: 64px; color: {p.get('accent_soft', '#1b2e22')};")
        icon_lbl.setAlignment(Qt.AlignCenter)
        layout.addWidget(icon_lbl)

        # Title
        title = QLabel(tr("ANALYSIS NOT STARTED"))
        self._title_lbl = title
        title.setStyleSheet(
            f"font-family: 'Silkscreen', 'JetBrains Mono'; font-size: 14px; letter-spacing: 4px; "
            f"color: {p.get('text_dim', '#8a9b8f')};"
        )
        title.setAlignment(Qt.AlignCenter)
        layout.addWidget(title)

        # Description
        desc = QLabel(
            tr("Run an analysis to see a visual breakdown of your storage.\n"
               "Podbye will categorize files into meaningful groups.")
        )
        desc.setStyleSheet(
            f"font-size: 13px; color: {p.get('text_faint', '#57685e')}; line-height: 1.5;"
        )
        desc.setAlignment(Qt.AlignCenter)
        desc.setWordWrap(True)
        layout.addWidget(desc)
        self._desc_lbl = desc

        layout.addSpacing(20)

        # Start button
        if self.on_start_scan:
            start_btn = QPushButton(tr("Start Analysis →"))
            start_btn.setObjectName("Primary")
            start_btn.setStyleSheet("padding: 10px 24px; font-size: 13px;")
            start_btn.setCursor(Qt.PointingHandCursor)
            start_btn.clicked.connect(self.on_start_scan)
            layout.addWidget(start_btn, alignment=Qt.AlignCenter)

        layout.addStretch()


    def set_saved_results(self, saved: bool):
        """Say whether an analysis exists that simply is not open here.

        Home shows the last saved analysis; this view only knows what is
        loaded. "Analysis not started" beside Home's completed results read
        as a contradiction.
        """
        if saved:
            self._title_lbl.setText(tr("NO RESULTS OPEN"))
            self._desc_lbl.setText(tr("Your last analysis is saved. Open it from Home or "
                                      "History, or run a new analysis."))
        else:
            self._title_lbl.setText(tr("ANALYSIS NOT STARTED"))
            self._desc_lbl.setText(
                tr("Run an analysis to see a visual breakdown of your storage.\n"
                   "Podbye will categorize files into meaningful groups."))


class LoadingStateWidget(QFrame):
    """Loading state shown while entity detection is in progress."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._in_style_change = False
        self.setObjectName("Panel")
        self._build_ui()

    def _build_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(40, 60, 40, 60)
        layout.setSpacing(16)
        layout.setAlignment(Qt.AlignCenter)

        p = get_palette()

        # Spinner. U+25D4, not U+25D0 (see _AI_SYMBOL): the half-filled
        # circle is in neither bundled font and drew as a .notdef box.
        self._spinner_lbl = QLabel("\u25d4")
        self._spinner_lbl.setAlignment(Qt.AlignCenter)
        layout.addWidget(self._spinner_lbl)

        # Title
        self._title_lbl2 = QLabel(tr("PREPARING STORAGE OVERVIEW"))
        self._title_lbl2.setAlignment(Qt.AlignCenter)
        layout.addWidget(self._title_lbl2)

        # Current stage label
        self._phase_lbl = QLabel(tr("Initializing..."))
        self._phase_lbl.setAlignment(Qt.AlignCenter)
        layout.addWidget(self._phase_lbl)

        layout.addSpacing(8)

        # Semantic coverage stats grid
        self._stats_frame = QFrame()
        stats_layout = QGridLayout(self._stats_frame)
        stats_layout.setContentsMargins(24, 16, 24, 16)
        stats_layout.setHorizontalSpacing(32)
        stats_layout.setVerticalSpacing(10)

        self._stat_labels = []
        self._stat_vals = []

        def _add_stat(row, col, label_text, attr_name):
            lbl = QLabel(label_text)
            val = QLabel("\u2014")
            stats_layout.addWidget(lbl, row * 2,     col)
            stats_layout.addWidget(val, row * 2 + 1, col)
            setattr(self, attr_name, val)
            self._stat_labels.append(lbl)
            self._stat_vals.append(val)

        _add_stat(0, 0, tr("GROUPED FILES"),    "_stat_grouped")
        _add_stat(0, 1, tr("UNKNOWN FILES"),    "_stat_unknown")
        _add_stat(1, 0, tr("ITEMS GROUPED"), "_stat_entities")
        _add_stat(1, 1, tr("COVERAGE"),         "_stat_coverage")

        layout.addWidget(self._stats_frame)
        layout.addSpacing(4)

        # Reassuring note
        self._note_lbl = QLabel(tr("Unknown files are normal \u2014 they will be grouped into Mixed Storage."))
        self._note_lbl.setAlignment(Qt.AlignCenter)
        self._note_lbl.setWordWrap(True)
        layout.addWidget(self._note_lbl)

        layout.addStretch()

        self._apply_loading_colors(p)

    def _apply_loading_colors(self, p: dict = None):
        if p is None:
            p = get_palette()
        accent   = p.get("accent",      "#7cc596")
        text_dim = p.get("text_dim",    "#8a9b8f")
        text     = p.get("text",        "#d6e2da")
        faint    = p.get("text_faint",  "#57685e")
        panel    = p.get("panel",       "#141d18")
        border   = p.get("border",      "#213028")

        self._spinner_lbl.setStyleSheet(f"font-size: 48px; color: {accent};")
        self._title_lbl2.setStyleSheet(
            f"font-family: 'Silkscreen', 'JetBrains Mono'; font-size: 14px; letter-spacing: 3px; color: {text_dim};"
        )
        self._phase_lbl.setStyleSheet(
            f"font-family: 'JetBrains Mono'; font-size: 11px; color: {accent};"
        )
        self._stats_frame.setStyleSheet(
            f"background: {panel}; border: 1px solid {border}; border-radius: 2px;"
        )
        for lbl in self._stat_labels:
            lbl.setStyleSheet(f"font-family: 'JetBrains Mono'; font-size: 10px; color: {faint}; border: none;")
        for val in self._stat_vals:
            val.setStyleSheet(f"font-family: 'JetBrains Mono'; font-size: 13px; color: {text}; font-weight: bold; border: none;")
        self._note_lbl.setStyleSheet(f"font-size: 11px; color: {faint};")

    def changeEvent(self, event):
        from PySide6.QtCore import QEvent
        if event.type() == QEvent.StyleChange:
            self._apply_loading_colors()
        super().changeEvent(event)

    def set_phase(self, phase: str, message: str = ""):
        """Update the current stage label."""
        phase_display = {
            "filesystem":        tr("Scanning filesystem\u2026"),
            "entity_detection":  tr("Grouping into semantic categories\u2026"),
            "ai_classification": tr("AI is reading the results\u2026"),
            "error":             message or tr("An error occurred"),
        }.get(phase, message or tr("Processing\u2026"))
        self._phase_lbl.setText(phase_display)
        p = get_palette()
        if phase == "error":
            self._phase_lbl.setStyleSheet(
                f"font-family: 'JetBrains Mono'; font-size: 11px; color: {p.get('risk', '#d68a78')};"
            )
        else:
            self._phase_lbl.setStyleSheet(
                f"font-family: 'JetBrains Mono'; font-size: 11px; color: {p.get('accent', '#7cc596')};"
            )

    def set_entity_progress(self, grouped_files: int, ungrouped_files: int, entities_created: int, coverage_pct: int = 0):
        """Update the semantic coverage stats panel."""
        self._stat_grouped.setText(f"{grouped_files:,}")
        self._stat_unknown.setText(f"{ungrouped_files:,}")
        self._stat_entities.setText(f"{entities_created:,}")
        self._stat_coverage.setText(f"{coverage_pct}%")


# Clear space under the strips above the results.
NOTICE_GAP = 14


class PartialResultsNotice(QFrame):
    """A persistent line saying the map on screen is incomplete.

    Findings has no separate "partial" results mode and must not grow one: the
    dashboard, the category lists and the folder tree all read the same scan
    state whether the walk finished or was stopped. What is missing without
    this strip is not a different UI, it is the one fact that distinguishes the
    two — that some files were never visited, so an absence here is not
    evidence of absence on disk.

    It sits above the view stack rather than inside any one view, so drilling
    into a category or the folder tree cannot leave it behind.
    """

    _TEXT_MAX_WIDTH = 700
    _TEXT_MIN_WIDTH = 260

    def __init__(self, parent=None, on_resume: Callable = None):
        super().__init__(parent)
        self.on_resume = on_resume
        self.setObjectName("PanelAlt")
        self._build_ui()

    def _build_ui(self):
        row = QHBoxLayout(self)
        row.setContentsMargins(22, 7, 22, 7)
        row.setSpacing(10)

        self._badge = Badge(tr("PARTIAL RESULTS"), "partial_halted")
        row.addWidget(self._badge, alignment=Qt.AlignVCenter)

        self._text = QLabel("")
        self._text.setObjectName("Dim")
        self._text.setWordWrap(True)
        # Capped rather than stretched. Given the whole width, the sentence
        # ran to the far edge and pushed the action into the top-right corner,
        # 9px from and 53px above "Browse by folder" — the two read as a
        # stacked pair of corner buttons belonging to the same control group.
        # The action belongs beside the sentence that explains it; the space
        # left over stays empty on purpose.
        self._text.setMaximumWidth(self._TEXT_MAX_WIDTH)
        self._text_cap = self._TEXT_MAX_WIDTH
        self._text.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Preferred)
        # stretch=1 against the trailing addStretch(0): the sentence grows
        # into the space it has until the cap stops it, and the leftover goes
        # to the spacer instead of to the label.
        row.addWidget(self._text, stretch=1, alignment=Qt.AlignVCenter)

        self._resume_btn = QPushButton(tr("Resume analysis"))
        self._resume_btn.setObjectName("Subtle")
        self._resume_btn.setCursor(Qt.PointingHandCursor)
        # A strip, not a dialog: the 44px this inherited made the notice as
        # tall as the section header under it.
        self._resume_btn.setFixedHeight(26)
        self._resume_btn.setStyleSheet("padding: 0px 12px; font-size: 11px;")
        if self.on_resume:
            self._resume_btn.clicked.connect(self.on_resume)
        row.addWidget(self._resume_btn, alignment=Qt.AlignVCenter)

        row.addStretch(0)

        self.set_counts(0, "")
        self.apply_style()

    def resizeEvent(self, event):
        """Keep the action in the left half at every width.

        A fixed cap is not enough. At the 1100px minimum window the sentence
        still filled the row and pushed Resume to the right edge, landing 2px
        from "Browse by folder" in the header below — the same stacked-corner
        pair the fixed cap was meant to break up, just at a narrower window.
        Tying the cap to the width keeps a gap at the right on any monitor.
        """
        super().resizeEvent(event)
        cap = max(self._TEXT_MIN_WIDTH,
                  min(self._TEXT_MAX_WIDTH, int(self.width() * 0.38)))
        if cap != self._text_cap:
            self._text_cap = cap
            self._text.setMaximumWidth(cap)

    def apply_style(self):
        p = get_palette()
        # Scoped: a bare rule here would reach the badge and the button and
        # strip the chrome that makes them readable as what they are.
        style_container(self, (
            f"background: {p.get('panel_alt', '#1b241e')}; "
            f"border: none; "
            f"border-bottom: 1px solid {p.get('border_alt', '#2a3830')};"
        ))
        self._text.setStyleSheet(f"font-size: 11px; color: {p.get('text_dim', '#8a9b8f')};")
        self._badge.refresh_style()

    def set_counts(self, count: int, size_str: str = ""):
        """State what is on screen, so the gap is a size rather than a mood."""
        if count > 0 and size_str:
            self._text.setText(tr(
                "Analysis was stopped. Showing {count:,} items found so far "
                "({size}) — some files were never scanned and are missing here.",
                count=count, size=size_str))
        elif count > 0:
            self._text.setText(tr(
                "Analysis was stopped. Showing {count:,} items found so far — "
                "some files were never scanned and are missing here.",
                count=count))
        else:
            self._text.setText(tr(
                "Analysis was stopped — some files were never scanned and are "
                "missing here."))


class StoppedStateWidget(QFrame):
    """Stopped state shown when analysis was stopped before completion."""

    def __init__(self, parent=None, on_resume: Callable = None,
                 on_view_partial: Callable = None):
        super().__init__(parent)
        self.on_resume = on_resume
        self.on_view_partial = on_view_partial
        self.setObjectName("Panel")
        self._build_ui()

    def _build_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(40, 60, 40, 60)
        layout.setSpacing(20)
        layout.setAlignment(Qt.AlignCenter)

        # Icon
        icon_lbl = QLabel("◪")
        _p = get_palette()
        icon_lbl.setStyleSheet(f"font-size: 48px; color: {_p.get('review', '#d8b46a')};")
        icon_lbl.setAlignment(Qt.AlignCenter)
        layout.addWidget(icon_lbl)

        # Title
        title = QLabel(tr("ANALYSIS STOPPED"))
        title.setStyleSheet(
            f"font-family: 'Silkscreen', 'JetBrains Mono'; font-size: 14px; letter-spacing: 3px; "
            f"color: {_p.get('text_dim', '#8a9b8f')};"
        )
        title.setAlignment(Qt.AlignCenter)
        layout.addWidget(title)

        # Description
        desc = QLabel(
            tr("The analysis was stopped before the storage map was fully ready.\n"
               "Partial results have been preserved.")
        )
        desc.setStyleSheet(
            f"font-size: 13px; color: {_p.get('text_faint', '#57685e')}; line-height: 1.5;"
        )
        desc.setAlignment(Qt.AlignCenter)
        desc.setWordWrap(True)
        layout.addWidget(desc)
        self._desc = desc

        layout.addSpacing(20)

        # Actions. Resume stays primary — finishing the walk is what this
        # screen is for. Looking at what was already found is the lesser
        # thing, and is only offered when there is something to look at: a
        # button leading to an empty dashboard is worse than no button.
        actions = QHBoxLayout()
        actions.setSpacing(10)
        actions.addStretch()

        if self.on_resume:
            resume_btn = QPushButton(tr("Resume Analysis →"))
            resume_btn.setObjectName("Primary")
            resume_btn.setStyleSheet("padding: 10px 24px; font-size: 13px;")
            resume_btn.setCursor(Qt.PointingHandCursor)
            resume_btn.clicked.connect(self.on_resume)
            actions.addWidget(resume_btn)
            self._resume_btn = resume_btn

        self._partial_btn = QPushButton(tr("View partial results"))
        self._partial_btn.setObjectName("Subtle")
        self._partial_btn.setStyleSheet("padding: 10px 24px; font-size: 13px;")
        self._partial_btn.setCursor(Qt.PointingHandCursor)
        self._partial_btn.setVisible(False)
        if self.on_view_partial:
            self._partial_btn.clicked.connect(self.on_view_partial)
        actions.addWidget(self._partial_btn)

        actions.addStretch()
        layout.addLayout(actions)

        layout.addStretch()

    def set_partial_results(self, count: int, size_str: str = ""):
        """Offer the partial view only when something was actually preserved.

        Entity detection is cancelled on stop, so "preserved" here is the
        findings the walk had already collected — not a finished storage map.
        A stop in the first seconds of a scan leaves nothing behind, and then
        there is no second action to offer.
        """
        self._partial_btn.setVisible(count > 0 and bool(self.on_view_partial))
        if count > 0:
            found = (tr("{count:,} items ({size}) were found before it stopped.",
                        count=count, size=size_str) if size_str
                     else tr("{count:,} items were found before it stopped.",
                             count=count))
            self._desc.setText(
                tr("The analysis was stopped before the storage map was fully "
                   "ready.") + "\n" + found)
        else:
            self._desc.setText(
                tr("The analysis was stopped before the storage map was fully "
                   "ready.") + "\n"
                + tr("Nothing was found before it stopped."))


class FindingsDashboard(QWidget):
    """Main findings dashboard with semantic storage map.
    
    Three distinct states:
    1. No scan: "Analysis has not been started yet"
    2. In progress: "Storage map is being prepared" (loading state)
    3. Complete: Storage Map with category blocks
    
    Signals:
        navigate_to_analyze: Emitted when user wants to start a new analysis
            (connected in main.py to switch to Analyze screen)
    """
    
    # Signal emitted when "Start Analysis" button clicked in empty state
    navigate_to_analyze = Signal()

    # Emitted with the preserved session when Resume is chosen. main.py wires
    # it to the same handler as the Home screen's Resume Scan, which is the
    # only path that actually continues a stopped walk — navigating to Analyze
    # alone lands on "Start scan", and starting one discards the very partial
    # data this screen is offering to keep.
    resume_requested = Signal(dict)

    # Ask AI has nothing to ask until a model is chosen, and says so. This
    # carries the offer to go and choose one out to main.py.
    ai_settings_requested = Signal()

    def __init__(self, scan_state=None, parent=None):
        super().__init__(parent)
        self._scan_state = scan_state
        self._viewed_categories: set[str] = set()

        # View state machine
        self._current_view = "dashboard"  # dashboard | category | entity
        # Set when the user chooses to look at what a stopped run collected.
        # Not a results mode: the views below read the same scan state either
        # way, and this only decides which of them a stopped phase opens on.
        self._viewing_partial = False
        self._current_category: Optional[str] = None
        
        # Performance: debounced refresh
        self._refresh_timer: Optional[QTimer] = None
        self._pending_refresh = False
        self._last_category_data: Optional[dict] = None

        self._build_ui()
        self._connect_signals()

        # Findings has a lot of inline-palette styling (StorageOverview cards,
        # the entity detail block, the donut chart, category cards). Re-apply
        # them when the theme changes so colours don't stay stale.
        theme_signaller().theme_changed.connect(self._on_theme_changed)

        # Initial state check
        self._update_for_current_state()

    def _on_theme_changed(self, _key: str = ""):
        try:
            notice = getattr(self, "_partial_notice", None)
            if notice is not None:
                notice.apply_style()
            self._btn_scan_again.setStyleSheet(ask_ai_button_qss())
            if hasattr(self, "_overview_view") and self._overview_view is not None:
                self._overview_view._apply_panel_colors()
                if hasattr(self._overview_view, "_donut"):
                    self._overview_view._donut.update()
            if hasattr(self, "_category_view") and self._category_view is not None:
                cv = self._category_view
                # The category heading bakes its hue into a stylesheet too.
                if getattr(cv, "category", ""):
                    cv._apply_title_color()
                    cv._dup_intro.setStyleSheet(text_qss("advice"))
                if hasattr(cv, "_detail_widget") and cv._detail_widget is not None:
                    cv._detail_widget._apply_block_styles()
                # Same for the sort dropdown: apply_reference_style() bakes the
                # palette in, and nothing re-applied it.
                combo = getattr(cv, "_sort_combo", None)
                if combo is not None:
                    combo.apply_reference_style(get_palette(), compact=True)
        except Exception:
            pass

    def _build_ui(self):
        self._main_layout = QVBoxLayout(self)
        self._main_layout.setContentsMargins(0, 0, 0, 0)
        self._main_layout.setSpacing(0)

        page_header = QHBoxLayout()
        page_header.setContentsMargins(22, 16, 22, 12)
        page_header.setSpacing(10)

        title_col = QVBoxLayout()
        title_col.setSpacing(2)
        self._page_title = QLabel(tr("FINDINGS"))
        apply_tactical_label(self._page_title, font_size=16, letter_spacing=4)
        title_col.addWidget(self._page_title)

        self._page_sub = QLabel(tr("semantic storage map"))
        self._page_sub.setObjectName("Dim")
        self._page_sub.setStyleSheet("font-size: 12px;")
        title_col.addWidget(self._page_sub)
        page_header.addLayout(title_col)
        page_header.addStretch()
        self._main_layout.addLayout(page_header)

        # Above the stack on purpose: the dashboard, the category lists and
        # the folder tree are all reached from here, and a notice that lived
        # inside one of them would vanish on the first drill-down.
        self._partial_notice = PartialResultsNotice(
            on_resume=self._on_resume_analysis)
        self._partial_notice.setVisible(False)
        # The strips own the space under them, so no view has to leave room for
        # a strip it does not know about. The overview left none, and "Browse
        # by folder" sat against the banner.
        self._notices = QWidget()
        notices = QVBoxLayout(self._notices)
        notices.setContentsMargins(0, 0, 0, NOTICE_GAP)
        notices.setSpacing(0)
        notices.addWidget(self._partial_notice)
        self._notices.setVisible(False)
        self._main_layout.addWidget(self._notices)

        # Results an older classifier made, which could not be migrated, can
        # be browsed but not cleaned from. Said here, before a cleanup is
        # attempted, rather than only when the gate refuses one.
        self._outdated_notice = QFrame()
        self._outdated_notice.setObjectName("PanelAlt")
        _on_row = QHBoxLayout(self._outdated_notice)
        _on_row.setContentsMargins(22, 7, 22, 7)
        _on_row.setSpacing(10)
        # The only "Scan again" on the page: this is about every result shown,
        # not about whichever one is selected.
        self._outdated_text = QLabel("")
        self._outdated_text.setObjectName("Dim")
        self._outdated_text.setWordWrap(True)
        _on_row.addWidget(self._outdated_text, stretch=1, alignment=Qt.AlignVCenter)
        self._btn_scan_again = QPushButton(tr("Scan again"))
        self._btn_scan_again.setCursor(Qt.PointingHandCursor)
        self._btn_scan_again.setStyleSheet(ask_ai_button_qss())
        self._btn_scan_again.clicked.connect(self.navigate_to_analyze.emit)
        _on_row.addWidget(self._btn_scan_again, alignment=Qt.AlignVCenter)
        self._outdated_notice.setVisible(False)
        notices.addWidget(self._outdated_notice)

        # Stacked widget for view switching
        self._stack = QStackedWidget()

        # View 1: Empty state (no scan ever run)
        self._empty_view = EmptyStateWidget(on_start_scan=self._on_start_scan)
        self._stack.addWidget(self._empty_view)

        # View 2: Loading state (scan in progress, entity detection running)
        self._loading_view = LoadingStateWidget()
        self._stack.addWidget(self._loading_view)

        # View 3: Stopped state (analysis stopped before completion)
        self._stopped_view = StoppedStateWidget(
            on_resume=self._on_resume_analysis,
            on_view_partial=self._on_view_partial_results)
        self._stack.addWidget(self._stopped_view)

        # View 4: Dashboard — inner stack: Overview (default) + Map
        self._dashboard_container = self._build_dashboard_container()
        self._stack.addWidget(self._dashboard_container)

        # View 5: Category detail
        self._category_view = CategoryDetailView(on_back=self._on_back_to_dashboard)
        self._category_view.ai_settings_requested.connect(
            self.ai_settings_requested)
        self._stack.addWidget(self._category_view)

        # View 6: By folder — the escape hatch when a classification is wrong.
        self._tree_view = FolderTreeView(on_back=self._on_back_to_dashboard)
        self._tree_view.entity_activated.connect(self._show_detail_for_entity)
        self._stack.addWidget(self._tree_view)

        self._main_layout.addWidget(self._stack)

        # Show appropriate state initially
        self._update_for_current_state()

    def _build_dashboard_container(self) -> QWidget:
        """Build the dashboard — StorageOverviewWidget is the sole visualization."""
        self._overview_view = StorageOverviewWidget(
            on_category_click=self._on_category_click
        )
        self._overview_view.browse_by_folder.connect(self._show_tree)
        # Let the dashboard fill the available width. The category list inside
        # already has stretch=1 and the summary panel is capped at 340px wide,
        # so the table grows into the empty space and the summary stays right.
        self._overview_view.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)

        host = QWidget()
        lay = QHBoxLayout(host)
        lay.setContentsMargins(22, 0, 22, 18)
        lay.addWidget(self._overview_view, stretch=1)
        return host

    @property
    def _dashboard_view(self):
        """Compatibility shim — returns the StorageOverviewWidget."""
        return self._overview_view

    def _connect_signals(self):
        """Connect to ScanState signals. Called on init and when scan_state changes."""
        if not self._scan_state:
            return
        ss = self._scan_state
        ss.scan_started.connect(self._on_scan_started)
        ss.scan_finished.connect(self._on_scan_finished)
        ss.entities_ready.connect(self._on_entities_ready)
        ss.session_restored.connect(self._on_session_restored)
        if hasattr(ss, "presence_changed"):
            ss.presence_changed.connect(self._on_presence_changed)
        ss.skipped_entries_updated.connect(self._on_skipped_updated)
        ss.ui_refresh.connect(self._on_ui_refresh)
        ss.ai_finding_updated.connect(self._on_ai_finding_updated)
        ss.scan_phase_changed.connect(self._on_phase_changed)
        ss.scan_halted.connect(self._on_scan_halted)
        ss.entity_progress.connect(self._on_entity_progress)
        # Programs of these results that get uninstalled, here or in Windows.
        from app.state.program_watch import ProgramWatch
        self._programs = ProgramWatch(ss, self)
        self._programs.removed.connect(self._on_program_removed)
        ss.entities_ready.connect(self._programs.look)
        self._category_view.leaving.connect(self._programs.expect)

    def event(self, event):
        # Back from an uninstaller or from Windows Settings, perhaps.
        if event.type() == QEvent.WindowActivate and getattr(self, "_programs", None):
            self._programs.look()
        return super().event(event)

    def _on_program_removed(self, row: dict):
        self._last_category_data = None
        self._scan_state.log_line.emit(
            f"[uninstall] {row['name']}: removed, {_format_size(row['freed'])} freed")
        if (self._current_view == "category"
                and canonical_category(row["category"]) == self._current_category):
            self._category_view.program_removed(row)


    def _update_for_current_state(self):
        """Determine and show the correct view based on scan state.
        
        States:
        1. No scan run: Show empty state
        2. Filesystem scan or entity detection in progress: Show loading state
        3. Stopped: Show stopped state  
        4. Entities ready (even if AI running): Show dashboard immediately
        5. Complete: Show dashboard
        
        KEY: Findings shows dashboard as soon as entities are ready.
        AI may continue in background - don't wait for it.
        """
        if not self._scan_state:
            self._show_empty()
            return
        
        phase = self._scan_state.current_phase
        has_entities = self._scan_state.has_entities
        is_active = self._scan_state.is_analysis_active

        # Priority: stopped > loading > dashboard > empty
        if phase == "stopped":
            # The one exception: once the user has asked to see what was
            # collected, a stopped phase opens on the results with the notice
            # rather than sending them back through the door they just used.
            if self._viewing_partial and self._partial_count() > 0:
                self._show_dashboard()
            else:
                self._show_stopped()
        # Show loading ONLY during filesystem scan or entity detection
        # Once entities are ready, switch to dashboard even if AI is running
        elif phase in ("filesystem", "entity_detection") or (is_active and not has_entities):
            self._show_loading(phase)
        elif has_entities or phase in ("duplicates", "ai_classification", "complete"):
            self._show_dashboard()
        elif self._scan_state.display_count() > 0:
            # Findings exist but no entities (e.g. restored session) — show dashboard
            self._show_dashboard()
        else:
            self._show_empty()

    def _show_empty(self):
        try:
            from app.state.session_store import load_session_summary
            saved = bool(load_session_summary())
        except Exception:
            saved = False
        self._empty_view.set_saved_results(saved)
        self._stack.setCurrentWidget(self._empty_view)
        self._current_view = "empty"
        self._sync_partial_notice()

    def _show_loading(self, phase: str = ""):
        """Show loading state with current phase."""
        if phase:
            self._loading_view.set_phase(phase)
        self._stack.setCurrentWidget(self._loading_view)
        self._current_view = "loading"
        self._sync_partial_notice()

    def _show_stopped(self):
        """Show stopped state."""
        self._stopped_view.set_partial_results(self._partial_count(),
                                               self._partial_size_str())
        self._stack.setCurrentWidget(self._stopped_view)
        self._current_view = "stopped"
        self._sync_partial_notice()

    def _partial_count(self) -> int:
        """What a stopped run left behind, if anything.

        display_count() already prefers entities and falls back to findings,
        which is exactly right here: entity detection is cancelled on stop, so
        a stopped run usually has findings and no entities at all.
        """
        if not self._scan_state:
            return 0
        try:
            return int(self._scan_state.display_count())
        except Exception:
            return 0

    def _partial_size_str(self) -> str:
        if not self._scan_state:
            return ""
        try:
            return _format_size(self._scan_state.total_size)
        except Exception:
            return ""

    def _sync_partial_notice(self):
        """The notice is shown exactly while incomplete results are on screen.

        Driven from state rather than set at the point of the click, so
        finishing a resumed scan, starting a new one, or landing here from
        anywhere else all take the notice away without a second code path.
        """
        notice = getattr(self, "_partial_notice", None)
        if notice is None:
            return
        stopped = bool(self._scan_state
                       and self._scan_state.current_phase == "stopped")
        showing_results = self._current_view in ("dashboard", "category", "tree")
        show = stopped and self._viewing_partial and showing_results
        if show:
            notice.set_counts(self._partial_count(), self._partial_size_str())
        notice.setVisible(show)
        outdated = getattr(self, "_outdated_notice", None)
        if outdated is not None:
            from app.state.result_freshness import (
                outdated_results_message, unchecked_results_message)
            is_current = getattr(self._scan_state, "classifier_is_current", None)
            stale_rules = bool(showing_results and callable(is_current)
                               and not self._scan_state.is_running
                               and not is_current())
            unchecked = getattr(self._scan_state, "restored_without_file_checks", None)
            no_checks = bool(showing_results and not stale_rules
                             and callable(unchecked) and unchecked())
            if stale_rules:
                self._outdated_text.setText(outdated_results_message())
            elif no_checks:
                self._outdated_text.setText(unchecked_results_message())
            outdated.setVisible(stale_rules or no_checks)
        self._notices.setVisible(show or outdated is not None and not outdated.isHidden())

    def _on_view_partial_results(self):
        """Open the ordinary Findings views over what the stopped run found."""
        if self._partial_count() <= 0:
            return
        self._viewing_partial = True
        self._show_dashboard()

    def _on_resume_analysis(self):
        """Continue the stopped walk, from the stopped screen or the notice.

        Falls back to plain navigation when there is no unfinished session on
        disk to continue from — a stop large enough to be saved in the
        background may not have landed yet, and sending the user to Analyze is
        still better than a button that does nothing.
        """
        try:
            from app.state.session_store import load_session
            data = load_session()
        except Exception:
            data = None
        if data and data.get("status") in ("stopped", "running"):
            self.resume_requested.emit(data)
            return
        self.navigate_to_analyze.emit()

    def _on_skipped_updated(self):
        """Handle new skipped/protected entries from ScanState."""
        if not self._scan_state:
            return
        entries = self._scan_state.skipped_entries
        # Update loading view count label if visible
        if self._current_view == "loading":
            self._loading_view.set_phase(
                "entity_detection",
                f"Grouping storage\u2026 ({len(entries):,} protected/skipped)",
            )
        # Always update the dashboard block so it's ready when entities_ready fires
        self._dashboard_view.update_skipped(entries)

    def _on_phase_changed(self, phase: str, message: str):
        """Handle scan phase change."""
        if phase in ("complete", "stopped") and self._current_view == "loading":
            self._update_for_current_state()
            return
        if self._current_view == "loading":
            self._loading_view.set_phase(phase, message)

    def _on_entity_progress(self, phase: str, grouped_files: int, ungrouped_files: int, entities_created: int, coverage_pct: int = 0):
        """Handle entity detection progress updates."""
        if self._current_view == "loading":
            _phase_labels = {
                "started":          "Detecting applications\u2026",
                "known_dirs":       "Detecting known directories\u2026",
                "applications":     "Detecting applications\u2026",
                "browser_profiles": "Grouping browser profiles\u2026",
                "cache_folders":    "Grouping cache and temp folders\u2026",
                "protected_paths":  "Grouping system files\u2026",
                "content_grouping": "Grouping media folders\u2026",
                "grouping":         "Grouping remaining folders\u2026",
                "unknown_sweep":    "Building fallback groups\u2026",
                "complete":         "Grouping complete",
            }
            self._loading_view.set_phase(
                "entity_detection",
                _phase_labels.get(phase, "Grouping storage\u2026"),
            )
            self._loading_view.set_entity_progress(grouped_files, ungrouped_files, entities_created, coverage_pct)

    def _on_entities_ready(self):
        """Handle entities ready — switch from loading to dashboard."""
        try:
            # A stopped run now commits the grouping it managed to finish, so
            # this fires for partial maps too. Those must land on the stopped
            # screen and its offer, not be shown as a finished scan.
            if (self._scan_state
                    and self._scan_state.current_phase == "stopped"
                    and self._current_view not in ("category", "tree")):
                self._last_category_data = None
                self._update_for_current_state()
                return
            entity_count = self._scan_state.entity_count if self._scan_state else 0
            if entity_count == 0:
                # Restore mode: show findings-based dashboard even without entities
                has_findings = self._scan_state and self._scan_state.display_count() > 0
                if has_findings:
                    self._last_category_data = None
                    self._refresh_dashboard()
                    if self._current_view != "category":
                        self._show_dashboard()
                else:
                    self._loading_view.set_phase("error", tr("The scan finished, but its files could not be grouped."))
                return
            self._last_category_data = None
            self._refresh_dashboard()
            if self._current_view != "category":
                self._show_dashboard()
        except Exception as e:
            self._loading_view.set_phase("error", tr("The storage map could not be drawn: {error}", error=e))

    def _on_scan_halted(self):
        """Handle scan halted - show stopped state."""
        self._update_for_current_state()

    def _show_dashboard(self):
        self._refresh_dashboard()
        self._stack.setCurrentWidget(self._dashboard_container)
        self._current_view = "dashboard"
        self._sync_partial_notice()

    def _show_tree(self):
        """Open the by-folder view over everything the scan found."""
        items = []
        if self._scan_state is not None:
            items = (self._scan_state.display_items()
                     if hasattr(self._scan_state, "display_items") else [])
        self._tree_view.set_entities(items)
        self._stack.setCurrentWidget(self._tree_view)
        self._current_view = "tree"
        self._sync_partial_notice()

    def _show_detail_for_entity(self, entity: dict):
        """A folder picked in the tree opens in its category's list, selected —
        so the tree hands the user back to the view that can act on it."""
        category = entity.get("category") or "Unknown"
        self._show_category(category)
        self._category_view.select_item(entity)

    def open_path(self, path: str) -> bool:
        """Open the folder at *path* in its category. False when it has no row."""
        wanted = path.replace("\\", "/").lower().rstrip("/")
        for entity in self._scan_state.display_items() if self._scan_state else ():
            if (entity.get("entity_type") != "duplicate_group"
                    and entity["path"].replace("\\", "/").lower().rstrip("/") == wanted):
                self._show_detail_for_entity(entity)
                return True
        return False

    def _show_category(self, category: str):
        entities, total = self._get_entities_for_category(category)
        self._category_view.set_category(category, entities, total)
        self._stack.setCurrentWidget(self._category_view)
        # This view is reused across categories. Reset only on navigation;
        # background refreshes of the current category keep normal scrolling.
        self._category_view._list_scroll.verticalScrollBar().setValue(0)
        inspector_scroll = self._category_view._right_sidebar._scroll
        if inspector_scroll is not None:
            inspector_scroll.verticalScrollBar().setValue(0)
        self._current_view = "category"
        self._current_category = category
        self._viewed_categories.add(category)
        self._sync_partial_notice()
        look = getattr(self._scan_state, "look_for_missing", None)
        if callable(look):
            look([item_key(entity) for entity in entities])

    def open_category(self, category_name: str) -> bool:
        """Open Findings directly to a specific category (called from Analyze category click)."""
        normalized = canonical_category(category_name)

        if not self._scan_state:
            return False

        category_data = self._aggregate_by_category()
        matched_category = next(
            (cat for cat in category_data if cat.lower() == normalized.lower()), None
        )

        if matched_category is None:
            self._show_dashboard()
            return False

        self._current_category = None
        self._show_category(matched_category)
        return True

    def _on_start_scan(self):
        """Navigate to analyze screen to start scan."""
        self.navigate_to_analyze.emit()

    def _on_category_click(self, category: str):
        """Handle category block click."""
        self._show_category(category)

    def _on_back_to_dashboard(self):
        """Return to dashboard from category view."""
        # Clear the category view state before going back
        self._category_view.clear_selection()
        self._show_dashboard()

    def _reset_session_views(self):
        self._current_category = None
        self._viewing_partial = False
        self._viewed_categories.clear()
        self._last_category_data = None
        self._pending_refresh = False
        if self._refresh_timer:
            self._refresh_timer.stop()
        self._category_view.set_category("", [])
        self._category_view._search.clear()
        self._tree_view.set_entities([])

    def _on_session_restored(self):
        self._reset_session_views()
        self._update_for_current_state()

    def _on_scan_started(self, target: str):
        """Scan started - show loading state (entities not ready yet)."""
        # A new or resumed run makes the previous partial view irrelevant: it
        # either completes, or stops again and gets asked for afresh.
        if self._category_view._session_context != self._scan_state.session_context:
            self._reset_session_views()
        self._viewing_partial = False
        self._show_loading("filesystem")

    def _on_scan_finished(self):
        """Scan finished - show loading state for entity detection."""
        # Don't show dashboard yet - entity detection is still running
        # The entities_ready signal will trigger _on_entities_ready to show dashboard
        if self._scan_state and self._scan_state.scan_mode == "all":
            self._update_for_current_state()
        elif self._current_view not in ("category", "dashboard"):
            self._show_loading("entity_detection")

    def _on_ui_refresh(self):
        """Throttled refresh from ScanState — debounced to prevent freezes."""
        # Debounce: schedule refresh instead of doing it immediately
        if self._refresh_timer is None:
            self._refresh_timer = QTimer(self)
            self._refresh_timer.setSingleShot(True)
            self._refresh_timer.timeout.connect(self._do_refresh)
        
        self._pending_refresh = True
        self._refresh_timer.start(REFRESH_DEBOUNCE_MS)

    def _on_ai_finding_updated(self, item):
        """Refresh visible selected/category AI state without resetting the view."""
        if self._current_view != "category" or not self._current_category:
            return
        try:
            as_shown = getattr(self._scan_state, "as_shown", None)
            entity = (dict(item) if not hasattr(item, "to_dict")
                      else as_shown(item) if callable(as_shown) else item.to_dict())
        except Exception:
            return
        cat_norm = canonical_category(entity.get("category"))
        if (cat_norm != self._current_category
                and item_key(entity) != self._category_view._inspected_key):
            return
        self._category_view.update_entity(entity)
        
    def _on_presence_changed(self, keys):
        """Some items are not where the scan found them. Say so in place."""
        self._last_category_data = None
        if self._current_view == "category" and self._current_category:
            self._category_view.update_presence(
                keys, self._get_entities_for_category(self._current_category)[0])
        else:
            self._pending_refresh = True
            self._do_refresh()

    def _do_refresh(self):
        """Perform the actual refresh (called after debounce delay)."""
        if not self._pending_refresh:
            return
        self._pending_refresh = False
        
        if self._current_view == "dashboard":
            self._refresh_dashboard()
        # Category view intentionally NOT refreshed: it is a stable snapshot of
        # entities at open time. Resetting the model mid-view causes crashes when
        # the proxy rebuilds its sort mapping while AI/dedup workers are active.

    def _refresh_dashboard(self):
        """Refresh the storage map with current data."""
        if not self._scan_state:
            return

        category_data = self._aggregate_by_category()
        if self._last_category_data == category_data:
            return
        self._last_category_data = category_data

        self._dashboard_view.update_categories(category_data)

        for cat in self._viewed_categories:
            self._dashboard_view.mark_viewed(cat)

    def _aggregate_by_category(self) -> dict:
        """Aggregate scan state data by category."""
        if not self._scan_state:
            return {}

        # When semantic entities are available, iterate the entity dict cache (small set).
        # When only raw findings are available (e.g. restored session with no entity detection),
        # use the pre-aggregated category_summary() counters — iterating findings_as_dicts()
        # on a 2M-file scan would OOM.
        if self._scan_state.has_entities:
            items = self._scan_state.display_items()
        elif hasattr(self._scan_state, "category_summary"):
            summary = self._scan_state.category_summary()
            categories: dict[str, dict] = {}
            for cat, data in summary.items():
                cat_norm = canonical_category(cat)
                if cat_norm not in categories:
                    categories[cat_norm] = {
                        "size_bytes": 0,
                        "reclaimable_bytes": 0,
                        "count": 0,
                        "ai_analyzed": 0,
                        "ai_pending": 0,
                        "ai_failed": 0,
                    }
                categories[cat_norm]["size_bytes"] += data.get("size_bytes", 0)
                categories[cat_norm]["count"] += data.get("count", 0)
            return categories
        else:
            return {}

        categories = {}
        for item in items:
            cat = canonical_category(item.get("category"))
            if cat not in categories:
                categories[cat] = {
                    "size_bytes": 0,
                    "reclaimable_bytes": 0,
                    "count": 0,
                    "ai_analyzed": 0,
                    "ai_pending": 0,
                    "ai_failed": 0,
                }
            categories[cat]["size_bytes"] += item.get("size_bytes", 0)
            categories[cat]["reclaimable_bytes"] += item.get("reclaimable_bytes", 0)
            categories[cat]["count"] += 1
            ai_status = item.get("ai_status", "none")
            if ai_status in ("ready", "done"):
                categories[cat]["ai_analyzed"] += 1
            elif ai_status in ("pending", "analyzing", "stopping"):
                categories[cat]["ai_pending"] += 1
            elif ai_status in ("failed", "error"):
                categories[cat]["ai_failed"] += 1

        return categories

    # Maximum entities to load into the table — prevents OOM on scans with millions of files.
    # A whole-drive smart scan holds about 10,000 items, so it is reached only
    # by the raw file list. The rows drawn are limited separately.
    _ENTITY_CAP = 10_000

    def _get_entities_for_category(self, category: str) -> tuple[list, int]:
        """Return (capped_entities, total_count) for the given category."""
        if not self._scan_state:
            return [], 0

        if hasattr(self._scan_state, "findings_for_category"):
            return self._scan_state.findings_for_category(category, limit=self._ENTITY_CAP)

        # Fallback: iterate pre-built dict list (safe only when not a 2M+ scan)
        all_items = self._scan_state.display_items() if hasattr(self._scan_state, "display_items") else []
        cat_norm = canonical_category(category)
        matched = []
        for e in all_items:
            if canonical_category(e.get("category")) == cat_norm:
                matched.append(e)
                if len(matched) >= self._ENTITY_CAP * 2:
                    break
        return matched[:self._ENTITY_CAP], len(matched)

    def set_comparison(self, analyze):
        self._category_view.set_comparison(analyze)

    def refresh_comparison(self):
        self._category_view.refresh_comparison()

    def set_scan_state(self, scan_state):
        """Connect to shared scan state."""
        self._scan_state = scan_state
        self._category_view.set_scan_state(scan_state)
        self._connect_signals()
        if scan_state and scan_state.has_entities:
            self._last_category_data = None
            self._update_for_current_state()
