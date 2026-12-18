"""Where Podbye itself lives — so it never offers to clean itself up.

Podbye stores its settings, scan sessions, logs and AI cache under
``%APPDATA%\\Podbye``. On a full C:/ scan those classify like anybody else's
data: ``logs`` reads as a log folder and ``cache`` as a cache folder, both Safe,
both recycle-able. Nothing stopped Podbye from proposing to delete its own
session store — the file holding the very results being displayed — while it was
running.

Two roots are recognised: the directory Podbye runs from, and its data directory.
"""
from __future__ import annotations

import os
import sys
from functools import lru_cache
from pathlib import Path


def _norm(path) -> str:
    return str(path).replace("\\", "/").rstrip("/").lower()


# A self root has to be a folder that belongs to Podbye alone. A portable build
# run straight out of C:/Users/<u>/Downloads would otherwise nominate Downloads
# as "Podbye's install directory" and protect the entire folder from cleanup.
_TOO_BROAD_NAMES = {
    "downloads", "download", "desktop", "documents", "my documents",
    "pictures", "videos", "music", "temp", "tmp", "users", "home",
    "program files", "program files (x86)", "programdata", "appdata",
    "local", "locallow", "roaming", "programs", "bin", "src", "app",
}


def _is_usable_root(norm: str) -> bool:
    """Reject drive roots and shared dump folders — see _TOO_BROAD_NAMES."""
    parts = [p for p in norm.split("/") if p]
    if len(parts) < 2:                      # "c:" — a whole drive
        return False
    return parts[-1] not in _TOO_BROAD_NAMES


def install_dir() -> str:
    """The directory Podbye runs from: the frozen exe's folder, or the source tree."""
    return _resolved_install_dir(bool(getattr(sys, "frozen", False)), sys.executable)


@lru_cache(maxsize=4)
def _resolved_install_dir(frozen: bool, executable: str) -> str:
    # Resolving a path asks the file system; cleanup asks this for every file.
    if frozen:
        return _norm(Path(executable).resolve().parent)
    # app/services/self_paths.py → <project root>
    return _norm(Path(__file__).resolve().parents[2])


def data_dir() -> str:
    """%APPDATA%/Podbye — config.json and the scan session store."""
    appdata = os.environ.get("APPDATA", "")
    if appdata:
        return _norm(Path(appdata) / "Podbye")
    return _norm(Path.home() / ".config" / "podbye")


def cache_root() -> str:
    """%LOCALAPPDATA%/Podbye — the AI explanation cache.

    Podbye's data is split across both AppData roots, and only the Roaming one
    used to be protected. The AI cache therefore classified like anybody else's
    cache folder — Safe, recycle-able — so a full C:/ scan could offer to delete
    Podbye's own data while Podbye was running.
    """
    local = os.environ.get("LOCALAPPDATA", "")
    if local:
        return _norm(Path(local) / "Podbye")
    return _norm(Path.home() / ".cache" / "podbye")


def data_dirs() -> tuple[str, ...]:
    """Every root that holds Podbye's data rather than its program files."""
    return tuple(d for d in (data_dir(), cache_root()) if d)


def self_roots() -> tuple[str, ...]:
    """Normalised, de-duplicated roots that belong to Podbye.

    Computed per call rather than cached at import: the tests move APPDATA, and
    a frozen build resolves sys.executable only once it is actually frozen.
    """
    roots: list[str] = []
    for candidate in (install_dir(), data_dir(), cache_root()):
        if candidate and _is_usable_root(candidate) and candidate not in roots:
            roots.append(candidate)
    return tuple(roots)


def is_self_path(path: str) -> bool:
    """True when *path* is one of Podbye's own roots, or sits inside one."""
    if not path:
        return False
    norm = _norm(path)
    return any(norm == r or norm.startswith(r + "/") for r in self_roots())
