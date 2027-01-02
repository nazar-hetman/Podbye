"""English text Podbye wrote earlier, in the reader's language.

Scans, History and the scan log keep their sentences in English: the same scan
is opened again later, perhaps in another language, and the AI prompts and a few
rules read those words. Sentences with a template of their own are Reasons (see
reasons.py). Everything here was stored as finished text, so it is recognised by
its shape and written again at display time. That covers scans saved by earlier
versions as well.

A text that fits no template comes back as it is. Order matters: the first
template that fits is used, so the more exact one stands first.
"""
from __future__ import annotations

import os
import re
from functools import lru_cache

# ── names Podbye gives to findings ────────────────────────────────

NAMES = (
    "VS Code (extensions and settings)",
    "VS Code Insiders (extensions and settings)",
    "{app} (app data)",
    "{app} · code cache",
    "{browser} cache · {where}",
    "Cache for {app}",
    "Crash Dumps – {app}",
    "Crash Dumps",
    "Crash dumps",
    "Logs – {app}",
    "Installer ({name})",
    "Conda packages – {where}",
    "Python environment – {where}",
    "Loose media files in {folder}",
    "Loose documents in {folder}",
    "Loose archives in {folder}",
    "Loose database files in {folder}",
    "Loose AI model files in {folder}",
    "Loose logs and backups in {folder}",
    "Uncategorized files in {folder}",
    "Misc files in {folder} · {kinds}",
    "Misc files in {folder}",
    "Unrecognized folder · {kinds}",
    "Unrecognized folder",
    "{name} · mostly unrecognized file types",
    "{name} · {kinds}",
    "Game Saves — {games}",
    "Application Packages",
    "Thumbnail & icon cache",
    "Internet file cache",
    "DirectX shader cache",
    "pip download cache",
    "Yarn cache",
    "npm cache",
    "Installer cache",
    "NuGet package cache",
    "Maven repository",
    "Gradle cache",
    "Cargo registry cache",
    "Microsoft (Windows components)",
    "NVIDIA Update Cache",
    "npm Packages",
    "Python Env",
    "Python Packages",
    "Test Coverage",
    "Development Assets",
    "Windows Paging File",
    "Windows Swap File",
    "Windows Hibernation File",
)
# Only where the kind of finding says that Podbye added the word: a folder may
# well be called "Work Data" by its owner.
NAMES_BY_TYPE = {
    "browser_profile": ("{browser} Data",),
    "game_saves": ("{game} Saves",),
    "user_profile": ("{name} Profile",),
    "installer": ("{app} Installer",),
}

# ── explanations stored without a template ────────────────────────

