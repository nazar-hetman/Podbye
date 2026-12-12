"""Shared restrictions for analysis and execution.

Classifications are descriptive. Only an independently verified individual
temporary file is eligible for the default selection. Nothing read from a
project, the environment or saved results authorizes cleanup.
"""
from __future__ import annotations

import csv
import hashlib
import json
import os
import stat
import time

from app.services import file_stamp

TEMP_MIN_AGE_SECONDS = 7 * 24 * 60 * 60
_HEADER_DENY = (b"PK", b"\xd0\xcf\x11\xe0", b"%PDF", b"SQLite format 3",
                b"7z\xbc\xaf\x27\x1c", b"Rar!")
_SECRETS = {".git", ".hg", ".svn", ".ssh", ".env", "id_rsa", "id_ed25519"}
_PRIVATE_EXTS = {".pem", ".key", ".pfx", ".p12", ".kdbx"}
_SYSTEM = {"windows", "system32", "syswow64", "winsxs", "programdata",
           "recovery", "boot", "$windows.~bt", "$windows.~ws", "msocache",
           "perflogs", "$recycle.bin", "system volume information", "config.msi"}
_PROFILES = {"chrome", "chrome beta", "chrome sxs", "chrome dev", "chromium",
             "edge", "edge dev", "edge beta", "edge sxs", "yandexbrowser",
             "brave-browser-beta", "brave-browser-nightly",
             "brave", "brave-browser", "vivaldi", "firefox", "opera", "opera stable",
             "opera gx stable"}
_CREDENTIALS = {"identities", "crypto", "protect", "vault", "credentials",
                "credential", "systemcertificates"}
_SOURCE = {".ts", ".tsx", ".js", ".jsx", ".py", ".cpp", ".cs", ".go", ".rs", ".php"}
_DATA = {".db", ".sqlite", ".sqlite3", ".dump", ".bak", ".snap"}
PROJECT_FILES = {
    "pubspec.yaml", "package.json", "pnpm-lock.yaml", "yarn.lock", "package-lock.json",
    "pyproject.toml", "requirements.txt", "poetry.lock", "pdm.lock",
    "cargo.toml", "cargo.lock", "go.mod", "go.sum", "pom.xml",
    "build.gradle", "settings.gradle", "composer.json", "gemfile",
    "makefile", "cmakelists.txt", "vite.config.js", "vite.config.ts",
    "next.config.js", "nuxt.config.ts", "tsconfig.json", "pnpm-workspace.yaml",
    "npm-shrinkwrap.json", "uv.lock", "pyvenv.cfg",
}
PROJECT_EXTS = {".sln", ".csproj", ".vcxproj", ".xcodeproj"}
_DEPENDENCY_MARKERS = PROJECT_FILES | {"patches"}
_DEPENDENCIES = {"packages": "dep_nuget", "node_modules": "dep_node", ".venv": "dep_venv"}
_MAX_MANIFEST = 1 << 20

# Shared with the semantic grouping passes and raw scan policy.
IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".gif", ".bmp", ".tiff", ".raw",
               ".svg", ".webp", ".heic", ".heif", ".cr2", ".nef", ".arw",
               ".dng", ".rw2", ".orf", ".pef", ".xmp", ".psd", ".ai"}
VIDEO_EXTS = {".mp4", ".mkv", ".mov", ".avi", ".wmv", ".flv", ".webm",
               ".m4v", ".ts", ".mts", ".m2ts", ".vob", ".mpg", ".mpeg"}
AUDIO_EXTS = {".mp3", ".wav", ".flac", ".aac", ".ogg", ".wma", ".m4a",
               ".opus", ".alac", ".aiff"}
CREATIVE_PROJECT_EXTS = {".prproj", ".aep", ".aet", ".drp", ".blend", ".psd",
                 ".ai", ".xd", ".sketch", ".fig", ".afdesign", ".afphoto"}
DOC_EXTS = {".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx",
             ".txt", ".md", ".csv", ".rtf", ".odt", ".ods", ".epub"}
ARCHIVE_EXTS = {".zip", ".rar", ".7z", ".tar", ".gz", ".iso", ".bz2", ".xz",
                 ".tgz", ".tar.gz", ".tar.bz2", ".tar.xz", ".cab"}
