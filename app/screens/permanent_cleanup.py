"""Explicit second confirmation for the concrete targets recycling refused."""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog, QHBoxLayout, QLabel, QPlainTextEdit, QPushButton, QVBoxLayout

from app.i18n import tr
from app.models.finding import _format_size
from app.services import bin_emptier
from app.services.cleanup_engine import CleanupWorker


def permanent_result_summary(result):
    return tr(
        "{deleted} permanently deleted · {left} refused or failed · {pending} not attempted",
        deleted=len(result.succeeded),
        left=(len(result.failed) + len(result.in_use) + len(result.skipped_kept)
              + len(result.skipped_protected) + len(result.skipped_cloud)),
        pending=len(result.unattempted),
    )


class PermanentCleanupDialog(QDialog):
    def __init__(self, candidates, *, session_id, session_is_current=None, parent=None,
                 follow_up_of: str = ""):
        super().__init__(parent)
        self._targets = dict(candidates)
        self._session_id = session_id
        self._follow_up_of = follow_up_of
        self._session_is_current = session_is_current
        self._worker = None
        self.result = None
        self.history_saved = None
        self.setWindowTitle(tr("Confirm permanent deletion"))
        self.resize(640, 370)

        layout = QVBoxLayout(self)
        self._warning = QLabel(tr(
            "These items could not be recycled. Permanent deletion bypasses the Recycle Bin "
            "and cannot be undone. Listed folders include all their verified contents."
        ))
        self._warning.setWordWrap(True)
        layout.addWidget(self._warning)
        self._estimate = QLabel(tr(
            "Estimated recoverable space: {size}. Actual space recovered may differ.",
            size=_format_size(sum(target.estimated_bytes for target in self._targets.values())),
        ))
        self._estimate.setWordWrap(True)
        layout.addWidget(self._estimate)
        self._paths = QPlainTextEdit()
        self._paths.setReadOnly(True)
        self._paths.setPlainText("\n".join(self._targets))
        layout.addWidget(self._paths)

        actions = QHBoxLayout()
        actions.addStretch()
        self._cancel = QPushButton(tr("Cancel"))
        self._cancel.setDefault(True)
        self._cancel.clicked.connect(self.reject)
        actions.addWidget(self._cancel)
        self._delete = QPushButton(tr("Permanently delete listed items"))
        self._delete.setAutoDefault(False)
        self._delete.setEnabled(bool(self._targets))
        self._delete.clicked.connect(self._start)
        actions.addWidget(self._delete)
        layout.addLayout(actions)
        self._cancel.setFocus()

    def _start(self):
        if not self._targets or self._worker is not None or bin_emptier.is_emptying():
            return
        if self._session_is_current is not None and not self._session_is_current():
            self.reject()
            return
        self._delete.setEnabled(False)
        self._warning.setText(tr("Permanently deleting verified items…") + "\n"
                              + tr("Cancel stops after the file being deleted now. "
                                   "Anything already deleted cannot be restored."))
        self._worker = CleanupWorker.for_permanent_retry(
            self._targets, session_is_current=self._session_is_current, parent=self,
        )
        self._worker.finished.connect(self._finished)
        self._worker.start()

    def reject(self):
        if self._worker is not None and self.result is None:
            self._worker.cancel()
            self._cancel.setEnabled(False)
            self._warning.setText(tr("Cancelling…"))
            return
        super().reject()

    def closeEvent(self, event):
        if self._worker is not None and self.result is None:
            self.reject()
            event.ignore()
        else:
            super().closeEvent(event)

    def _finished(self, result):
        self._worker.wait()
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
        self._warning.setTextFormat(Qt.PlainText)
        self._warning.setText(summary)
        self._estimate.setText(tr(
            "Permanently deleted: {size}. Podbye does not re-measure the drive, so the "
            "free space Windows reports may differ.",
            size=_format_size(result.total_bytes_freed),
        ))
        lines = [f"{tr('Deleted permanently')}  {p}" for p in result.succeeded]
        for label, paths in (
            (tr("In use"), result.in_use), (tr("Failed"), result.failed),
            (tr("Protected"), result.skipped_protected), (tr("Keep"), result.skipped_kept),
            (tr("Cloud-synced"), result.skipped_cloud), (tr("Not attempted"), result.unattempted),
        ):
            for path in paths:
                reason = result.errors_by_path.get(path, "")
                lines.append(f"{label}  {path}" + (f"  —  {tr(reason)}" if reason else ""))
        self._paths.setPlainText("\n".join(lines))
        self._delete.hide()
        self._cancel.setText(tr("Close"))
        self._cancel.setEnabled(True)
        self._cancel.setFocus()
