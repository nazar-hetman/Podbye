"""What is inside an entity, in words a person can act on.

The inspector used to answer "what am I deleting?" with a property table and a
separate Files tab, so the contents of a 160 GB folder were one click away from
a delete button and most people never looked. This module produces the answer
that goes *on* the main view.

Three things it is deliberately not:

* **Not a directory tree.** "Steam → steamapps → common → …" is the filesystem
  restating itself. What a user needs is "Installed games — 148 GB".
* **Not exhaustive.** Podbye is a cleanup tool, not a file browser. The section
  names what dominates and rolls the tail into one row.
* **Not free.** Measured on the reporting machine, a full walk of Steam's
  40,349 files takes ~390 ms warm and `E:/My Projects` does not finish inside
  400 ms at all. Everything here is budgeted and says so when it is cut short.

Two kinds of entity, decided by something already on the dict:

* one that stands for a **list of files** (a loose bucket, an installer group)
  — its ``removable_file_paths`` are the contents, and each is separately
  removable;
* one that stands for a **folder** — its contents are components, and they go
  with it whether the user likes it or not.

A single file, or a folder with nothing inside worth naming, gets no section.
Showing "Steam contains Steam" is what the redesign set out to remove.
"""
from __future__ import annotations

import os
import time
from dataclasses import dataclass, field

from app.models.deletion_scope import shown_bytes
from app.models.item_key import item_key

# ── modes ─────────────────────────────────────────────────────────

MODE_NONE = "none"          # nothing worth saying
MODE_FILES = "files"        # independently removable items
MODE_CONTENTS = "contents"  # parts of one indivisible thing
MODE_ITEMS = "items"        # things that live inside, each its own decision


@dataclass
class ContentRow:
    """One line of the contents section."""

    label: str
    size_bytes: int = 0
    path: str = ""
    # A rule named this row, so it is a concept ("Installed games") rather
    # than a folder that happens to be there. Worth showing first.
    named: bool = False
    file_count: int = 0
    # This row is what makes the branch add up — the bytes the walk never
    # reached. It is the last row removal_split appends and so the first one a
    # display cap would drop, which is precisely backwards: every other row is
    # a detail, this one is the accounting. Flagged rather than matched by
    # label so the panel does not have to recognise a translated string.
    residual: bool = False
    # A short fact shown after the name, already translated.
    note: str = ""
    # Which finding this row is, where it is one; see app/models/item_key.py.
    key: str = ""

    @property
    def is_other(self) -> bool:
        return not self.path and not self.named


@dataclass
class Contents:
    """The contents section for one entity."""

    mode: str = MODE_NONE
    rows: list = field(default_factory=list)
    total_bytes: int = 0
    total_files: int = 0
    # The walk hit its time budget, so the rows are a partial view and the
    # section has to say so rather than quietly under-report a folder.
    truncated: bool = False
    # The walk was *asked to stop* — the row was deselected, the panel is
    # being rebuilt. That is not an answer about the folder at all, and it
    # must never be shown or committed as one. It looked identical to
    # truncation for one release, and the inspector spent its single deeper
    # measurement on results that had been abandoned.
    cancelled: bool = False
    # True while only the free, no-I/O summary is available.
    provisional: bool = False
    # Findings counted in the total that sit too deep to have a row.
    deeper: int = 0
    # Where the rows are, relative to the entity, when one folder in it holds
    # (nearly) everything: "1.0/msvc_x86_64" for gstreamer.
    inside: str = ""

    def __bool__(self) -> bool:
        return self.mode != MODE_NONE and bool(self.rows)


# ── which mode ────────────────────────────────────────────────────

def file_paths_of(entity: dict) -> list:
    """The files this entity stands for: no blanks, no repeats, in order.

    Normalising here rather than at each reader is what keeps the section, the
    count and the cleanup plan agreeing with each other \u2014 a path listed twice
    would be counted twice, shown twice, and attempted twice.
    """
    seen = {}
    for raw in (entity.get("removable_file_paths") or []):
        if not isinstance(raw, str):
            continue
        path = raw.strip()
        if path:
            seen.setdefault(path.replace("\\", "/").lower(), path)
    return list(seen.values())


