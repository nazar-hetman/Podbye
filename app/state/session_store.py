"""Session persistence — save/load/clear last_run.json and history.

Stores partial and complete analysis sessions so the app can resume
an interrupted run after restart.

Paths:
  %APPDATA%\\Podbye\\sessions\\last_run.json     — current/last session (resume)
  %APPDATA%\\Podbye\\sessions\\history.json      — lightweight history index
  %APPDATA%\\Podbye\\sessions\\session_{id}.json — full session data per entry
  %APPDATA%\\Podbye\\sessions\\later_{id}.json   — what was added after that scan
"""
from __future__ import annotations

import json
import logging
import os
import re
import tempfile
import time
import threading
import uuid
from pathlib import Path
from typing import Any

from app.models.ai_answers import counts_of

MAX_ANALYZE_HISTORY = 10
_CLEANUP_WRITE_LOCK = threading.Lock()
_log = logging.getLogger("podbye.sessions")
_last_failure = threading.local()       # each save runs on one thread


def report_save_failure(what: str, exc: BaseException) -> None:
    """Leave a trace of results that could not be saved.

    Saving stays best-effort and callers still get False. The packaged app has
    no console, so the reason also goes to the local diagnostics log (redacted,
    never sent anywhere).
    """
    _log.warning("[session] %s failed: %s", what, exc, exc_info=exc,
                 extra={"podbye_recorded": True})      # by the next line
    from app import diagnostics
    diagnostics.record_exception(type(exc), exc, exc.__traceback__, what)
    _last_failure.text = str(exc) or type(exc).__name__


def take_last_save_failure() -> str:
    """Why the latest save on this thread failed, once ("" if none since)."""
    text, _last_failure.text = getattr(_last_failure, "text", ""), ""
    return text

# Above this size a session is read with _read_skipping_findings() instead of
# json.load(). Sessions written before Podbye stopped persisting raw findings
# hold ~1.6M of them in one 1.7 GB array; parsing that allocates gigabytes and
# blocks for minutes. Anything under the threshold parses in well under a
# second, so the plain loader stays in charge of the common case.
_SKIP_FINDINGS_ABOVE_BYTES = 32 * 1024 * 1024

# Session files keep the outline of indent=2 (see _dumps_layout), so a
# top-level array closes on a line of exactly two spaces + "]". JSON escapes
# newlines inside strings, so this byte sequence can never occur in data.
_TOP_LEVEL_ARRAY_END = b"\n  ]"
_FINDINGS_KEY = b'"findings":'
# The keys written before "findings" are all scalars/small dicts. If we have not
# found the key within this much of the file, the layout is not what we expect.
_MAX_FINDINGS_KEY_OFFSET = 8 * 1024 * 1024
_READ_CHUNK = 8 * 1024 * 1024
_NEXT_ROW = re.compile(r"[\s,]*")


def _dumps_layout(data: Any) -> str:
    """JSON with the outline of ``indent=2`` but each element on one line.

    ``json.dump(indent=2)`` runs the pure-Python encoder, which took most of the
    time a finished scan held the window up. Here every top-level value, and
    every element of a top-level list, goes through the C encoder.

    The outline is a contract with beta.9 and earlier, not a matter of taste:
    their _read_skipping_findings finds the end of "findings" as the first
    newline + two spaces + "]" after its key. An element on its own line,
    indented four spaces, can't contain that, because a newline inside a text
    is written as \\n.
    """
    if not isinstance(data, dict) or not all(isinstance(k, str) for k in data):
        return json.dumps(data, indent=2, default=str)
    encode = json.JSONEncoder(separators=(",", ":"), default=str).encode
    lines = []
    for key, value in data.items():
        if isinstance(value, list) and value:
            body = ",\n    ".join(map(encode, value))
            lines.append(f"  {encode(key)}: [\n    {body}\n  ]")
        else:
            lines.append(f"  {encode(key)}: {encode(value)}")
    return "{\n" + ",\n".join(lines) + "\n}" if lines else "{}"