USER_CONTENT_EXTS = frozenset(
    DOC_EXTS | IMAGE_EXTS | VIDEO_EXTS | AUDIO_EXTS | ARCHIVE_EXTS
    | CREATIVE_PROJECT_EXTS
    | {".sav", ".vcf", ".ics", ".epub", ".mobi", ".odt", ".ods", ".odp",
       ".rtf", ".heic", ".heif", ".tif", ".cr2", ".nef", ".arw", ".dng",
       ".sql", ".kdbx", ".pst", ".ost", ".img"})


def _parts(path: str) -> list[str]:
    return path.replace("\\", "/").lower().rstrip("/").split("/")


def blocked_reason(path: str) -> str:
    """Path-only vetoes, including individual entries of a selected folder."""
    parts = _parts(path)
    names = set(parts)
    if _SYSTEM & names or "inetcache" in names:
        return "system"
    if "appdata" in names:
        if names & {"packages", "local settings"}:
            return "system"
        if names & _CREDENTIALS:
            return "secret_or_vcs"
    if names & _SECRETS or any(p.startswith(".env.") for p in parts):
        return "secret_or_vcs"
    leaf = parts[-1].removesuffix(".tmp")
    if leaf in _SECRETS or os.path.splitext(leaf)[1] in _PRIVATE_EXTS:
        return "secret_or_vcs"
    if names & {"crashdumps", "d3dscache", "dxcache", "glcache", "nvcache"}:
        return "disabled"
    if names & _PROFILES and (names & {"user data", "profiles", "opera stable",
                                      "opera gx stable"}):
        return "disabled"
    return ""


def is_project_content(path: str) -> bool:
    parts = _parts(path)
    if "__snapshots__" in parts:
        return True
    if "packages" not in parts:
        return False
    name = parts[-1]
    return (name in PROJECT_FILES or os.path.splitext(name)[1] in _SOURCE | PROJECT_EXTS
            or "src" in parts[parts.index("packages") + 1:])


def content_issue(path: str, user_exts: frozenset = USER_CONTENT_EXTS) -> str:
    parts = _parts(path)
    name = parts[-1]
    ext = os.path.splitext(name)[1]
    if is_project_content(path):
        return "project_content"
    if (name in PROJECT_FILES or ext in PROJECT_EXTS or ext in user_exts
            or ext in _SOURCE or ext in _DATA):
        return "user_content"
    return ""


def _known_local_appdata() -> str:
    if os.name != "nt":
        return ""
    from win32com.shell import shell, shellcon
    try:
        return shell.SHGetFolderPath(0, shellcon.CSIDL_LOCAL_APPDATA, 0, 0)
    except Exception:
        return ""


def temp_root() -> str:
    """A redirected TEMP never widens the trusted Windows known folder."""
    local = _known_local_appdata()
    supplied = os.environ.get("LOCALAPPDATA", "")
    if not local or not supplied or not os.path.isabs(supplied):
        return ""
    try:
        if (file_stamp.path_issue(local) or file_stamp.path_issue(supplied)
                or not os.path.samefile(local, supplied)):
            return ""
        root = os.path.join(local, "Temp")
        if file_stamp.path_issue(root) or not os.path.isdir(root):
            return ""
        profile = os.environ.get("USERPROFILE", "")
        if profile and os.path.samefile(root, profile):
            return ""
        return os.path.realpath(root, strict=True)
    except OSError:
        return ""


def _under(path: str, root: str) -> bool:
    return bool(root) and os.path.normcase(path).startswith(os.path.normcase(root) + os.sep)


def is_temp_path(path: str) -> bool:
    # The known folder is always named Temp. Avoid opening a chain of
    # unrelated ancestors for every file in a non-Temp selection.
    if "temp" not in _parts(path):
        return False
    try:
        root = temp_root()
        full = os.path.realpath(path, strict=True)
        return os.path.normcase(full) == os.path.normcase(root) or _under(full, root)
    except OSError:
        return False


def now_seconds() -> float:
    return time.time()


