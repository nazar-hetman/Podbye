"""An explicit, short-lived inspection. No saved finding is a cleanup grant."""
from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path
import os
import json
import re
import struct
import threading
import time
import uuid

import psutil

from app.services import cleanup_policy, file_stamp, project_git
from app.services.cloud_detector import cloud_matches
from app.services.keep_list import cleanup_settings_issue, is_kept
from app.services.workers import cleanup_revision

PROFILE = "project_cache"
VERIFIED = "verified_project_cache"
BOUNDARIES = {".git", ".hg", ".svn", "pyvenv.cfg", "conda-meta", ".venv", "venv",
              "site-packages", "dist-packages", "__pypackages__", ".tox", ".nox",
              "node_modules", "vendor", "dist", "build", ".dart_tool"}
MARKERS = cleanup_policy.PROJECT_FILES | {"pubspec.yaml", "setup.py", "setup.cfg"}
PYC = re.compile(r"(.+)\.cpython-([0-9]{2,3}t?)(?:\.opt-[12]|-pytest-[\d.]+)?\.pyc")
TEST = re.compile(r"[a-f0-9]{32}\.cache\.dill\.track\.dill")
MAX_ENTRIES = 100_000


def rules():
    from app.services.entity_detector import _RULES
    data = _RULES["project_cache"]
    if data["version"] != 1:
        raise ValueError("disabled")
    return data


def cache_path(path):
    """Reserve supported cache shapes even when reached through another row."""
    name = "/" + str(path).replace("\\", "/").casefold().strip("/") + "/"
    return any(key in name for key in ("/__pycache__/", "/build/test_cache/build/",
                                       "/.dart_tool/flutter_build/",
                                       "/build/app/intermediates/merged_native_libs/"))


def is_project_row(row):
    return bool(row and (row.get("rule_id") == PROFILE or row.get("entity_type") == PROFILE
                         or row.get("policy_code") == VERIFIED or "inspection_id" in row))


def _token(path):
    result = file_stamp.file_token(str(path))
    if not result:
        raise ValueError("unreadable")
    return result


def _metadata(path):
    before = _token(path)
    with path.open("rb") as stream:
        data = stream.read(1_048_577)
    if len(data) > 1_048_576 or _token(path) != before:
        raise ValueError("changed")
    if path.name == "requirements.txt" and data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16")
    return data.decode("utf-8-sig")


def _check(path, roots):
    from app.services.cleanup_engine import _protection_reason
    name = str(path)
    issue = (cleanup_policy.blocked_reason(name) or file_stamp.path_issue(name)
             or _protection_reason(name, recursive=False))
    if issue:
        raise ValueError(issue)
    if is_kept(name):
        raise ValueError("kept")
    if roots is None or cloud_matches(name, roots) or cleanup_policy.is_temp_path(name):
        raise ValueError("cache_location")
    if len(name.encode("utf-16-le")) >= 520:
        raise ValueError("unreadable")


def _activity(root):
    """No launch of WSL or project tools. An ambiguous owner vetoes action."""
    project_arg = re.compile(re.escape(str(root).casefold()) + r"""(?=$|[\\/"'\s])""")
    try:
        names = {"python.exe", "pythonw.exe", "pytest.exe", "py.test.exe", "dart.exe", "dartaotruntime.exe",
                 "flutter.exe", "gradle.exe", "java.exe"}
        for proc in psutil.process_iter(["name"]):
            name = (proc.info["name"] or "").casefold()
            if name in {"vmmemwsl", "vmmem", "wslhost.exe", "wsl.exe"}:
                return "wsl_unknown"
            if proc.pid == os.getpid() or (
                    name not in names and not re.fullmatch(r"py(?:w|thonw?3(?:\.\d+t?)?)?\.exe", name)):
                continue
            try:
                argv = proc.cmdline()
                if not argv:
                    return "owner_unknown"
                args = " ".join(argv).casefold().replace("/", "\\")
                if name == "dart.exe" and "language-server" in argv:
                    continue
                cwd = Path(proc.cwd())
                if not cwd.is_absolute():
                    return "owner_unknown"
                if cwd.is_relative_to(root) or project_arg.search(args):
                    return "busy"
                pytest = name in {"pytest.exe", "py.test.exe"} or any(
                    Path(arg).name.casefold() in {"pytest", "pytest.exe", "pytest.py", "py.test"}
                    for arg in argv[1:])
                # A test runner can discover all projects below its working directory.
                for arg in argv[1:]:
                    value = arg.partition("=")[2] if arg.startswith("-") else arg
                    if not value:
                        continue
                    target = Path(os.path.normpath(cwd / value))
                    if target.is_relative_to(root):
                        return "busy"
                    if pytest and root.is_relative_to(target):
                        return "owner_unknown"
                if pytest and root.is_relative_to(cwd):
                    return "owner_unknown"
            except psutil.NoSuchProcess:
                continue
    except (psutil.Error, OSError):
        return "owner_unknown"
    return ""