def mode_for(entity: dict) -> str:
    """Which representation this entity's contents deserve.

    A file list of one is not a list — pass 8 already turns a bucket of one
    into the file itself, and a section repeating the row's own name adds
    nothing.
    """
    paths = file_paths_of(entity)
    if len(paths) >= 2:
        return MODE_FILES
    if len(paths) == 1:
        return MODE_NONE
    if int(entity.get("folder_count", 0) or 0) <= 0 \
            and int(entity.get("file_count", 0) or 0) <= 1:
        return MODE_NONE
    return MODE_CONTENTS


def _norm(path: str) -> str:
    """Comparison form for a path: forward slashes, no trailing one, folded."""
    return (path or "").replace("\\", "/").rstrip("/").lower()


# ── items: entities that live inside another entity ────────────

# How far below a finding a child may sit and still be one of its *items*.
# Measured on a real E:/ scan: "Projects" contains a colmap run's database.db
# eight levels down. That is not an item of Projects in any sense a person
# means it — it is a file inside a project inside the workspace — and listing
# it would be the folder-by-folder navigation this is meant to avoid.
MAX_ITEM_DEPTH = 3


def child_entities(entity: dict, everything: list,
                   max_depth: int | None = MAX_ITEM_DEPTH) -> list:
    """The entities that live directly inside *entity*, *max_depth* folders
    down at most (None: however deep).

    "Directly" in entity terms, not path terms: a child whose nearest
    entity-ancestor is something else belongs to that one instead, so a
    project's cache is an item of the project rather than of the workspace
    two levels up.

    Measured on a real E:/ scan, 57 of 137 entities live inside another one
    and every one of them is shown in the findings list as a sibling of its
    own container. This is what the inspector uses to say so.
    """
    root = _norm(entity.get("path", ""))
    if not root:
        return []

    inside = []
    for other in everything:
        path = _norm(other.get("path", ""))
        if path.startswith(root + "/"):
            inside.append((path, other))

    # A bucket's path is the folder its files sit in, not a subtree it owns, so
    # nothing is a child of one. Looked up folder by folder: a workspace held
    # 2,717 findings, and comparing each with every other is 7 million tests.
    owners = {path for path, other in inside if not other.get("removable_file_paths")}
    kept = []
    for path, other in inside:
        steps = path[len(root) + 1:].split("/")
        if any(f"{root}/{'/'.join(steps[:n])}" in owners for n in range(1, len(steps))):
            continue
        if max_depth is not None and len(steps) > max_depth:
            continue
        kept.append(other)
    kept.sort(key=lambda e: -shown_bytes(e))
    return kept


def _survives(row: dict, keep: set) -> bool:
    """True when *row* is, or stands for files that are all, in *keep*."""
    files = file_paths_of(row)
    return (_norm(row.get("path", "")) in keep
            or bool(files) and all(_norm(p) in keep for p in files))


def findings_kept(paths, everything: list) -> int:
    """How many findings *paths* belong to: a bucket is one, however many
    files it names."""
    keep = {_norm(p) for p in paths if p}
    return len(keep) - sum(len(files) - 1 for row in everything
                           if len(files := file_paths_of(row)) > 1 and _survives(row, keep))


