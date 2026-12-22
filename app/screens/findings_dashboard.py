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
    QTreeWidgetItem
)
from PySide6.QtCore import Qt, QThread, QTimer, Signal, Slot
from PySide6.QtGui import QBrush, QColor, QFont, QFontMetrics, QPainter, QPen

from app.widgets.pills import Badge
from app.models.finding import _format_size
from app.themes.theme_manager import get_category_colors, get_palette
from app.screens.cleanup_dialog import CleanupConfirmDialog
from app.models.findings_table_model import (
    FindingsTableModel, FindingsFilterProxy, COL_CHECK, COL_NAME,
)
from app.models.risk import (
    RISK_ORDER, normalize_risk, risk_fg as _risk_fg, risk_variant as _risk_variant,  # noqa: E501
)
from app.models.smart_entity import actionability_for_type
from app.models.deletion_scope import deletion_scope_bytes, own_bytes
from app.models.detail_actions import (
    FOLDER_TOO_LARGE, PERMANENT_BIN_OFF, PRIMARY_OPEN, PRIMARY_RECYCLE,
    PRIMARY_RESCAN, PRIMARY_REVIEW_PARTS, BinOutlook, bin_outlook,
    can_look_deeper, generated_parts, primary_action, rebuild_confirmed)
from app.models.entity_grouping import (group_entities, group_label,
                                        group_locations, location_label,
                                        owner_key)
from app.models.reasons import translate_reason
from app.services.keep_list import (is_kept, kept_root_for, keep as keep_path,
                                    unkeep as unkeep_path, can_keep,
                                    display_name as keep_display_name)
from app.models.path_tree import PathNode, build_tree, collapse_single_child_chains
from app.widgets.tables import install_header_fit
from app.i18n import tr, tr_count
from app.widgets.panels import (
    apply_section_header, apply_tactical_label, meta_caption)