@dataclass(frozen=True)
class Entry:
    path: Path
    token: bytes
    size: int
    source: Path | None = None
    original: bytes | None = None

    @property
    def selectable(self):
        return self.original is not None


@dataclass(frozen=True)
class Group:
    kind: str
    folder: Path
    entries: tuple[Entry, ...] = ()
    reason: str = ""
    total: int | None = None

    @property
    def files(self):
        return tuple(e for e in self.entries if e.selectable) if not self.reason else ()

    def row(self, inspection_id):
        names = [str(e.path) for e in self.files]
        return dict(path=str(self.folder), name=self.folder.name, entity_type=PROFILE,
                    category="Dev Artifacts", risk="Optional", policy_code=VERIFIED,
                    rule_id=PROFILE, inspection_id=inspection_id, size_bytes=sum(e.size for e in self.files),
                    removable_file_paths=names, cleanup_selected_paths=names.copy(), is_dir=False)


def _boundary(root, folder):
    if not folder.is_relative_to(root) or folder == root:
        raise ValueError("project_content")
    parent = folder.parent
    while parent != root:
        with os.scandir(parent) as listing:
            if any(_nested_marker(f.name.casefold()) for f in listing):
                raise ValueError("project_content")
        parent = parent.parent


def _nested_marker(name):
    return (name in {".git", ".svn", ".hg", "conda-meta"} or name in MARKERS
            or os.path.splitext(name)[1] in cleanup_policy.PROJECT_EXTS)


class _Budget:
    def __init__(self):
        self.remaining = MAX_ENTRIES

    def consume(self):
        self.remaining -= 1
        if self.remaining < 0:
            raise ValueError("incomplete_scope")


def _entries(folder, kind, roots, keepers, stop, budget=None):
    result = []
    python = kind == "python"
    if python:
        with os.scandir(folder.parent) as listing:
            sources = set()
            for i, f in enumerate(listing):
                if stop() or i >= MAX_ENTRIES:
                    raise ValueError("incomplete_scope")
                if f.name.endswith(".py"):
                    sources.add(f.name)
    with os.scandir(folder) as listing:
        for f in listing:
            if stop() or len(result) >= MAX_ENTRIES:
                raise ValueError("incomplete_scope")
            if budget is not None:
                budget.consume()
            path = Path(f.path)
            _check(path, roots)
            if not f.is_file(follow_symlinks=False) or os.path.normcase(f.path) in keepers:
                raise ValueError("project_content")
            token, header, size = file_stamp.cache_header(f.path)
            source = original = None
            if python:
                match = PYC.fullmatch(f.name)
                if not match or len(header) < 17 or header[2:4] != b"\r\n":
                    raise ValueError("unproven")
                stem, tag = match.groups()
                if tag == rules()["python"]["tag"] and "-pytest-" not in f.name and stem + ".py" in sources:
                    # CPython 3.12 timestamp-based pyc. Never unmarshal project data.
                    source = folder.parent / (stem + ".py")
                    original = _token(source)
                    info = source.stat()
                    flags, mtime, length = struct.unpack_from("<III", header, 4)
                    if (header[:4] != b"\xcb\r\r\n" or header[16] & 0x7f != ord("c")
                            or flags or not source.is_file() or original != _token(source)):
                        raise ValueError("unproven")
                    if mtime != int(info.st_mtime) or length != info.st_size:
                        original = None  # Recognizable but stale. Preserve it in the snapshot.
            else:
                kernel = rules()["flutter_tests"]["kernel"]
                if (not TEST.fullmatch(f.name) or size < 32
                        or header[:8] != b"\x90\xab\xcd\xef" + struct.pack(">I", kernel)
                        or not re.fullmatch(b"[a-f0-9]{10}", header[8:18])):
                    raise ValueError("unproven")
                original = token
            result.append(Entry(path, token, size, source, original))
    return tuple(sorted(result, key=lambda e: e.path.name))