def items_summary(entity: dict, everything: list, exclude=None,
                  restrict_to=None, total_bytes=None,
                  max_depth: int | None = MAX_ITEM_DEPTH) -> Contents:
    """The ITEMS section: what lives inside, each its own decision.

    Its own total, deliberately. A parent's size has its children subtracted
    by the disjointness pass — ``_src`` displays 2.4 GB while the two projects
    inside it hold 30 GB — so borrowing the header's figure would be wrong in
    both directions.

    *exclude* drops children the caller is already showing somewhere else. An
    entity's children are frequently members of the same group as the entity
    itself, so the panel that lists a group's parts and this section were
    listing the same rows — same names, same sizes, one above the other. What
    is left is what the parts list does not already say.
    """
    from app.i18n import tr_count
    children = child_entities(entity, everything, max_depth)
    if restrict_to is not None:
        # Exactly the findings that survive removing this one. Without it the
        # section counted every nested finding within MAX_ITEM_DEPTH while the
        # line below the button counted every finding that is kept, at any
        # depth — "6 items · 8.7 GB" above "13 finding(s) … will be kept
        # (12.5 GB)", two numbers for one idea, fifteen pixels apart.
        #
        # A nested *bucket* survives by its files: its path is only the folder
        # they sit in.
        keep = {_norm(p) for p in restrict_to if p}
        children = [c for c in children if _survives(c, keep)]
    if exclude:
        skip = {_norm(p) for p in exclude if p}
        children = [c for c in children if _norm(c.get("path", "")) not in skip]
    if not children:
        return Contents()
    rows = [ContentRow(label=child.get("name", ""),
                       size_bytes=shown_bytes(child),
                       path=child.get("path", ""), named=True, key=item_key(child),
                       file_count=int(child.get("file_count", 0) or 0))
            for child in children]
    # The caller may know the real total. Summing the rows understates it for
    # a nested chain: A keeps B, and B's row shows B's *own* size, which has
    # B's own children subtracted out — but those go on surviving too, because
    # they are findings of their own. What A gives up is B's whole subtree.
    summed = sum(r.size_bytes for r in rows)
    # The rows stop at MAX_ITEM_DEPTH and the total does not, so a project with
    # 132 findings read "1 items · 202 MB" above one row of 94 KB.
    deeper = (findings_kept(restrict_to, everything) - len(children)
              if restrict_to is not None and not exclude else 0)
    if deeper > 0 and total_bytes is not None and total_bytes > summed:
        rows.append(ContentRow(
            label=tr_count("{n} more, deeper inside", deeper,
                           singular="1 more, deeper inside", n=deeper),
            size_bytes=total_bytes - summed, named=True, residual=True))
    return Contents(mode=MODE_ITEMS, rows=rows, deeper=max(0, deeper),
                    total_bytes=total_bytes if total_bytes is not None else summed,
                    total_files=sum(r.file_count for r in rows))


# ── the free summary, before any disk is touched ──────────────────

def quick_summary(entity: dict) -> Contents:
    """What can be said with no I/O at all.

    Every entity carries ``children_sample`` — up to 15 names, in scandir
    order, without sizes. For a collection that is genuinely useful ("Models"
    leads with checkpoints, loras, vae); for Steam it is alphabetical noise
    (".cef-dev-tools-size.vdf", "aom.dll"). So it is shown as a *sample*, not
    as a breakdown, and it is replaced the moment measured rows arrive.
    """
    mode = mode_for(entity)
    if mode == MODE_NONE:
        return Contents()

    if mode == MODE_FILES:
        paths = file_paths_of(entity)
        rows = [ContentRow(label=os.path.basename(p) or p, path=p)
                for p in paths]
        return Contents(mode=MODE_FILES, rows=rows,
                        total_bytes=int(entity.get("size_bytes", 0) or 0),
                        total_files=len(paths), provisional=True)

    names = [str(n) for n in (entity.get("children_sample") or []) if str(n)]
    rows = [ContentRow(label=n) for n in names[:8]]
    return Contents(mode=MODE_CONTENTS, rows=rows,
                    total_bytes=int(entity.get("size_bytes", 0) or 0),
                    total_files=int(entity.get("file_count", 0) or 0),
                    provisional=True)


def measure_files(paths: list, should_stop=None) -> Contents:
    """Size the files a bucket stands for, biggest first.

    Bounded by the list itself, which is short by construction: measured on a
    real all-drives scan, 67 entities carry a file list, 43 of them hold two
    files or fewer, and the longest is 25. There is no paging problem here to
    solve, so there is no paging.
    """
    rows = []
    total = 0
    for path in paths:
        if should_stop is not None and should_stop():
            break
        try:
            size = os.path.getsize(path)
        except OSError:
            size = 0
        total += size
        rows.append(ContentRow(label=os.path.basename(path) or path,
                               size_bytes=size, path=path, file_count=1))
    rows.sort(key=lambda r: -r.size_bytes)
    return Contents(mode=MODE_FILES, rows=rows, total_bytes=total,
                    total_files=len(rows))


