"""What cleanups took out of a scan after it was saved.

A scan is written once, when it completes, and a cleanup only corrects the rows
in memory. Recycling a folder moves its files one by one and leaves the folder,
so after a restart the folder was found on disk and showed the size it had had
before. Every cleanup is on record file by file, so what it took can be taken
out of the scan again each time that is opened. The saved scan stays as it was
recorded.
"""
from __future__ import annotations

import os


def is_back(path: str, size: int, cleaned_at: float) -> bool:
    """Whether the file cleaned then is there again, restored from the Recycle Bin.

    That keeps its size and the dates it had. A cache writes new files under old
    names; those differ, and the file the scan measured is still gone.
    """
    try:
        info = os.lstat(path)
    except (OSError, ValueError):
        return False
    return info.st_size == size and max(
        info.st_mtime, getattr(info, "st_birthtime", info.st_ctime)) < cleaned_at


def cleaned_since(session_id: str, saved_at: float) -> dict[str, int]:
    """{path: bytes} that cleanups of this scan removed after *saved_at*.

    Reads the disk once per file, so not for the UI thread.
    """
    from app.state.session_store import load_cleanup_detail, load_cleanup_records
    taken: dict[str, int] = {}
    if not session_id or not saved_at:
        return taken
    for record in load_cleanup_records():
        # Written when the cleanup had ended, so nothing it took is newer.
        at = (record.get("created_at_ns") or 0) / 1e9 or record.get("timestamp") or 0
        if record.get("session_id") != session_id or at <= saved_at:
            continue
        if record.get("mode") == "uninstall":
            continue            # see uninstalled_since()
        outcomes = load_cleanup_detail(record).get("outcomes")
        if not isinstance(outcomes, dict):
            continue
        sizes = outcomes.get("bytes_by_path")
        sizes = sizes if isinstance(sizes, dict) else {}
        for path in outcomes.get("succeeded") or ():
            if not isinstance(path, str) or path in taken:
                continue
            size = sizes.get(path, 0)
            size = size if isinstance(size, int) else 0
            if not is_back(path, size, at):
                taken[path] = size
    return taken


def not_under(folders: list[str], paths: dict[str, int]) -> dict[str, int]:
    """*paths* without those at or below one of *folders*."""
    def norm(path):
        return path.replace("\\", "/").rstrip("/").lower()
    starts = tuple(norm(folder) + "/" for folder in folders)
    return {path: size for path, size in paths.items()
            if not (norm(path) + "/").startswith(starts)} if starts else paths


def uninstalled_since(saved_at: float) -> list[dict]:
    """Programs seen to be uninstalled after *saved_at*, oldest first, as
    ``{"path", "at", "left"}`` with what is in the folder now.

    From every scan, not only the one on screen then: a program is gone from
    older results too, and must not be counted again when those are opened. One
    that has been installed again is left out.
    """
    from app.services.program_check import Left, measure
    from app.services.uninstall_lookup import find_uninstaller, read_now
    from app.state.session_store import load_cleanup_records
    rows = {}
    for record in load_cleanup_records():
        at = (record.get("created_at_ns") or 0) / 1e9 or record.get("timestamp") or 0
        if record.get("mode") != "uninstall" or not saved_at or at <= saved_at:
            continue
        for item in record.get("items") or ():
            path = item.get("path") if isinstance(item, dict) else ""
            if isinstance(path, str) and path:
                rows.setdefault(path.replace("\\", "/").rstrip("/").lower(), (at, path, item))
    if not rows:
        return []
    entries = read_now()
    found = []
    for at, path, item in sorted(rows.values(), key=lambda row: row[0]):
        match = find_uninstaller(path, "", entries)
        own = item.get("own_uninstaller")
        if match.entry or match.inside or (own and os.path.exists(own)):
            continue
        left = measure(path)
        if left is None:        # its drive is away: what was there then
            left = Left(*(item.get("left") or ()))
        found.append({"path": path, "at": at, "left": left})
    return found
