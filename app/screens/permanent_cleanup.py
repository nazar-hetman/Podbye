"""Permanent deletion: one question of its own, for what no Recycle Bin can take.

Reached from a refused recycle (Quick Cleanup, the cleanup dialog) or directly
from Findings and from Quick Cleanup when no bin would take anything, where the
plan is made first. Either way it lists concrete
targets the engine has checked, says why they cannot be recycled, and starts
nothing unless the button is pressed. Cancel is the default, and there is
deliberately no way to stop it from asking. What Podbye advises keeping is said
to be so, with the reason, and needs a tick before the button works.
"""
from __future__ import annotations

import os
import stat
import time
from copy import deepcopy
from dataclasses import dataclass

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog, QHBoxLayout, QLabel, QPlainTextEdit, QPushButton, QVBoxLayout

from app.i18n import tr, tr_count
from app.models.finding import _format_size
from app.services import bin_emptier
from app.services.cleanup_engine import (
    SCOPE_REASONS, CleanupWorker, ScopeCapture, capture_cleanup_scope)
from app.services.keep_list import kept_inside
from app.services.path_safety import is_link_or_junction
from app.themes.theme_manager import get_palette
from app.widgets.controls import TacticalCheckBox
from app.widgets.detail import style_button


def permanent_result_summary(result):
    return tr(
        "{deleted} permanently deleted · {left} refused or failed · {pending} not attempted",
        deleted=len(result.succeeded),
        left=(len(result.failed) + len(result.in_use) + len(result.skipped_kept)
              + len(result.skipped_protected) + len(result.skipped_cloud)),
        pending=len(result.unattempted),
    )


_NAMED = 4      # items whose reason to keep is spelled out before "+n more"
_SHOWN = 10     # paths named of what goes, and of what stays
KEPT = "You excluded it from cleanup"          # English source text, as SCOPE_REASONS
LISTED = "Listed as a separate item"


@dataclass(frozen=True)
class Remaining:
    """Something under a selected folder that would not be deleted."""
    path: str
    files: int
    size: int
    known: bool = True      # False when part of it could not be measured
    reason: str = ""        # English source text


def _key(path: str) -> str:
    return os.path.abspath(path).replace("\\", "/").rstrip("/").lower()


def _measure(path: str, should_stop) -> tuple[int, int, bool]:
    """(files, bytes, whether all of it could be read). Follows no link."""
    if is_link_or_junction(path):
        return 0, 0, True
    try:
        info = os.lstat(path)
    except OSError:
        return 0, 0, False
    if not stat.S_ISDIR(info.st_mode):
        return 1, info.st_size, True
    files = size = 0
    errors = []
    for root, _dirs, names in os.walk(path, onerror=errors.append):
        if should_stop():
            break
        for name in names:
            try:
                size += os.lstat(os.path.join(root, name)).st_size
                files += 1
            except OSError as error:
                errors.append(error)
    return files, size, not errors


def remaining(roots, going, reasons: dict, should_stop=lambda: False) -> list[Remaining]:
    """What stays on disk under *roots* once *going* has been deleted.

    Read from the disk as everything *going* does not cover, rather than put
    together from the reasons to keep something: what was forgotten there would
    be missing here, on the page that promises it stays. Empty unless part of a
    root goes and part of it stays.
    """
    gone = {_key(path) for path in going}
    reasons = {_key(path): why for path, why in reasons.items()}
    above, cut = set(), set()       # folders that hold something that goes, or either
    for found, keys in ((above, gone), (cut, gone | set(reasons))):
        for key in keys:
            while (key := key.rpartition("/")[0]) and key not in found:
                found.add(key)
    if not any(key not in gone and key in above for key in map(_key, roots)):
        return []
    stays = {}

    def visit(path):
        key = _key(path)
        if key in gone or key in stays or should_stop():
            return
        if key in cut and key not in reasons and not is_link_or_junction(path):
            try:
                children = os.listdir(path)
            except OSError:
                children = None
            if children is not None:
                for name in children:
                    visit(os.path.join(path, name))
                return
        why = reasons.get(key) or (SCOPE_REASONS["link"] if is_link_or_junction(path) else "")
        stays[key] = Remaining(os.path.normpath(path), *_measure(path, should_stop), why)

    for root in roots:
        visit(root)
    return sorted(stays.values(), key=lambda left: (-left.size, left.path))