REASONS = (
    # app/services/known_paths.py
    "Windows thumbnail and icon cache — rebuilt automatically the next time you browse folders",
    "Temporary internet files — regenerated as you browse",
    "Crash dumps kept for troubleshooting — safe to clear",
    "DirectX shader cache — rebuilt by games automatically",
    "Python package download cache — re-downloaded on demand",
    "Yarn package cache — restored by a reinstall",
    "npm package cache — restored by a reinstall",
    "Installer payloads Windows keeps to repair or modify programs — "
    "removing them means the installers are downloaded again if needed",
    "NuGet packages — restored on the next build",
    "Maven artifacts — re-downloaded on the next build",
    "Gradle build cache — rebuilt on the next build",
    "Rust crate cache — re-downloaded on the next build",
    "Windows-installed components such as Edge and Copilot — "
    "installed by Windows, not by you; removing them breaks OS features",
    # app/services/app_presence.py
    "Shared support folder — not tied to a single application",
    "{name} appears to be installed (found in {source}) — keep this data",
    "Could not confirm whether {name} is still installed — check before removing",
    # app/services/entity_detector.py
    "{name} — {root} rebuilds this from sources it still has. "
    "Verified by {evidence}; no build activity seen.",
    "{name} — removable, but these files are fetched again over the network "
    "when they are next needed. Verified by {evidence}.",
    "Compiled-code cache for {app}, one copy per version it has run ({n} kept, only the "
    "current one is used). {app2} rebuilds it on the next start — this is not browsing data.",
    "Save data for {game} · game not installed · created {date} · "
    "likely leftover if you no longer play it",
    "Save data for {game} · game not installed · likely leftover if you no longer play it",
    "Save data for {game} · game installed · created {date}",
    "Save data for {game} · game installed",
    "Save data for {n} game(s) · all owning games still installed",
    "Save data for {n} game(s) · none of the owning games were found in this scan",
    "Save data for {n} game(s) · {some} of {total} owning games still installed",
    "Save data for {game}",
    "Installed application — remove it through its own uninstaller, not by deleting the folder",
    "Installed application from registry: {publisher}",
    "Installed application from registry",
    "Installed application (Program Files)",
    "Likely database for {app}",
    "Known monolith distribution: {name}",
    "Contains {name} directory",
    "Browser profile path: {name}",
    "Sandboxed app data for {app}",
    "{platform} game installation",
    "Application support data path",
    "Podbye's own data — settings, scan history and cached AI answers",
    "Podbye itself — the app doing the cleaning",
    "Name suggests {kind}, but the contents were not read",
    "name suggested media, but the files did not confirm it",
    "Name-based classification",
    "Project/workspace folder name",
    "Development/test folder name",
    "Configuration/support folder name",
    "Generated development output",
    "Application configuration/support data",
    "Development project marker file",
    "Development project file",
    "Development project folder structure",
    "User profile root — review only",
    "Sandboxed application data — review only",
    "Virtual machine storage — review only",
    "Development environment — review only",
    "NVIDIA update/cache staging — review only",
    "NVIDIA update/cache staging folder",
    # app/models/finding.py, the "All files" mode
    "system-critical or protected path",
    "managed by Windows — its paging, swap or hibernation file; change it in Windows settings",
    "{category} — auto-regenerated",
    "{category} — may contain user data",
    "source code — user-written, verify before removing",
    "named like build output, but a single path cannot show it belongs to a project — "
    "review before removing",
    "installed Python package — an app or project may need it, and pip can put it back only "
    "from a list of what was installed; review before removing",
    "installed Java runtime or SDK — programs may need it; "
    "uninstall it rather than deleting its files",
    "Docker Desktop data — settings, build cache, and the disk holding images, containers "
    "and volumes; clean it up from Docker",
    "dev artifact — regenerated by build tools",
    "application files — verify they are no longer needed",
    "archive file — usually removable if no longer needed",
    "database or save file — may contain user data",
    "AI model or environment — safe to remove if not needed",
    "program library — used by an app, game, runtime or build; verify before removing",
    "system file — verify before removing",
    "unknown large file ({size})",
    "uncategorized item",
)

# ── why Windows or a check left something ─────────────────────────

ERRORS = (
    "Cleanup scope changed. Scan again.",
    "Cleanup ancestor changed",
    "A reparse point appeared in the cleanup scope.",
    "The cleanup path is now a link or marked Keep.",
    "A directory still contains unremoved items. Scan again.",
    "Outside the confirmed cleanup selection",
    "Recycling refused or aborted by Windows",
    "Windows did not confirm an item in the Recycle Bin",
    "No model configured",
)

# ── the scan log ──────────────────────────────────────────────────
#
# What a user can act on or is waiting for. The numbered passes of the grouping
# and its timings ("[smart] pass 3", "[perf]") stay as they are, for reports.

