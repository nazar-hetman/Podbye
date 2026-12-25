"""On-demand single-item AI explanation dialog.

Used when the user has AI explanations switched off globally but wants an
answer about one specific file or entity. The request is issued immediately;
the answer streams back asynchronously via ``AIExplainer.finding_updated``.
"""
from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QLabel, QPushButton, QTextEdit,
)

from app.i18n import tr
from app.widgets.controls import has_saved_explanation
from app.widgets.text_fit import ScrollBody, available_geometry, breakable, fit_to_content


class AskAIDialog(QDialog):
    """Ask the AI about one item and show the answer when it arrives.

    The dialog holds the *live* Finding/SmartEntity so the explainer's result
    lands on the same object the rest of the UI reads from.
    """

    #: Asked for when no model is configured. The shell answers it by opening
    #: Settings on the AI section; the dialog does not know where that is.
    ai_settings_requested = Signal()

    def __init__(self, item, explainer, parent=None, facts: dict | None = None,
                 *, cached_answer: str = ""):
        super().__init__(parent)
        self._item = item
        self._explainer = explainer
        # What the caller measured about this item — a folder's real size and
        # file count. Sent with every request from this dialog, the first one
        # and each "Ask again", so a regenerated answer is held to the same
        # facts as the first.
        self._facts = dict(facts or {})
        self._connected = False

        self.setWindowTitle(tr("Ask AI"))
        self.setMinimumWidth(520)
        self.setModal(True)

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 14)
        root.setSpacing(8)

        # Name, path and status change length after the dialog opens (an
        # error arrives as several lines). They live in a ScrollBody so the
        # window can grow to fit them, and scroll once the screen is full,
        # while the buttons below stay in view.
        self._header = ScrollBody()
        self._header.setSpacing(8)
        root.addWidget(self._header)

        name = QLabel(breakable(getattr(item, "name", "") or tr("Item")))
        name.setStyleSheet("font-size: 14px; font-weight: bold;")
        name.setWordWrap(True)
        self._header.addWidget(name)

        path = QLabel(breakable(getattr(item, "path", "")))
        path.setObjectName("Muted")
        path.setStyleSheet("font-family: 'JetBrains Mono'; font-size: 10px;")
        path.setWordWrap(True)
        self._header.addWidget(path)

        self._status = QLabel("")
        self._status.setStyleSheet("font-family: 'JetBrains Mono'; font-size: 11px;")
        self._status.setWordWrap(True)
        self._header.addWidget(self._status)

        self._body = QTextEdit()
        self._body.setReadOnly(True)
        # Sized to the answer when it arrives (_fit_answer); this is only
        # the floor the user can shrink the window to afterwards.
        self._body.setMinimumHeight(self._min_answer_height())
        self._answer_fit_pending = False
        self._body.setStyleSheet(
            "QTextEdit { font-family: 'JetBrains Mono'; font-size: 12px; }"
        )
        self._body.setVisible(False)
        root.addWidget(self._body, stretch=1)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(10)
        # Regenerating lives here rather than on the row behind the dialog: the
        # row reopens this window, and the decision to spend a model run again
        # belongs next to the answer you are dissatisfied with.
        self._btn_again = QPushButton(tr("Ask again"))
        self._btn_again.setCursor(Qt.PointingHandCursor)
        self._btn_again.setToolTip(
            tr("Generate a new explanation and replace the saved one"))
        self._btn_again.setVisible(False)
        self._btn_again.clicked.connect(self._on_ask_again)
        btn_row.addWidget(self._btn_again)

        # Shown only in the no-model state. "Select an AI model in Settings"
        # named the destination and left the user to find it — Settings has
        # six sections and the model lives in one of them.
        self._btn_ai_settings = QPushButton(tr("Open AI Settings"))
        self._btn_ai_settings.setCursor(Qt.PointingHandCursor)
        self._btn_ai_settings.setVisible(False)
        self._btn_ai_settings.clicked.connect(self._on_open_ai_settings)
        btn_row.addWidget(self._btn_ai_settings)
        btn_row.addStretch()
        self._btn_close = QPushButton(tr("Close"))
        self._btn_close.setCursor(Qt.PointingHandCursor)
        self._btn_close.clicked.connect(self.reject)
        btn_row.addWidget(self._btn_close)
        root.addLayout(btn_row)

        self._begin(cached_answer)

    # ── Request lifecycle ────────────────────────────────────────────

    def _begin(self, cached_answer: str = ""):
        """Show a cached answer if we already have one, otherwise ask."""
        status = getattr(self._item, "ai_status", "")
        answer = getattr(self._item, "ai_explanation", "")
        if cached_answer or has_saved_explanation(status, answer):
            self._show_answer(cached_answer or answer)
            return

        # Listen before requesting so a fast (cached) result isn't missed.
        self._explainer.finding_updated.connect(self._on_updated)
        self._connected = True
        if status in ("pending", "analyzing", "stopping"):
            self._show_progress(status)
            return

        reason = self._explainer.explain_item(self._item, facts=self._facts)
        if reason == "no-model":
            self._disconnect()
            self._show_no_model()
            return
        self._show_progress(getattr(self._item, "ai_status", "pending"))

    def _on_updated(self, updated):
        """Only react to *our* item; other queue items may finish meanwhile."""
        if updated is not self._item:
            return
        status = getattr(updated, "ai_status", "")
        if has_saved_explanation(status, getattr(updated, "ai_explanation", "")):
            self._show_answer(updated.ai_explanation)
        elif status in ("failed", "error", "ready", "done"):
            from app.services.ai_explainer import explain_ai_error
            self._disconnect()
            err = getattr(updated, "ai_error", "") or tr("Unknown error")
            self._set_status(explain_ai_error(err))
            self._offer_retry()
        elif status == "cancelled":
            self._disconnect()
            self._set_status(tr("Stopped"))
            self._offer_retry()
        elif status == "stopping":
            # The request already sent keeps running on the server and its
            # answer will be discarded. A new ask does not wait for it.
            self._disconnect()
            self._set_status(tr(
                "Stopped. The AI server may still be finishing the request it already "
                "started; that answer will not be shown."))
            self._offer_retry()
        else:
            self._show_progress(status)

    def _show_progress(self, status: str):
        """Say where the request is: waiting its turn, being answered, or
        being stopped. A request already sent cannot be withdrawn from the
        server, so "stopping" lasts until the server returns it."""
        if status == "analyzing":
            self._set_status(tr("Analyzing…"))
        elif status == "stopping":
            self._set_status(tr("Stopping… waiting for the AI server to finish the "
                                    "request it is already working on."))
        else:
            self._set_status(tr("Queued · starts when the AI server is free."))

    def _offer_retry(self):
        self._btn_again.setText(tr("Try again"))
        self._btn_again.setEnabled(True)
        self._btn_again.setVisible(True)

    def _on_ask_again(self):
        """Generate a new explanation over the top of the stored one."""
        self._btn_again.setEnabled(False)
        self._show_progress("pending")
        if not self._connected:
            self._explainer.finding_updated.connect(self._on_updated)
            self._connected = True
        reason = self._explainer.explain_item(self._item, force_refresh=True,
                                              facts=self._facts)
        if reason == "no-model":
            self._disconnect()
            self._btn_again.setEnabled(True)
            self._show_no_model()

    def _show_no_model(self):
        """Both request paths land here: nothing was asked, and why."""
        self._set_status(
            tr("Select an AI model in Settings to use Ask AI."))
        self._btn_ai_settings.setVisible(True)

    def _on_open_ai_settings(self):
        """Close, then ask the shell to open Settings on the AI section.

        The dialog is modal, so it has to be out of the way before anything
        behind it is worth looking at. accept() rather than reject(): the user
        asked for something and is getting it.
        """
        self.accept()
        self.ai_settings_requested.emit()

    def _show_answer(self, text: str):
        self._disconnect()
        self.setWindowTitle(tr("View explanation"))
        self._set_status("")
        self._body.setPlainText(text)
        self._body.setVisible(True)
        # Only once there is something to replace.
        self._btn_again.setText(tr("Ask again"))
        self._btn_again.setEnabled(True)
        self._btn_again.setVisible(True)
        self._answer_fit_pending = True
        self._refit()

    def _set_status(self, text: str):
        """Every status change: errors carry URLs and server detail, and the
        dialog was sized for the one-line status it opened with."""
        self._status.setText(breakable(text))
        self._status.setVisible(bool(text))
        self._refit()

    def _refit(self):
        if self._answer_fit_pending and not self._body.isHidden():
            self._fit_answer()
            return
        # Shrink back only while the answer box is hidden: once an answer is
        # showing, the user may have resized the window to read it.
        fit_to_content(self, shrink=not self._body.isVisible())

    def _min_answer_height(self) -> int:
        frame = 2 * self._body.frameWidth() + 8
        return self._body.fontMetrics().lineSpacing() * 3 + frame

    def _fit_answer(self):
        """Make the answer box as tall as the answer, within limits.

        A fixed box left a two-line answer floating in an empty panel, and
        cut a long one to a few lines with the screen half empty. The box now
        takes the text's height at the window's width: never under three
        lines, never over 60% of the screen (it scrolls beyond that). This
        runs when an answer arrives; after that the user's size is kept.
        """
        layout = self.layout()
        layout.activate()
        document = self._body.document()
        document.setTextWidth(max(80, self._body.viewport().width()))
        frame = 2 * self._body.frameWidth() + 8
        text_height = int(document.size().height()) + frame
        cap = int(available_geometry(self).height() * 0.6)
        target = max(self._min_answer_height(), min(text_height, cap))
        self._body.setMinimumHeight(target)
        self._body.setMaximumHeight(target)
        fit_to_content(self, shrink=True)
        # Let the user resize from here.
        self._body.setMinimumHeight(self._min_answer_height())
        self._body.setMaximumHeight(16777215)
        if self.isVisible():
            self._answer_fit_pending = False

    def showEvent(self, event):
        super().showEvent(event)
        self._refit()  # the real frame size is known only now

    def _disconnect(self):
        if not self._connected:
            return
        try:
            self._explainer.finding_updated.disconnect(self._on_updated)
        except (RuntimeError, TypeError):
            pass
        self._connected = False

    # Ensure we never leave a dangling connection into a destroyed dialog.
    def reject(self):
        self._disconnect()
        super().reject()

    def closeEvent(self, event):
        self._disconnect()
        super().closeEvent(event)