def _walk(root, stop, budget, python=False):
    """Bounded traversal of one tree. Never follow a directory entry by name alone."""
    todo = [root]
    while todo:
        folder = todo.pop()
        if stop() or file_stamp.path_issue(str(folder)):
            raise ValueError("incomplete_scope")
        with os.scandir(folder) as listing:
            entries = []
            for entry in listing:
                budget.consume()
                if stop():
                    raise ValueError("incomplete_scope")
                entries.append(entry)
        names = {f.name.casefold() for f in entries}
        if names.intersection({"pyvenv.cfg", "conda-meta"}) or (
                folder != root and any(map(_nested_marker, names))):
            continue
        for f in entries:
            if (python and f.name.casefold() in BOUNDARIES) or f.is_symlink() or f.is_junction():
                continue
            if f.is_dir(follow_symlinks=False):
                if python and f.name == "__pycache__":
                    yield Path(f.path)
                else:
                    todo.append(Path(f.path))
            elif not python:
                yield f.stat(follow_symlinks=False).st_size


def _diagnostic(kind, location, stop, budget):
    try:
        return Group(kind, location, reason="diagnostic_only", total=sum(_walk(location, stop, budget)))
    except (ValueError, OSError) as exc:
        if stop() or budget.remaining < 0:
            raise
        return Group(kind, location, reason=_reason(exc))


def _flutter_verified(root, profile):
    try:
        config = json.loads(_metadata(root / ".dart_tool/package_config.json"))
        return (isinstance(config, dict) and config.get("generator") == "pub"
                and config.get("flutterVersion") == profile["flutter"]
                and config.get("generatorVersion") == profile["dart"]
                and _metadata(root / ".dart_tool/version").strip() == profile["flutter"]
                and _metadata(root / "pubspec.lock").strip()
                and any(p.get("name") == "flutter_test" for p in config.get("packages", ())))
    except (ValueError, OSError, AttributeError, TypeError):
        return False


def _groups(root, roots, keepers, stop):
    cfg = rules()
    budget = _Budget()
    for kind in ("python", "flutter_tests"):
        profile = cfg[kind]
        markers = [root / m for m in profile["markers"] if (root / m).is_file()]
        if not markers:
            continue
        if kind == "python":
            if not any(_metadata(m).strip() for m in markers):
                continue
            folders = _walk(root, stop, budget, python=True)
        else:
            if len(markers) != 2:
                continue
            spec = _metadata(root / "pubspec.yaml")
            if not re.search(r"(?m)^  flutter:\s*\n    sdk: flutter\s*$", spec):
                continue
            for name in ("flutter_build", "android_libs"):
                location = root / cfg[name]["directory"]
                if name == "android_libs" and not all(
                        any((root / (base + ext)).is_file() for ext in ("", ".kts"))
                        for base in ("android/settings.gradle", "android/app/build.gradle")):
                    continue
                if location.is_dir():
                    yield _diagnostic(name, location, stop, budget)
            location = root / profile["directory"]
            folders = [location] if location.is_dir() else []
            if folders and not _flutter_verified(root, profile):
                yield _diagnostic(kind, location, stop, budget)
                continue
        for folder in folders:
            try:
                _check(folder, roots)
                _boundary(root, folder)
                entries = _entries(folder, kind, roots, keepers, stop, budget)
                issue = "" if any(e.selectable for e in entries) else "unproven"
                if profile["action"] != "recycle":
                    issue = "diagnostic_only"
                yield Group(kind, folder, entries, issue, sum(e.size for e in entries))
            except (ValueError, OSError) as exc:
                if stop() or str(exc) == "incomplete_scope":
                    raise
                yield Group(kind, folder, reason=_reason(exc))