def _write_json_atomic(path: Path, data: Any, *, compact: bool = False) -> None:
    """Serialize *data* to *path* so readers only ever see a complete file.

    *compact* writes one line through the C encoder. ``json.dump`` with an
    indent runs the pure-Python encoder, which took 2.5 s on the UI thread for
    a 500,000-file cleanup record.

    Sessions are written from daemon threads and can be several hundred MB. A
    plain ``open(path, "w")`` truncates the previous file up front, so a crash,
    a power loss, or interpreter shutdown killing the daemon mid-``json.dump``
    leaves behind a half-written file. Every loader treats a JSONDecodeError as
    "no session", so that silently discards the user's resumable scan.

    Writing to a temp file in the same directory and then ``os.replace``-ing it
    over the target makes the swap atomic: the old session survives a failed
    write intact, and a partial write only ever orphans the temp file.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_name = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=str(path.parent),
            prefix=f".{path.name}.", suffix=".tmp", delete=False,
        ) as tmp:
            tmp_name = tmp.name
            if compact:
                tmp.write(json.dumps(data, separators=(",", ":"), default=str))
            else:
                tmp.write(_dumps_layout(data))
            tmp.flush()
            os.fsync(tmp.fileno())
        os.replace(tmp_name, path)
        tmp_name = None
    finally:
        if tmp_name:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass


def _sessions_dir() -> Path:
    appdata = os.environ.get("APPDATA", "")
    if appdata:
        return Path(appdata) / "Podbye" / "sessions"
    return Path.home() / ".config" / "podbye" / "sessions"


def sessions_dir() -> Path:
    """Public accessor for the session store location.

    Settings/About reports this path, and it must read the real value rather
    than restate a literal — About used to list two directories that no code
    had ever created.
    """
    return _sessions_dir()


def _last_run_path() -> Path:
    return _sessions_dir() / "last_run.json"


def _history_path() -> Path:
    return _sessions_dir() / "history.json"


def _summary_path() -> Path:
    return _sessions_dir() / "summary.json"


def _last_run_summary_path() -> Path:
    return _sessions_dir() / "last_run_summary.json"


def _session_file_path(session_id: str) -> Path:
    return _sessions_dir() / f"session_{session_id}.json"


def _later_path(session_id: str) -> Path:
    return _sessions_dir() / f"later_{session_id}.json"


def _cleanup_record_path(timestamp: int | str) -> Path:
    return _sessions_dir() / f"cleanup_{timestamp}.json"


# Per-file outcomes of a cleanup, one file per record. Kept in a subfolder so
# no "cleanup_*.json" glob (this version's or beta.7's) ever parses them.
# sweep_orphaned_files takes only temp files a crashed write left there.
_CLEANUP_DETAILS_DIR = "cleanup_details"


def _cleanup_details_path(record_id: str) -> Path:
    return _sessions_dir() / _CLEANUP_DETAILS_DIR / f"{record_id}.json"


# ── Crash-leftover sweep ─────────────────────────────────────────

# How long a stray file must sit untouched before the sweep will take it.
# Another Podbye instance may be writing right now; a live temp file is seconds
# old, and append_to_history writes session_<id>.json a moment before it adds
# the matching history record.
_STALE_AFTER_SECONDS = 60 * 60


def sweep_orphaned_files(now: float | None = None) -> tuple[int, int]:
    """Delete files in the sessions directory that nothing can ever reach.

    Returns ``(files_removed, bytes_reclaimed)``.

    Two kinds accumulate, neither covered by MAX_ANALYZE_HISTORY:

    * ``.<name>.<rand>.tmp`` — _write_json_atomic unlinks its temp file in a
      finally block, which does not run when the process is killed rather than
      raising. Measured on a real profile: 2.80 GB in two such files, one of
      them a 2.8 GB last_run.json left by a single kill.
    * ``session_<id>.json`` with no record in history.json — the index is what
      History reads and what pruning walks, so a file it does not name can
      never be opened, listed, or evicted. Measured: 839 MB in one file.

    Together that was 3.55 GB on a 6.9 GB sessions folder. Fresh files are
    always left alone, so a concurrent instance is never disturbed.

    Sessions the index *does* name are never deleted here — see
    compact_oversized_sessions() for the oversized ones.
    """
    now = time.time() if now is None else now
    sess_dir = _sessions_dir()
    if not sess_dir.is_dir():
        return 0, 0

    # None means "the index could not be trusted". load_history() reports a
    # corrupt or missing file as an empty list, which is indistinguishable from
    # a profile with no sessions — acting on that would delete every session
    # file the moment history.json got truncated. Temp files are unambiguous
    # garbage either way, so only the session sweep waits for a good index.
    known: set | None = None
    hist_path = _history_path()
    if hist_path.is_file():
        try:
            with open(hist_path, "r", encoding="utf-8") as fh:
                records = json.load(fh)
            if isinstance(records, list):
                known = {r.get("session_id", "") for r in records
                         if isinstance(r, dict)}
                # The last run can be opened too, listed or not.
                last_run = (load_session_summary() or {}).get("session_id", "")
        except (json.JSONDecodeError, OSError, ValueError):
            known = None

    removed = reclaimed = 0
    details_dir = sess_dir / _CLEANUP_DETAILS_DIR
    # Cleanup details are never swept: only a write's own leftover temp files.
    detail_temps = list(details_dir.iterdir()) if details_dir.is_dir() else []
    for entry in list(sess_dir.iterdir()) + detail_temps:
        try:
            if not entry.is_file():
                continue
            name = entry.name
            if name.endswith(".tmp") and name.startswith("."):
                pass
            elif entry.parent != sess_dir:
                continue
            elif name.startswith("session_") and name.endswith(".json"):
                if known is None:
                    continue
                if name[len("session_"):-len(".json")] in known:
                    continue
            elif name.startswith("later_") and name.endswith(".json"):
                if known is None or name[len("later_"):-len(".json")] in known | {last_run}:
                    continue
            else:
                continue
            stat = entry.stat()
            if now - stat.st_mtime < _STALE_AFTER_SECONDS:
                continue
            size = stat.st_size
            entry.unlink()
        except OSError:
            continue
        removed += 1
        reclaimed += size
    return removed, reclaimed


def compact_oversized_sessions(now: float | None = None) -> tuple[int, int]:
    """Rewrite retained session files whose findings array is already ignored.

    Returns ``(files_compacted, bytes_reclaimed)``.

    sweep_orphaned_files only takes files the index does *not* name, so a
    session listed in history.json is protected however large it is. Three
    files written before Podbye stopped persisting raw findings held 3.42 GB of
    a 3.44 GB folder that way, and they only drop off after MAX_ANALYZE_HISTORY
    further scans push them out of the index.

    Nothing is lost by rewriting them: _load_session_file already reads
    anything past _SKIP_FINDINGS_ABOVE_BYTES with _read_skipping_findings, so
    those findings are discarded on every read anyway. Compacting just stops
    paying disk for bytes the loader is contractually unable to return. The
    same threshold governs both, which keeps the invariant simple — if the
    loader would throw the findings away, they are not kept on disk.

    Files below the threshold are left alone: the win there is a fraction of a
    megabyte and would cost a full parse-and-rewrite of every session on every
    startup.
    """
    now = time.time() if now is None else now
    sess_dir = _sessions_dir()
    if not sess_dir.is_dir():
        return 0, 0

    compacted = reclaimed = 0
    for entry in sess_dir.iterdir():
        try:
            if not entry.is_file():
                continue
            name = entry.name
            if not (name == "last_run.json"
                    or (name.startswith("session_") and name.endswith(".json"))):
                continue
            stat = entry.stat()
            if stat.st_size <= _SKIP_FINDINGS_ABOVE_BYTES:
                continue
            # Another instance may be mid-scan writing this very session.
            if now - stat.st_mtime < _STALE_AFTER_SECONDS:
                continue

            data = _read_skipping_findings(entry)
            if data is None:
                # Unexpected layout. A full parse of a multi-gigabyte file is
                # exactly the freeze this whole path exists to avoid, so leave
                # it: the loader cannot read it either, and the index will
                # eventually evict it.
                continue
            data["findings"] = []
            data["findings_omitted"] = True
            data["entities"] = _strip_derived_fields(
                data.get("entities") or [], _DERIVED_ENTITY_KEYS)

            # Reading a multi-gigabyte file takes seconds, and a scan that
            # started meanwhile can checkpoint last_run.json in that window.
            # os.replace would swap in our older content over the newer save,
            # so re-check the file we actually read is still the one on disk.
            if entry.stat().st_mtime != stat.st_mtime:
                continue
            _write_json_atomic(entry, data)
            reclaimed += stat.st_size - entry.stat().st_size
        except (OSError, MemoryError, ValueError):
            continue
        compacted += 1
    return compacted, reclaimed


# ── Snapshot slimming ────────────────────────────────────────────

# Keys written into a session file that no reader ever reads back.
#
# Every load path goes restore_from_session() -> SmartEntity/Finding ->
# to_dict(), so display text is rebuilt from the model on the way to the
# screen. Persisting it too cost ~40% of a session file (`why` alone was
# 198 KB of a 2.2 MB snapshot) and actively hurt: `why`, `recommendation` and
# the *_label fields are user-facing prose frozen in whatever language the
# scan ran in, so a session reopened after a language switch rendered stale
# text. Dropping them makes reopened sessions follow the current language.
#
# Anything listed here MUST be derivable from the fields that survive — see
# SmartEntity.__post_init__ / its properties, and Finding.__post_init__.
_DERIVED_ENTITY_KEYS = frozenset({
    "category",           # property of entity_type + origin
    "is_dir", "is_entity",  # constants for every entity
    "size", "age",        # formatted from size_bytes / modified
    "source_rule",        # f"entity detection: {entity_type}"
    "why", "recommendation",
    "entity_type_label",  # ENTITY_TYPES lookup
    "actionability",      # property of entity_type + risk
    "confidence_label",   # property of confidence_score
    "last_access", "first_seen",  # formatted from accessed / modified
    "reclaimable_bytes",  # recomputed; the per-session total is stored instead
})

# Findings keep category/risk/source_rule: re-deriving those means re-running
# categorize() over up to _LARGE_SCAN_THRESHOLD findings on restore, which is
# real work, unlike the formatting below.
_DERIVED_FINDING_KEYS = frozenset({
    "size", "age",
    "why", "recommendation",
    "last_access", "first_seen",
    "reclaimable_bytes",
})


def _strip_derived_fields(items: list[dict], derived: frozenset) -> list[dict]:
    """Drop re-derivable and default-valued keys from serialized items.

    Empty strings and empty lists go too — every reader fetches these with a
    matching ``.get(key, "")`` / ``.get(key, [])`` default, and on a real scan
    most entities carry a dozen empty app-metadata fields at ~25 bytes of JSON
    each.
    """
    out = []
    for item in items:
        if not isinstance(item, dict):
            continue
        out.append({
            k: v for k, v in item.items()
            if k not in derived and v != "" and v != []
            and not (k == "ai_detailed" and not v)
        })
    return out


# ── Public API ───────────────────────────────────────────────────

def save_session(data: dict) -> bool:
    """Write session data to last_run.json. Returns True on success."""
    path = _last_run_path()
    try:
        data["saved_at"] = time.time()
        _write_json_atomic(path, data)
        summary = _build_last_run_summary(data)
        with _summary_lock:
            _save_last_run_summary(summary)
        return True
    except OSError as exc:
        report_save_failure("saving the scan", exc)
        return False


def _read_skipping_findings(path: Path) -> dict | None:
    """Parse a session file with its top-level "findings" array replaced by [].

    A full C:/ scan produced by an older build stores ~1.6M raw findings in a
    1.7 GB file. json.load() on that allocates gigabytes and blocks the caller
    for minutes — that is what froze the app when the user reopened a big scan.

    Nothing on screen needs the raw array: Findings renders entities, and new
    sessions no longer persist findings for a large scan at all. So the array is
    skipped at the byte level. We keep the (small) text before it, seek past the
    array without decoding a single entry, keep the text after it, and parse the
    result. Peak memory tracks the entities, not the file.

    Returns None when the file does not have the expected shape; the caller
    decides whether falling back to a full parse is affordable.
    """
    with open(path, "rb") as f:
        head = b""
        while True:
            chunk = f.read(_READ_CHUNK)
            if not chunk:
                return None
            head += chunk
            key_at = head.find(_FINDINGS_KEY)
            if key_at != -1:
                break
            if len(head) > _MAX_FINDINGS_KEY_OFFSET:
                return None

        before = head[:key_at]
        window = head[key_at + len(_FINDINGS_KEY):]

        # An empty array is written inline as "[]", so there is no multi-line
        # block to skip — and searching for a closing bracket would run on into
        # the next top-level array and corrupt the document.
        if window.lstrip()[:2] == b"[]":
            tail = window
        else:
            overlap = len(_TOP_LEVEL_ARRAY_END) - 1
            while True:
                end_at = window.find(_TOP_LEVEL_ARRAY_END)
                if end_at != -1:
                    # Drop the array body; keep "[]" plus everything after it.
                    tail = b" []" + window[end_at + len(_TOP_LEVEL_ARRAY_END):]
                    break
                chunk = f.read(_READ_CHUNK)
                if not chunk:
                    return None
                window = window[-overlap:] + chunk
        tail += f.read()

    try:
        data = json.loads((before + _FINDINGS_KEY + tail).decode("utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError):
        return None
    return data if isinstance(data, dict) else None


def _load_session_file(path: Path) -> dict | None:
    """Load a session snapshot from *path*, without freezing on legacy files."""
    if not path.exists():
        return None
    try:
        if path.stat().st_size > _SKIP_FINDINGS_ABOVE_BYTES:
            data = _read_skipping_findings(path)
            if data is not None:
                data["findings_omitted"] = True
                return data
            # Unexpected layout — every file this app writes matches the fast
            # path, so this is a last resort. A full parse is slow and hungry,
            # but callers run this off the UI thread behind BusyDialog, so it
            # costs the user time rather than a frozen window.
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            return data
    except (json.JSONDecodeError, OSError, MemoryError):
        pass
    return None


def load_scan_rows(session_id: str) -> dict | None:
    """A saved scan as it was recorded, without its files. None if unreadable.

    json.loads() lets no other thread run until it is done, 0.2 s for a scan of
    all drives. Here the rows are decoded one by one, so the window can go on.
    """
    try:
        data = _session_file_path(session_id).read_bytes() if session_id else b""
        rows = b""
        for name in (b"findings", b"entities"):
            found = re.search(rb'\n  "%s": \[(?=\r?\n)' % name, data)
            if found:
                end = data.index(_TOP_LEVEL_ARRAY_END, found.end())
                rows = data[found.end():end]
                data = data[:found.end()] + data[end:]
        scan = json.loads(data)
        text, decode = rows.decode("utf-8") if found else "", json.JSONDecoder().raw_decode
        at, scan["entities"] = 0, []
        while (at := _NEXT_ROW.match(text, at).end()) < len(text):
            row, at = decode(text, at)
            scan["entities"].append(row)
        return scan
    except (OSError, ValueError, TypeError, MemoryError):
        return None


def load_session() -> dict | None:
    """Load last_run.json. Returns dict or None if missing/corrupt."""
    return _as_it_is_now(_load_session_file(_last_run_path()))


def save_later_results(session_id: str, answers: list[dict], groups: list[dict] | None,
                       at: float, ai_counts: tuple | None = None) -> None:
    """Write what was learned about a saved scan since; see state/later_results.py.

    *ai_counts* go into the summary Home reads, while that is about this scan.
    """
    data = {"session_id": session_id, "saved_at": at, "answers": answers}
    if groups is not None:
        data["groups"] = _strip_derived_fields(groups, _DERIVED_ENTITY_KEYS)
    _write_json_atomic(_later_path(session_id), data, compact=True)
    if ai_counts is None:
        return
    with _summary_lock:
        summary = load_session_summary() or {}
        fields = _ai_fields(ai_counts)
        if summary.get("session_id") == session_id and any(
                summary.get(name) != value for name, value in fields.items()):
            _save_last_run_summary({**summary, **fields})


def _as_it_is_now(data: dict | None) -> dict | None:
    """*data*, a saved scan, with what was learned and what was cleaned since."""
    data = _with_later_results(data)
    if data:
        from app.state.cleaned_since import cleaned_since, not_under, uninstalled_since
        saved_at = data.get("results_at") or data.get("last_update") or 0
        data["uninstalled"] = uninstalled_since(saved_at)
        # A program's folder is measured as it is now, cleanups in it included.
        data["cleaned"] = not_under([row["path"] for row in data["uninstalled"]],
                                    cleaned_since(data.get("session_id", ""), saved_at))
    return data


def _with_later_results(data: dict | None) -> dict | None:
    """*data*, a saved scan, with what was added to it after it was saved.

    The file is also handed on as ``later``, so ScanState can check the stamps
    in it and keep adding to it.
    """
    session_id = (data or {}).get("session_id", "")
    if not session_id:
        return data
    try:
        with open(_later_path(session_id), "r", encoding="utf-8") as f:
            later = json.load(f)
    except (json.JSONDecodeError, OSError, ValueError):
        return data
    if not isinstance(later, dict) or later.get("session_id") != session_id:
        return data
    entities = data.get("entities") or []
    if isinstance(later.get("groups"), list):
        if later.get("saved_at", 0) > data.get("results_at", 0):
            entities = [e for e in entities if e.get("entity_type") != "duplicate_group"]
            data["entities"] = entities + later["groups"]
        else:
            del later["groups"]         # the scan was saved again after them
    answers = [row for row in later.get("answers") or []
               if isinstance(row, dict) and row.get("text")]
    if answers:
        from app.models.item_key import AMBIGUOUS, index_by_key
        index = index_by_key(data.get("findings") or [])
        index.update(index_by_key(data.get("entities") or []))
        for row in answers:
            item = index.get(row.get("key"))
            if item is None or item is AMBIGUOUS:
                continue
            if row.get("kind") == "detailed":
                item["ai_detailed"] = {"status": "ready", **{
                    name: row.get(name, "") for name in ("text", "model", "language", "advice")}}
            else:
                item.update(ai_status="ready", ai_explanation=row["text"], ai_error="",
                            ai_model=row.get("model", ""), ai_language=row.get("language", ""),
                            ai_advice=row.get("advice", ""),
                            ai_updated_at=row.get("updated_at", 0.0))
    data["later"] = later
    return data


def load_session_summary() -> dict | None:
    """Load lightweight last-run metadata without parsing large findings arrays."""
    summary_path = _last_run_summary_path()
    if summary_path.exists():
        try:
            with open(summary_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                return data
        except (json.JSONDecodeError, OSError):
            pass

    data = _load_session_prefix_summary(_last_run_path())
    if data:
        try:
            _save_last_run_summary(data)
        except OSError:
            pass
    return data


def clear_session() -> bool:
    """Delete last_run.json. Returns True on success."""
    path = _last_run_path()
    summary_path = _last_run_summary_path()
    try:
        if path.exists():
            path.unlink()
        if summary_path.exists():
            summary_path.unlink()
        return True
    except OSError:
        return False


def has_unfinished_session() -> bool:
    """Check if an unfinished (stopped/crashed) session exists."""
    data = load_session_summary()
    if not data:
        return False
    return data.get("status") in ("stopped", "running")


def _default_summary() -> dict:
    return {
        "total_recovered_bytes": 0,
        "cleanup_sessions": 0,
        "total_cleanup_items": 0,
        "total_scanned_bytes": 0,
        "analyze_sessions": 0,
        "total_analyzed_items": 0,
        "updated_at": 0.0,
    }


def _sum_reclaimable(items: list[dict]) -> int:
    total = 0
    for item in items or []:
        value = item.get("reclaimable_bytes", 0)
        if isinstance(value, (int, float)):
            total += int(value)
    return total


def load_summary() -> dict:
    """Load cumulative workstation summary stats."""
    path = _summary_path()
    if not path.exists():
        return _default_summary()
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            summary = _default_summary()
            summary.update(data)
            return summary
    except (json.JSONDecodeError, OSError):
        pass
    return _default_summary()


def _save_summary(summary: dict) -> None:
    summary["updated_at"] = time.time()
    _write_json_atomic(_summary_path(), summary)


# ── Snapshot builder ─────────────────────────────────────────────

def _build_history_record(data: dict) -> dict:
    """Extract a lightweight summary record for the history index."""
    risk_totals = data.get("risk_totals", {})
    entities = data.get("entities", [])
    findings = data.get("findings", [])
    entity_count = len(entities)
    finding_count = len(findings)
    display_count = entity_count if entity_count > 0 else finding_count
    reclaimable_bytes = data.get("total_reclaimable_bytes")
    if not isinstance(reclaimable_bytes, (int, float)):
        reclaimable_bytes = _sum_reclaimable(entities or findings)
    return {
        "session_id": data.get("session_id", ""),
        "target": data.get("target", ""),
        "scan_mode": data.get("scan_mode", "smart"),
        "status": data.get("status", ""),
        "start_time": data.get("start_time", 0.0),
        "saved_at": data.get("saved_at", time.time()),
        "scanned_count": data.get("scanned_count", 0),
        "display_count": display_count,
        "total_size": data.get("total_size", 0),
        "total_reclaimable_bytes": int(reclaimable_bytes or 0),
        "risk_totals": risk_totals,
        "category_totals": data.get("category_totals", {}),
        "classifier_version": int(data.get("classifier_version", 1) or 1),
        **({"file_checks": data["file_checks"]}
           if isinstance(data.get("file_checks"), bool) else {}),
    }


_AI_FIELDS = ("ai_ready_count", "ai_attempted_count", "ai_active_count")
# The summary is written by a finished scan and by what comes after it.
_summary_lock = threading.Lock()


def _ai_fields(counts) -> dict:
    return dict(zip(_AI_FIELDS, map(int, counts)))


def _build_last_run_summary(data: dict) -> dict:
    """Extract lightweight metadata for startup/Home rendering."""
    summary = _build_history_record(data)
    entities = data.get("entities", [])
    findings = data.get("findings", [])
    display_items = entities if entities else findings
    risk_totals = data.get("risk_totals", {}) or {}
    display_count = len(display_items)
    if display_count == 0 and isinstance(risk_totals, dict):
        display_count = sum(
            int(v or 0) for v in risk_totals.values()
            if isinstance(v, (int, float))
        )
    display_unit = "entities" if entities else ("files" if findings else "items")
    # Only items somebody asked about may appear in a denominator. Bulk AI is
    # off by default (ai_findings_enabled) and per-item "Ask AI" is the normal
    # path, so counting every finding invented a queue of work nobody had asked
    # for. The live counts also hold files that are no item of their own.
    ai_counts = data.get("ai_counts") or counts_of(display_items)
    summary.update({
        "last_update": data.get("last_update", 0.0),
        "saved_at": data.get("saved_at", time.time()),
        "has_entities": bool(entities),
        "display_count": display_count,
        "display_unit": display_unit,
        **_ai_fields(ai_counts),
    })
    return summary


def _save_last_run_summary(summary: dict) -> None:
    _write_json_atomic(_last_run_summary_path(), summary)


def _load_session_prefix_summary(path: Path) -> dict | None:
    """Recover top-level session metadata without loading giant arrays into memory."""
    if not path.exists():
        return None
    try:
        marker = '"findings":'
        marker_alt = '"entities":'
        buf = ""
        with open(path, "r", encoding="utf-8") as f:
            while len(buf) < 2_000_000:
                chunk = f.read(65_536)
                if not chunk:
                    break
                buf += chunk
                idx = buf.find(marker)
                if idx == -1:
                    idx = buf.find(marker_alt)
                if idx != -1:
                    prefix = buf[:idx]
                    lightweight_json = prefix.rstrip()
                    if not lightweight_json.endswith(","):
                        lightweight_json = lightweight_json.rstrip() + ","
                    lightweight_json += '\n  "findings": [],\n  "entities": []\n}'
                    data = json.loads(lightweight_json)
                    if isinstance(data, dict):
                        summary = _build_last_run_summary(data)
                        return summary
                    return None

        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            return _build_last_run_summary(data)
    except (json.JSONDecodeError, OSError, ValueError):
        pass
    return None


def append_to_history(data: dict) -> bool:
    """Append a completed session to the history index and save its full data."""
    try:
        sess_dir = _sessions_dir()
        sess_dir.mkdir(parents=True, exist_ok=True)
        session_id = data.get("session_id", "")
        if session_id:
            _write_json_atomic(_session_file_path(session_id), data)
        history = load_history()
        history = [r for r in history if r.get("session_id") != session_id]
        history.insert(0, _build_history_record(data))
        while len(history) > MAX_ANALYZE_HISTORY:
            old = history.pop()
            old_id = old.get("session_id", "")
            for old_path in (_session_file_path(old_id), _later_path(old_id)):
                try:
                    if old_path.exists():
                        old_path.unlink()
                except OSError:
                    pass
        _write_json_atomic(_history_path(), history)
        summary = load_summary()
        summary["analyze_sessions"] += 1
        summary["total_scanned_bytes"] += int(data.get("total_size", 0) or 0)
        analyzed_count = len(data.get("entities", [])) or len(data.get("findings", [])) or int(data.get("scanned_count", 0) or 0)
        summary["total_analyzed_items"] += int(analyzed_count)
        _save_summary(summary)
        return True
    except OSError as exc:
        report_save_failure("adding the scan to History", exc)
        return False


def load_history() -> list:
    """Load history index (newest first). Returns empty list if missing/corrupt."""
    path = _history_path()
    if not path.exists():
        return []
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, list):
            return data
    except (json.JSONDecodeError, OSError):
        pass
    return []


# The mode of a record about a program its own uninstaller removed.
UNINSTALL = "uninstall"


def new_cleanup_record_id() -> str:
    """An id for a cleanup record about to be written; see save_cleanup_record."""
    return f"{int(time.time())}_{uuid.uuid4().hex}"


def save_cleanup_record(session_id: str, items: list, result, mode: str, *,
                        record_id: str | None = None, follow_up_of: str = "",
                        cleaned_categories: list[dict] | None = None,
                        listed_apart_count: int = 0) -> bool:
    """Write a cleanup operation to its own cleanup_{timestamp}_{uuid}.json.

    Args:
        session_id: ID of the scan session that spawned the cleanup.
        items: list of dicts with path/name/size/risk/category fields.
        result: CleanupResult from cleanup_engine.
        mode: "recycle_bin", "permanent" or UNINSTALL.
        record_id: the id to write under, so a follow-up can name this record.
        follow_up_of: the record_id of the cleanup this one continues: a
            permanent deletion of items that run's Recycle Bin refused. It is
            its own History entry, but not another cleanup in the totals.
        cleaned_categories: Quick Cleanup's category counts and bytes from
            successful receipts. When supplied, selected items stay in details.
        listed_apart_count: files that stayed in a selected folder because an
            unselected row lists them. Such a run cleaned the folder in part.
    """
    ts = int(time.time())
    record_id = record_id or f"{ts}_{uuid.uuid4().hex}"
    # Keep the stored historical verdict in step with the classifier History
    # uses. A run that removed some files and then hit an error is partial,
    # rather than a total failure.
    from app.services.cleanup_result_classifier import assess_cleanup_counts
    succeeded_count = len(result.succeeded)
    in_use_count = len(getattr(result, "in_use", []))
    failed_count = len(result.failed)
    outcomes = {name: getattr(result, name, {}) if name in (
                    "skipped_not_recyclable", "bytes_by_path", "errors_by_path",
                    "error_codes_by_path") else list(getattr(result, name, []))
                for name in ("succeeded", "in_use", "failed", "skipped_protected",
                             "skipped_kept", "skipped_cloud", "skipped_not_recyclable",
                             "not_recycled", "unattempted", "unverified", "mismatched",
                             "retained_folders", "bytes_by_path", "errors_by_path",
                             "error_codes_by_path")}
    skip_counts = {f"{name}_count": len(outcomes[name]) for name in (
        "skipped_protected", "skipped_kept", "skipped_cloud", "skipped_not_recyclable")}
    skipped_count = sum(skip_counts.values())
    result_state = assess_cleanup_counts(
        succeeded_count=succeeded_count,
        in_use_count=in_use_count,
        failed_count=failed_count,
        skipped_count=skipped_count,
    ).state
    if succeeded_count and (skipped_count or listed_apart_count) and result_state == "success":
        result_state = "partial"
    if getattr(result, "cancelled", False):
        result_state = "partial" if succeeded_count else "cancelled"
    elif outcomes["unattempted"] and not failed_count:
        result_state = "partial" if succeeded_count else "skipped"
    data = {
        "type": "cleanup",
        "record_id": record_id,
        "created_at_ns": time.time_ns(),
        "timestamp": ts,
        "session_id": session_id,
        "mode": mode,
        "follow_up_of": follow_up_of,
        "cancelled": bool(getattr(result, "cancelled", False)),
        "session_changed": bool(getattr(result, "session_changed", False)),
        "total_bytes_freed": result.total_bytes_freed,
        "succeeded_count": succeeded_count,
        "in_use_count": in_use_count,
        "failed_count": failed_count,
        **skip_counts,
        "skipped_count": skipped_count,
        "listed_apart_count": listed_apart_count,
        "outcomes": outcomes,
        "result_state": result_state,
        "items": items,
        # Marks that each item's "size" is its own bytes. Records written
        # before 2026-08-20 carry the *bucket's* total on every one of its
        # members — a nine-file cleanup recorded nine identical 668 MB items
        # for 3.9 GB actually freed — and History cannot tell the two apart by
        # looking, so it declines to add up the ones without this stamp.
        "item_sizes": "measured",
        "errors_by_path": result.errors_by_path,
    }
    details = {
        "type": "cleanup_details", "schema": CLEANUP_RECORD_SCHEMA,
        "record_id": record_id, "outcomes": outcomes,
    }
    if cleaned_categories is not None:
        details["items"] = items
        data["items"] = []
        data["cleaned_categories"] = cleaned_categories
    record = _summary_record(data)
    try:
        with _CLEANUP_WRITE_LOCK:
            # Details first: a summary on disk always has its details, and a
            # crash between the two only leaves an unreferenced details file.
            _write_json_atomic(_cleanup_details_path(record_id), details, compact=True)
            _write_json_atomic(_cleanup_record_path(record_id), record)
            # Never evict historical files. These counters are kept for older
            # versions reading summary.json; Podbye itself totals the records
            # (cleanup_totals). A run that removed nothing, or a follow-up of
            # one that did, is not another cleanup.
            summary = load_summary()
            if succeeded_count and not follow_up_of and mode != UNINSTALL:
                summary["cleanup_sessions"] += 1
            summary["total_recovered_bytes"] += int(result.total_bytes_freed or 0)
            summary["total_cleanup_items"] += succeeded_count
            _save_summary(summary)
        return True
    except OSError:
        return False


def save_uninstall_record(session_id: str, path: str, name: str, freed: int,
                          left: tuple, *, category: str, risk: str, at: float,
                          own_uninstaller: str = "") -> bool:
    """Record that the program in the folder *path* was uninstalled.

    Podbye did not remove it, its uninstaller did. *freed* is what the scan had
    measured less what is there now; *left* is what that is (program_check.Left).
    """
    from app.services.cleanup_engine import CleanupResult
    result = CleanupResult(succeeded=[path], bytes_by_path={path: freed},
                           total_bytes_freed=freed)
    return save_cleanup_record(session_id, [{
        "path": path, "name": name, "size": freed, "size_bytes": freed, "risk": risk,
        "category": category, "left": list(left), "uninstalled_at": at,
        "own_uninstaller": own_uninstaller}], result, UNINSTALL)


# Schema 2 splits a cleanup record in two. cleanup_<id>.json is a summary:
# counts, totals and the selected items or Quick Cleanup category totals,
# read on every Home and History visit.
# cleanup_details/<id>.json holds the per-file outcome lists, read only by
# load_cleanup_detail(). With file-by-file recycling one folder can produce
# 100,000 outcomes; keeping them in the summary made every Home and History
# visit parse all of them (0.9 s for five such cleanups). Records without
# "schema" are complete in one file and are read exactly as before.
CLEANUP_RECORD_SCHEMA = 2

# The outcome lists a record keeps, and the ones the summary counts.
_OUTCOME_LISTS = ("succeeded", "in_use", "failed", "skipped_protected", "skipped_kept",
                  "skipped_cloud", "skipped_not_recyclable", "not_recycled", "unattempted",
                  "unverified", "mismatched", "retained_folders")


def _path_key(path: str) -> str:
    """Separators unified, case folded: paths reach a record spelled differently."""
    return (path or "").replace("\\", "/").rstrip("/").lower()


def credit_cleaned_items(items: list, succeeded, bytes_by_path) -> list[tuple[bool, int]]:
    """(cleaned, bytes) for each selected item, from the per-file receipts.

    An item is cleaned when a succeeded path is the item or lies under it. A
    receipt's bytes go to the deepest item holding it, so nested items never
    count a file twice. A partial folder cleanup is credited with what was
    actually recycled, not with the folder's planned size.
    """
    # Items sharing a path are all shown; the last of them takes the bytes.
    index: dict[str, list[int]] = {}
    for n, item in enumerate(items):
        key = _path_key(item.get("path", "") if isinstance(item, dict) else "")
        index.setdefault(key, []).append(n)
    cleaned = [False] * len(items)
    credited = [0] * len(items)
    # Item paths on the chain above each folder, deepest first. Files share
    # their folder's chain, so 500,000 files walk each folder once.
    chains: dict[str, tuple[str, ...]] = {}

    def chain(key: str) -> tuple[str, ...]:
        found = chains.get(key)
        if found is None:
            here = (key,) if key in index else ()
            found = here + (chain(key.rsplit("/", 1)[0]) if "/" in key else ())
            chains[key] = found
        return found

    leaves = {key.rsplit("/", 1)[-1] for key in index}
    folders: dict[str, tuple[str, ...]] = {}

    def holders(path: str) -> tuple[str, ...]:
        """Item paths holding *path*, deepest first (its own key if an item)."""
        folder, _sep, name = path.rpartition("\\")
        if not folder or not name or "/" in name:
            # Not a plain Windows file path: no shortcut, normalize it whole.
            key = _path_key(path)
            return ((key,) if key in index else ()) + (
                chain(key.rsplit("/", 1)[0]) if "/" in key else ())
        # Normalizing the folder once serves every file in it; the file's own
        # key, folder key + "/" + name, is only needed when an item has its name.
        above = folders.get(folder)
        if above is None:
            parent = folder.replace("\\", "/").lower()
            above = folders[folder] = (parent, chain(parent))
        parent, above = above
        name = name.lower()
        if name in leaves and parent + "/" + name in index:
            return (parent + "/" + name,) + above
        return above

    found_for: dict[str, tuple[str, ...]] = {}
    marked = None
    for path in succeeded or ():
        found = found_for[path] = holders(path)
        if found is marked:
            continue  # same folder as the file before: already marked
        marked = found
        for held in found:
            for n in index[held]:
                cleaned[n] = True
    if isinstance(bytes_by_path, dict):
        succeeded_keys = None
        for path, size in bytes_by_path.items():
            if not isinstance(size, (int, float)):
                continue
            found = found_for.get(path)
            if found is None:  # a receipt spelled unlike its succeeded path
                if succeeded_keys is None:
                    succeeded_keys = {_path_key(p) for p in found_for}
                if _path_key(path) not in succeeded_keys:
                    continue
                found = holders(path)
            if found:
                credited[index[found[0]][-1]] += int(size)
    return list(zip(cleaned, credited))


def cleanup_outcome_counts(record: dict) -> dict | None:
    """How many paths each outcome list of *record* holds, or None.

    Schema-2 summaries store the counts; complete records are counted from
    their lists. None for records that predate per-path outcomes.
    """
    counts = record.get("outcome_counts")
    if isinstance(counts, dict):
        return counts
    outcomes = record.get("outcomes")
    if not isinstance(outcomes, dict):
        return None
    counts = {name: len(outcomes.get(name) or ()) for name in _OUTCOME_LISTS}
    counts["unverified_only"] = len(set(outcomes.get("unverified") or ())
                                    - set(outcomes.get("mismatched") or ()))
    from app.services.cleanup_engine import count_verification_failures
    counts["verification_failed"] = count_verification_failures(
        outcomes.get("failed") or [], record.get("errors_by_path") or {})
    return counts


def _summary_record(data: dict) -> dict:
    """The schema-2 summary of a complete record built by save_cleanup_record."""
    outcomes = data["outcomes"]
    summary = {key: value for key, value in data.items()
               if key not in ("outcomes", "errors_by_path")}
    summary["schema"] = CLEANUP_RECORD_SCHEMA
    summary["outcome_counts"] = cleanup_outcome_counts(data)
    summary["split"] = dict(zip(("recycled_bytes", "recycled_items", "permanent_bytes",
                                 "permanent_items"), _record_split(data)))
    if data["items"]:
        summary["items"] = [
            dict(item, cleaned=cleaned, cleaned_bytes=size) if isinstance(item, dict) else item
            for item, (cleaned, size) in zip(
                data["items"], credit_cleaned_items(data["items"], outcomes["succeeded"],
                                                    outcomes["bytes_by_path"]))]
    return summary


def load_cleanup_detail(record: dict) -> dict:
    """*record* with its per-file outcomes, as one complete record.

    A summary whose details file is missing or unreadable comes back
    unchanged: its counts and totals still stand on their own.
    """
    if record.get("schema") != CLEANUP_RECORD_SCHEMA or "outcomes" in record:
        return record
    try:
        with open(_cleanup_details_path(str(record.get("record_id", ""))), "r",
                  encoding="utf-8") as f:
            details = json.load(f)
    except (json.JSONDecodeError, OSError, ValueError):
        return record
    if not isinstance(details, dict) or not isinstance(details.get("outcomes"), dict):
        return record
    full = dict(record)
    full["outcomes"] = details["outcomes"]
    full["errors_by_path"] = details["outcomes"].get("errors_by_path", {})
    if isinstance(details.get("items"), list):
        full["items"] = details["items"]
    return full


def _load_all_cleanup_records() -> list[dict]:
    """Return all cleanup records, newest first."""
    sess_dir = _sessions_dir()
    if not sess_dir.exists():
        return []
    records = []
    for p in sess_dir.glob("cleanup_*.json"):
        try:
            with open(p, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict) and data.get("type") == "cleanup":
                records.append(data)
        except (json.JSONDecodeError, OSError):
            pass
    records.sort(key=lambda r: (r.get("timestamp", 0), r.get("created_at_ns", 0)), reverse=True)
    return records


def load_cleanup_records() -> list[dict]:
    """Every cleanup record on disk, newest first.

    Records were never pruned from disk, but History used to show only the
    newest ten, so older cleanups existed and could not be reached.
    """
    return _load_all_cleanup_records()


def _record_split(record: dict) -> tuple[int, int, int, int]:
    """(recycled_bytes, recycled_items, permanent_bytes, permanent_items).

    Only what the record itself says. A legacy record without per-path
    outcomes is attributed whole to its mode; nothing is estimated. A
    schema-2 summary carries the split worked out when it was saved.
    """
    split = record.get("split")
    if isinstance(split, dict):
        return tuple(int(split.get(name, 0) or 0) for name in (
            "recycled_bytes", "recycled_items", "permanent_bytes", "permanent_items"))
    total = int(record.get("total_bytes_freed", 0) or 0)
    items = int(record.get("succeeded_count", 0) or 0)
    if record.get("mode") == UNINSTALL:
        return 0, 0, 0, 0           # neither: see cleanup_totals
    if record.get("mode") == "permanent":
        return 0, 0, total, items
    outcomes = record.get("outcomes") or {}
    gone = set(outcomes.get("not_recycled") or ())
    sizes = outcomes.get("bytes_by_path") or {}
    if not gone:
        return total, items, 0, 0
    gone_bytes = sum(int(sizes.get(path, 0) or 0) for path in gone)
    gone_bytes = min(gone_bytes, total)
    return total - gone_bytes, max(items - len(gone), 0), gone_bytes, len(gone)


def cleanup_totals(records: list[dict] | None = None) -> dict:
    """Lifetime cleanup figures from the records on disk.

    recycled_bytes went to the Recycle Bin and still occupy the drive until it
    is emptied; permanent_bytes were deleted. Neither is a measurement of
    free space: Podbye does not re-measure the drive after a cleanup.
    ``cleanups`` counts operations that removed something; a permanent
    follow-up belongs to the cleanup it continued. What went with programs
    that were uninstalled is program_bytes: freed, but not by a cleanup.
    """
    if records is None:
        records = _load_all_cleanup_records()
    totals = {"recycled_bytes": 0, "recycled_items": 0, "permanent_bytes": 0,
              "permanent_items": 0, "program_bytes": 0, "programs": 0,
              "cleanups": 0, "records": len(records)}
    removed_something = {r.get("record_id") for r in records
                         if int(r.get("succeeded_count", 0) or 0) > 0}
    for record in records:
        if record.get("mode") == UNINSTALL:
            totals["program_bytes"] += int(record.get("total_bytes_freed", 0) or 0)
            totals["programs"] += int(record.get("succeeded_count", 0) or 0)
            continue
        rb, ri, pb, pi = _record_split(record)
        totals["recycled_bytes"] += rb
        totals["recycled_items"] += ri
        totals["permanent_bytes"] += pb
        totals["permanent_items"] += pi
        parent = record.get("follow_up_of") or ""
        if (int(record.get("succeeded_count", 0) or 0) > 0
                and not (parent and parent in removed_something)):
            totals["cleanups"] += 1
    totals["cleaned_bytes"] = (totals["recycled_bytes"] + totals["permanent_bytes"]
                               + totals["program_bytes"])
    totals["cleaned_items"] = (totals["recycled_items"] + totals["permanent_items"]
                               + totals["programs"])
    return totals


def load_session_by_id(session_id: str) -> dict | None:
    """Load full session data by id. Returns None if missing/corrupt."""
    return _as_it_is_now(_load_session_file(_session_file_path(session_id)))


def build_snapshot(
    session_id: str,
    target: str,
    scan_mode: str,
    status: str,
    start_time: float,
    scanned_count: int,
    total_size: int,
    category_totals: dict,
    risk_totals: dict,
    findings_dicts: list[dict],
    entities_dicts: list[dict] | None = None,
    scan_frontier: list[str] | None = None,
    findings_omitted: bool = False,
    classifier_version: int | None = None,
    scan_roots: list[str] | None = None,
) -> dict:
    """Build a serializable session snapshot dict.

    ``scan_frontier`` is the list of directories the scanner had discovered but
    not yet walked when the snapshot was taken. On resume it lets the scanner
    continue from where it stopped instead of re-walking the whole tree. Empty
    for a completed scan.

    Item dicts are slimmed by _strip_derived_fields on the way in, so the
    snapshot is what gets *persisted* — not what gets displayed. Callers that
    want display-ready dicts go through the model's to_dict().
    """
    entities_dicts = entities_dicts or []
    # Summed before stripping: the per-item value is derived, but History reads
    # the session total and cannot recompute it without the models.
    total_reclaimable = _sum_reclaimable(entities_dicts or findings_dicts)
    return {
        "session_id": session_id,
        "target": target,
        "scan_roots": list(scan_roots or []),
        "scan_mode": scan_mode,
        "status": status,
        "start_time": start_time,
        "last_update": time.time(),
        "scanned_count": scanned_count,
        "total_size": total_size,
        "total_reclaimable_bytes": total_reclaimable,
        "category_totals": category_totals,
        "risk_totals": risk_totals,
        # Whether any saved file carries the scan check cleanup matches against.
        # Written ahead of the findings so History can read it from the head.
        "file_checks": any(fd.get("scan_stamp") for fd in findings_dicts),
        "findings": _strip_derived_fields(findings_dicts, _DERIVED_FINDING_KEYS),
        # True when the raw per-file list was too large to persist. Findings
        # renders entities, so this only tells a resume it cannot dedup by path.
        "findings_omitted": findings_omitted,
        "rescan_required": findings_omitted and status != "completed",
        "summary_only": findings_omitted and not entities_dicts,
        "entities": _strip_derived_fields(entities_dicts, _DERIVED_ENTITY_KEYS),
        "scan_frontier": scan_frontier or [],
        # The rules that produced these verdicts. A session without it was
        # saved before versions existed, and is treated as the oldest.
        "classifier_version": (classifier_version if classifier_version
                               is not None else _current_classifier_version()),
    }


# build_snapshot writes classifier_version after the entity list, so it sits in
# the last few hundred bytes of a session file; only scan_error and saved_at
# follow it.
_VERSION_TAIL_BYTES = 16 * 1024
_VERSION_RE = re.compile(rb'"classifier_version"\s*:\s*(\d+)')


def _classifier_version_in_file(path: Path) -> int | None:
    """The classifier version a session file records, without parsing it.

    A file whose tail has no version predates versions, and is the oldest (1).
    None when the file cannot be read.
    """
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            f.seek(max(0, f.tell() - _VERSION_TAIL_BYTES))
            tail = f.read()
    except OSError:
        return None
    found = _VERSION_RE.findall(tail)
    return int(found[-1]) if found else 1


def saved_classifier_version(record: dict, *, last_run: bool = False) -> int | None:
    """The classifier version behind a History record or the last-run summary.

    Records written before they carried it are answered from the session file
    they describe. None when neither says.
    """
    version = record.get("classifier_version")
    if isinstance(version, int):
        return version
    path = (_last_run_path() if last_run
            else _session_file_path(str(record.get("session_id", "") or "")))
    if not path.is_file():
        return None
    return _classifier_version_in_file(path)


_FILE_CHECKS_HEAD_BYTES = 1024 * 1024
_FILE_CHECKS_RE = re.compile(rb'"file_checks"\s*:\s*(true|false)')
_EMPTY_FINDINGS_RE = re.compile(rb'"findings"\s*:\s*\[\s*\]')
_SAVED_STAMP_RE = re.compile(rb'"scan_stamp"\s*:\s*"[0-9a-f]{64}"')
_FILE_CHECKS: dict[tuple, bool] = {}


def saved_results_have_file_checks(record: dict, *, last_run: bool = False) -> bool | None:
    """Whether a saved session holds the per-file checks cleanup needs.

    Sessions saved by this version say so in the record. Older ones are
    answered from the head of the session file: its findings come right after
    a short header, so a saved check shows up there, and a large scan saved as
    totals has an empty findings list. None when the file cannot be read.
    """
    checks = record.get("file_checks")
    if isinstance(checks, bool):
        return checks
    path = (_last_run_path() if last_run
            else _session_file_path(str(record.get("session_id", "") or "")))
    try:
        stat = path.stat()
    except OSError:
        return None
    key = (str(path), stat.st_mtime_ns, stat.st_size)
    if key not in _FILE_CHECKS:
        try:
            with open(path, "rb") as f:
                head = f.read(_FILE_CHECKS_HEAD_BYTES)
        except OSError:
            return None
        said = _FILE_CHECKS_RE.search(head)
        if said:
            _FILE_CHECKS[key] = said.group(1) == b"true"
        else:
            _FILE_CHECKS[key] = bool(not _EMPTY_FINDINGS_RE.search(head)
                                     and _SAVED_STAMP_RE.search(head))
    return _FILE_CHECKS[key]


_MIGRATED_TOTALS: dict[tuple, dict | None] = {}


def with_current_classification(record: dict, *, last_run: bool = False) -> dict:
    """*record* with the counts Findings will show for its session.

    A session from a classifier that can be migrated is re-judged when it is
    opened (ScanState.restore_from_session), so its saved risk_totals and
    reclaimable bytes no longer match Findings. This answers them from the
    saved rows, re-judged the same way, and returns a copy; any other record
    comes back as it is. Neither the record nor the session file is changed,
    and each file is read once while it stays the same.
    """
    from app.services.entity_detector import MIGRATABLE_CLASSIFIER_VERSIONS
    if not record or saved_classifier_version(
            record, last_run=last_run) not in MIGRATABLE_CLASSIFIER_VERSIONS:
        return record
    path = (_last_run_path() if last_run
            else _session_file_path(str(record.get("session_id", "") or "")))
    try:
        stat = path.stat()
    except OSError:
        return record
    key = (str(path), stat.st_mtime_ns, stat.st_size)
    if key not in _MIGRATED_TOTALS:
        totals = None
        data = _load_session_file(path)
        if data and data.get("session_id", "") == record.get("session_id", ""):
            from app.state.scan_state import migrated_classification_totals
            totals = migrated_classification_totals(data)
        _MIGRATED_TOTALS[key] = totals
    totals = _MIGRATED_TOTALS[key]
    return {**record, **totals} if totals else record


def _current_classifier_version() -> int:
    from app.services.entity_detector import CLASSIFIER_VERSION
    return CLASSIFIER_VERSION