def _project_issue(parent: str, cache: dict) -> str:
    """Reuse a negative directory listing only while its metadata is unchanged.

    Each ancestor is checked independently. Creating a project marker in a
    grandparent need not change the immediate parent of the temporary file.
    """
    try:
        while True:
            info = os.stat(parent, follow_symlinks=False)
            stamp = (info.st_dev, info.st_ino, info.st_mtime_ns)
            if cache.get(parent) != stamp:
                with os.scandir(parent) as entries:
                    for item in entries:
                        name = item.name.lower()
                        if (name in PROJECT_FILES or name in {".git", ".hg", ".svn"}
                                or os.path.splitext(name)[1] in PROJECT_EXTS):
                            return "project_content"
                cache[parent] = stamp
            upper = os.path.dirname(parent)
            if upper == parent:
                return ""
            parent = upper
    except OSError:
        return "unreadable"


_UNCHECKED = object()


class TempPolicy:
    """Single detection phase. S1 and S2 construct fresh checks per call."""

    def __init__(self, *, now=None, projects=None, cloud_roots=_UNCHECKED):
        self.now = now_seconds() if now is None else now
        self._root = None
        self._projects = {} if projects is None else projects
        self._cloud = cloud_roots

    @property
    def root(self) -> str:
        if self._root is None:
            self._root = temp_root()
        return self._root

    def issue(self, path: str) -> str:
        from app.services import cloud_detector, keep_list

        name = os.path.basename(path).lower()
        reason = blocked_reason(path)
        if reason:
            return reason
        if (not name.endswith(".tmp") or name.startswith(("~", ".~"))
                or name.endswith((".part.tmp", ".partial.tmp", ".crdownload.tmp"))):
            return "temp_unverified"
        if reason := content_issue(name[:-4]):
            return reason
        if not self.root:
            return "temp_root"
        issue = file_stamp.path_issue(path)
        if issue:
            return issue
        try:
            full = os.path.realpath(path, strict=True)
            if not _under(full, self.root):
                return "temp_root"
            if reason := blocked_reason(full):
                return reason
            if reason := keep_list.cleanup_settings_issue("recycle", profile="temp_file"):
                return reason
            if keep_list.is_kept(full):
                return "kept"
            if self._cloud is _UNCHECKED:
                # A failed probe is also a result for this detection phase.
                self._cloud = None
                self._cloud = cloud_detector.detect_cloud_roots()
            if self._cloud is None:
                return "sync_unknown"
            if cloud_detector.is_cloud_path(full, self._cloud):
                return "sync_confirm"
        except OSError:
            return "sync_unknown"
        if reason := _project_issue(os.path.dirname(full), self._projects):
            return reason
        relative = set(_parts(os.path.relpath(full, self.root)))
        if relative & {"appdata", "node_modules", "user data", "profiles", "packages",
                       "downloads", "attachments", "cache", "code cache", "gpucache"}:
            return "temp_unverified"
        try:
            info = os.stat(full, follow_symlinks=False)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                return "temp_unverified"
            birth = getattr(info, "st_birthtime", 0)
            if not birth or birth <= 0 or info.st_mtime <= 0:
                return "time_unknown"
            if self.now - max(birth, info.st_mtime) < TEMP_MIN_AGE_SECONDS:
                return "recent"
            header, failure = file_stamp.temp_header(full)
            if failure:
                return failure
            if len(header) < 16 or header.startswith(_HEADER_DENY):
                return "temp_unverified"
        except OSError:
            return "unreadable"
        return ""


def temp_issue(path: str, *, now=None, projects=None, cloud_roots=_UNCHECKED) -> str:
    return TempPolicy(now=now, projects=projects, cloud_roots=cloud_roots).issue(path)


def guard_finding(finding, policy=None) -> None:
    """Stamp raw rows as the scanner sees them; never infer Safe from name."""
    issue = blocked_reason(finding.path)
    if issue or finding.cloud_only or finding.risk == "Protected":
        finding.risk = "Protected"
        finding.policy_code = issue or ("placeholder" if finding.cloud_only else "system")
        finding.risk_reason = "system-critical or protected path"
        return
    code = content_issue(finding.path)
    if finding.is_dir and is_temp_path(finding.path):
        finding.risk = "Protected"
        finding.policy_code = "temp_root"
        finding.risk_reason = "Review this item before cleanup."
        return
    if not finding.is_dir and finding.name.lower().endswith(".tmp"):
        code = (policy or TempPolicy()).issue(finding.path)
        if not code and finding.scan_token:
            finding.risk = "Safe"
            finding.rule_id = "temp_file"
            finding.policy_code = "verified_temp"
            finding.risk_reason = "Verified temporary file"
            return
        if code in {"sync_unknown", "kept", "disabled", "busy", "link", "unreadable",
                    "case_sensitive", "placeholder", "unsupported_volume"}:
            finding.risk = "Protected"
    if finding.risk in {"Safe", "Optional"}:
        finding.risk = "Review"
        finding.risk_reason = "Review this item before cleanup."
    elif finding.risk == "Protected":
        finding.risk_reason = "system-critical or protected path"
    finding.policy_code = code or "unproven"


