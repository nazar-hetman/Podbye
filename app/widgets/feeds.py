"""Operator feed / log widget for Podbye."""
from __future__ import annotations

from PySide6.QtWidgets import QFrame, QVBoxLayout, QLabel, QPlainTextEdit
from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QTextCursor
from app.i18n import tr
from app.models.stored_text import log_text

# Maximum lines retained in the feed before old ones are discarded
_MAX_LINES = 1000

# Batch append interval (ms) — buffer rapid-fire log lines
_BATCH_MS = 120

# How far back replace_line() looks for its line: other parts of the app write
# in the feed in the meantime, but not that much.
_LOOK_BACK = 200


class OperatorFeed(QFrame):
    """A scrollable stdout-style log feed using a single QPlainTextEdit
    instead of per-line QLabel widgets.  Lines are batched and appended
    at a throttled interval so rapid-fire log output cannot freeze the UI.
    """

    def __init__(self, parent=None, show_header: bool = True):
        super().__init__(parent)
        if show_header:
            self.setObjectName("Panel")

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        if show_header:
            header = QLabel("  " + tr("OPERATOR FEED"))
            header.setObjectName("SectionHeader")
            header.setFixedHeight(28)
            header.setStyleSheet(
                "font-family: 'Silkscreen', 'JetBrains Mono'; font-size: 9px; letter-spacing: 2px; padding-left: 12px;"
            )
            outer.addWidget(header)

        self._text = QPlainTextEdit()
        self._text.setReadOnly(True)
        self._text.setUndoRedoEnabled(False)
        self._text.setMaximumBlockCount(_MAX_LINES)
        self._text.setStyleSheet(
            "QPlainTextEdit {"
            "  font-family: 'JetBrains Mono'; font-size: 11px;"
            "  border: none; background: transparent;"
            "  padding: 6px 10px;"
            "}"
        )
        self._text.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        # Says what it is waiting for, like the findings table beside it does.
        # An empty panel next to one reading "Waiting for scan" looks like the
        # feed failed rather than like it has nothing to report yet.
        self._text.setPlaceholderText(tr("Scan output appears here."))
        outer.addWidget(self._text)

        # Batch buffer
        self._buffer: list[str] = []
        self._flush_timer = QTimer(self)
        self._flush_timer.setInterval(_BATCH_MS)
        self._flush_timer.setSingleShot(True)
        self._flush_timer.timeout.connect(self._flush)

        self._line_count = 0

    def add_line(self, text: str, dim: bool = False):
        """Queue a line for display. Lines are flushed in batches."""
        self._buffer.append(log_text(text))
        if not self._flush_timer.isActive():
            self._flush_timer.start()

    def replace_line(self, old: str, new: str):
        """Let the latest line that reads *old* read *new*, wherever it is now.

        One that is no longer there, because the feed has been cleared or is
        full, is said again.
        """
        old, new = log_text(old), log_text(new)
        for i in range(len(self._buffer) - 1, -1, -1):
            if self._buffer[i] == old:
                self._buffer[i] = new
                return
        block = self._text.document().lastBlock()
        for _ in range(_LOOK_BACK):
            if not block.isValid():
                break
            if block.text() == old:
                bar = self._text.verticalScrollBar()
                at_end, place = bar.value() == bar.maximum(), bar.value()
                cursor = QTextCursor(block)
                cursor.movePosition(QTextCursor.EndOfBlock, QTextCursor.KeepAnchor)
                cursor.insertText(new)
                bar.setValue(bar.maximum() if at_end else place)
                return
            block = block.previous()
        self.add_line(new)

    def load_lines(self, lines: list[str]):
        """Bulk-load lines (e.g. restoring from history)."""
        self._buffer.extend(map(log_text, lines))
        self._flush()

    def clear(self):
        self._flush_timer.stop()
        self._buffer.clear()
        self._text.clear()

    def _flush(self):
        """Append buffered lines to the text widget in one shot."""
        if not self._buffer:
            return
        chunk = "\n".join(self._buffer)
        self._buffer.clear()
        self._text.appendPlainText(chunk)
        # Auto-scroll to bottom
        vbar = self._text.verticalScrollBar()
        vbar.setValue(vbar.maximum())
