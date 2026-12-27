"""Which folders got larger between two scans of the same place.

A folder with rows of its own inside counts with them: what its rows are split
into can differ from scan to scan, what is in it can't. Growth is said once, at
the innermost folder that explains it.
"""
from __future__ import annotations

from typing import NamedTuple

LEAST = 50 * 1024 * 1024        # smaller growth is everyday noise
_OWN_ROW = "duplicate_group"    # lists files that belong to other rows


class Grown(NamedTuple):
    path: str
    name: str
    bytes: int
    new: bool       # not there at the earlier scan


def _key(path: str) -> str:
    return path.replace("\\", "/").lower().rstrip("/")


def _sizes(entities: list[dict]) -> dict[str, tuple[int, str, str]]:
    """{key: (bytes with everything inside, path, name)}. Several rows can share
    a path: a folder and the loose files in it."""
    rows: dict[str, list] = {}
    for e in entities:
        if e.get("entity_type") != _OWN_ROW and e.get("path"):
            rows.setdefault(_key(e["path"]), []).append(e)
    return {key: (sum(e.get("size_bytes") or 0 for e in group)
                  + max(e.get("contained_bytes") or 0 for e in group),
                  group[0]["path"], group[0].get("name") or group[0]["path"])
            for key, group in rows.items()}


def _roots(scan: dict) -> set[str]:
    return set(map(_key, scan.get("scan_roots") or [scan.get("target") or ""])) - {""}


def comparable(earlier: dict, later: dict) -> set[str]:
    """The places both scans walked, when both are finished and *earlier* is the
    older one. "All drives" can be fewer drives the next time."""
    if not (earlier.get("status") == later.get("status") == "completed"
            and earlier.get("session_id") != later.get("session_id")
            and (earlier.get("start_time") or 0) < (later.get("start_time") or 0)
            and earlier.get("scan_mode") == later.get("scan_mode")
            and _key(earlier.get("target") or "") == _key(later.get("target") or "")):
        return set()
    return _roots(earlier) & _roots(later)


def grown(earlier: list[dict], later: list[dict], least: int = LEAST) -> list[Grown]:
    """The folders of *later* that grew by at least *least* bytes, most first."""
    before, now = _sizes(earlier), _sizes(later)

    def around(key):
        while key := key.rpartition("/")[0]:
            if key in now:
                return key
        return None

    growth = {key: size - before[key][0] for key, (size, *_ ) in now.items() if key in before}
    # A row that is new can also be a folder that was there without a row. It
    # did not grow by more than the folder around it did.
    for key in sorted(now.keys() - before.keys(), key=lambda k: k.count("/")):
        outer = around(key)
        growth[key] = now[key][0] if outer is None else min(now[key][0], growth[outer])
    left, found = dict(growth), []
    for key in sorted(now, key=lambda k: -k.count("/")):
        if left[key] >= least:
            size, path, name = now[key]
            found.append(Grown(path, name, left[key], key not in before))
            explained = growth[key]
        else:
            # Too little to name here; it stays part of the folder around it.
            explained = growth[key] - left[key]
        outer = around(key)
        if outer is not None:
            left[outer] -= explained
    return sorted(found, key=lambda g: (-g.bytes, g.path))


class Growth(NamedTuple):
    earlier: float          # when the scans started
    later: float
    folders: list[Grown]


def since_the_scan_before(session_id: str) -> Growth | None:
    """What grew up to the saved scan *session_id*, or None when there is no
    earlier scan of the same place. Reads two saved scans, so not for the UI
    thread; it does so in small steps, or the window would stall all the same."""
    from app.state.session_store import load_history, load_scan_rows
    later = load_scan_rows(session_id)
    if later is None or later.get("status") != "completed":
        return None
    older = [r for r in load_history()
             if comparable({**r, "scan_roots": later.get("scan_roots")}, later)]
    for record in sorted(older, key=lambda r: -(r.get("start_time") or 0)):
        earlier = load_scan_rows(record.get("session_id", ""))
        roots = comparable(earlier, later) if earlier else None
        if not roots:
            continue

        def inside(rows):
            return [e for e in rows if any(
                (key := _key(e.get("path") or "")) == root or key.startswith(root + "/")
                for root in roots)]
        return Growth(earlier["start_time"], later["start_time"],
                      grown(inside(earlier["entities"]), inside(later["entities"])))
    return None