def _guard(path, risk, code, rule, cloud, entity_type):
    blocked = blocked_reason(path)
    if blocked or risk == "Protected":
        return "Protected", blocked or code or "system"
    if cloud:
        return "Review", "sync_confirm"
    if entity_type == "duplicate_group":
        return "Review", code or "unproven"
    if risk == "Safe" and code == "verified_temp" and rule == "temp_file":
        return risk, code
    if risk == "Optional" and code == "verified_project_cache" and rule == "project_cache":
        return risk, code
    if risk == "Optional" and code == "dependency" and rule in _DEPENDENCIES.values():
        return risk, code
    return "Review", code or content_issue(path) or "unproven"


def guard_row(row: dict) -> None:
    """Pure final display restriction. Execution always revalidates the file."""
    risk, code = _guard(row.get("path", ""), row.get("risk"), row.get("policy_code"),
                        row.get("rule_id"), row.get("cloud_sync_provider"), row.get("entity_type"))
    if row.get("risk") != risk:
        row["reclaimable_bytes"] = 0
    row.update(risk=risk, policy_code=code)
    if risk == "Protected":
        row["actionability"] = "protected"


def guard_entity(entity) -> None:
    entity.risk, entity.policy_code = _guard(
        entity.path, entity.risk, entity.policy_code, entity.rule_id,
        entity.cloud_sync_provider, entity.entity_type)


def _read_metadata(path: str) -> str:
    """Bounded, data-only manifest access. Never import a package or resolve a pointer."""
    if file_stamp.path_issue(path):
        raise ValueError("Unverified metadata path")
    with open(path, "rb") as stream:
        data = stream.read(_MAX_MANIFEST + 1)
    if len(data) > _MAX_MANIFEST:
        raise ValueError("Oversize manifest")
    return data.decode("utf-8-sig")


def _node_files(files: dict[str, str]) -> bool:
    """Every package, including nested packages, must have its own manifest."""
    verified = set()
    for relative in files:
        components = relative.split("/")
        start = 0
        while True:
            if components[start] == ".bin":
                if len(components) != start + 2 or os.path.splitext(relative)[1] not in {"", ".cmd", ".ps1"}:
                    return False
                break
            if components[start] == ".package-lock.json":
                if (len(components) != start + 1
                        or not isinstance(json.loads(_read_metadata(files[relative])), dict)):
                    return False
                break
            end = start + (2 if components[start].startswith("@") else 1)
            if len(components) <= end:
                return False
            manifest = "/".join(components[:end] + ["package.json"])
            if manifest not in verified:
                if manifest not in files or not isinstance(json.loads(_read_metadata(files[manifest])), dict):
                    return False
                verified.add(manifest)
            if components[end] != "node_modules":
                break
            start = end + 1
            if start >= len(components):
                return False
    return bool(verified)


def _python_files(files: dict[str, str]) -> bool:
    """Only interpreter scaffolding and files listed by installed distributions."""
    import io
    import posixpath

    if "pyvenv.cfg" not in files:
        return False
    known = {"pyvenv.cfg", ".gitignore", "scripts/activate", "scripts/activate.bat",
             "scripts/deactivate.bat", "scripts/activate.ps1", "scripts/python.exe",
             "scripts/pythonw.exe"}
    site = "lib/site-packages/"
    for name, path in files.items():
        if not name.startswith(site) or not name.endswith(".dist-info/record"):
            continue
        for row in csv.reader(io.StringIO(_read_metadata(path)), strict=True):
            if row:
                entry = posixpath.normpath(site + row[0].replace("\\", "/").lower())
                if entry.startswith((site, "scripts/", "share/")):
                    known.add(entry)
    return files.keys() <= known