# ── the removal split ─────────────────────────────────────────────

# How many preserved findings are worth listing. C:/Windows keeps 59 and
# E:/Work/Projects 13; enumerating them buries the branch that actually
# answers "what am I about to lose". The *total* stays exact whatever the cap
# hides — the guarantee is the number, not the list.
REMAIN_ROWS_SHOWN = 4


@dataclass
class Branch:
    """One side of the split: a total, and rows that explain it."""

    total_bytes: int = 0
    rows: list = field(default_factory=list)
    hidden: int = 0                 # rows the cap left out


@dataclass
class RemovalSplit:
    """What the cleanup takes, what it leaves, and the sum of the two.

    The invariant this exists to hold:

        in_folder == removed.total_bytes + remain.total_bytes

    Both totals come from the model — ``own_bytes`` and ``contained_bytes``,
    which ``_enforce_disjoint_sizes`` already guarantees are disjoint — never
    from summing the rows. Rows explain a number; they do not produce it, and
    that distinction is what lets a truncated walk still be honest.

    A snapshot of the scan model, not a live comparison with the disk. A
    session stored before the scanner counted undescended object stores will
    carry its old figures, and re-measuring here would only disagree with the
    row above it.
    """

    in_folder: int = 0
    removed: Branch = field(default_factory=Branch)
    remain: Branch = field(default_factory=Branch)
    truncated: bool = False

    @property
    def balances(self) -> bool:
        return self.in_folder == self.removed.total_bytes + self.remain.total_bytes


def removal_split(entity: dict, contents: "Contents", world: list,
                  remain_cap: int = REMAIN_ROWS_SHOWN) -> RemovalSplit:
    """Split *contents* into what this cleanup removes and what it leaves.

    *contents* must be a walk of the entity that already excluded the nested
    findings (``walk_contents(root, exclude=excluded_paths(entity))``), so no
    byte can appear on both sides.

    The removed branch is totalled from ``own_bytes`` and then made to account
    for it. Two different residuals can appear under it, and they mean
    different things:

    * the unnamed "Other" row ``_condense`` already produces — measured, just
      too small to name;
    * "Rest of this folder", emitted here when the walk ran out of budget —
      *not measured at all*. Without it C:/Windows showed 10.9 GB of itemised
      content beneath a 46.4 GB heading and left the reader to notice the
      35 GB that had gone unmentioned.
    """
    from app.i18n import tr
    from app.models.deletion_scope import (
        contained_bytes, excluded_paths, own_bytes)

    removed_total = own_bytes(entity)
    remain_total = contained_bytes(entity)

    rows = list(contents.rows if contents else [])
    measured = sum(r.size_bytes for r in rows)
    shortfall = removed_total - measured
    truncated = bool(contents and contents.truncated)
    if truncated and shortfall > 0:
        rows.append(ContentRow(label=tr("Rest of this folder — not itemised"),
                               size_bytes=shortfall, named=True, residual=True))

    kept = excluded_paths(entity)
    remain_rows = []
    if kept and world:
        summary = items_summary(entity, world, restrict_to=kept,
                               total_bytes=remain_total)
        remain_rows = list(summary.rows)
    hidden = max(0, len(remain_rows) - remain_cap)

    return RemovalSplit(
        in_folder=removed_total + remain_total,
        removed=Branch(total_bytes=removed_total, rows=rows),
        remain=Branch(total_bytes=remain_total,
                      rows=remain_rows[:remain_cap], hidden=hidden),
        truncated=truncated,
    )


# ── component rules ───────────────────────────────────────────────