LOG = (
    "[scan] complete: {n} entities · findings explanations disabled",
    "[scan] duplicates: {n} entities",
    "[scan] starting recursive walk: {n} roots ({folders})",
    "[scan] starting recursive walk: {folder}",
    "[scan] symlinks/junctions: skipped (not followed)",
    "[scan] cross-volume descent: off (staying on the selected drive(s))",
    "[scan] cross-volume descent: on",
    "[scan] {n} items · {time}s · {rate}/s",
    "[dedup] {n} files share a size with another",
    "[dedup] done · {n} duplicate groups · {size} read · {time}s",
    "[dedup] stopped · {n} duplicate groups · {size} read · {time}s",
    "[dedup] skipped · {n} duplicate groups · {size} read · {time}s",
    "[dedup] drive_lost · {n} duplicate groups · {size} read · {time}s",
    "[dedup] failed · {n} duplicate groups · {size} read · {time}s",
    "[cloud] detected {app} sync root at {folder}",
    "[cloud] {n} entities in cloud-synced paths",
    "[cleanup] skipped: {name}: {reason}",
    "[scan] target: all fixed drives ({letters})",
    "[scan] target selected: {folder}",
    "[scan] no fixed drives detected — pick a folder instead",
    "[scan] still stopping the previous run",
    "[scan] stop requested",
    "[scan] {n} items scanned · {size} · {rate}/s",
    "[scan] complete · {n} items · {size} · {rate}/s · {time}s",
    "[scan] filesystem complete · starting entity grouping…",
    "[scan] stopped · partial results preserved",
    "[scan] complete: storage analysis complete · AI not started",
    "[scan] complete: storage analysis complete · AI cancelled before starting",
    "[scan] complete: analysis complete",
    "[scan] complete: no entities found",
    "[scan] stopped: analysis stopped by user",
    "[scan] stopped: Scan failed: {message} · partial results only",
    "[scan] entity_detection: grouping storage into semantic entities…",
    "[protected] {reason}: {n} item(s) skipped",
    "[smart] {n} semantic entities ready",
    "[smart] analysis complete · {n} entities",
    "[smart] stopped · {n} entities from a partial scan",
    "[smart] starting entity detection in background…",
    "[smart] Entity Detection complete · {n} entities · {percent}% coverage",
    "[smart] entity detection cancelled",
    "[smart] pipeline complete",
    "[history] re-run target: {folder}",
    "[resume] restored {n} findings · {size}",
    "[resume] continuing scan on {folder}",
    "[resume] per-file results were not saved; rescanning all selected roots",
    "[ai] AI classification in progress…",
    "[ai] AI classification finished · waiting for entity grouping...",
    "[ai] AI classification finished",
    "[ai] retrying {n} failed explanation(s)",
    "[ai] disabled · findings explanations off",
    "[ai] unavailable · no AI explainer configured",
    "[ai] enqueuing {n} entities for explanation",
    "[ai] enqueuing {n} findings for explanation",
    "[ai] queue started · {n} items · model: {model}",
    "[ai] queue finished — {n} explained, {failed} failed",
    "[ai] queue cancelled",
    "[ai] cancellation requested",
    "[ai] stopped · AI server offline · {n} item(s) not attempted",
    "[ai] waiting for another AI job to finish…",
    "[ai] gave up waiting for the AI slot — run AI again to retry",
    "[ai] cannot explain · no model selected",
    "[ai] settings changed · continuing with the current model",
    "[ai] analyzing {name}",
    "[ai] completed {name} in {time}s",
    "[ai] cached · {name}",
    "[cleanup] moving {n} item(s) → Recycle Bin...",
    "[cleanup] moving {n} item(s) → permanent delete...",
    "[cleanup] cancelled by user part-way through {name}",
    "[cleanup] cancelled by user",
    "[cleanup] stopped: the active scan changed",
    "[cleanup] stopped: unverified recycle outcome: {name}",
    "[cleanup] skipped (kept): {name}",
    "[cleanup] skipped (outside selection): {name}",
    "[cleanup] in use: {name} — still used by Windows or another app",
    "[cleanup] failed: {name} — {reason}",
    "[cleanup] kept on disk: {name}; Recycle Bin policy refused it. "
    "Permanent deletion requires separate approval.",
    "[uninstall] {name}: removed, {size} freed",
)