def dependency_stamp(root: str) -> str:
    """Bind a dependency verdict to the evidence outside the selected tree.

    In-tree manifests are part of the regular scan. A sibling lockfile,
    project or patches directory must not silently change between phases.
    Include filenames to distinguish missing evidence from a replacement.
    """
    name = os.path.basename(root).lower()
    if name not in _DEPENDENCIES:
        return ""
    parent = os.path.dirname(root)
    if file_stamp.path_issue(parent):
        return ""
    try:
        with os.scandir(parent) as listing:
            markers = sorted(entry.path for entry in listing
                             if entry.name.lower() in _DEPENDENCY_MARKERS
                             or entry.name.lower().endswith(".sln"))
        if not markers:
            return ""
        digest = hashlib.sha256()
        for marker in markers:
            token = file_stamp.file_token(marker)
            if not token:
                return ""
            digest.update(token)
        return digest.hexdigest()
    except OSError:
        return ""


def dependency_issue(row: dict, profile: str) -> str:
    if profile not in _DEPENDENCIES.values():
        return ""
    root = row.get("path", "")
    if (not row.get("dependency_stamp")
            or _DEPENDENCIES.get(os.path.basename(root).lower()) != profile):
        return "incomplete_scope"
    return "" if dependency_stamp(root) == row["dependency_stamp"] else "changed"


def dependency_verdict(root: str, children: list) -> tuple[str, str]:
    """Return (rule, reason) for a complete dependency tree from the scan."""
    name = os.path.basename(root).lower()
    rule = _DEPENDENCIES.get(name)
    if not rule:
        return "", ""
    files = {}
    for item in children:
        if not item.scan_token:
            return "", "incomplete_scope"
        if item.is_dir:
            continue
        relative = os.path.relpath(item.path, root).replace("\\", "/").lower()
        if relative.startswith("../") or relative in files:
            return "", "incomplete_scope"
        files[relative] = item.path
    if not files:
        return "", "unproven"
    try:
        parent = os.path.dirname(root)
        if file_stamp.path_issue(parent):
            return "", "unreadable"
        with os.scandir(parent) as listing:
            siblings = {entry.name.lower(): entry.path for entry in listing}
        if "patches" in siblings:
            return "", "modified_dependency"
        for rel, path in files.items():
            leaf = rel.rsplit("/", 1)[-1]
            if "__snapshots__" in rel.split("/"):
                return "", "project_content"
            if leaf.endswith(".egg-link") or leaf.startswith("__editable__") or "patches" in rel.split("/"):
                return "", "modified_dependency"
            if leaf == "direct_url.json":
                url = json.loads(_read_metadata(path))
                if url.get("dir_info", {}).get("editable") is True:
                    return "", "modified_dependency"
            if os.path.splitext(leaf)[1] in _DATA:
                return "", "user_content"
        if name == "node_modules":
            locks = {"package-lock.json", "npm-shrinkwrap.json", "pnpm-lock.yaml", "yarn.lock"}
            if not _node_files(files):
                return "", "user_content" if any(content_issue(p) for p in files.values()) else "unproven"
            if "package.json" not in siblings or not locks.intersection(siblings):
                return "", "unproven"
            manifest = json.loads(_read_metadata(siblings["package.json"]))
            for lock in locks.intersection(siblings):
                data = _read_metadata(siblings[lock])
                if not data.strip() or (lock.endswith(".json") and not isinstance(json.loads(data), dict)):
                    return "", "unproven"
            valid = isinstance(manifest, dict)
        elif name == ".venv":
            markers = {"requirements.txt", "poetry.lock", "uv.lock"}.intersection(siblings)
            valid = bool(markers) and all(_read_metadata(siblings[m]).strip() for m in markers)
            valid = valid and _python_files(files)
        else:
            if "pnpm-workspace.yaml" in siblings or "package.json" in siblings:
                return "", "project_content"
            groups = {rel.split("/")[0] for rel in files}
            valid = (any(s.endswith(".sln") and not file_stamp.path_issue(p)
                         for s, p in siblings.items())
                     and all("/" in rel and not content_issue(p) for rel, p in files.items())
                     and all(f"{group}/{group}.nupkg" in files for group in groups))
    except (OSError, ValueError, TypeError, AttributeError, RecursionError, csv.Error):
        return "", "unproven"
    return (rule, "dependency") if valid else ("", "unproven")