def _rules() -> tuple:
    """``((relative path, display name), …)`` — most specific first.

    Loaded from classification_rules.json, beside the cache-source hints that
    already live there. Every rule is matched **relative to the entity's own
    folder**, which is why they are all more than one segment deep: a bare
    "userdata" means Steam's cloud saves under Steam and nothing in
    particular anywhere else, and a rule that fires on the wrong app is worse
    than no rule.
    """
    from app.services.entity_detector import _RULES
    raw = _RULES.get("component_rules") or {}
    items = [(str(k).replace("\\", "/").strip("/").lower(), str(v))
             for k, v in raw.items() if k and v]
    return tuple(sorted(items, key=lambda kv: -kv[0].count("/")))


def rule_for(relative: str, rules=None) -> tuple:
    """``(rule path, display name)`` covering *relative*, or ``("", "")``."""
    rel = (relative or "").replace("\\", "/").strip("/").lower()
    if not rel:
        return "", ""
    for path, name in (rules if rules is not None else _rules()):
        if rel == path or rel.startswith(path + "/"):
            return path, name
    return "", ""


# ── the measured breakdown ────────────────────────────────────────

# Long enough to finish nearly everything, short enough that a click still
# feels like a click. Steam needs ~390 ms; most entities need under 20.
DEFAULT_BUDGET_MS = 700

# How often the walk looks at the clock while inside one directory. Small
# enough that Stop feels immediate and the budget is honoured on a single huge
# folder; large enough that the check does not show up in a profile.
_BUDGET_CHECK_EVERY = 256

# Below this share of the folder a row is noise, and it joins "Other".
_MIN_ROW_SHARE = 0.01
_MAX_ROWS = 6

# A folder that holds this much of the whole is opened instead of listed. The
# share is always of the whole, not of the level above, so however deep this
# goes at most a tenth of the size ends up in the one line for what lies beside
# it. At 0.8 MEmu's 41 GB came out as two disk image files, with 4.7 GB of its
# parts in that line.
DOMINATES = 0.9


def _dominant_folders(start: str, own: dict, total: int) -> list:
    """[(folder, its subfolders' sizes)] below *start*, each inside the last,
    that hold DOMINATES of the whole.

    *own* maps each folder to [bytes, files] lying directly in it, named parts
    left out.
    """
    from app.services.folder_sample import MAX_DESCENT
    depth = start.count("/") + 1 if start else 0
    inner: dict[str, dict[str, list]] = {}
    for relative, (size, files) in own.items():
        parts = relative.split("/") if relative else []
        for level in range(depth, min(len(parts), depth + MAX_DESCENT + 1)):
            row = inner.setdefault("/".join(parts[:level]), {}).setdefault(
                parts[level], [0, 0])
            row[0] += size
            row[1] += files
    found, here = [], start
    for _ in range(MAX_DESCENT):
        below = inner.get(here)
        if not below:
            break
        name = max(below, key=lambda one: below[one][0])
        if below[name][0] < DOMINATES * total:
            break
        here = f"{here}/{name}".strip("/")
        found.append((here, inner.get(here, {})))
    return found


