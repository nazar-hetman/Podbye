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
import time
from copy import deepcopy

from PySide6.QtCore import QThread, Qt, Signal
from PySide6.QtWidgets import QDialog, QHBoxLayout, QLabel, QPlainTextEdit, QPushButton, QVBoxLayout

from app.i18n import tr, tr_count
from app.models import permanent_policy
from app.models.finding import _format_size
from app.services import bin_emptier
from app.services.cleanup_engine import (
    INLINE_SCOPE_BUDGET_S, CleanupWorker, ScopeCapture, capture_cleanup_scope)
from app.services.recycle_bin import quiet_edit_note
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


_SHOWN = 10     # paths named of what goes, and of what stays


def _first(paths: list) -> list:
    """The first few of *paths*, and how many more there are."""
    more = len(paths) - _SHOWN
    return paths[:_SHOWN] + ([tr("+{n} more", n=f"{more:,}")] if more > 0 else [])


def _files_and_size(files: int, size: int, known: bool = True) -> str:
    values = dict(n=f"{files:,}", size=_format_size(size))
    if not known:
        return tr("at least {n} files · {size}", **values)
    return tr_count("{n} files · {size}", files, singular="{n} file · {size}", **values)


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
        self.sides = permanent_policy.Sides()

    def run(self):
        self._approved_scope = capture_cleanup_scope(
            self._paths, self._exclude_by_path, should_stop=lambda: self._cancel,
            observations=self._observations).snapshot()
        super().run()

    def _conclude(self, result):
        """Look at both sides here, on this thread, for the question to show."""
        if self._cancel or result.session_changed or not result.permanent_candidates:
            return
        self.sides = permanent_policy.look(
            result.permanent_candidates, self._selection_scopes, result, lambda: self._cancel)
        if self.sides is None:
            result.cancelled = True     # closed while this was being read


class LookWorker(QThread):
    """permanent_policy.look() off the UI thread, after a cleanup on a large folder."""
    looked = Signal(object)

    def __init__(self, look, parent=None):
        super().__init__(parent)
        self._look = look
        self._cancel = False

    def cancel(self):
        self._cancel = True

    def run(self):
        self.looked.emit(self._look(lambda: self._cancel))


class PermanentCleanupDialog(QDialog):
    def __init__(self, candidates, *, session_id, session_is_current=None, parent=None,
                 follow_up_of: str = "", plan: PlanWorker | None = None, items=(), found=None,
                 afterwards=None):
        """*items* are what the candidates came from, *found* the result of the
        cleanup that left them. Every screen gives both, or a *plan* that has
        them: permanent_policy needs them for what to show and the tick.
        *afterwards* is CleanupWorker's; follow_up is what it returned."""
        super().__init__(parent)
        self._afterwards, self.follow_up = afterwards, None
        self._items = list(items)
        self._sides = permanent_policy.Sides()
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
        if plan is None and found is not None:
            self._look_at(found)
        elif plan is None:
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
                     temp_paths=(), temp_scan_scope=None, afterwards=None):
        """*temp_paths* and *temp_scan_scope* are Quick Cleanup's Temp items, which
        must still be a week old and as they were found."""
        return cls({}, session_id=session_id, session_is_current=session_is_current,
                   parent=parent, items=items, afterwards=afterwards, plan=PlanWorker(
                       items, observations=observations,
                       session_is_current=session_is_current,
                       temp_paths=temp_paths, temp_scan_scope=temp_scan_scope))

    def _look_at(self, found):
        """Both sides after a cleanup: at once if that is quick, else from a thread."""
        def look(should_stop):
            return permanent_policy.look(self._targets, self._items, found, should_stop,
                                         follow_up=True)

        deadline = time.monotonic() + INLINE_SCOPE_BUDGET_S
        sides = look(lambda: time.monotonic() >= deadline)
        if sides is not None:
            self._sides = sides
            self._ask()
            return
        self._delete.setEnabled(False)
        self._estimate.setText(tr("Checking what would be deleted…"))
        self._plan = LookWorker(look, self)
        self._plan.looked.connect(self._looked)
        self._plan.start()

    def _looked(self, sides):
        self._plan.wait()
        self._plan = None
        if sides is None:
            super().reject()
            return
        self._sides = sides
        self._ask()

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
        linked = sum(t.linked for t in self._targets.values())
        notes = [tr("{n} of these files also exist under another name, so deleting them here "
                    "frees no space.", n=f"{linked:,}")] if linked else []
        notes += filter(None, [quiet_edit_note(self._targets)])
        self._warning.setText("\n".join([self._warning.text(), *notes]))
        self._warning.setStyleSheet(f"color: {get_palette().get('risk', '#d68a78')};")
        self._paths.setPlainText("\n".join(map(os.path.normpath, self._targets)))
        if self._sides.remaining:
            self._show_both_sides()
        if advice := permanent_policy.advice(self._targets, self._items, self._sides.personal):
            self._advise_against(advice)
        elif notes:
            self._make_room()
        self._allow_delete()

    def _show_both_sides(self):
        """A folder goes in part: what of it is deleted, and what is not."""
        targets, left = self._targets, self._sides.remaining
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
        self._sides = self._plan.sides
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
        if (not self._targets or self._plan is not None or self._worker is not None
                or bin_emptier.is_emptying()):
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
            afterwards=self._afterwards,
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
        self.follow_up = getattr(self._worker, "follow_up", None)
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
                                        follow_up_of=self._follow_up_of,
                                        listed_apart_count=sum(
                                            left.files for left in self._sides.remaining
                                            if left.reason == permanent_policy.LISTED))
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