def _first(paths: list) -> list:
    """The first few of *paths*, and how many more there are."""
    more = len(paths) - _SHOWN
    return paths[:_SHOWN] + ([tr("+{n} more", n=f"{more:,}")] if more > 0 else [])


def _files_and_size(files: int, size: int, known: bool = True) -> str:
    values = dict(n=f"{files:,}", size=_format_size(size))
    if not known:
        return tr("at least {n} files · {size}", **values)
    return tr_count("{n} files · {size}", files, singular="{n} file · {size}", **values)


def _advice(targets: dict, items: list, personal: dict | None = None) -> str:
    """Which of *targets* Podbye advises keeping and why, or "".

    *personal* names, for a target that is part of a folder, one file of the
    user's own in it. The folder's rating says nothing about that file.
    """
    from app.models import bottom_line
    from app.models.deletion_scope import covered_paths
    from app.models.detail_actions import _GENERATED_TYPES

    def keep_advice(item, path):
        why = bottom_line.keep_advice(item, path)
        mine = (personal or {}).get(path)
        if why or not mine or item.get("entity_type") in _GENERATED_TYPES:
            return why
        return bottom_line.keep_advice({**item, "is_dir": False}, mine)

    chosen, keep = 0, {}
    for index, (item, paths) in enumerate(zip(items, covered_paths(items, targets))):
        chosen += bool(paths)
        why = next(filter(None, (keep_advice(item, path) for path in paths)), "")
        if why:
            keep[index] = (item.get("name") or paths[0], why)
    if not keep:
        return ""
    if chosen == 1:
        return tr("Podbye advises keeping this.") + "\n" + keep.popitem()[1][1]
    head = (tr("Podbye advises keeping all of these.") if len(keep) == chosen else
            tr("Podbye advises keeping {n} of these {total} items.", n=len(keep), total=chosen))
    lines = [f"• {name}: {why}" for name, why in list(keep.values())[:_NAMED]]
    if len(keep) > _NAMED:
        lines.append(tr("+{n} more", n=len(keep) - _NAMED))
    return "\n".join([head, *lines])


def _reasons(targets: dict) -> list[str]:
    """One line for each reason and drive among *targets*."""
    lines = []
    for path, target in targets.items():
        drive = os.path.splitdrive(path)[0]
        line = {
            "no_recycle_bin": tr("{drive} has no Recycle Bin.", drive=drive),
            "bin_disabled": tr("The Recycle Bin is turned off for {drive}.", drive=drive),
            "too_large": tr("Too large for the Recycle Bin on {drive}.", drive=drive),
        }.get(target.reason, tr("These items could not be recycled."))
        if line not in lines:
            lines.append(line)
    return lines


class PlanWorker(CleanupWorker):
    """Checks findings as cleanup would and reports what only permanent
    deletion could remove. Removes nothing."""

    def __init__(self, items: list, *, observations=None, session_is_current=None, parent=None,
                 temp_paths=(), temp_scan_scope=None):
        from app.screens.cleanup_dialog import _cleanup_targets_for_item
        items = deepcopy(items)
        targets = [target for item in items
                   for target in _cleanup_targets_for_item(item, measure=False)]
        super().__init__(
            [target["path"] for target in targets],
            exclude_by_path={target["path"]: list(target["cleanup_exclude_paths"])
                             for target in targets if target.get("cleanup_exclude_paths")},
            approved_scope=ScopeCapture(), selection_scopes=items,
            session_is_current=session_is_current, plan_only=True, parent=parent,
            temp_paths=temp_paths, temp_scan_scope=temp_scan_scope)
        self._observations = observations
        self.remaining: list[Remaining] = []    # what stays of folders that go in part
        self.personal: dict[str, str] = {}      # part of such a folder -> a personal file in it

    def run(self):
        self._roots = list(self._paths)
        self._approved_scope = capture_cleanup_scope(
            self._paths, self._exclude_by_path, should_stop=lambda: self._cancel,
            observations=self._observations).snapshot()
        super().run()

    def _conclude(self, result):
        """Find out what stays, for the question to say. Here because it reads the disk."""
        if self._cancel or result.session_changed or not result.permanent_candidates:
            return
        from app.models.finding import _DB_EXTS, _DOC_EXTS, _MEDIA_EXTS
        scope = self._approved_scope
        reasons = {}
        for path in self._paths:
            if path in result.permanent_candidates:
                continue
            why = result.errors_by_path.get(path, "")
            if path in result.skipped_cloud:
                why = "Cloud-synced"
            elif path in result.skipped_kept:
                why = KEPT
            elif missing := scope.omitted.get(os.path.abspath(path)):
                why = why or SCOPE_REASONS[scope.reasons[missing[0]]]
            reasons[path] = why
        for root in self._roots:
            reasons.update(dict.fromkeys(self._exclude_by_path.get(root) or (),
                                         LISTED))
            reasons.update(dict.fromkeys(kept_inside(root), KEPT))
        self.remaining = remaining(self._roots, result.permanent_candidates, reasons,
                                   lambda: self._cancel)
        if self.remaining:
            mine = _DB_EXTS | _DOC_EXTS | _MEDIA_EXTS
            for path in result.permanent_candidates:
                for member in scope.files.get(os.path.abspath(path), ()):
                    if os.path.splitext(member.path)[1].lower() in mine:
                        self.personal[path] = member.path
                        break
        if self._cancel:
            result.cancelled = True     # closed while this was being read