def _reason(exc):
    return str(exc) if isinstance(exc, ValueError) and re.fullmatch("[a-z_]+", str(exc)) else "unreadable"


def _markers(root):
    return {p: project_git.stamp(p) for p in
            (root / f for f in ("pyproject.toml", "requirements.txt", "pubspec.yaml", "pubspec.lock",
                                ".dart_tool/package_config.json", ".dart_tool/version",
                                "pyvenv.cfg", "conda-meta"))}


def inspect(root, current, keepers=(), stop=lambda: False):
    from app.services.cleanup_engine import _cloud_roots
    root = Path(os.path.abspath(root))
    rev = cleanup_revision()
    roots = _cloud_roots()
    _check(root, roots)
    before = _markers(root)
    if any(before[root / m] for m in ("pyvenv.cfg", "conda-meta")):
        raise ValueError("project_content")
    blockers = (cleanup_settings_issue("recycle", PROFILE) or file_stamp.elevation_issue()
                or _activity(root))
    retained = frozenset(os.path.normcase(os.path.abspath(p)) for p in keepers)
    groups = tuple(_groups(root, roots, retained, stop))
    paths = [e.path for g in groups for e in g.files]
    git, allowed = {}, set()
    if stop():
        raise ValueError("cancelled")
    if paths and not blockers:
        try:
            git, allowed = project_git.evidence(root, paths, stop)
        except ValueError:
            blockers = "git_unknown"
    if stop() or _markers(root) != before or not current() or rev != cleanup_revision():
        raise ValueError("changed")
    groups = tuple(replace(g, reason=blockers or "git_unknown")
                   if g.files and any(e.path not in allowed for e in g.files) else g for g in groups)
    return Inspection(root, groups, tuple(before.items()), tuple(git.items()), retained,
                      current, rev, uuid.uuid4().hex)


@dataclass(frozen=True)
class Inspection:
    root: Path
    groups: tuple
    markers: tuple
    git: tuple
    keepers: frozenset
    guard: object
    revision: int
    id: str

    def current(self):
        return self.guard() and self.revision == cleanup_revision()

    def items(self):
        return ((str(e.path), e.token) for group in self.groups for e in group.files)

    def prepare(self, paths, rows, stop):
        chosen = select(self, paths, rows)
        if not self.current() or _activity(self.root) or _markers(self.root) != dict(self.markers):
            raise ValueError("changed")
        from app.services.cleanup_engine import _cloud_roots
        roots = _cloud_roots()
        for group in chosen:
            _boundary(self.root, group.folder)
            if _entries(group.folder, group.kind, roots, self.keepers, stop) != group.entries:
                raise ValueError("changed")
        members = {e.path for g in chosen for e in g.files}
        git, allowed = project_git.evidence(self.root, members, stop)
        expected = dict(self.git)
        if allowed != members or any(p not in expected or expected[p] != t for p, t in git.items()):
            raise ValueError("git_unknown")
        return Plan(self, chosen, git)


def select(source, paths, rows):
    if not paths or not rows or len(paths) != len(set(paths)):
        raise ValueError("invalid_plan")
    available = {str(g.folder): g for g in source.groups if g.files}
    chosen = []
    for row in rows:
        group = available.pop(row.get("path"), None)
        if not group or any(row.get(k) != v for k, v in group.row(source.id).items()):
            raise ValueError("invalid_plan")
        chosen.append(group)
    if paths != [str(e.path) for g in chosen for e in g.files]:
        raise ValueError("invalid_plan")
    return tuple(chosen)