def walk_contents(root: str, budget_ms: int = DEFAULT_BUDGET_MS,
                  rules=None, should_stop=None, exclude=None) -> Contents:
    """Measure what is inside *root*, one level down, rules applied.

    A folder that holds only one other folder is passed through first: "1.0,
    4.5 GB" under a heading of 4.5 GB says nothing about what is inside. The
    same goes for one that holds nearly everything (DOMINATES); what lies
    beside it becomes the last row, so the rows still add up.

    Buckets by the deepest matching rule, falling back to the top-level child
    the bytes belong to. One pass, so a rule two levels down ("steamapps/
    common") costs nothing extra over the plain walk that has to happen
    anyway.

    Returns whatever was measured when the budget ran out, with
    ``truncated`` set — a short answer that admits it is short beats a
    confident one that is wrong.
    """
    if rules is None:
        rules = _rules()
    started = time.perf_counter()
    buckets: dict[str, list] = {}      # key -> [bytes, files, label, named]
    own: dict[str, list] = {}          # folder -> [bytes, files] directly in it
    total_bytes = total_files = 0
    truncated = cancelled = False

    def asked_to_stop() -> bool:
        return should_stop is not None and should_stop()

    def out_of_time() -> bool:
        return (time.perf_counter() - started) * 1000 > budget_ms

    def add(key: str, label: str, named: bool, size: int, relative: str = ""):
        # *relative* is carried so the row can be given a real path. The row
        # used to derive one from the bucket key, which is a grouping token
        # rather than a location: "child:chrome" yielded the path "chrome",
        # and "rule:cache/cache_data" yielded "cache/cache_data". Clicking such
        # a row asked the AI about a path that does not exist anywhere, and the
        # lookup's failure was reported as "This file is no longer on disk".
        row = buckets.get(key)
        if row is None:
            buckets[key] = [size, 1, label, named, relative]
        else:
            row[0] += size
            row[1] += 1

    root_norm = (root or "").replace("\\", "/").rstrip("/")
    if not root_norm or not os.path.isdir(root):
        return Contents()

    # Findings nested inside this one are owned by their own row and are not
    # removed with it, so they are not part of what this section describes.
    # Without this the section measured the physical folder and its total
    # disagreed with every other number for the same finding.
    skip = {p.replace("\\", "/").rstrip("/").lower() for p in (exclude or []) if p}

    from app.services.folder_sample import descend
    start = descend(root, skip)
    inside = ("" if start == root else
              os.path.relpath(start, root).replace("\\", "/"))
    prefix = f"{inside}/" if inside else ""

    # (absolute path, path relative to root, the top-level child it is under)
    stack = [(start, inside, "")]
    while stack:
        if asked_to_stop():
            cancelled = truncated = True
            break
        if out_of_time():
            truncated = True
            break
        current, relative, top = stack.pop()
        try:
            entries = list(os.scandir(current))
        except OSError:
            continue
        direct = own.setdefault(relative, [0, 0])
        for entry in entries:
            child_rel = f"{relative}/{entry.name}".strip("/")
            child_top = top or entry.name
            if skip and entry.path.replace("\\", "/").rstrip("/").lower() in skip:
                continue
            try:
                is_dir = entry.is_dir(follow_symlinks=False)
            except OSError:
                continue
            if is_dir:
                stack.append((entry.path, child_rel, child_top))
                continue
            try:
                size = entry.stat(follow_symlinks=False).st_size
            except OSError:
                size = 0
            total_bytes += size
            total_files += 1
            # The budget and cancel checks above run between directories. One
            # directory holding hundreds of thousands of files therefore ran
            # to completion whatever the budget said, and ignored a cancel
            # request for the whole of it - the inspector's Stop did nothing
            # until that folder finished. Checked every _BUDGET_CHECK_EVERY
            # files rather than every file: perf_counter() per file is
            # measurable on a large tree, and a few hundred files is a small
            # fraction of even the 700ms list budget.
            if total_files % _BUDGET_CHECK_EVERY == 0:
                if asked_to_stop():
                    cancelled = truncated = True
                    break
                if out_of_time():
                    truncated = True
                    break
            rule_path, rule_name = rule_for(child_rel, rules)
            if rule_name:
                add("rule:" + rule_path, rule_name, True, size, rule_path)
                continue
            direct[0] += size
            direct[1] += 1
            if child_top:
                # child_top keeps its real case; the key is lowercased only to
                # group case-variant siblings together.
                add("child:" + child_top.lower(), child_top, False, size, prefix + child_top)
            else:
                add("loose", "", False, size)
        # Leaving the file loop early has to leave the directory loop too.
        if truncated:
            break

    def listed() -> list:
        return _condense([
            ContentRow(label=label, size_bytes=size, file_count=files, named=named,
                       path=(f"{root_norm}/{relative}" if relative else ""))
            for (size, files, label, named, relative) in buckets.values()], total_bytes)

    rows = listed()
    # Only with everything measured: a walk that was cut short has seen some
    # folders and not others, and the biggest so far may be nothing special.
    deeper = [] if truncated or not total_bytes else _dominant_folders(
        inside, own, total_bytes)
    parts = {key: row for key, row in buckets.items() if row[3]}
    for here, below in reversed(deeper):
        buckets = dict(parts)
        for name, (size, files) in below.items():
            buckets["child:" + name.lower()] = [size, files, name, False, f"{here}/{name}"]
        for name, size in _files_in(os.path.join(root, here), skip):
            if not rule_for(f"{here}/{name}", rules)[1]:
                add("child:" + name.lower(), name, False, size, f"{here}/{name}")
        opened = listed()
        # A folder of thousands of photos opens into "Other, 15.5 GB". Its own
        # name says more, so the level above is the one to show.
        if sum(r.size_bytes for r in opened if r.is_other) > total_bytes / 2:
            continue
        rows, inside = opened, here
        beside = total_bytes - sum(row.size_bytes for row in rows)
        if beside > 0:
            from app.i18n import tr
            rows.append(ContentRow(
                label=tr("Outside {folder}", folder=os.path.basename(here)),
                size_bytes=beside, named=True, residual=True,
                file_count=max(0, total_files - sum(r.file_count for r in rows))))
        break
    return Contents(mode=MODE_CONTENTS, rows=rows, total_bytes=total_bytes,
                    total_files=total_files, truncated=truncated,
                    cancelled=cancelled, inside=inside)