from app.widgets.controls import (
    ConfidenceMeter, ElidedLabel, TacticalCheckBox, TacticalComboBox, ask_ai_button_qss,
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


def _verdict_tone(risk: str) -> str:
    """The palette key a verdict is drawn in."""
    return {"Safe": "safe", "Optional": "optional",
            "Protected": "risk"}.get(normalize_risk(risk), "review")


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
    return tr("{name} · {count} copies", name=name, count=copies)


def _short_parent(path: str, segments: int = 2) -> str:
    """Collapse a long absolute path to its last few segments for display.

    e.g. ``E:/My Projects/client-odm-dev/lib/.../site-packages/cv2`` →
    ``…/site-packages/cv2``. Keeps the readable tail, drops the noisy prefix.
    """
    norm = str(path or "").replace("\\", "/").rstrip("/")
    if not norm:
        return ""
    parts = [p for p in norm.split("/") if p]
    if len(parts) <= segments:
        return norm
    return "…/" + "/".join(parts[-segments:])


def _norm_path(path: str) -> str:
    """One slash style for display. Scanned paths mix both within one string.

    Shortening is ElidedLabel's job now — it fits the width the panel actually
    has, where the character budget this replaced always cut at 54 regardless
    of how wide the window was.
    """
    return str(path or "").replace("\\", "/")


def _duplicate_short_parents(entity: dict) -> list[str]:
    """De-duplicated, shortened parent folders for a duplicate group."""
    shorts: list[str] = []
    seen: set[str] = set()
    for loc in _duplicate_locations(entity):
        parent = loc.get("parent") or os.path.dirname(loc.get("path", ""))
        sp = _short_parent(parent)
        if not sp:
            continue
        key = sp.lower()
        if key in seen:
            continue
        seen.add(key)
        shorts.append(sp)
    return shorts


def _duplicate_subtitle(entity: dict) -> str:
    copies = _duplicate_copy_count(entity)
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


def _duplicate_row_meta(entity: dict) -> str:
    """Compact one-line meta for a duplicate row.

    The title already shows ``name · N copies`` and the right column shows the
    total size, so the row meta only needs the reclaimable saving plus a short
    hint of where the copies live — not full absolute paths.
    """
    reclaimable = entity.get("dup_reclaimable", 0) or entity.get("reclaimable_bytes", 0)
    shorts = _duplicate_short_parents(entity)
    parts: list[str] = []
    if reclaimable:
        parts.append(tr("{size} reclaimable", size=_format_size(reclaimable)))
    if shorts:
        shown = shorts[:2]
        where = tr("Locations: {locations}", locations=", ".join(shown))
        if len(shorts) > len(shown):
            where += f" +{len(shorts) - len(shown)}"
        parts.append(where)
    return " · ".join(parts) if parts else _duplicate_subtitle(entity)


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


def _duplicate_locations_text(entity: dict) -> str:
    locations = _duplicate_locations(entity)
    if not locations:
        return tr("No duplicate locations were captured for this saved group.")
    lines = []
    for idx, loc in enumerate(locations, 1):
        # Short, readable path (tail segments) — the full primary path is
        # already shown in the PATH field, so this avoids repeating long roots.
        short = _short_parent(loc.get("path", ""), 3)
        role = tr(loc.get("role") or "review before removing")
        lines.append(
            f"{idx}. {short}\n"
            f"   {loc.get('size', '—')} · {loc.get('modified', '—')} · {role}"
        )
    return "\n".join(lines)


# File kinds where every copy is required by its owning program — deleting one
# copy breaks that app. Duplicates here are NOT spare space to reclaim.
_BINARY_DUP_EXTS = frozenset({
    ".dll", ".pyd", ".so", ".dylib", ".exe", ".sys", ".lib", ".bin",
    ".node", ".ocx", ".drv", ".a", ".framework",
})


def _duplicate_is_per_app_binary(entity: dict) -> bool:
    """True when the duplicate is a binary that each app ships its own copy of.

    Combines the file kind (library/executable) with the detector's ownership
    verdict (Review/Protected = lives inside an app, runtime, or Windows tree).
    """
    if _duplicate_extension(entity) not in _BINARY_DUP_EXTS:
        return False
    return normalize_risk(entity.get("risk", "Review")) in ("Review", "Protected")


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

    if _duplicate_is_per_app_binary(entity):
        return tr(
            "{count} identical copies of this file exist, each inside a separate "
            "application or runtime ({where}). These are not spare copies — every "
            "program ships and depends on its own, so deleting one will likely break "
            "that application. To recover the {size}, uninstall a program you no "
            "longer use (Deep Uninstall) instead of removing this file.",
            count=copies, where=where, size=saving,
        )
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
    accessed = entity.get("last_access", "")
    if accessed and accessed != "—":
        return tr("Last active {when}", when=accessed)
    modified = entity.get("first_seen", "")
    if modified and modified != "—":
        return tr("Updated {when}", when=modified)
    age = entity.get("age", "")
    if age and age != "—":
        return tr("Age {age}", age=age)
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
        parts.append(tr("{n:,} files", n=count))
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
        lines.append(f"{size:>10}  {name}" + (f"  ({where})" if where else ""))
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


def _entity_scale_text(entity: dict) -> str:
    """"160.1 GB · 40,349 files · 4,344 folders · updated Aug 22".

    "Last active" is only shown when it is a fact. NTFS last-access updates
    are off by default on Windows — measured on the reporting machine,
    ``fsutil`` reports DisableLastAccess=1 and 82% of entities have an access
    time within a day of their modification time, median gap 0.0 days. Printing
    it regardless dresses the modification date up as something it is not.
    """
    bits = [entity.get("size", "") or _format_size(entity.get("size_bytes", 0))]
    files = int(entity.get("file_count", 0) or 0)
    folders = int(entity.get("folder_count", 0) or 0)
    # "412 MB · 1 files" on a row that *is* one file counts the thing the
    # reader is already looking at, and gets the plural wrong doing it.
    if files and not _entity_is_single_file(entity):
        bits.append(tr("{n:,} files", n=files))
    if folders:
        bits.append(tr("{n:,} folders", n=folders))

    modified = entity.get("first_seen", "")
    accessed = entity.get("last_access", "")
    try:
        gap_days = (float(entity.get("accessed", 0) or 0)
                    - float(entity.get("modified", 0) or 0)) / 86400.0
    except (TypeError, ValueError):
        gap_days = 0.0
    if accessed and accessed != "—" and gap_days > 7:
        bits.append(tr("last active {when}", when=accessed))
    elif modified and modified != "—":
        bits.append(tr("updated {when}", when=modified))
    return " · ".join(b for b in bits if b)


def _entity_contains_text(entity: dict) -> str:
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
    file_count = entity.get("file_count", 0)
    folder_count = entity.get("folder_count", 0)
    parts = []
    if file_count:
        parts.append(tr("{n:,} files", n=file_count))
    if folder_count:
        parts.append(tr("{n:,} folders", n=folder_count))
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
    if is_kept(entity.get("path", "")):
        return _part_reason_text(entity)
    file_count = int(entity.get("file_count", 0) or 0)
    folder_count = int(entity.get("folder_count", 0) or 0)
    bits = []
    if file_count:
        bits.append(tr("{n:,} files", n=file_count))
    if folder_count:
        bits.append(tr("{n:,} folders", n=folder_count))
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


def _container_explanation(entity: dict) -> str:
    """Plain-language help for a content container — what it is and how to act.

    Replaces a bare "go verify this yourself" with a useful read of the folder:
    its size/contents and the safe way to reclaim space without nuking personal
    data.
    """
    name = entity.get("name") or tr("This folder")
    size = entity.get("size", "—")
    file_count = int(entity.get("file_count", 0) or 0)
    folder_count = int(entity.get("folder_count", 0) or 0)
    entity_type = entity.get("entity_type", "")
    category = entity.get("category", "")
    where = tr("{count:,} files", count=file_count)
    if folder_count:
        where += tr(" across {count:,} folders", count=folder_count)
    scale = tr("{contents} ({size})", contents=where, size=size) if where else size

    if entity_type in ("mixed_folder", "unknown_folder", "loose_files"):
        return tr(
            "{name} contains {contents} of mixed or unrecognized content. Because "
            "the files are not all one kind, deleting the whole folder could remove "
            "things you still need. Open it to see what is inside, or clean only "
            "specific items — duplicates and very old large files are safer.",
            name=name, contents=scale,
        )
    if entity_type == "dev_workspace":
        return tr(
            "{name} contains several separate projects ({contents}). It is not one "
            "thing to delete — open the projects inside and decide about each of "
            "them, or reclaim generated parts under Dev Artifacts.",
            name=name, contents=scale,
        )
    if entity_type == "dev_project":
        return tr(
            "{name} looks like a source/project folder ({contents}). Keep the source "
            "itself — instead, reclaim space from generated parts (build output, "
            "node_modules, caches) shown separately under Dev Artifacts.",
            name=name, contents=scale,
        )
    label = tr(category or "personal").lower()
    return tr(
        "{name} is a personal {category} location with {contents}. Podbye keeps "
        "personal data intact, so it will not bulk-delete this folder. Open it to "
        "review, or target only reclaimable items inside — duplicates or files "
        "untouched for years.",
        name=name, category=label, contents=scale,
    )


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


# What Podbye recommends *doing*, per actionability. Deliberately free of any
# hedging: the uncertainty belongs to the detection, and is shown there.
_REMOVAL_METHODS = {
    "uninstall": "Use the application's own uninstaller",
    "recycle": "Move to the Recycle Bin",
    "review_only": "Review the contents before removing anything",
    "protected": "Podbye will not remove this",
    "kept": "You are keeping this",
}


def _detected_as_text(entity: dict) -> str:
    """What Podbye believes this is — the type, in the user's language.

    A single loose file says what kind of file it is rather than which bucket
    it came out of: a promoted .docx is a document, not a "Documents Folder".
    """
    if _entity_is_single_file(entity):
        from app.models.file_grouping import kind_of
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


def _removal_method_text(entity: dict) -> str:
    """How Podbye recommends removing it.

    Actionability decides the method, with one exception: when the detection
    behind it is graded Uncertain, an instruction like "move to the Recycle
    Bin" asserts a confidence the classifier does not have. The button stays
    — the user may know perfectly well what the folder is — but the sentence
    stops pretending Podbye does.
    """
    action = _entity_actionability(entity)
    if (action in ("recycle", "uninstall")
            and (entity.get("confidence_label") or "").lower() == "uncertain"):
        return tr("Check what this is before removing it")
    method = _REMOVAL_METHODS.get(action)
    return tr(method) if method else tr("Review before removing")


def _why_lines(entity: dict, evidence: str) -> tuple[str, str]:
    """``(first line, second line)`` of the Why block.

    The reason leads. The removal method follows only when it adds something:
    "Move to the Recycle Bin" is what the button already says. When Podbye is
    not sure what it is looking at, or will not touch it, that comes first,
    because it changes how the reason should be read.
    """
    method = _removal_method_text(entity)
    actionability = _entity_actionability(entity)
    uncertain = (entity.get("confidence_label") or "").lower() == "uncertain"
    if uncertain or actionability in ("kept", "protected") or not evidence:
        return method, evidence
    return evidence, "" if actionability == "recycle" else method


def _finding_recommendation(entity: dict) -> tuple[str, str, str, str]:
    """Return (status, recommendation, evidence, accent_color)."""
    p = get_palette()
    risk = normalize_risk(entity.get("risk", "Review"))
    is_duplicate = entity.get("entity_type") == "duplicate_group"
    is_app = _is_application_action_target(entity)
    category = entity.get("category", "Unknown")
    size = entity.get("size", "—")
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
    if is_duplicate and _duplicate_is_per_app_binary(entity):
        return (
            tr("KEEP COPIES"),
            tr("Recommendation: keep every copy — each belongs to a separate program that needs its own. To free space, uninstall an app you no longer use instead of deleting this file."),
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
            tr("Recommendation: remove applications with their own uninstaller (Run uninstaller); recycle only leftover files you recognize."),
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
            translate_reason(entity) or tr("{category} · {size} · usually recoverable from the Recycle Bin.").format(category=category, size=size),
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
                label = (tr("{n} smaller categories").format(n=seg["pooled"])
                         if seg.get("is_other") else seg["cat"])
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
    clicked = Signal(str)               # path — drilling in, nothing else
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

        self._path = ""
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
            if self._drillable and self._path:
                self.clicked.emit(self._path)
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
        if event.button() == Qt.LeftButton and self._path and self._drillable:
            self.clicked.emit(self._path)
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
    _PART_ROWS_SHOWN = 8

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
        blocked_cb: Callable | None = None,
        rescan_cb: Callable | None = None,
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
        # "" when these results may be cleaned from, else one line saying why not.
        self._blocked_cb = blocked_cb
        self._rescan_cb = rescan_cb
        self._compact = compact
        self._primary = ""
        self._generated: list = []
        self._bin_outlook = BinOutlook()
        # path -> the answer a detailed look produced ("" while it is running).
        self._detailed_answers: dict = {}
        self._current_path: str = ""
        self._current_entity: dict = {}
        self._current_signature: tuple = ()
        self._current_risk: str = "Review"
        self._current_recommendation: str = ""
        self._ai_has_long_reasoning = False
        # Contents state: what was measured, whether the tail is unfolded,
        # which files of a collection are ticked, and the walk in flight.
        self._contents = None
        self._contents_expanded = False
        self._checked_files: set = set()
        self._file_selection_active = False
        self._contents_worker = None
        # Per-selection state for the inspector's one deeper walk.
        self._contents_inputs_seen: tuple = ()
        self._deep_walk_for = ""
        self._contents_shutting_down = False
        self._measuring_more = False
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
        root.setContentsMargins(12, 10, 12, 12)
        root.setSpacing(10)

        # ── Identity ───────────────────────────────────────
        # Four lines instead of a seven-row CATEGORY:/TYPE:/PATH:/SIZE: table.
        # The table gave every field the same weight and repeated the column
        # heading on each row; a person reading it wants the name, then what
        # kind of thing it is, then where, then how big.
        # Where you are, when you have drilled into something. Hidden at the
        # top level, which is almost always.
        self._crumb_btn = QPushButton("")
        self._crumb_btn.setObjectName("Subtle")
        self._crumb_btn.setStyleSheet("font-size: 10px; padding: 1px 7px;")
        self._crumb_btn.setCursor(Qt.PointingHandCursor)
        self._crumb_btn.clicked.connect(self._on_crumb_clicked)
        self._crumb_btn.setVisible(False)
        root.addWidget(self._crumb_btn, alignment=Qt.AlignLeft)

        hdr = QHBoxLayout()
        # The parts pane disappears for a thing with one part, so this is the
        # only place a lone folder can be armed for a batch cleanup. It arms
        # whatever the inspector is showing, which is the deletion unit.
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
        self._name_lbl.setStyleSheet(
            "font-family: 'JetBrains Mono'; font-size: 15px; font-weight: bold;"
        )
        hdr.addWidget(self._name_lbl, stretch=1)

        root.addLayout(hdr)

        self._kind_lbl = ElidedLabel("")
        self._kind_lbl.setStyleSheet(
            "font-family: 'JetBrains Mono'; font-size: 11px;")
        root.addWidget(self._kind_lbl)

        # Elided in the middle so the drive and the leaf both survive; the
        # whole path is the tooltip.
        self._path_lbl = ElidedLabel("", mode=Qt.ElideMiddle)
        self._path_lbl.setStyleSheet(
            "font-family: 'JetBrains Mono'; font-size: 11px;")
        root.addWidget(self._path_lbl)

        self._scale_lbl = ElidedLabel("")
        self._scale_lbl.setStyleSheet(
            "font-family: 'JetBrains Mono'; font-size: 11px;")
        root.addWidget(self._scale_lbl)

        # ── Is it safe? One verdict, said once ────────────────
        # The badge is the verdict and the grade beside it is how sure Podbye
        # is of what it found. They stay two things: an Uncertain detection
        # with a calm-looking badge must still read as uncertain.
        self._verdict_frame = QFrame()
        self._verdict_frame.setObjectName("VerdictBlock")
        verdict_row = QHBoxLayout(self._verdict_frame)
        verdict_row.setContentsMargins(10, 9, 10, 9)
        verdict_row.setSpacing(12)
        self._risk_badge = Badge("REVIEW", "review")
        verdict_row.addWidget(self._risk_badge, alignment=Qt.AlignVCenter)
        grade = QVBoxLayout()
        grade.setSpacing(4)
        self._confidence_meter = ConfidenceMeter()
        grade.addWidget(self._confidence_meter)
        self._rec_status_lbl = ElidedLabel("")
        grade.addWidget(self._rec_status_lbl)
        verdict_row.addLayout(grade, stretch=1)
        root.addWidget(self._verdict_frame)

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
        apply_section_header(self._contents_title)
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
        self._btn_contents_more.setObjectName("Subtle")
        self._btn_contents_more.setStyleSheet(
            "font-size: 10px; padding: 1px 7px;")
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
        apply_section_header(self._remain_title)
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
        contents_l.addWidget(self._consequence_lbl)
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
        apply_section_header(self._parts_title)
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
        self._btn_select_parts.setObjectName("Subtle")
        self._btn_select_parts.setStyleSheet("font-size: 10px; padding: 1px 7px;")
        self._btn_select_parts.setCursor(Qt.PointingHandCursor)
        self._btn_select_parts.clicked.connect(self.parts_select_all.emit)
        parts_hdr.addWidget(self._btn_select_parts)
        # Same tail-folding CONTENTS uses. NVIDIA Corporation has 57 parts, and
        # 57 rows between the identity and the classification would bury both.
        self._btn_parts_more = QPushButton("")
        self._btn_parts_more.setObjectName("Subtle")
        self._btn_parts_more.setStyleSheet("font-size: 10px; padding: 1px 7px;")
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
        self._selected_part_path = ""
        self._parts_section.setVisible(False)

        # ── Duplicate locations block ────────────────────────────────
        self._dup_section = QFrame()
        self._dup_section.setObjectName("DuplicateLocationsBlock")
        dup_l = QVBoxLayout(self._dup_section)
        dup_l.setContentsMargins(0, 0, 0, 0)
        dup_l.setSpacing(5)

        dup_hdr = QHBoxLayout()
        dup_hdr.setSpacing(8)
        self._dup_title = QLabel(tr("DUPLICATE COPIES"))
        apply_section_header(self._dup_title)
        dup_hdr.addWidget(self._dup_title)
        self._dup_meta = QLabel()
        self._dup_meta.setStyleSheet("font-family: 'JetBrains Mono'; font-size: 11px;")
        dup_hdr.addWidget(self._dup_meta)
        dup_hdr.addStretch()
        dup_l.addLayout(dup_hdr)

        # Same rule as the reasoning block: the panel scrolls, this does not.
        # A duplicate group with a dozen copies filled this 126 px box and put
        # its scrollbar alongside the panel's, at every window height.
        self._dup_text = QTextEdit()
        self._dup_text.setReadOnly(True)
        self._dup_text.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._dup_text.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._dup_text.setFrameShape(QFrame.NoFrame)
        self._dup_text.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self._dup_text.document().documentLayout().documentSizeChanged.connect(
            self._fit_dup_text_height)
        dup_l.addWidget(self._dup_text)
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

        self._ai_frame = QFrame()
        self._ai_frame.setObjectName("ReasoningBlock")
        ai_frame_layout = QVBoxLayout(self._ai_frame)
        ai_frame_layout.setContentsMargins(0, 0, 0, 0)
        ai_frame_layout.setSpacing(5)

        ai_hdr_row = QHBoxLayout()
        ai_hdr_row.setSpacing(8)
        ai_hdr_row.addWidget(self._ai_title)
        # "Available · Simplified Chinese" — the language makes this the one
        # variable-length item in the row, and a plain label treats its full
        # text as a hard minimum, so it pushed the whole inspector wider than
        # the sidebar and the overflow was cut with no scrollbar to reach it
        # (19 px lost on Ukrainian, 82 px on Simplified Chinese).
        #
        # Preferred keeps its natural width whenever the row has room, and the
        # explicit minimum is what lets it shrink and elide when it does not.
        # Only this one yields: the caption beside it is the section heading
        # and must stay readable.
        self._ai_state_badge = ElidedLabel()
        self._ai_state_badge.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Preferred)
        # 24, not 60. Both items had a floor, so a narrow row shrank them
        # together and the *heading* lost letters — "PODBYE ASSESSME…". The
        # caption is the half that can be guessed from context, so it yields
        # first. Reported when "Summary" became "Podbye's summary" (naming who
        # wrote the text) and the extra 40px came out of the heading.
        self._ai_state_badge.setMinimumWidth(24)
        self._ai_state_badge.setStyleSheet("font-family: 'JetBrains Mono'; font-size: 11px;")
        ai_hdr_row.addWidget(self._ai_state_badge)
        ai_hdr_row.addStretch()
        ai_frame_layout.addLayout(ai_hdr_row)

        self._rec_text_lbl = QLabel("")
        self._rec_text_lbl.setWordWrap(True)
        ai_frame_layout.addWidget(self._rec_text_lbl)
        self._rec_evidence_lbl = QLabel("")
        self._rec_evidence_lbl.setWordWrap(True)
        ai_frame_layout.addWidget(self._rec_evidence_lbl)

        # The panel's one Ask AI. The first click gets a quick read; with an
        # answer on screen it becomes "Detailed look", which samples the folder.
        self._ai_ask_btn = QPushButton(tr("Ask AI"))
        self._ai_ask_btn.setCursor(Qt.PointingHandCursor)
        self._ai_ask_btn.setStyleSheet(ask_ai_button_qss())
        self._ai_ask_btn.setVisible(False)
        self._ai_ask_btn.clicked.connect(self._on_ask_ai_clicked)

        # A plain container, not a scroll area. This block used to be a 156 px
        # QScrollArea holding a 132 px self-scrolling QTextEdit, inside the
        # sidebar's own page-level scroll area — so once the window was short
        # enough for the page to scroll, a long AI answer put two vertical
        # scrollbars side by side at the right edge. The page scroll is the one
        # that belongs to the panel; nothing nested inside it scrolls now.
        self._ai_body = QWidget()
        ai_layout = QVBoxLayout(self._ai_body)
        ai_layout.setContentsMargins(0, 0, 0, 0)
        ai_layout.setSpacing(4)
        self._ai_content_lbl = QLabel()
        self._ai_content_lbl.setStyleSheet("font-family: 'JetBrains Mono'; font-size: 12px;")
        self._ai_content_lbl.setWordWrap(True)
        self._ai_content_lbl.setVisible(False)
        ai_layout.addWidget(self._ai_content_lbl)

        # Kept a QTextEdit for selectable prose, but it no longer scrolls: it
        # grows to its document and lets the panel scroll instead.
        self._ai_text = QTextEdit()
        self._ai_text.setReadOnly(True)
        self._ai_text.setStyleSheet(
            "QTextEdit { background: transparent; border: none; padding: 0; "
            "font-family: 'JetBrains Mono'; font-size: 12px; }"
        )
        # The block already has its own padding, and the app-wide stylesheet
        # gives every QTextEdit another 12px top and bottom for the input
        # fields it was written for — which is what made a two-line answer read
        # as an oversized empty text box. The answer is prose in a card, not a
        # field, so the padding above goes and the document keeps a hairline.
        self._ai_text.document().setDocumentMargin(2)
        self._ai_text.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._ai_text.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._ai_text.setFrameShape(QFrame.NoFrame)
        self._ai_text.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self._ai_text.setVisible(False)
        # Re-fit whenever the document reflows — on new text and on every panel
        # width change, since wrapping decides how tall the answer is.
        # Bound method rather than a lambda, so Qt drops the connection with
        # the panel instead of calling into a destroyed widget.
        self._ai_text.document().documentLayout().documentSizeChanged.connect(
            self._fit_ai_text_height)
        ai_layout.addWidget(self._ai_text)

        self._ai_body.setVisible(False)
        ai_frame_layout.addWidget(self._ai_body)
        ai_frame_layout.addWidget(self._ai_ask_btn, alignment=Qt.AlignLeft)

        self._ai_section = QWidget()
        ai_sec_l = QVBoxLayout(self._ai_section)
        ai_sec_l.setContentsMargins(0, 0, 0, 0)
        ai_sec_l.setSpacing(0)
        ai_sec_l.addWidget(self._ai_frame)
        root.addWidget(self._ai_section)

        # Stretch BEFORE the preview, so it and the buttons sit together at the
        # bottom of the panel however much the assessment above them says.
        root.addStretch(1)

        # ── What will happen, directly above what makes it happen ─────
        self._preview_title = QLabel("")
        apply_section_header(self._preview_title)
        root.addWidget(self._preview_title)
        root.addWidget(self._parts_section)
        root.addWidget(self._contents_section)
        root.addWidget(self._dup_section)

        # ── Smart action buttons ──────────────────────────────────────
        action_stack = QVBoxLayout()
        action_stack.setSpacing(6)
        self._action_stack = action_stack

        # Where it goes and whether it can come back, or why nothing can be
        # removed right now.
        self._outcome_lbl = QLabel("")
        self._outcome_lbl.setObjectName("Dim")
        self._outcome_lbl.setWordWrap(True)
        self._outcome_lbl.setVisible(False)
        action_stack.addWidget(self._outcome_lbl)

        # The headline action whenever that is not removal: open the folder,
        # open a project's generated parts, or go and scan again.
        self._btn_primary = QPushButton("")
        self._btn_primary.setObjectName("Primary")
        self._btn_primary.setCursor(Qt.PointingHandCursor)
        self._btn_primary.clicked.connect(self._on_primary)
        self._btn_primary.setVisible(False)
        action_stack.addWidget(self._btn_primary)

        self._btn_recycle = QPushButton(tr("Move to Recycle Bin"))
        self._btn_recycle.setObjectName("Primary")
        self._btn_recycle.setCursor(Qt.PointingHandCursor)
        self._btn_recycle.clicked.connect(self._on_recycle)
        action_stack.addWidget(self._btn_recycle)

        # What the button removes, stated where the button is. The row's
        # figure is this entity's *exclusive* share — correct for totals,
        # and not what recycling a folder takes.
        self._workspace_lbl = QLabel("")
        self._workspace_lbl.setObjectName("Dim")
        self._workspace_lbl.setWordWrap(True)
        self._workspace_lbl.setVisible(False)
        action_stack.addWidget(self._workspace_lbl)

        self._scope_lbl = QLabel("")
        self._scope_lbl.setObjectName("Dim")
        self._scope_lbl.setWordWrap(True)
        self._scope_lbl.setAlignment(Qt.AlignCenter)
        self._scope_lbl.setVisible(False)
        action_stack.addWidget(self._scope_lbl)

        # Built here, placed at the end of the footer row below. It is the
        # alternative route for one kind of entity, not the headline action,
        # and at full width directly under Move to Recycle Bin it read as a
        # second primary button competing with the first.
        # "Deep" promised a leftover sweep this never did: it launches the
        # program's own uninstaller, and the label now says exactly that.
        self._btn_uninstall = QPushButton(tr("Run uninstaller"))
        self._btn_uninstall.setObjectName("Subtle")
        self._btn_uninstall.setCursor(Qt.PointingHandCursor)
        self._btn_uninstall.clicked.connect(self._on_uninstall)

        utility_row = QHBoxLayout()
        utility_row.setSpacing(6)
        self._btn_open = QPushButton(tr("Open in Explorer"))
        self._btn_open.setObjectName("SecondaryAction")
        self._btn_open.setCursor(Qt.PointingHandCursor)
        self._btn_open.clicked.connect(self._on_open)
        utility_row.addWidget(self._btn_open)

        self._btn_copy = QPushButton(tr("Copy path"))
        self._btn_copy.setObjectName("SecondaryAction")
        self._btn_copy.setCursor(Qt.PointingHandCursor)
        self._btn_copy.clicked.connect(self._on_copy)
        utility_row.addWidget(self._btn_copy)
        utility_row.addStretch()
        action_stack.addLayout(utility_row)

        # Keep — the user's own standing instruction about this path. Sits
        # with the utility actions rather than the destructive ones: it is
        # the opposite of a delete, and it must be reachable on a row whose
        # delete button is hidden precisely because it is kept.
        #
        # The label says what it does. It hides nothing: the row stays in the
        # list, marked, and no cleanup will select or delete it.
        self._btn_keep = QPushButton(tr("Keep · never clean up"))
        self._btn_keep.setObjectName("SecondaryAction")
        self._btn_keep.setCursor(Qt.PointingHandCursor)
        self._btn_keep.clicked.connect(self._on_keep)
        # A line of its own: with the longer label the four do not fit side by
        # side at the panel's minimum width in every language.
        standing_row = QHBoxLayout()
        standing_row.setSpacing(6)
        standing_row.addWidget(self._btn_keep)
        standing_row.addStretch()
        standing_row.addWidget(self._btn_uninstall)
        action_stack.addLayout(standing_row)
        root.addLayout(action_stack)

        self._apply_block_styles()

    # ── Files tab (paginated per-file browser) ────────────────────────

    _FILES_PER_PAGE = 50

    # ── Slot helpers ──────────────────────────────────────────────────

    def _apply_ai_reasoning_visibility(self):
        """Show exactly one of the two reasoning widgets — never both.

        They are alternatives: the label carries a short rule-based note, the
        text edit carries long AI prose. Showing both stacks a 132 px scrolling
        QTextEdit under a label inside a 156 px scroll area, so the block grows
        its own scrollbar next to the one the text edit already has — the two
        scrollbars reported after clicking Ask AI on an item that was showing a
        default explanation.

        Both visibilities are decided here, from one flag, so a caller cannot
        set half the state and leave the other half stale.
        """
        self._ai_body.setVisible(True)
        self._ai_text.setVisible(self._ai_has_long_reasoning)
        self._ai_content_lbl.setVisible(not self._ai_has_long_reasoning)
        if self._ai_has_long_reasoning:
            self._fit_ai_text_height()

    def _fit_ai_text_height(self, _size=None):
        """Size the answer box to its text so the panel is the only scroller."""
        self._fit_text_height(self._ai_text)

    def _fit_dup_text_height(self, _size=None):
        self._fit_text_height(self._dup_text)

    @staticmethod
    def _fit_text_height(edit):
        """Grow to the document, with a floor of two lines.

        No ceiling: the block deliberately does not scroll - it used to be a
        scroll area inside the panel's own scroll area, which put two vertical
        scrollbars side by side at the right edge - so it grows and the panel
        scrolls. Nothing is ever cut off; it simply gets taller.

        The floor keeps the section from changing size under the reader every
        time a shorter answer replaces a longer one - but it is a floor and not
        a height: a one-sentence answer gets a one-sentence card, and only the
        text decides where the bottom edge lands.

        The chrome term is what the document does not know about. A QTextEdit
        carries whatever padding and frame the stylesheet gives it, none of
        which is in the document's height, so a box sized to the document alone
        both clipped its own last line and drew the leftover as blank space.
        Measured rather than assumed, and ignored when the widget has not been
        laid out yet and the numbers do not mean anything.
        """
        doc = edit.document()
        doc.setTextWidth(max(1, edit.viewport().width()))
        two_lines = int(edit.fontMetrics().lineSpacing() * 2)
        chrome = edit.height() - edit.viewport().height()
        if not 0 <= chrome <= 64:
            chrome = 0
        edit.setFixedHeight(max(int(doc.size().height()), two_lines) + chrome + 2)

    def _on_open(self):
        if self._current_path:
            self._open_cb(self._current_path)

    def _on_arm_clicked(self, checked: bool):
        if self._arm_cb and self._current_path:
            self._arm_cb(self._current_path, checked)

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
            self._copy_cb(self._current_path)

    def _state_workspace_note(self, is_workspace: bool):
        """Say why there is no button, where the button would have been.

        A missing action with no explanation reads as a bug. This one is a
        judgement: the folder holds several separate projects, so the thing to
        act on is a project, not the folder around them.
        """
        lbl = getattr(self, "_workspace_lbl", None)
        if lbl is None:
            return
        if not is_workspace:
            lbl.setVisible(False)
            return
        p = get_palette()
        lbl.setStyleSheet(f"font-size: 11px; color: {p.get('text_dim', '#8a9b8f')};")
        lbl.setText(tr(
            "This folder holds several separate projects, so there is nothing "
            "here to remove as one piece. Open a project inside and decide "
            "about it on its own."))
        lbl.setVisible(True)

    def _state_scope(self, entity: dict, allow_recycle: bool):
        """Say what the button takes, whenever that is more than the row says.

        Silent in the ordinary case — a folder with no nested rows removes
        exactly its own figure and a second number would be noise. It speaks
        only where the two diverge, which is the case that was destroying
        more than it advertised.
        """
        from app.models.deletion_scope import (
            contained_bytes, excluded_paths, keeps_something_inside)

        lbl = getattr(self, "_scope_lbl", None)
        if lbl is None:
            return
        if not allow_recycle or not keeps_something_inside(entity):
            lbl.setVisible(False)
            return
        p = get_palette()
        lbl.setStyleSheet(
            f"font-size: 11px; color: {p.get('text_dim', '#8a9b8f')};")
        # Reassurance, not a warning. The figure on the button is the figure
        # on the row; this says what stays behind and why, so a folder that
        # survives the removal is expected rather than alarming.
        lbl.setText(tr(
            "{n} finding(s) inside are listed separately and will be kept "
            "({size}).",
            n=len(excluded_paths(entity)),
            size=_format_size(contained_bytes(entity))))
        lbl.setVisible(True)

    def _on_primary(self):
        if self._primary == PRIMARY_REVIEW_PARTS and self._review_parts_cb:
            self._review_parts_cb(self._current_entity, list(self._generated))
        elif self._primary == PRIMARY_RESCAN and self._rescan_cb:
            self._rescan_cb()
        elif self._primary == PRIMARY_OPEN:
            self._on_open()

    def _blocked_reason(self) -> str:
        return (self._blocked_cb() if self._blocked_cb else "") or ""

    def _decide_primary(self, entity: dict) -> str:
        """The headline action for *entity*. Read by the preview and the
        buttons, so the two cannot describe different things."""
        return primary_action(
            entity, destructive=self._destructive_action(entity),
            generated=len(self._generated),
            blocked=bool(self._blocked_reason()),
            bin_fit=self._bin_outlook.fit,
            is_container=(bool(entity.get("path")) and not entity.get("is_group")
                          and _is_content_container(entity)
                          and not _is_application_action_target(entity)),
            files_chosen=bool(self._file_selection_active and self._checked_files))

    def _sync_actions(self):
        """Put the buttons, their order and the text above them in step."""
        entity = self._current_entity or {}
        destructive = self._destructive_action(entity)
        offered = destructive == "recycle"
        blocked = self._blocked_reason() if destructive else ""
        outlook = self._bin_outlook
        self._primary = primary = self._decide_primary(entity)

        label = {
            PRIMARY_OPEN: tr("Open in Explorer"),
            PRIMARY_RESCAN: tr("Scan again"),
            PRIMARY_REVIEW_PARTS: tr_count(
                "Review {n} generated parts", len(self._generated),
                singular="Review {n} generated part", n=len(self._generated)),
        }.get(primary, "")
        self._btn_primary.setText(label)
        self._btn_primary.setVisible(bool(label))
        self._btn_open.setVisible(primary != PRIMARY_OPEN)

        refused = outlook.refused
        size = deletion_scope_bytes(
            {**entity, "cleanup_selected_paths": sorted(self._checked_files)}
            if self._file_selection_active and self._checked_files else entity)
        text = (tr("Delete permanently…") if outlook.permanent
                else tr("Move to Recycle Bin"))
        self._btn_recycle.setText(
            f"{text} · {_format_size(size)}" if size > 0 else text)
        self._btn_recycle.setVisible(offered)
        nothing_ticked = self._file_selection_active and not self._checked_files
        self._btn_recycle.setEnabled(
            offered and not blocked and not refused and not nothing_ticked)
        # Headline or afterthought: one button in one of two places. Below the
        # everyday actions, removal is still there without being the suggestion.
        lead = primary == PRIMARY_RECYCLE
        self._action_stack.removeWidget(self._btn_recycle)
        self._action_stack.insertWidget(
            self._action_stack.indexOf(self._btn_primary) + 1 if lead
            else self._action_stack.count(), self._btn_recycle)
        self._action_stack.removeWidget(self._scope_lbl)
        self._action_stack.insertWidget(
            self._action_stack.indexOf(self._btn_recycle) + 1, self._scope_lbl)
        self._style_recycle(lead)
        if destructive == "uninstall":
            self._btn_uninstall.setEnabled(not blocked)

        limit = _format_size(outlook.limit_bytes)
        if blocked:
            outcome = blocked
        elif destructive == "uninstall":
            outcome = tr("Starts the program's own uninstaller, which decides "
                         "what is removed.")
        elif not offered:
            outcome = ""
        elif refused and outlook.fit != FOLDER_TOO_LARGE:
            outcome = tr("The Recycle Bin on this drive cannot take this, so "
                         "Podbye will not remove it.")
        elif refused:
            outcome = tr(
                "This folder is larger than this drive's Recycle Bin can hold "
                "({limit}), so Podbye will not remove it in one go. Remove "
                "smaller parts inside it instead.", limit=limit)
        elif outlook.fit == PERMANENT_BIN_OFF:
            outcome = tr(
                "The Recycle Bin is turned off for this drive, so this will be "
                "deleted permanently and cannot be restored.")
        elif outlook.permanent:
            outcome = tr(
                "This is larger than the Recycle Bin can hold ({limit}), so it "
                "will be deleted permanently and cannot be restored.",
                limit=limit)
        elif lead:
            outcome = tr(
                "Moves to the Recycle Bin. You can usually restore it from "
                "there, but Windows may remove old items when the bin is full.")
        elif primary == PRIMARY_REVIEW_PARTS:
            outcome = tr(
                "Opens the generated parts, each with its own checkbox. "
                "Nothing is removed yet.")
        else:
            outcome = tr("Nothing is selected for removal. Look inside first.")
        self._outcome_lbl.setText(outcome)
        self._outcome_lbl.setVisible(bool(outcome))
        tone = ("review" if blocked or refused else
                "risk" if outlook.permanent and offered else "text_dim")
        self._outcome_lbl.setStyleSheet(
            f"font-size: 11px; color: {get_palette().get(tone, '#8a9b8f')};")
        self._btn_recycle.setToolTip("" if lead or blocked or refused
                                     or outlook.permanent else tr(
            "Moves to the Recycle Bin. You can usually restore it from "
            "there, but Windows may remove old items when the bin is full."))

        # The heading for everything between the assessment and the buttons.
        # "What will happen" is only true once something would.
        previewing = not all(section.isHidden() for section in (
            self._parts_section, self._contents_section, self._dup_section))
        will_happen = lead or destructive == "uninstall"
        self._preview_title.setText(
            tr("WHAT WILL HAPPEN") if will_happen or outlook.permanent
            else tr("WHAT'S INSIDE"))
        self._preview_title.setVisible(previewing or will_happen)

    def _style_recycle(self, lead: bool):
        p = get_palette()
        accent = p.get("accent", "#7cc596")
        risk = p.get("risk", "#d68a78")
        self._btn_recycle.setStyleSheet(
            "QPushButton { font-size: 11px; "
            + (f"padding: 6px 10px; color: {p.get('bg_deep', '#080d0a')}; "
               f"background: {accent}; border: 1px solid {accent}; "
               if lead else
               f"padding: 5px 10px; color: {risk}; background: transparent; "
               f"border: 1px solid {_finding_rgba(risk, 110)}; ")
            + "border-radius: 2px; } "
            "QPushButton:disabled { "
            f"color: {p.get('text_faint', '#57685e')}; background: transparent; "
            f"border: 1px solid {p.get('border', '#213028')}; }}")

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

    def _on_ask_ai_clicked(self):
        """User asked to explain just this item. Kick off the request first; if
        it couldn't start (e.g. no model) leave the button as-is. On success,
        show 'Analyzing…' until the answer streams back via the
        finding_updated → populate() signal path."""
        if not (self._current_entity and self._ask_ai_cb):
            return
        # The label is the state: with an answer on screen this is a
        # regeneration, and the cached one must be stepped over. A detailed
        # look has an answer of its own, which a second visit may reuse.
        label = self._ai_ask_btn.text()
        regenerate = label == tr("Ask again")
        detailed = (label == tr("Detailed look")
                    or (regenerate and self._shows_detailed(self._current_entity)))
        reason = (self._ask_ai_cb(self._current_entity, regenerate, True) if detailed
                  else self._ask_ai_cb(self._current_entity, regenerate))
        if reason:
            return  # couldn't queue (handled/announced by the callback)
        if detailed:
            self._detailed_answers[self._current_path] = ""
        else:
            self._detailed_answers.pop(self._current_path, None)
        # Optimistic in-progress state so the panel reacts instantly. Keep the
        # button visible but disabled and relabelled, so the response is obvious
        # right where the user clicked — not only in the AI block further down,
        # which is often scrolled out of view.
        self._ai_ask_btn.setEnabled(False)
        self._ai_ask_btn.setText(tr("Asking AI…"))
        self._ai_section.setVisible(True)
        self._ai_state_badge.setText(tr("Analyzing"))
        self._ai_state_badge.setStyleSheet(
            f"font-family: 'JetBrains Mono'; font-size: 11px; "
            f"color: {get_palette().get('review', '#d8b46a')};"
        )
        self._ai_content_lbl.setText(tr("Reasoning will appear when analysis finishes."))
        # The previous selection may have had AI prose. Without this reset the
        # stale flag re-showed its answer under the "analyzing" note.
        self._ai_has_long_reasoning = False
        self._apply_ai_reasoning_visibility()

    def _shows_detailed(self, entity: dict) -> bool:
        """True when the answer on screen came from a detailed look.

        Known for this session only: a saved answer does not record how it was
        asked for, so a reopened one is offered the detailed look again.
        """
        answer = entity.get("ai_explanation", "")
        known = self._detailed_answers.get(entity.get("path", ""))
        return bool(answer) and known == answer

    # ── Contained-files list ──────────────────────────────────────────

    # How many files of a folder the list will draw, and how many entries it
    # will look at to choose them. The scan cap is generous because reading a
    # directory entry is cheap — 1,639 of them with sizes measured 3 ms — while
    # the draw cap exists so the panel does not build thousands of rows.

    # ── Contents ──────────────────────────────────────

    _CONTENT_ROWS_SHOWN = 5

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
                self._shown_as_parts(),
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
        self._contents_expanded = False
        # Per-selection state for the deeper walk. Cleared here so moving to
        # another row cannot inherit the previous one's escalation.
        self._deep_walk_for = ""
        self._measuring_more = False
        self._contents_file_paths = []
        self._contents_exclude = []

        world = self._entities_cb() if self._entities_cb else []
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
                               total_bytes=contained_bytes(entity) if kept else None)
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
                        label=part.get("name", ""), path=part.get("path", ""),
                        size_bytes=int(part.get("size_bytes", 0) or 0), named=True,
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

    def set_parts(self, parts: list, checked_cb=None, selected_path: str = ""):
        """The entities inside this one, or [] when it has none.

        *parts* is [(source row, entity)] — the row index travels with the
        entity because arming happens against the model, and the section is a
        view of it rather than an owner of it.
        """
        self._parts = list(parts or [])
        self._parts_checked_cb = checked_cb
        self._selected_part_path = selected_path or ""
        self._parts_expanded = False
        self._render_parts()

    def part_rows(self) -> dict:
        """path -> row, for the callers that update one row in place."""
        rows = {}
        for row in self._part_row_pool:
            if not row.isHidden():
                rows[row.entity().get("path", "") or f"row:{row.source_row()}"] = row
        return rows

    def set_selected_part(self, path: str):
        self._selected_part_path = path or ""
        for row in self._part_row_pool:
            if row.isHidden():
                continue
            row_path = row.entity().get("path", "")
            row.set_selected(bool(path) and row_path == path)

    def _set_parts_meta(self):
        """Scale, count, and how much of it is armed — the line that has to
        stay true while someone ticks their way down the list."""
        total_bytes = sum(int(e.get("size_bytes", 0) or 0) for _sr, e in self._parts)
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
            row.set_selected(bool(self._selected_part_path)
                             and entity.get("path", "") == self._selected_part_path)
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
        """"recycle", "uninstall", or "" — what this panel actually offers.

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
        has_path = bool(path and path != "—")
        is_app = _is_application_action_target(entity)
        has_uninstaller = _has_uninstaller(entity)
        actionability = _entity_actionability(entity)
        is_group = bool(entity.get("is_group"))

        # Not gated on "review_only", and that is deliberate. It reads like the
        # taxonomy forbidding a delete button, and excluding it here was tried:
        # it removes the button from 18 types — dev_project, document_folder,
        # every media collection, mixed and unknown folders — and, because
        # _removal_split returns None for anything that is not "recycle", it
        # takes the whole contents breakdown with it. 30 tests caught that.
        # _REVIEW_ONLY_TYPES says deleting the whole thing is "rarely what the
        # user wants", which is about what Quick Cleanup may select in bulk,
        # not about whether a person may remove one folder they are looking at.
        allow_recycle = (
            has_path and self._recycle_cb is not None
            and not is_group
            and actionability not in ("protected", "kept")
        )
        if is_app and has_uninstaller:
            allow_recycle = False
        if entity.get("entity_type") == "dev_workspace":
            allow_recycle = False
        if allow_recycle:
            return "recycle"

        can_uninstall = (is_app and has_uninstaller
                         and actionability != "kept"
                         and self._uninstall_cb is not None)
        return "uninstall" if can_uninstall else ""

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
        rows += [ContentRow(label=child.get("name", ""), named=True,
                            path=child.get("path", ""),
                            size_bytes=int(child.get("size_bytes", 0) or 0))
                 for child in child_entities(entity, world)
                 if child.get("path", "") not in shown]
        return RemovalSplit(remain=Branch(
            total_bytes=sum(r.size_bytes for r in rows),
            rows=rows[:REMAIN_ROWS_SHOWN],
            hidden=max(0, len(rows) - REMAIN_ROWS_SHOWN)))

    def _render_contents(self):
        from app.models.entity_contents import (
            MODE_FILES, MODE_ITEMS, ContentRow, removal_consequence,
        )
        contents = self._contents
        if not contents or self._repeats_what_is_above(contents):
            self._hide_contents()
            return

        # The split. Present only where a separately listed finding keeps a
        # material amount — 4% of findings on a real scan. Everywhere else
        # this stays None and the section renders exactly as it always has.
        split = self._removal_split(contents)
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
        entity = self._current_entity or {}
        # Only what the headline button would do. Offered underneath, removal is
        # a possibility and not something the preview may announce.
        action = self._destructive_action(entity)
        if action == "recycle" and self._decide_primary(entity) != PRIMARY_RECYCLE:
            action = ""
        # Never over FINDINGS INSIDE. Those rows are separate findings that
        # this cleanup leaves alone — they are the *remain* side — so naming
        # the action above them would say the exact opposite of what happens.
        action_header = ("" if is_items or (is_files and self._file_selection_active) else
                         self._action_header(action) if action else "")
        self._contents_title.setText(
            action_header if action_header else
            tr("POTENTIALLY RECLAIMABLE") if is_items and self._generated else
            tr("FINDINGS INSIDE") if is_items else
            tr("FILES") if is_files else tr("CONTENTS"))
        # "CONTENTS" straight under "WHAT'S INSIDE" says one thing twice.
        self._contents_title.setVisible(
            bool(action_header) or is_items or is_files)

        # The thing being acted on, as the root of what sits under it. Without
        # it the rows float under a heading and the reader has to infer which
        # object they belong to.
        #
        # Never in FILES mode: a bucket removes the files it lists and the
        # folder they are in stays, so a root row would say the opposite of
        # what happens. removal_consequence() says as much in words.
        root_row = None
        if action and not is_files and not is_items and entity.get("path"):
            root_row = ContentRow(
                label=entity.get("name") or os.path.basename(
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
            shown = (contents.rows if self._contents_expanded
                     else contents.rows[:self._CONTENT_ROWS_SHOWN])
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
        if root_row is not None and not is_items:
            # The size moved to the root row, beside the name of the thing it
            # is the size of. Repeating it here said one number twice and
            # still left the reader to work out what it was the size *of*.
            #
            # The "Measuring more details…" line that used to live here is
            # gone: the placeholder row below sits exactly where the
            # breakdown will appear and says the same thing once.
            meta = []
        elif contents.truncated and known > 0:
            meta = [tr("{measured} of {total} measured so far",
                       measured=_format_size(contents.total_bytes),
                       total=_format_size(known))]
        else:
            meta = [_format_size(contents.total_bytes)]
            if contents.truncated:
                meta.append(tr("PARTIAL"))
        if is_files or is_items:
            meta.insert(0, tr("{n} items", n=len(contents.rows)))
        if is_files and self._file_selection_active:
            scope = {**entity, "cleanup_selected_paths": sorted(self._checked_files)}
            meta = [tr("{n} selected", n=len(self._checked_files)),
                    _format_size(deletion_scope_bytes(scope))]
        self._contents_meta.setText(" · ".join(meta))
        self._contents_meta.setToolTip(
            tr("Only part of this folder was measured, so the breakdown "
               "covers what was reached.") if contents.truncated else "")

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
                       if is_files and not is_root and not is_placeholder
                       else False)
            # No checkbox on an item: it is a finding in its own right, with
            # its own row and its own buttons one click away. Two ways to arm
            # one thing is how a screen starts disagreeing with itself. The
            # root is the row already selected, so it is not armable here
            # either.
            widget.bind(row, selectable=(is_files and not is_root
                                         and not is_placeholder),
                        checked=checked,
                        # provisional blanks a zero size, which is what keeps
                        # the placeholder from reading as "0 B".
                        provisional=((contents.provisional or is_placeholder)
                                     and not is_root),
                        drillable=is_items and not is_root and not is_placeholder,
                        askable=False, analysed=bool(self._analysed_cb
                                      and row.path
                                      and self._analysed_cb(row.path)),
                        indent=depth, strong=is_root)
            widget.setVisible(True)
        for spare in self._content_row_pool[len(drawn):]:
            spare.setVisible(False)

        self._render_remain(split)

        self._btn_contents_more.setVisible(bool(hidden) or self._contents_expanded)
        self._btn_contents_more.setText(
            tr("Show less") if self._contents_expanded
            else tr("+{n} more", n=hidden))

        consequence = removal_consequence(self._current_entity, contents)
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
        p = get_palette()
        self._contents_meta.setStyleSheet(
            f"font-family: 'JetBrains Mono'; font-size: 10px; "
            f"color: {p.get('text_faint', '#57685e')};")
        self._consequence_lbl.setStyleSheet(
            f"font-family: 'JetBrains Mono'; font-size: 11px; "
            f"color: {p.get('text_dim', '#8a9b8f')};")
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
        self._contents_expanded = not self._contents_expanded
        self._render_contents()

    def _on_content_toggled(self, path: str, checked: bool):
        """Tick one file of a collection.

        Only a collection of independently removable files gets boxes; the
        components of one folder go with it whether or not anyone ticks them.
        """
        if path not in (self._current_entity.get("removable_file_paths") or []):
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

    def _on_content_clicked(self, path: str):
        """Drilling into an item. Nothing else - see _on_content_ask."""
        if not path:
            return
        from app.models.entity_contents import MODE_ITEMS
        if self._contents is not None and self._contents.mode == MODE_ITEMS:
            if self._drill_cb:
                self._drill_cb(path)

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
        """Quiet workstation styling for the inspector sections.

        A card where a card groups something, and none where it does not. The
        two lists — what the selected thing is made of, and where its copies
        are — are nested tables inside a column of prose, and a box is what
        stops them merging into the lines above and below them. The reasoning
        block is prose itself, so it is drawn as prose: a heading and its text,
        with space doing the separating.

        This is one rectangle deep now, not three. The panes above and below no
        longer carry borders of their own — the inspector shell draws the one
        card, and these sit inside it.
        """
        p = get_palette()
        border = p.get("border", "#213028")
        self._ai_frame.setStyleSheet(
            "QFrame#ReasoningBlock { background: transparent; border: none; }"
        )
        if self._ai_frame.layout():
            self._ai_frame.layout().setContentsMargins(0, 4, 0, 4)
        self._dup_section.setStyleSheet(
            f"QFrame#DuplicateLocationsBlock {{ background: transparent; "
            f"border: 1px solid {border}; border-radius: 2px; }}"
        )
        if self._dup_section.layout():
            self._dup_section.layout().setContentsMargins(10, 9, 10, 9)
        self._name_lbl.setStyleSheet(
            f"font-family: 'JetBrains Mono'; font-size: 15px; font-weight: bold; color: {p.get('text', '#d6e2da')};"
        )
        # The identity block: one bright line (what kind of thing), two quiet
        # ones (where, how big). No repeated column headings.
        self._kind_lbl.setStyleSheet(
            f"font-family: 'JetBrains Mono'; font-size: 11px; "
            f"color: {p.get('text_dim', '#8a9b8f')};"
        )
        for lbl in (self._path_lbl, self._scale_lbl):
            lbl.setStyleSheet(
                f"font-family: 'JetBrains Mono'; font-size: 11px; "
                f"color: {p.get('text_faint', '#57685e')};"
            )
        self._contents_section.setStyleSheet(
            f"QFrame#ContentsBlock {{ background: transparent; "
            f"border: 1px solid {border}; border-radius: 2px; }}"
        )
        if self._contents_section.layout():
            self._contents_section.layout().setContentsMargins(10, 9, 10, 9)
        # A rung above CONTENTS and well below the findings list: the brighter
        # of the two borders, because every row in here is a decision with its
        # own checkbox and its own risk, and the reader has to see at a glance
        # that this list is not the passive one.
        self._parts_section.setStyleSheet(
            f"QFrame#PartsBlock {{ background: transparent; "
            f"border: 1px solid {p.get('border_alt', '#2b3d33')}; "
            f"border-radius: 2px; }}"
        )
        if self._parts_section.layout():
            self._parts_section.layout().setContentsMargins(10, 9, 10, 9)
        self._parts_meta.setStyleSheet(
            f"font-family: 'JetBrains Mono'; font-size: 10px; "
            f"color: {p.get('text_dim', '#8a9b8f')};")
        self._apply_contents_style()
        self._ai_content_lbl.setStyleSheet(
            f"font-family: 'JetBrains Mono'; font-size: 12px; color: {p.get('text', '#d6e2da')};"
        )
        self._ai_text.setStyleSheet(
            f"QTextEdit {{ background: transparent; border: none; padding: 0; "
            f"font-family: 'JetBrains Mono'; font-size: 12px; color: {p.get('text', '#d6e2da')}; }}"
        )
        self._dup_meta.setStyleSheet(
            f"font-family: 'JetBrains Mono'; font-size: 11px; color: {p.get('text_dim', '#8a9b8f')};"
        )
        self._dup_text.setStyleSheet(
            f"QTextEdit {{ background: transparent; border: none; padding: 0; "
            f"font-family: 'JetBrains Mono'; font-size: 11px; color: {p.get('text', '#d6e2da')}; }}"
        )
        accent = p.get("accent", "#7cc596")
        self._btn_primary.setStyleSheet(
            f"font-size: 11px; padding: 6px 10px; "
            f"color: {p.get('bg_deep', '#080d0a')}; background: {accent}; "
            f"border: 1px solid {accent}; border-radius: 2px;")
        self._style_recycle(self._primary == PRIMARY_RECYCLE)
        # _finding_rgba, not a hex alpha suffix: "#d8b46a" + "88" is an
        # eight-digit hex and Qt reads those as #AARRGGBB, so the border was
        # drawn in a rotated colour rather than a faded review gold. 136 is the
        # 0x88 it meant. Third site of this bug, after Analyze's stage chips
        # and History's badges — and this file already had the helper.
        self._btn_uninstall.setStyleSheet(
            "QPushButton { font-size: 11px; padding: 5px 10px; "
            f"color: {p.get('review', '#d8b46a')}; "
            f"background: transparent; "
            f"border: 1px solid {_finding_rgba(p.get('review', '#d8b46a'), 136)}; "
            "border-radius: 2px; } "
            "QPushButton:disabled { "
            f"color: {p.get('text_faint', '#57685e')}; "
            f"border: 1px solid {p.get('border', '#213028')}; }}"
        )
        utility_style = (
            "QPushButton#SecondaryAction { "
            f"font-size: 11px; padding: 5px 10px; "
            f"color: {p.get('text', '#d6e2da')}; "
            f"background: {p.get('panel_alt', '#18241e')}; "
            f"border: 1px solid {p.get('border_alt', '#2b3d33')}; "
            "border-radius: 2px; } "
            "QPushButton#SecondaryAction:hover { "
            f"background: {p.get('panel_hover', '#1d2c25')}; "
            f"border-color: {p.get('border_hover', '#3a5648')}; }} "
            "QPushButton#SecondaryAction:disabled { "
            f"color: {p.get('text_faint', '#57685e')}; "
            f"background: {p.get('bg_deep', '#080d0a')}; "
            f"border-color: {p.get('border', '#213028')}; }}"
        )
        self._btn_open.setStyleSheet(utility_style)
        self._btn_copy.setStyleSheet(utility_style)
        # Keep was left out, so it alone kept the base #SecondaryAction rule:
        # a larger font and 7px/14px padding against the other two at 11px and
        # 5px/10px. Same object name, same row, different button — which is
        # what made it read as a label sitting between two controls.
        self._btn_keep.setStyleSheet(utility_style)
        self._apply_verdict_style()

    def _apply_verdict_style(self):
        p = get_palette()
        tone = p.get(_verdict_tone(self._current_risk), "#d8b46a")
        self._verdict_frame.setStyleSheet(
            "QFrame#VerdictBlock { background: transparent; "
            f"border: 1px solid {_finding_rgba(tone, 90)}; border-radius: 2px; }}")
        self._rec_status_lbl.setStyleSheet(
            f"font-family: 'JetBrains Mono'; font-size: 10px; "
            f"color: {p.get('text_dim', '#8a9b8f')};")
        self._rec_text_lbl.setStyleSheet(
            f"font-size: 13px; font-weight: 650; color: {p.get('text', '#d6e2da')};"
        )
        self._rec_evidence_lbl.setStyleSheet(
            f"font-size: 12px; color: {p.get('text_dim', '#8a9b8f')};"
        )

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
        prose = entity.get("ai_explanation", "")
        if prose and self._detailed_answers.get(path) == "":
            self._detailed_answers[path] = prose
        generated = (generated_parts(entity, self._entities_cb())
                     if entity.get("entity_type") == "dev_project"
                     and self._entities_cb else [])
        signature = (
            path,
            bool(entity.get("parts_review")),
            tuple(part.get("path", "") for part in generated),
            self._blocked_reason(),
            normalize_risk(entity.get("risk", "Review")),
            entity.get("ai_status", "none"),
            entity.get("ai_explanation", ""),
            entity.get("ai_error", ""),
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
        if (path, entity.get("entity_type")) != (
                self._current_path, self._current_entity.get("entity_type")):
            self._checked_files.clear()
            self._file_selection_active = False
        self._current_path = path
        self._current_entity = dict(entity)
        self._current_signature = signature
        self._ai_has_long_reasoning = False
        # Read before the contents, whose heading depends on both.
        self._generated = generated
        self._bin_outlook = (bin_outlook(entity)
                             if self._destructive_action(entity) == "recycle"
                             else BinOutlook())

        name = entity.get("name", "Unknown")
        size = entity.get("size", "—")
        category = entity.get("category", "—")
        risk = normalize_risk(entity.get("risk", "Review"))
        self._current_risk = risk
        file_count = entity.get("file_count", 0)
        folder_count = entity.get("folder_count", 0)
        item_count = file_count + folder_count
        ai_status = entity.get("ai_status", "none")
        ai_explanation = entity.get("ai_explanation", "")
        ai_recommendation = entity.get("recommendation", "")
        self._current_recommendation = ai_recommendation
        semantic_label = entity.get("entity_type_label", entity.get("semantic_label", ""))
        owner_confidence = entity.get("owner_confidence", "none")
        activity_text = _entity_activity_text(entity)
        importance_text = _entity_importance_text(entity)
        contains_text = _entity_contains_text(entity)
        is_duplicate = entity.get("entity_type") == "duplicate_group"
        if is_duplicate:
            self._current_recommendation = _duplicate_recommendation(entity)

        # Header
        self._name_lbl.setText(_duplicate_title(entity) if is_duplicate else name)

        # KEPT, not KEEP. The badge reports a state and the button beside it
        # performs an action; sharing one word made the indicator read as a
        # second button and the button read as a label. The row above the
        # inspector says the same thing, because two badges disagreeing about
        # one path is what makes a screen untrustworthy.
        if is_kept(path):
            self._risk_badge.set_badge(tr("Kept").upper(), "locked")
        else:
            self._risk_badge.set_badge(tr(risk).upper(), _status_variant(risk))

        # ── Identity: what is this? ──────────────────────────────
        # The one place the type is named.
        kind = _detected_as_text(entity)
        self._kind_lbl.setText(kind)
        self._kind_lbl.setVisible(bool(kind))

        self._path_lbl.setText(
            _norm_path(_duplicate_path_preview(entity)) if is_duplicate
            else (_norm_path(path) if path else "—"))

        self._scale_lbl.setText(_entity_scale_text(entity))
        self._activity_lbl_text = activity_text

        _status, rec_text, rec_evidence, _accent = _finding_recommendation(entity)
        grade = _detection_confidence_text(entity)
        self._confidence_meter.set_level(entity.get("confidence_label", ""),
                                         _verdict_tone(risk))
        self._rec_status_lbl.setText(
            tr("Confidence: {level}", level=grade.lower()) if grade else "")
        self._rec_status_lbl.setVisible(bool(grade))
        if entity.get("parts_review"):
            why, method = tr(
                "Tools created these folders. Tick the ones you no longer "
                "need, then remove them with the button below the list."), ""
        else:
            why, method = _why_lines(entity, rec_evidence or rec_text)
        self._rec_text_lbl.setText(why)
        self._rec_evidence_lbl.setText(method)
        self._rec_evidence_lbl.setVisible(bool(method))
        self._apply_verdict_style()

        # ── Contents: what exactly will be removed? ────────────────
        self._populate_contents(entity)

        # ── Reasoning section ─────────────────────────────────────────
        # Duplicates always carry a plain-language explanation (rule-based)
        # when the model hasn't produced its own prose, so the panel reads as
        # reasoning rather than a second copy of the path list.
        has_ai_prose = ai_status in ("ready", "done") and bool(ai_explanation)
        is_container = (_is_content_container(entity)
                        and ai_status not in ("failed", "error", "cancelled"))
        # On-demand: offer "Ask AI" when this item has no answer yet (or failed)
        # and an explainer is wired. This lets the user get reasoning for a
        # single item even if the bulk AI pass never ran.
        # Offered whether or not an answer exists: with one it regenerates,
        # which is the only way to get a different reading after switching
        # models or changing tone. It used to disappear the moment an answer
        # arrived, so the one point at which re-asking becomes useful was the
        # point the control went away.
        can_ask_ai = (
            self._ask_ai_cb is not None
            and not entity.get("parts_review")
            and ai_status not in ("pending", "analyzing")
        )
        deeper = (can_ask_ai and has_ai_prose and can_look_deeper(entity)
                  and not self._shows_detailed(entity))
        ask_again = can_ask_ai and has_ai_prose and not deeper
        self._ai_ask_btn.setText(
            tr("Detailed look") if deeper
            else tr("Ask again") if ask_again else tr("Ask AI"))
        self._ai_ask_btn.setToolTip(
            tr("Measures the largest subfolders and file types, then asks the "
               "AI again. Takes longer.") if deeper
            else tr("Generate a new explanation and replace the saved one")
            if ask_again else "")
        self._ai_ask_btn.setVisible(can_ask_ai)
        self._ai_ask_btn.setEnabled(True)
        # Quiet, integrated reasoning block — no accent glow.
        self._apply_block_styles()
        if ai_status in ("pending", "analyzing", "stopping"):
            self._ai_has_long_reasoning = False
            # Waiting its turn, being answered, or being stopped: three
            # different things to wait for.
            self._ai_state_badge.setText(
                tr("Analyzing") if ai_status == "analyzing"
                else tr("Stopping") if ai_status == "stopping" else tr("Queued"))
            self._ai_state_badge.setStyleSheet(
                f"font-family: 'JetBrains Mono'; font-size: 11px; color: {get_palette().get('review', '#d8b46a')};"
            )
            self._ai_content_lbl.setText(
                tr("Stopping… waiting for the AI server to finish the request it is "
                   "already working on.") if ai_status == "stopping"
                else tr("Reasoning will appear when analysis finishes."))
            self._ai_content_lbl.setStyleSheet(
                f"font-family: 'JetBrains Mono'; font-size: 12px; "
                f"color: {get_palette().get('review', '#d8b46a')};"
            )
            self._apply_ai_reasoning_visibility()
        elif has_ai_prose:
            self._ai_has_long_reasoning = True
            # Signpost the language so a Ukrainian explanation under an
            # English UI reads as intentional, not a glitch.
            ai_lang = (entity.get("ai_language") or "").strip()
            # "Available" described whether text existed, not who wrote
            # it — the one thing a reader needs in order to weigh it. The
            # rule-based blocks below said "Summary" in the same style, so
            # a model's guess and Podbye's own reasoning were
            # indistinguishable at a glance.
            self._ai_state_badge.setText(
                tr("AI answer · {lang}").format(lang=ai_lang) if ai_lang
                # Older sessions stored the prose but predate ai_language.
                # Preserve that evidence verbatim; a generic "AI answer"
                # would make it look as though it followed today's answer
                # language setting when it may not have.
                else tr("AI answer · original language unknown")
            )
            self._ai_state_badge.setStyleSheet(
                f"font-family: 'JetBrains Mono'; font-size: 11px; color: {get_palette().get('text_dim', '#8a9b8f')};"
            )
            self._ai_text.setPlainText(ai_explanation)
            self._apply_ai_reasoning_visibility()
        elif is_duplicate and ai_status not in ("failed", "error", "cancelled"):
            # Rule-based duplicate explanation in place of AI prose.
            self._ai_has_long_reasoning = False
            self._ai_state_badge.setText(tr("Podbye rules"))
            self._ai_state_badge.setStyleSheet(
                f"font-family: 'JetBrains Mono'; font-size: 11px; color: {get_palette().get('text_dim', '#8a9b8f')};"
            )
            self._ai_content_lbl.setText(_duplicate_explanation(entity))
            self._ai_content_lbl.setStyleSheet(
                f"font-family: 'JetBrains Mono'; font-size: 12px; "
                f"color: {get_palette().get('text', '#d6e2da')};"
            )
            self._apply_ai_reasoning_visibility()
        elif is_container:
            # Rule-based help for personal/mixed containers — what it holds
            # and how to reclaim space without deleting the whole folder.
            self._ai_has_long_reasoning = False
            self._ai_state_badge.setText(tr("Podbye rules"))
            self._ai_state_badge.setStyleSheet(
                f"font-family: 'JetBrains Mono'; font-size: 11px; color: {get_palette().get('text_dim', '#8a9b8f')};"
            )
            self._ai_content_lbl.setText(_container_explanation(entity))
            self._ai_content_lbl.setStyleSheet(
                f"font-family: 'JetBrains Mono'; font-size: 12px; "
                f"color: {get_palette().get('text', '#d6e2da')};"
            )
            self._apply_ai_reasoning_visibility()
        elif ai_status in ("failed", "error", "cancelled"):
            self._ai_has_long_reasoning = False
            self._ai_state_badge.setText(tr("Stopped") if ai_status == "cancelled"
                                         else tr("Unavailable"))
            self._ai_state_badge.setStyleSheet(
                f"font-family: 'JetBrains Mono'; font-size: 11px; color: {get_palette().get('risk', '#d68a78')};"
            )
            from app.services.ai_explainer import explain_ai_error
            ai_error = entity.get("ai_error", "") or tr("Unknown error")
            self._ai_content_lbl.setText(tr("Analysis was cancelled.")
                if ai_status == "cancelled" else explain_ai_error(ai_error))
            self._ai_content_lbl.setStyleSheet(
                f"font-family: 'JetBrains Mono'; font-size: 12px; "
                f"color: {get_palette().get('risk', '#d68a78')}; "
            )
            self._apply_ai_reasoning_visibility()
        else:
            # Podbye's reason stands on its own. No box inviting a question:
            # the button under it already does.
            self._ai_has_long_reasoning = False
            self._ai_state_badge.setText(tr("Podbye rules"))
            self._ai_state_badge.setStyleSheet(
                f"font-family: 'JetBrains Mono'; font-size: 11px; color: {get_palette().get('text_dim', '#8a9b8f')};"
            )
            self._ai_body.setVisible(False)

        if is_duplicate:
            self._dup_title.setText(tr("DUPLICATE COPIES"))
            locations = _duplicate_locations(entity)
            self._dup_meta.setText(tr("// {n} copies",
                                      n=len(locations) or _duplicate_copy_count(entity)))
            self._dup_text.setPlainText(_duplicate_locations_text(entity))
            self._dup_section.setVisible(True)
        else:
            self._dup_section.setVisible(False)

        # Re-apply compact local styling after badge text/state updates.
        self._apply_block_styles()

        # Buttons — actionability decides which destructive action is even
        # offered; _sync_actions decides which button leads.
        has_path = bool(path and path != "—")
        is_app = _is_application_action_target(entity)
        has_uninstaller = _has_uninstaller(entity)
        actionability = _entity_actionability(entity)
        # A group stands for its parts, and its path is the folder they happen
        # to share — for Discord's four npm folders that is the whole Discord
        # installation, hundreds of megabytes of application under a header
        # reading "4 MB". Nothing here may act on that path. Removal is what
        # the parts' own checkboxes are for, and the parts are on screen.
        is_group = bool(entity.get("is_group"))
        allow_recycle = (
            has_path and self._recycle_cb is not None
            and not is_group
            and actionability not in ("protected", "kept")
        )
        # For an application, Deep Uninstall (the app's own uninstaller) is the
        # correct removal — recycling the install tree leaves registry/state
        # behind. So when a real uninstaller exists, it's the ONLY destructive
        # action; recycle is offered only as a fallback when none is registered.
        if is_app and has_uninstaller:
            allow_recycle = False
        # A workspace is not one thing to delete, and Podbye already says so:
        # _retype_workspaces reclassifies "a folder that holds several
        # separate projects rather than being one", and the assessment on
        # screen reads "It is not one thing to delete — open the projects
        # inside and decide about each of them". A full-width primary button
        # offering to recycle 255 GB of someone's source code contradicted
        # every other thing the panel said about it. The projects inside are
        # each their own finding, with their own button.
        is_workspace = entity.get("entity_type") == "dev_workspace"
        if is_workspace:
            allow_recycle = False
        # Asserted rather than recomputed: _destructive_action is what the
        # contents section reads, and the two must never part company.
        assert allow_recycle == (self._destructive_action(entity) == "recycle")
        self._state_workspace_note(is_workspace)
        self._state_scope(entity, allow_recycle)
        # Only offer Deep Uninstall when an uninstaller actually exists. Plenty
        # of Program Files folders (WSL, gstreamer, Fortinet, vendor
        # components…) register no uninstall command.
        #
        # This used to stay visible-but-disabled, carrying the reason in a
        # tooltip. Reported as confusing, and rightly: a tooltip is invisible
        # until you hover and unreachable from the keyboard, so what the user
        # actually sees is a button for an action the app cannot perform. Don't
        # offer the affordance unless it works — recycle stays available as the
        # fallback, because allow_recycle is only suppressed when a real
        # uninstaller exists.
        can_uninstall = (is_app and has_uninstaller
                         and actionability != "kept"
                         and self._uninstall_cb is not None)
        self._btn_uninstall.setVisible(can_uninstall)
        self._btn_uninstall.setEnabled(can_uninstall)
        self._btn_open.setEnabled(has_path)
        self._btn_copy.setEnabled(has_path)

        # Protected is Podbye's refusal, Keep is the user's; neither can be
        # armed. The checked state itself comes from the model, through
        # set_armed().
        # A group has no row of its own to arm — its parts each have one, and
        # they are listed directly above with their own boxes.
        armable = (has_path and not is_group
                   and actionability not in ("protected", "kept"))
        self._check_btn.setEnabled(armable)
        self._check_btn.setVisible(armable)

        # Keep: offered on anything with a real path that is not already
        # protected by Podbye, and never on a group, whose path names one of
        # several folders. On something already kept the button is the way
        # back out, so it says so.
        kept_now = actionability == "kept"
        can_offer = (self._keep_cb is not None and has_path and not is_group
                     and actionability != "protected"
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
        blocked_cb: Callable | None = None,
        rescan_cb: Callable | None = None,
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
        title = QLabel(tr("SELECTED ITEM"))
        apply_section_header(title)
        hdr.addWidget(title)
        self._meta = QLabel(tr("// details"))
        self._meta.setObjectName("Muted")
        self._meta.setStyleSheet("font-family: 'JetBrains Mono'; font-size: 9px;")
        hdr.addWidget(self._meta)
        hdr.addStretch()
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
            blocked_cb=blocked_cb,
            rescan_cb=rescan_cb,
            compact=True,
        )
        style_container(self.detail_widget, "background: transparent; border: none;")
        self.detail_widget.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Minimum)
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
        # Name the parent when there is one. "// selected" says this is the
        # selection; "// part of Discord" says what it is a selection *in*,
        # which is the sentence the pane was missing.
        if parent_name:
            # Set only when this is a part of something and nothing has been
            # drilled into, so it outranks the generic "inside".
            self._meta.setText(tr("// part of {name}", name=parent_name))
        elif trail:
            self._meta.setText(tr("// inside"))
        else:
            self._meta.setText(tr("// selected"))
        self._stack.setCurrentWidget(self._content_page)

    def clear(self):
        self.detail_widget._current_path = ""
        self.detail_widget._current_entity = {}
        self.detail_widget._current_signature = ()
        self._meta.setText(tr("// details"))
        self._stack.setCurrentWidget(self._empty)


# Was a byte-identical copy of Quick Cleanup's; both now share one widget.
_FindingSelectionCheckBox = TacticalCheckBox


class ThingRow(QFrame):
    """One *thing* in the left pane: an app, a folder, a group of both.

    It carries no checkbox, and that is the whole point of the redesign. The
    old list mixed rolled-up headers and plain rows, each with a box, and a
    collapsed header could not say how much of what was under it was armed —
    reported as "we are grouping up items and it can be unclear for the user
    what exactly he is deleting". Here a thing is only ever a place to look;
    arming happens in the right pane, on parts you can see.

    What it must always show is how much of itself is selected, so a thing can
    never hide a decision the way the old header did.
    """

    clicked = Signal(str)          # thing key

    def __init__(self, thing: dict, parent=None):
        super().__init__(parent)
        self.setObjectName("ThingRow")
        self.setCursor(Qt.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Minimum)
        self.setMinimumHeight(54)

        self._thing: dict = thing
        self._selected = False
        self._hovered = False

        outer = QHBoxLayout(self)
        outer.setContentsMargins(12, 8, 12, 8)
        outer.setSpacing(10)

        center = QVBoxLayout()
        center.setSpacing(3)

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
        title_row.addWidget(self._risk_badge, alignment=Qt.AlignVCenter)
        center.addLayout(title_row)

        self._meta_lbl = ElidedLabel("")
        self._meta_lbl.setObjectName("Muted")
        self._meta_lbl.setStyleSheet(
            "font-family: 'JetBrains Mono'; font-size: 10px;")
        center.addWidget(self._meta_lbl)
        outer.addLayout(center, stretch=1)

        right = QVBoxLayout()
        right.setSpacing(2)
        right.setAlignment(Qt.AlignVCenter | Qt.AlignRight)
        self._size_lbl = QLabel("")
        self._size_lbl.setStyleSheet(
            "font-family: 'JetBrains Mono'; font-size: 12px; font-weight: 600;")
        self._size_lbl.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self._size_lbl.setMinimumWidth(78)
        right.addWidget(self._size_lbl)

        # The armed count. Never hidden once anything in the thing is armed —
        # a thing that is partly selected has to say so on its own row.
        self._armed_lbl = QLabel("")
        self._armed_lbl.setStyleSheet(
            "font-family: 'JetBrains Mono'; font-size: 10px;")
        self._armed_lbl.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self._armed_lbl.setMinimumWidth(78)
        right.addWidget(self._armed_lbl)
        outer.addLayout(right)

        self.bind(thing)

    # ── binding ───────────────────────────────────────────────────

    def bind(self, thing: dict):
        """Repoint a pooled row at another thing."""
        self._thing = thing
        self._name_lbl.setText(thing.get("name") or tr("Unknown"))
        risk = normalize_risk(thing.get("risk", "Review"))
        self._risk_badge.set_badge(tr(risk), _status_variant(risk))
        self._meta_lbl.setText(thing.get("meta", ""))
        self._size_lbl.setText(_format_size(thing.get("size_bytes", 0)))
        self.refresh_armed()
        self._apply_style()

    def key(self) -> str:
        return self._thing.get("key", "")

    def thing(self) -> dict:
        return self._thing

    def refresh_armed(self):
        armed = int(self._thing.get("armed", 0) or 0)
        total = len(self._thing.get("parts") or [])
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
            self.setStyleSheet(
                "QFrame#ThingRow { background: transparent; border: none; }")
        self._name_lbl.setStyleSheet(
            f"font-size: 13px; font-weight: 700; color: {primary};")
        self._meta_lbl.setStyleSheet(
            f"font-family: 'JetBrains Mono'; font-size: 10px; "
            f"color: {p.get('text_dim', '#8a9b8f')};")
        self._size_lbl.setStyleSheet(
            f"font-family: 'JetBrains Mono'; font-size: 12px; "
            f"font-weight: 600; color: {primary};")
        self.refresh_armed()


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
                               else entity.get("name", tr("Unknown")))
        self._size_lbl.setText(entity.get("size", "\u2014"))
        self._why_lbl.setText(_part_scale_text(entity))
        self.setToolTip(_part_reason_text(entity))

        action = _entity_actionability(entity)
        if action == "kept":
            # "locked", not a risk colour: Keep is the user's own decision,
            # not a warning about the files. "Kept" because this reports what
            # is true of the path, not what pressing something would do.
            self._risk_badge.set_badge(tr("Kept"), "locked")
        else:
            risk = normalize_risk(entity.get("risk", "Review"))
            self._risk_badge.set_badge(tr(risk), _status_variant(risk))

        selectable = action not in ("protected", "kept")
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


class CategoryDetailView(QFrame):
    """Category drill-down using a calmer list with right-side inspection."""

    #: Raised by the Ask AI dialog when no model is configured. Forwarded to
    #: the dashboard and on to the shell, which is the only object that knows
    #: where Settings is.
    ai_settings_requested = Signal()
    #: "Scan again" in the inspector, over results cleanup will not act on.
    rescan_requested = Signal()

    def __init__(self, parent=None, on_back: Callable = None):
        super().__init__(parent)
        self.on_back = on_back
        self.category: Optional[str] = None
        self.entities: list = []
        self._scan_state = None
        self._session_context = None
        self._selected_path: str = ""
        # What the inspector is showing, and how it got there. Equal to
        # the selection until someone drills into an item.
        self._inspected_path: str = ""
        self._inspect_trail: list = []
        # [(source row, entity)] while a project's generated parts are open.
        self._review_rows: list = []
        # Left pane: one pooled row per thing. Right pane: one per part, and
        # _row_widgets maps a part's path to its row so a single entity update
        # can find it without a rebuild.
        self._row_pool: list[ThingRow] = []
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

        # AI status bar
        ai_bar = QHBoxLayout()
        ai_bar.setSpacing(16)

        self._ai_summary_lbl = QLabel(tr("AI queue idle"))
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

        # Bulk select — shown only for disposable-data categories (see
        # _BULK_SELECT_CATEGORIES). Selects every item passing the current
        # filters, skipping anything Protected.
        self._btn_select_all = QPushButton(tr("Select all"))
        self._btn_select_all.setObjectName("Subtle")
        self._btn_select_all.setStyleSheet("font-size: 10px; padding: 2px 8px;")
        self._btn_select_all.setCursor(Qt.PointingHandCursor)
        self._btn_select_all.clicked.connect(self._select_all_visible)
        self._btn_select_all.setVisible(False)
        sel_bar.addWidget(self._btn_select_all)

        self._btn_clear_sel = QPushButton(tr("Clear"))
        self._btn_clear_sel.setObjectName("Subtle")
        self._btn_clear_sel.setStyleSheet("font-size: 10px; padding: 2px 8px;")
        self._btn_clear_sel.setCursor(Qt.PointingHandCursor)
        self._btn_clear_sel.clicked.connect(self._clear_selection_state)
        self._btn_clear_sel.setVisible(False)
        sel_bar.addWidget(self._btn_clear_sel)

        self._btn_clean = QPushButton(tr("Move to Recycle Bin"))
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
        # Apps and folders, with no checkbox anywhere on them. Selecting is
        # the right pane's job, on parts the user can actually see.
        self._list_panel = QFrame()
        self._list_panel.setObjectName("PanelAlt")
        self._list_panel.setMinimumHeight(320)
        self._list_panel.setMinimumWidth(300)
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
        self._list_empty_lbl.setVisible(False)
        self._list_layout.addWidget(self._list_empty_lbl)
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
            analysed_cb=self._path_has_explanation,
            keep_cb=self._toggle_keep,
            arm_cb=self._arm_path,
            entities_cb=self._all_entities,
            drill_cb=self._drill_into,
            back_cb=self._drill_back,
            review_parts_cb=self._review_generated_parts,
            blocked_cb=self._cleanup_blocked_reason,
            rescan_cb=self.rescan_requested.emit,
        )
        self._detail_widget = self._right_sidebar.detail_widget
        # Arming and opening both come from rows the inspector owns now, so
        # they arrive as signals from it rather than from a pane of our own.
        self._detail_widget.part_clicked.connect(self._select_source_row)
        self._detail_widget.part_toggled.connect(self._set_checked_state)
        self._detail_widget.parts_select_all.connect(self._select_all_parts)
        self._detail_widget.file_selection_changed.connect(self._on_file_selection_changed)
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

    def set_category(self, category: str, entities: list, cap_notice: str = ""):
        """Set the category and entities to display."""
        self._session_context = getattr(self._scan_state, "session_context", None)
        if self._session_context is not None:
            entities = [dict(entity, _session_context=self._session_context) for entity in entities]
        self.category = category
        self.entities = entities
        self._selected_path = ""
        self._update_selection_display()
        self._clear_detail_sidebar()
        self._btn_select_all.setVisible(category in _BULK_SELECT_CATEGORIES)
        self._refresh_select_all_label()

        self._title_lbl.setText(tr(category).upper())
        self._apply_title_color()

        total_size = sum(e.get("size_bytes", 0) for e in entities)
        self._stats_lbl.setText(tr_count(
            "// {n} items · {size}", len(entities), singular="// {n} item · {size}",
            n=len(entities), size=_format_size(total_size)))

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
            msg = tr("AI queue idle")
        self._ai_summary_lbl.setText(msg)

        self._model.set_entities(entities)
        self._rebuild_entity_rows()
        if cap_notice:
            self._cap_lbl.setText(f"[!]  {cap_notice}")
            self._cap_lbl.setVisible(True)
        else:
            self._cap_lbl.setVisible(False)
        self._update_footer()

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
            row = self._row_widgets.get(entity.get("path", f"row:{src}"))
            if row is not None and row.source_row() == src:
                row.set_checked(self._model.is_checked(src))
        # The left pane states how much of each thing is armed. It used to be
        # updated only by a full rebuild, so "select all" left every group
        # header showing an empty box over 77 armed items.
        self._refresh_thing_counters()
        self._sync_inspector_arm()
        thing = self._current_thing()
        if thing is not None:
            thing["armed"] = sum(1 for r in thing["rows"]
                                 if r >= 0 and self._model.is_checked(r))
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

    def _eligible_rows(self) -> set:
        """Every filtered row a bulk action may arm.

        Protected is Podbye's own refusal; Keep is the user's. Neither is ever
        swept up by a bulk action, and Keep is checked live because the mark
        can be made after the scan that produced these rows.
        """
        rows: set[int] = set()
        for proxy_row in range(self._proxy.rowCount()):
            src = self._proxy.mapToSource(
                self._proxy.index(proxy_row, COL_NAME)).row()
            entity = self._model.get_entity(src)
            if not entity:
                continue
            if _entity_actionability(entity) in ("protected", "kept"):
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
        n = len(self._eligible_rows())
        self._btn_select_all.setText(tr("Select all {n}", n=n) if n
                                     else tr("Select all"))
        self._btn_select_all.setEnabled(bool(n))

    def _on_sort_changed(self, index: int):
        key = self._sort_combo.itemData(index)
        if not key:
            return
        self._proxy.set_sort_key(key)
        self._proxy.sort(COL_NAME, Qt.AscendingOrder)
        self._rebuild_entity_rows()

    def _update_footer(self, *args):
        visible = self._proxy.rowCount()
        total = self._model.rowCount()
        has_search = bool(self._search.text().strip())
        has_filter = any(not btn.isChecked() for btn in self._risk_btns.values())
        show_footer = has_search or has_filter or visible != total
        self._footer_lbl.setVisible(show_footer)
        if show_footer:
            self._footer_lbl.setText(tr("Showing {visible:,} of {total:,} items",
                                        visible=visible, total=total))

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
        path = self._inspected_path or self._selected_path
        if panel is None or not path:
            return
        row = self._model.row_for_entity({"path": path})
        if row < 0:
            for candidate in range(self._model.rowCount()):
                entity = self._model.get_entity(candidate)
                if (entity and entity.get("path", "") == path
                        and entity.get("entity_type") == panel._current_entity.get("entity_type")):
                    row = candidate
                    break
        panel.set_armed(row >= 0 and self._model.is_checked(row))
        panel.set_file_selection(self._model.file_selection(row) if row >= 0 else None)

    def _all_entities(self) -> list:
        """Every entity the model holds, for working out what lives inside what."""
        return [e for e in (self._model.get_entity(row)
                            for row in range(self._model.rowCount())) if e]

    def _drill_into(self, path: str):
        """Inspect an item that lives inside whatever is on screen now.

        Only ever an entity: the ITEMS list is built from findings, so there
        is no path here that is not already something Podbye has a verdict
        about. That is what keeps this from turning into a file browser.
        """
        for entity in self._all_entities():
            if entity.get("path", "") != path:
                continue
            if self._inspected_path:
                self._inspect_trail.append(self._inspected_path)
            self._show_detail_sidebar(entity, keep_trail=True)
            return

    def _review_generated_parts(self, project: dict, parts: list):
        """Open a project's generated parts, each with its own checkbox.

        Opens them and nothing else: ticking arms a part exactly as its row in
        the list would, and removal still goes through the footer button and
        its confirmation.
        """
        if len(parts) == 1:
            self._drill_into(parts[0].get("path", ""))
            return
        rows = []
        for part in parts:
            row = next((r for r in range(self._model.rowCount())
                        if (e := self._model.get_entity(r))
                        and e.get("path") == part.get("path")
                        and e.get("entity_type") == part.get("entity_type")), -1)
            if row >= 0:
                rows.append((row, self._model.get_entity(row)))
        if not rows:
            return
        if self._inspected_path and self._inspect_trail[-1:] != [self._inspected_path]:
            self._inspect_trail.append(self._inspected_path)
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
                self._selected_path = ""
                self._sync_row_selection()
                self._inspect_parent()
            return
        path = self._inspect_trail.pop()
        for entity in self._all_entities():
            if entity.get("path", "") == path:
                self._show_detail_sidebar(entity, keep_trail=True)
                return
        # The row it came from is gone — deleted, or filtered away. Land on
        # the selection rather than on nothing.
        self._inspect_trail = []
        if self._selected_path:
            self.select_by_path(self._selected_path)

    def _trail_names(self) -> list:
        names = []
        for path in self._inspect_trail:
            for entity in self._all_entities():
                if entity.get("path", "") == path:
                    names.append(entity.get("name") or path)
                    break
        return names

    def _show_detail_sidebar(self, entity: dict, keep_trail: bool = False,
                             review_rows: list | None = None):
        """Populate the persistent right-side inspector."""
        if not keep_trail:
            # A fresh click in either pane leaves wherever you had drilled to.
            self._inspect_trail = []
        self._inspected_path = entity.get("path", "")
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
                selected_path=self._selected_path)
            self._row_widgets = self._detail_widget.part_rows()
            self._right_sidebar.populate(entity, trail, parent_name=parent)
            self._sync_inspector_arm()
            QTimer.singleShot(0, self, self._ensure_selected_row_visible)
        except Exception as exc:
            import traceback
            print(f"[findings] detail sidebar error: {exc}\n{traceback.format_exc()}")
            self._right_sidebar.clear()

    def _ensure_selected_row_visible(self):
        if not self._selected_path:
            return
        row = self._row_widgets.get(self._selected_path)
        if row:
            self._list_scroll.ensureWidgetVisible(row, 0, 28)

    def _clear_detail_sidebar(self):
        self._inspect_trail = []
        self._inspected_path = ""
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
                return
            if os.name == 'nt':
                if os.path.isdir(target):
                    subprocess.Popen(['explorer', target])
                else:
                    subprocess.Popen(['explorer', f'/select,{target}'])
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

    def _find_live_item(self, path: str):
        """Map a displayed entity/finding path back to its live object so the
        AI explainer can mutate the same instance the UI reads from.

        Uses ScanState's indexed lookup — a linear scan over a large findings
        list would stall the UI on every click.
        """
        if not path or not self._scan_state:
            return None
        return self._scan_state.find_by_path(path)

    def _on_ask_ai(self, entity: dict, regenerate: bool = False,
                   detailed: bool = False):
        """On-demand 'Ask AI' for a single item — works even when the bulk AI
        pass was never run. The explanation streams back via ai_finding_updated,
        which refreshes the inspector in place.

        *regenerate* is "Ask again": step over the stored answer and write the
        new one in its place. *detailed* is "Detailed look": the folder itself
        is sampled first.
        """
        if not self._scan_state:
            return "unavailable"
        ai = getattr(self._scan_state, "ai_explainer", None)
        if not ai:
            return "unavailable"
        live = self._find_live_item(entity.get("path", ""))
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

    def _path_has_explanation(self, path: str) -> bool:
        """True when this path already carries an answer worth reopening.

        Read from the live item rather than a cache probe: the cache is keyed
        on model, tone, length and language, so asking it whether *some* answer
        exists would say yes for a reading the user can no longer get back.
        """
        live = self._find_live_item(path)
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
        live = (self._find_live_item(path)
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
        checked = self._model.checked_entities()
        count = sum(len(e["cleanup_selected_paths"])
                    if "cleanup_selected_paths" in e else 1 for e in checked)
        if count == 0:
            self._sel_count_lbl.setText(tr("0 selected"))
            self._sel_size_lbl.setText("")
            self._btn_clear_sel.setVisible(False)
            self._btn_clean.setEnabled(False)
        else:
            total_size = self._model.checked_size()
            self._sel_count_lbl.setText(tr("{n} selected", n=count))
            self._sel_size_lbl.setText(f"· {_format_size(total_size)}")
            self._btn_clear_sel.setVisible(True)
            self._btn_clean.setEnabled(True)

    def _clear_selection_state(self):
        self._model.clear_checked()
        self._update_selection_display()

    def _show_cleanup(self):
        checked = self._model.checked_entities()
        if self._run_cleanup(checked):
            self._clear_selection_state()

    def _confirm_permanent(self, entity: dict) -> bool:
        """Ask before something the Recycle Bin cannot hold.

        Read again at the click rather than taken from the panel: the bin's
        limit is a Windows setting and may have changed since. This is asked
        on top of the cleanup dialog's own approval, never instead of it.
        """
        outlook = bin_outlook(entity)
        if not outlook.permanent:
            return True
        if outlook.fit == PERMANENT_BIN_OFF:
            text = tr("The Recycle Bin is turned off for this drive, so {name} "
                      "({size}) will be deleted permanently. It cannot be "
                      "restored.\n\nContinue?")
        else:
            text = tr("{name} ({size}) is larger than the Recycle Bin can hold, "
                      "so it will be deleted permanently. It cannot be "
                      "restored.\n\nContinue?")
        answer = QMessageBox.question(
            self, tr("Delete permanently?"),
            text.format(name=entity.get("name") or entity.get("path", ""),
                        size=_format_size(own_bytes(entity))),
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        return answer == QMessageBox.Yes

    def _show_selected_cleanup(self, entity: dict):
        # Blocked results go straight on: _run_cleanup refuses them and says why.
        if not self._cleanup_blocked_reason() and not self._confirm_permanent(entity):
            return
        if self._run_cleanup([entity]):
            path = entity.get("path", "")
            if path and path == self._selected_path:
                self._selected_path = ""
                self._sync_row_selection()
                self._clear_detail_sidebar()

    def _on_file_selection_changed(self, entity: dict, paths: list[str]):
        if entity.get("_session_context") != self._session_context:
            return
        for row in range(self._model.rowCount()):
            candidate = self._model.get_entity(row)
            if (candidate.get("path"), candidate.get("entity_type")) == (
                    entity.get("path"), entity.get("entity_type")):
                self._model.set_file_selection(row, paths)
                return

    def _run_cleanup(self, items: list[dict]) -> bool:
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
            OUTDATED, STALE, cleanup_gate, outdated_results_message)
        gate = cleanup_gate(self._scan_state)
        if gate == OUTDATED:
            QMessageBox.information(
                self, tr("Scan again before cleaning up"),
                outdated_results_message())
            return False
        if gate == STALE:
            answer = QMessageBox.question(
                self, tr("These results are more than a day old"),
                tr("Files may have changed since this scan. Scanning again is "
                   "safer. Clean up from these results anyway?"),
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
            if answer != QMessageBox.Yes:
                return False
        if self._scan_state.session_context != context:
            return False
        def _log(msg: str):
            if hasattr(self._scan_state, "log_line"):
                self._scan_state.log_line.emit(msg)
        # With confirmation turned off ("Don't ask again"), the dialog still
        # opens for progress and result, and auto-starts only a selection of
        # Safe and Optional items outside any cloud folder; anything else is
        # asked about. The dialog decides that, not this call.
        store = getattr(self._scan_state, "_settings_store", None)
        confirm = store.get("confirm_risky_cleanup", True) if store else True
        dlg = CleanupConfirmDialog(
            items=items,
            scan_state=self._scan_state,
            session_id=context[0],
            session_context=context,
            log_fn=_log,
            auto_confirm=not confirm,
            parent=self,
        )
        dlg.exec()
        result = dlg.cleanup_result()
        if result and result.succeeded and self._scan_state.session_context == context:
            # Remove the cleaned rows from THIS category view immediately so the
            # user can't re-click cleanup on items that are already gone.
            self._model.remove_cleaned(result.succeeded, bytes_by_path=result.bytes_by_path)
            self._rebuild_entity_rows()
            self._update_footer()
            self._clear_detail_sidebar()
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

    def _handle_deep_uninstall(self, entity: dict):
        name = entity.get("name") or entity.get("path") or "this application"
        uninstall_cmd = (entity.get("uninstall_string") or "").strip()

        if not uninstall_cmd:
            QMessageBox.information(
                self, tr("No uninstaller found"),
                tr("Windows has no registered uninstaller for {name}.\n\n"
                   "Use “Move to Recycle Bin” to remove leftover files you "
                   "recognize instead.").format(name=name),
            )
            return

        from app.services.uninstaller import (
            CANCELLED, LAUNCHED, launch_uninstaller, uninstaller_is_runnable,
        )

        # A registry entry outlives the program it describes. Say so plainly
        # rather than launching nothing and reporting success.
        if not uninstaller_is_runnable(uninstall_cmd):
            QMessageBox.information(
                self, tr("Uninstaller is missing"),
                tr("Windows still lists an uninstaller for {name}, but the file "
                   "it points to is gone — the entry is left over from a "
                   "program that was already removed or moved.\n\n"
                   "Use “Move to Recycle Bin” for any leftover files you "
                   "recognise.").format(name=name),
            )
            return

        # Installed for this account only (HKCU): no administrator needed,
        # and elevating would run it as whoever approves the prompt.
        per_user = entity.get("uninstall_scope") == "user"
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
        reply = QMessageBox.question(
            self, tr("Run uninstaller"), question,
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        )
        if reply != QMessageBox.Yes:
            return

        outcome, message = launch_uninstaller(uninstall_cmd, elevate=not per_user)
        if self._scan_state and hasattr(self._scan_state, "log_line"):
            self._scan_state.log_line.emit(f"[uninstall] {name}: {message}")
        if outcome == CANCELLED:
            return          # the user declined UAC; nothing to report
        if outcome == LAUNCHED:
            # Both caches are now stale. The registry snapshot is obvious; the
            # presence evidence (Start Menu, installed folders, PATH, processes)
            # matters just as much — without clearing it, a re-scan still reports
            # the app as installed and tells the user to KEEP the very leftovers
            # they just uninstalled, which is the case this detection exists for.
            try:
                from app.services.entity_detector import invalidate_installed_programs_cache
                from app.services.app_presence import reset_cache as reset_presence_cache
                invalidate_installed_programs_cache()
                reset_presence_cache()
            except Exception:
                pass
            self._show_toast(tr(
                "Uninstaller launched · {name} — re-scan to confirm removal",
                name=name))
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
        self._model.clear_checked()
        self._selected_path = ""
        for row in self._row_widgets.values():
            row.set_selected(False)
        self._refresh_thing_counters()
        self._clear_detail_sidebar()

    def select_by_path(self, path: str) -> bool:
        """Open the thing that owns *path* and highlight that part.

        Used when the by-folder view hands an entity back: the user found it
        by location, so both panes have to land on it rather than merely open
        in the vicinity.
        """
        for row in range(self._model.rowCount()):
            entity = self._model.get_entity(row)
            if not entity or entity.get("path", "") != path:
                continue
            self._selected_path = path
            self._rebuild_entity_rows()
            for thing in self._things_by_key.values():
                if any(e.get("path", "") == path for e in thing["parts"]):
                    self._select_thing(thing["key"])
                    break
            self._show_detail_sidebar(entity)
            return True
        return False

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
        ordered = []
        for proxy_row in range(self._proxy.rowCount()):
            sr = self._proxy.mapToSource(
                self._proxy.index(proxy_row, COL_NAME)).row()
            entity = self._model.get_entity(sr)
            if entity:
                ordered.append((sr, entity))

        groups = group_entities([e for _sr, e in ordered], self._app_index())
        row_of = {id(e): sr for sr, e in ordered}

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
            parts.sort(key=lambda e: -int(e.get("size_bytes", 0) or 0))
            rows = [row_of.get(id(e), -1) for e in parts]
            solo = parts[0] if len(parts) == 1 else None
            if solo is not None:
                key = f"row:{rows[0]}"
                name = solo.get("name", "")
                meta = _entity_contains_text(solo)
                risk = normalize_risk(solo.get("risk", "Review"))
                size_bytes = int(solo.get("size_bytes", 0) or 0)
            else:
                key = "group:" + (group.get("owner") or "").lower()
                header = self._group_header_entity(group, len(parts))
                name = header["name"]
                meta = _entity_contains_text(header)
                risk = header["risk"]
                size_bytes = header["size_bytes"]
            things.append({
                "key": key,
                "name": name,
                "meta": meta,
                "risk": risk,
                "size_bytes": size_bytes,
                "parts": parts,
                "rows": rows,
                "group": None if solo is not None else group,
                "armed": sum(1 for r in rows
                             if r >= 0 and self._model.is_checked(r)),
                "kept": sum(1 for e in parts
                            if _entity_actionability(e) == "kept"),
            })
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
            "entity_type": root.get("entity_type", "application"),
            "entity_type_label": tr("{n} items in this app", n=total),
            "group_locations": group_locations(group),
            "is_group": True,
            **{key: representative.get(key, "none" if key == "ai_status" else "")
               for key in ("ai_status", "ai_explanation", "ai_error", "ai_language", "ai_model")},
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

    def _rebuild_entity_rows(self):
        """Repopulate the left pane, reusing pooled row widgets."""
        things = self._things()
        visible = self._proxy.rowCount()
        total_things = len(things)
        if total_things > self._ROW_RENDER_CAP:
            things = things[:self._ROW_RENDER_CAP]
        self._things_by_key = {t["key"]: t for t in things}
        shown = len(things)
        if total_things > shown:
            self._list_count_lbl.setText(tr(
                "// showing {shown:,} of {total:,} — search or filter to narrow",
                shown=shown, total=total_things))
        else:
            self._list_count_lbl.setText(
                tr("// {n:,} visible", n=shown) if shown == visible
                else tr("// {shown:,} rows · {total:,} items",
                        shown=shown, total=visible))

        if not things:
            for row in self._row_pool:
                row.setVisible(False)
            self._list_empty_lbl.setVisible(True)
            self._selected_thing_key = ""
            self._selected_path = ""
            self._rebuild_parts()
            self._refresh_select_all_label()
            self._update_footer()
            return

        self._list_empty_lbl.setVisible(False)
        self._populate_rows(things)

        if self._selected_thing_key not in self._things_by_key:
            self._select_thing(things[0]["key"])
        else:
            self._rebuild_parts()
        self._refresh_select_all_label()
        self._update_footer()

    def _populate_rows(self, things: list):
        """Bind or build one row per thing, then hide the unused tail.

        Split out so the caller can suspend layout updates around exactly this
        loop and nothing else — the selection and footer work that follows
        needs a live layout.
        """
        for idx, thing in enumerate(things):
            if idx < len(self._row_pool):
                row = self._row_pool[idx]
                row.bind(thing)
                row.setVisible(True)
            else:
                row = ThingRow(thing)
                row.clicked.connect(self._select_thing)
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
        for j in range(len(things), len(self._row_pool)):
            self._row_pool[j].setVisible(False)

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
            thing["armed"] = sum(1 for r in thing["rows"]
                                 if r >= 0 and self._model.is_checked(r))
            row.refresh_armed()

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
        paths = [e.get("path", "") for e in thing["parts"]]
        if self._selected_path not in paths:
            self._selected_path = ""
            self._inspect_parent(thing)
        else:
            entity = next((e for e in thing["parts"]
                           if e.get("path", "") == self._selected_path), None)
            if entity is not None:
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
                if r >= 0 and _entity_actionability(e)
                not in ("protected", "kept")}
        if rows:
            self._model.set_checked_rows(rows, True)

    def _arm_path(self, path: str, checked: bool):
        """Tick the entity the inspector is showing."""
        for row in range(self._model.rowCount()):
            entity = self._model.get_entity(row)
            if entity and entity.get("path", "") == path:
                self._apply_check(row, checked)
                return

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
        for row in range(self._model.rowCount()):
            entity = self._model.get_entity(row)
            if entity and is_kept(entity.get("path", "")):
                self._apply_check(row, False)
        self._rebuild_entity_rows()
        for row in range(self._model.rowCount()):
            entity = self._model.get_entity(row)
            if entity and entity.get("path", "") == path:
                self._show_detail_sidebar(entity, keep_trail=True)
                break

    def _sync_row_selection(self):
        for path, row in self._row_widgets.items():
            row.set_selected(path == self._selected_path
                             and bool(self._selected_path))

    def _sync_row_check_states(self):
        # Called on theme change: restyle each visible row and re-tint its
        # badge, which Badge only does when explicitly asked.
        for path, row in self._row_widgets.items():
            row.set_checked(self._model.is_checked(row.source_row()))
            row.set_selected(path == self._selected_path
                             and bool(self._selected_path))
            row._risk_badge.refresh_style()
        for row in self._row_pool:
            row._risk_badge.refresh_style()
            row._apply_style()

    def update_entity(self, entity: dict):
        """Update a single entity in-place without resetting filters/checks."""
        if self._session_context is not None:
            entity = dict(entity, _session_context=self._session_context)
        row_idx = self._model.update_entity_by_path(entity)
        if row_idx < 0:
            return
        path = entity.get("path", "")
        row = self._row_widgets.get(path)
        if row:
            checked = self._model.is_checked(row_idx)
            row.bind(row_idx, entity, checked)
            row.set_selected(path == self._selected_path and bool(self._selected_path))
        if path and _path_key(path) == _path_key(self._inspected_path):
            if self._review_rows:
                pass    # the project's own answer; it is shown on the way back
            elif self._detail_widget._current_entity.get("is_group"):
                self._inspect_parent()
            else:
                self._show_detail_sidebar(entity, keep_trail=True)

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
        self._selected_path = entity.get("path", "")
        self._sync_row_selection()
        self._show_detail_sidebar(entity)

    def _set_checked_state(self, source_row: int, checked: bool):
        self._apply_check(source_row, checked)

    def _apply_check(self, source_row: int, checked: bool):
        if source_row < 0:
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
        from app.themes.theme_manager import theme_signaller
        theme_signaller().theme_changed.connect(self._on_theme_changed)

        # Initial state check
        self._update_for_current_state()

    def _on_theme_changed(self, _key: str = ""):
        try:
            notice = getattr(self, "_partial_notice", None)
            if notice is not None:
                notice.apply_style()
            if hasattr(self, "_overview_view") and self._overview_view is not None:
                self._overview_view._apply_panel_colors()
                if hasattr(self._overview_view, "_donut"):
                    self._overview_view._donut.update()
            if hasattr(self, "_category_view") and self._category_view is not None:
                cv = self._category_view
                # The category heading bakes its hue into a stylesheet too.
                if getattr(cv, "category", ""):
                    cv._apply_title_color()
                if hasattr(cv, "_detail_widget") and cv._detail_widget is not None:
                    cv._detail_widget._apply_block_styles()
                    # Built with the palette that was live at construction, so
                    # without this the Ask AI button kept the old theme's
                    # accent and border after a switch.
                    btn = getattr(cv._detail_widget, "_ai_ask_btn", None)
                    if btn is not None:
                        btn.setStyleSheet(ask_ai_button_qss())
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
        self._main_layout.addWidget(self._partial_notice)

        # Results an older classifier made, which could not be migrated, can
        # be browsed but not cleaned from. Said here, before a cleanup is
        # attempted, rather than only when the gate refuses one.
        self._outdated_notice = QFrame()
        self._outdated_notice.setObjectName("PanelAlt")
        _on_row = QHBoxLayout(self._outdated_notice)
        _on_row.setContentsMargins(22, 7, 22, 7)
        _on_row.setSpacing(10)
        _on_row.addWidget(Badge(tr("SCAN AGAIN"), "partial_halted"),
                          alignment=Qt.AlignVCenter)
        self._outdated_text = QLabel("")
        self._outdated_text.setObjectName("Dim")
        self._outdated_text.setWordWrap(True)
        _on_row.addWidget(self._outdated_text, stretch=1, alignment=Qt.AlignVCenter)
        self._outdated_notice.setVisible(False)
        self._main_layout.addWidget(self._outdated_notice)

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
        self._category_view.rescan_requested.connect(self.navigate_to_analyze)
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
        ss.skipped_entries_updated.connect(self._on_skipped_updated)
        ss.ui_refresh.connect(self._on_ui_refresh)
        ss.ai_finding_updated.connect(self._on_ai_finding_updated)
        ss.scan_phase_changed.connect(self._on_phase_changed)
        ss.scan_halted.connect(self._on_scan_halted)
        ss.entity_progress.connect(self._on_entity_progress)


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
        elif has_entities or phase in ("ai_classification", "complete"):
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
                    self._loading_view.set_phase("error", "No semantic entities were created")
                return
            self._last_category_data = None
            self._refresh_dashboard()
            if self._current_view != "category":
                self._show_dashboard()
        except Exception as e:
            self._loading_view.set_phase("error", f"Storage map could not be rendered: {e}")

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
        path = entity.get("path", "")
        if path:
            self._category_view.select_by_path(path)

    def _show_category(self, category: str):
        entities, total = self._get_entities_for_category(category)
        cap = self._ENTITY_CAP
        cap_notice = f"Showing {cap:,} of {total:,} — use Analyze for the full list." if total > cap else ""
        self._category_view.set_category(category, entities, cap_notice=cap_notice)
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
            entity = item.to_dict() if hasattr(item, "to_dict") else dict(item)
        except Exception:
            return
        cat_norm = canonical_category(entity.get("category"))
        if cat_norm != self._current_category:
            return
        self._category_view.update_entity(entity)
        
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
    _ENTITY_CAP = 5_000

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

    def set_scan_state(self, scan_state):
        """Connect to shared scan state."""
        self._scan_state = scan_state
        self._category_view.set_scan_state(scan_state)
        self._connect_signals()
        if scan_state and scan_state.has_entities:
            self._last_category_data = None
            self._update_for_current_state()