class PermanentCleanupDialog(QDialog):
    def __init__(self, candidates, *, session_id, session_is_current=None, parent=None,
                 follow_up_of: str = "", plan: PlanWorker | None = None, items=()):
        """*items* are the findings the candidates came from. Quick Cleanup has
        none after a refused recycle: it offers only what Podbye rates Safe."""
        super().__init__(parent)
        self._items = list(items)
        self._remaining: list[Remaining] = []
        self._personal: dict = {}
        self._understood = None
        self._targets = dict(candidates)
        self._session_id = session_id
        self._follow_up_of = follow_up_of
        self._session_is_current = session_is_current
        self._worker = None
        self._plan = plan
        self.result = None
        self.planned = None     # what the check found, when it was made here
        self.elapsed = 0.0      # seconds the deletion itself took
        self.history_saved = None
        self.setWindowTitle(tr("Delete permanently?"))
        self.resize(640, 370)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 22, 24, 22)
        layout.setSpacing(10)
        self._estimate = QLabel("")
        self._estimate.setWordWrap(True)
        self._estimate.setStyleSheet("font-size: 15px; font-weight: 600;")
        layout.addWidget(self._estimate)
        self._stays = QLabel("")
        self._stays.setWordWrap(True)
        self._stays.setStyleSheet("font-size: 15px; font-weight: 600;")
        self._stays.hide()
        layout.addWidget(self._stays)
        self._stay_paths = QPlainTextEdit()
        self._stay_paths.setReadOnly(True)
        self._stay_paths.setLineWrapMode(QPlainTextEdit.WidgetWidth)
        self._stay_paths.hide()
        layout.addWidget(self._stay_paths)
        self._advice = QLabel("")
        self._advice.setTextFormat(Qt.PlainText)
        self._advice.setWordWrap(True)
        self._advice.hide()
        layout.addWidget(self._advice)
        self._why = QLabel("")
        self._why.setWordWrap(True)
        layout.addWidget(self._why)
        self._warning = QLabel("")
        self._warning.setTextFormat(Qt.PlainText)
        self._warning.setWordWrap(True)
        layout.addWidget(self._warning)
        self._paths = QPlainTextEdit()
        self._paths.setReadOnly(True)
        self._paths.setLineWrapMode(QPlainTextEdit.WidgetWidth)
        layout.addWidget(self._paths)

        actions = QHBoxLayout()
        actions.setSpacing(10)
        self._actions = actions
        actions.addStretch()
        self._cancel = QPushButton(tr("Cancel"))
        self._cancel.setDefault(True)
        self._cancel.clicked.connect(self.reject)
        actions.addWidget(self._cancel)
        self._delete = QPushButton(tr("Delete permanently"))
        style_button(self._delete, "danger")
        self._delete.setAutoDefault(False)
        self._delete.clicked.connect(self._start)
        actions.addWidget(self._delete)
        layout.addLayout(actions)
        if plan is None:
            self._ask()
        else:
            plan.setParent(self)
            self._delete.setEnabled(False)
            self._estimate.setText(tr("Checking what would be deleted…"))
            plan.finished.connect(self._planned)
            plan.start()
        self._cancel.setFocus()

    @classmethod
    def for_findings(cls, items: list, *, session_id, observations=None,
                     session_is_current=None, parent=None,
                     temp_paths=(), temp_scan_scope=None):
        """*temp_paths* and *temp_scan_scope* are Quick Cleanup's Temp items, which
        must still be a week old and as they were found."""
        return cls({}, session_id=session_id, session_is_current=session_is_current,
                   parent=parent, items=items, plan=PlanWorker(
                       items, observations=observations,
                       session_is_current=session_is_current,
                       temp_paths=temp_paths, temp_scan_scope=temp_scan_scope))

    def _ask(self, left_out: int = 0):
        """Say what would go, why it cannot be recycled, and that it is final."""
        count, files = len(self._targets), sum(t.files for t in self._targets.values())
        size = _format_size(sum(t.estimated_bytes for t in self._targets.values()))
        text = tr_count("{n} items · {size}", count, singular="{n} item · {size}",
                        n=f"{count:,}", size=size)
        if files > count:
            text += " · " + tr("{n} files in all", n=f"{files:,}")
        self._estimate.setText(text)
        self._why.setText("\n".join(_reasons(self._targets)))
        self._warning.setText(tr("This can't be undone.") + (
            "\n" + tr("{n} selected item(s) are left out: they changed since the scan "
                      "or may not be deleted.", n=left_out) if left_out else ""))
        self._warning.setStyleSheet(f"color: {get_palette().get('risk', '#d68a78')};")
        self._paths.setPlainText("\n".join(self._targets))
        if self._remaining:
            self._show_both_sides()
        if advice := _advice(self._targets, self._items, self._personal):
            self._advise_against(advice)
        self._allow_delete()

    def _show_both_sides(self):
        """A folder goes in part: what of it is deleted, and what is not."""
        targets, left = self._targets, self._remaining
        self._estimate.setText(tr("Will be permanently deleted:") + " " + _files_and_size(
            sum(t.files for t in targets.values()),
            sum(t.estimated_bytes for t in targets.values())))
        self._stays.setText(tr("Will stay on disk:") + " " + _files_and_size(
            sum(r.files for r in left), sum(r.size for r in left), all(r.known for r in left)))
        self._stays.show()
        self._stay_paths.show()
        self.layout().insertWidget(1, self._paths)      # each list under its own total
        going = sorted(targets, key=lambda p: (-targets[p].estimated_bytes, p))
        self._paths.setPlainText("\n".join(_first([
            f"{_format_size(targets[p].estimated_bytes)}  ·  {os.path.normpath(p)}"
            for p in going])))
        self._stay_paths.setPlainText("\n".join(_first([
            f"{_format_size(r.size)}  ·  {r.path}" + (f"  —  {tr(r.reason)}" if r.reason else "")
            for r in left])))
        for paths in (self._paths, self._stay_paths):
            paths.setMinimumHeight(100)
        self.layout().setStretchFactor(self._paths, 2)
        self.layout().setStretchFactor(self._stay_paths, 1)
        self._make_room(560)

    def _make_room(self, height=0):
        """The text above the list is read in full."""
        for label in (self._estimate, self._stays, self._advice, self._why, self._warning):
            label.ensurePolished()
        self.layout().activate()
        self.resize(self.width(), max(
            self.height(), height, self.layout().totalHeightForWidth(self.width())))

    def _advise_against(self, advice: str):
        self._advice.setText(advice)
        self._advice.setStyleSheet(
            f"color: {get_palette().get('review', '#d8b46a')}; font-weight: 600;")
        self._advice.show()
        self._understood = TacticalCheckBox(tr("I understand this can't be recovered"))
        self._understood.toggled.connect(self._allow_delete)
        self.layout().insertWidget(self.layout().indexOf(self._actions), self._understood)
        # The advice is read in full or the tick means nothing.
        self._make_room()

    def _allow_delete(self):
        self._delete.setEnabled(bool(self._targets) and (
            self._understood is None or self._understood.isChecked()))

    def _planned(self, result):
        self._plan.wait()
        self._remaining, self._personal = self._plan.remaining, self._plan.personal
        self._plan = None
        if result.cancelled or result.session_changed:
            super().reject()
            return
        self.planned = result
        self._targets = dict(result.permanent_candidates)
        left_out = len(set(result.failed) | set(result.skipped_kept) | set(result.skipped_cloud)
                       | set(result.skipped_protected)
                       | set(result.skipped_not_recyclable) - set(self._targets))
        if self._targets:
            self._ask(left_out)
            return
        self.setWindowTitle(tr("Nothing was deleted"))
        self._estimate.setText(tr("Nothing here can be deleted."))
        self._why.hide()
        self._warning.setText(tr("The list below gives the reason for each item."))
        self._list_outcome(result)
        self._delete.hide()
        self._cancel.setText(tr("Close"))

    def _start(self):
        if not self._targets or self._worker is not None or bin_emptier.is_emptying():
            return
        if self._understood is not None:
            if not self._understood.isChecked():
                return
            self._understood.hide()
        if self._session_is_current is not None and not self._session_is_current():
            self.reject()
            return
        self._delete.setEnabled(False)
        self._why.hide()
        self._stays.hide()
        self._stay_paths.hide()
        self._advice.hide()
        self._warning.setText(tr("Permanently deleting verified items…") + "\n"
                              + tr("Cancel stops after the file being deleted now. "
                                   "Anything already deleted cannot be restored."))
        self._worker = CleanupWorker.for_permanent_retry(
            self._targets, session_is_current=self._session_is_current, parent=self,
        )
        self._worker.finished.connect(self._finished)
        self.elapsed = -time.monotonic()
        self._worker.start()

    def reject(self):
        busy = self._plan or (self._worker if self.result is None else None)
        if busy is not None:
            busy.cancel()
            self._cancel.setEnabled(False)
            self._warning.setText(tr("Cancelling…"))
            return
        super().reject()

    def closeEvent(self, event):
        if self._plan is not None or self._worker is not None and self.result is None:
            self.reject()
            event.ignore()
        else:
            super().closeEvent(event)

    def _finished(self, result):
        self._worker.wait()
        self.elapsed += time.monotonic()
        self.result = result
        from app.state.session_store import save_cleanup_record

        # One History item per confirmed target, as the user saw them listed.
        # The record credits each with the bytes actually deleted under it;
        # an item per deleted file made a large folder's record list every file.
        items = [{"path": path, "name": path, "size": target.estimated_bytes}
                 for path, target in self._targets.items()]
        try:
            saved = save_cleanup_record(self._session_id, items, result, CleanupWorker.MODE_PERMANENT,
                                        follow_up_of=self._follow_up_of)
        except Exception:
            saved = False
        self.history_saved = saved
        summary = permanent_result_summary(result)
        if result.cancelled:
            summary = tr("Cleanup cancelled") + "\n" + summary
        if not saved:
            summary += "\n" + tr("Could not save all cleanup information to History.")
        self.setWindowTitle(tr("Permanent deletion"))
        self._warning.setStyleSheet("")
        self._warning.setText(summary)
        self._estimate.setStyleSheet("")
        self._estimate.setText(tr(
            "Permanently deleted: {size}. Podbye does not re-measure the drive, so the "
            "free space Windows reports may differ.",
            size=_format_size(result.total_bytes_freed),
        ))
        self._list_outcome(result)
        self._delete.hide()
        self._cancel.setText(tr("Close"))
        self._cancel.setEnabled(True)
        self._cancel.setFocus()

    def _list_outcome(self, result):
        lines = [f"{tr('Deleted permanently')}  {p}" for p in result.succeeded]
        for label, paths in (
            (tr("In use"), result.in_use), (tr("Failed"), result.failed),
            (tr("Protected"), result.skipped_protected), (tr("Keep"), result.skipped_kept),
            (tr("Cloud-synced"), result.skipped_cloud), (tr("Not attempted"), result.unattempted),
            (tr("Kept on disk"), result.skipped_not_recyclable),
        ):
            for path in paths:
                reason = result.errors_by_path.get(path, "")
                lines.append(f"{label}  {path}" + (f"  —  {tr(reason)}" if reason else ""))
        self._paths.setPlainText("\n".join(lines))