class Watch:
    """Watch one flat unit before listing it. Unexpected events stop the plan."""

    def __init__(self, folder):
        import win32file
        import win32event
        import pywintypes
        self.buffer = win32file.AllocateReadBuffer(65536)
        self.pending = pywintypes.OVERLAPPED()
        self.pending.hEvent = win32event.CreateEvent(None, True, False, None)
        self.handle = win32file.CreateFile(str(folder), 1, 7, None, 3,
                                           0x40000000 | 0x02000000 | 0x00200000, None)
        self.expected = set()
        try:
            self._arm()
        except Exception:
            self.handle.Close()
            raise

    def _arm(self):
        import win32file
        import win32event
        self.armed = False
        win32event.ResetEvent(self.pending.hEvent)
        win32file.ReadDirectoryChangesW(self.handle, self.buffer, False, 0x11F, self.pending)
        self.armed = True

    def check(self):
        import win32file
        import win32event
        while win32event.WaitForSingleObject(self.pending.hEvent, 0) != win32event.WAIT_TIMEOUT:
            size = win32file.GetOverlappedResult(self.handle, self.pending, False)
            if not size:
                raise ValueError("changed")
            events = win32file.FILE_NOTIFY_INFORMATION(self.buffer, size)
            self._arm()
            for action, name in events:
                if action not in (2, 4) or name not in self.expected:
                    raise ValueError("changed")
                self.expected.remove(name)

    def close(self):
        import win32file
        import win32event
        try:
            if self.armed:
                win32file.CancelIo(self.handle)
                win32event.WaitForSingleObject(self.pending.hEvent, win32event.INFINITE)
        finally:
            self.handle.Close()


class Plan:
    """Only S1 creates this object. Shared across the explicit selection, used once."""

    def __init__(self, source, groups, git):
        self.source, self.groups, self.git = source, groups, git
        self.members = {str(e.path): (g, e) for g in groups for e in g.files}
        self.claimed = threading.Lock()
        self.watch = None
        self.active = None
        self.next_poll = 0
        self.common = {p: s for p, s in git.items() if p.name != ".gitignore"}

    def claim(self, paths, rows):
        if (not self.claimed.acquire(False) or not self.source.current()
                or select(self.source, paths, rows) != self.groups):
            raise ValueError("invalid_plan")

    def close(self):
        if self.watch:
            watch, self.watch = self.watch, None
            watch.close()

    def check(self, path, roots, stop):
        group, entry = self.members[path]
        if group is not self.active:
            if self.watch:
                self.watch.check()
            self.close()
            _boundary(self.source.root, group.folder)
            self.watch = Watch(group.folder)
            if _entries(group.folder, group.kind, roots, self.source.keepers, stop) != group.entries:
                raise ValueError("changed")
            self.active = group
        if time.monotonic() >= self.next_poll:
            issue = _activity(self.source.root)
            if issue:
                raise ValueError(issue)
            self.next_poll = time.monotonic() + 0.5
        if (not self.source.current() or stop() or
                _markers(self.source.root) != dict(self.source.markers) or
                any(project_git.stamp(p) != t for p, t in self.common.items())):
            raise ValueError("changed")
        folder = entry.path.parent
        while True:
            p = folder / ".gitignore"
            if p not in self.git or project_git.stamp(p) != self.git[p]:
                raise ValueError("changed")
            if folder == self.source.root:
                break
            folder = folder.parent
        if entry.source and _token(entry.source) != entry.original:
            raise ValueError("changed")
        if file_stamp.cache_header(path)[0] != entry.token:
            raise ValueError("changed")
        self.watch.check()

    def receipt(self, path):
        self.watch.expected.add(os.path.basename(path))