def _files_in(folder: str, skip) -> list:
    """(name, size) of the files lying directly in *folder*."""
    found = []
    try:
        with os.scandir(folder) as entries:
            for entry in entries:
                try:
                    if (not entry.is_dir(follow_symlinks=False)
                            and entry.path.replace("\\", "/").lower() not in skip):
                        found.append((entry.name, entry.stat(follow_symlinks=False).st_size))
                except OSError:
                    continue
    except OSError:
        pass
    return found


def _condense(rows: list, total: int) -> list:
    """Named concepts first, then the biggest folders, then one Other row."""
    rows.sort(key=lambda r: (not r.named, -r.size_bytes))
    kept, spilled = [], []
    for row in rows:
        share = (row.size_bytes / total) if total else 0
        if len(kept) < _MAX_ROWS and (row.named or share >= _MIN_ROW_SHARE):
            kept.append(row)
        else:
            spilled.append(row)
    if spilled:
        kept.append(ContentRow(
            label="", size_bytes=sum(r.size_bytes for r in spilled),
            file_count=sum(r.file_count for r in spilled)))
    return kept


# ── the sentence that stops a bad deletion ────────────────────────

def removal_consequence(entity: dict, contents: Contents) -> str:
    """A consequence worth saying out loud, or "".

    Deliberately not part of the AI assessment: bulk AI is off by default
    (``ai_findings_enabled``), so an explanation that only exists once a model
    has run is one most people never see.

    Just as deliberately, not a restatement of the table above it. A line
    reading "Removing this deletes 29 files in 8 folders, including
    checkpoints (54.3 GB), LM (33.3 GB), loras (2.8 GB)" under a table saying
    exactly that adds nothing and trains the reader to skip the row that
    might one day matter. It speaks only when it knows something the contents
    section cannot show:

    * that the deletion leaves the folder itself in place;
    * that it will propagate to a cloud account and other devices;
    * (partial coverage is a marker on the section header, not a sentence
      here — "the scan stopped measuring" is Podbye talking about itself);
    * or, when there is no contents section at all, how much is in there.
    """
    from app.i18n import tr

    if contents.mode == MODE_FILES:
        # Not obvious from a list of file names: the folder survives.
        return tr("Only these files are removed \u2014 the folder they are in "
                  "stays.")

    provider = (entity.get("cloud_sync_provider") or "").strip()
    if provider:
        return tr("This is inside {provider}. Deleting it removes it from "
                  "your account and every synced device.", provider=provider)

    if contents.mode in (MODE_CONTENTS, MODE_ITEMS) and contents.rows:
        # The table already answers "what is inside". Nothing to add.
        return ""

    files = contents.total_files or int(entity.get("file_count", 0) or 0)
    folders = int(entity.get("folder_count", 0) or 0)
    if not files and not folders:
        return ""
    if folders:
        return tr("Removing this deletes {files:,} files in {folders:,} "
                  "folders.", files=files, folders=folders)
    return tr("Removing this deletes {files:,} files.", files=files)