# Words that stand inside another text and are translated on their own.
SKIP_REASONS = (
    "Permission denied", "Locked by system", "Encrypted or unavailable",
    "Symbolic link / junction (skipped to prevent loops)",
    "Different drive / volume (not followed)",
    "Microsoft Store application storage", "Windows operating system files",
    "Windows restore and indexing data", "Windows upgrade staging files",
    "Windows upgrade workspace", "Installed 64-bit applications",
    "Installed 32-bit applications", "Shared application data",
    "Windows recovery partition data", "Boot configuration files",
    "Performance log files", "Microsoft Office installation cache",
    "Windows Installer temporary data", "Legacy user profile junction",
)
_TRANSLATED_PARTS = frozenset({"reason", "category"})

_FIELD = re.compile(r"\{(\w+)\}")
_NUMBER = r"[\d,]+"
# What entity_detector._content_descriptor can say; nothing else after a " · ".
KINDS = ("images", "videos", "audio", "documents", "archives", "installers", "programs",
         "AI models", "databases", "logs & backups", "code & config")
_KIND = "(?:" + "|".join(map(re.escape, KINDS)) + ")"
_VALUES = {"n": _NUMBER, "some": _NUMBER, "total": _NUMBER, "failed": _NUMBER,
           "percent": _NUMBER, "kinds": f"(?:mostly )?{_KIND}(?: and {_KIND})?"}


@lru_cache(maxsize=None)
def _shape(template: str) -> re.Pattern:
    """*template* as a pattern; its fields are groups of the same names."""
    parts, last = [], 0
    for field in _FIELD.finditer(template):
        parts.append(re.escape(template[last:field.start()]))
        parts.append(f"(?P<{field[1]}>{_VALUES.get(field[1], '.+?')})")
        last = field.end()
    parts.append(re.escape(template[last:]))
    return re.compile("".join(parts), re.DOTALL)


def _rewritten(text: str, templates) -> str | None:
    from app.i18n import tr
    for template in templates:
        # Most texts differ from most templates in their first letters.
        start = template.partition("{")[0]
        if not text.startswith(start):
            continue
        found = _shape(template).fullmatch(text)
        if found is None:
            continue
        values = {name: tr(value) if name in _TRANSLATED_PARTS else value
                  for name, value in found.groupdict().items()}
        return tr(template, **values)
    return None


def _in_english() -> bool:
    from app.i18n import get_language
    return get_language() == "English"


def reason_text(text: str) -> str:
    """An explanation that was stored without its template."""
    if not text or _in_english():
        return text
    return _rewritten(text, REASONS) or text


def error_text(text: str) -> str:
    """Why something was left in place, as the cleanup recorded it."""
    from app.i18n import tr
    if not text or _in_english():
        return text
    return tr(text)


def log_text(line: str) -> str:
    """One line of the scan log."""
    if not line.startswith("[") or _in_english():
        return line
    return _rewritten(line, LOG) or line


def _kinds(text: str) -> str:
    """What a folder holds: "mostly documents", "images and videos"."""
    from app.i18n import tr
    mostly = text.startswith("mostly ")
    first, _, second = text.removeprefix("mostly ").partition(" and ")
    if second:
        return tr("{first} and {second}", first=tr(first), second=tr(second))
    return tr("mostly {kinds}", kinds=tr(first)) if mostly else tr(first)


def name_text(name: str, path: str = "", entity_type: str = "") -> str:
    """The name of a finding. One that is its folder's or file's own is left alone."""
    if not name or _in_english():
        return name
    if os.path.basename(str(path).rstrip("/\\")).lower() == name.lower():
        return name
    for template in NAMES_BY_TYPE.get(entity_type, ()) + NAMES:
        found = _shape(template).fullmatch(name)
        if found is None:
            continue
        from app.i18n import tr
        values = found.groupdict()
        if "kinds" in values:
            values["kinds"] = _kinds(values["kinds"])
        return tr(template, **values)
    return name


def shown_name(entity: dict, default: str = "") -> str:
    """name_text() for an entity or a part of one."""
    return name_text(entity.get("name") or default, entity.get("path", ""),
                     entity.get("entity_type", ""))
