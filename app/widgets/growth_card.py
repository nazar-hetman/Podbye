"""Which folders grew since the scan before, as a part of a scan's detail in History.

Two saved scans are read for it, on a thread. Until the answer is there, and
when there is no earlier scan of the same place, it is not shown.
"""
from __future__ import annotations

import threading
import time

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtWidgets import QGridLayout, QLabel, QPushButton, QSizePolicy, QVBoxLayout, QWidget

from app.i18n import tr
from app.models.finding import _format_size
from app.services.scan_growth import LEAST, Growth
from app.widgets.controls import ElidedLabel

SHOWN = 5
_MONO = "font-family: 'JetBrains Mono';"


class _Signaller(QObject):
    answered = Signal(str, object)      # session_id, Growth or None


_signaller = _Signaller()       # an answer may come after its card is gone
_lock = threading.Lock()
_reading: set[str] = set()
_known: dict[str, Growth] = {}  # the last answer; a saved scan doesn't change


def ask(session_id: str) -> None:
    """Compare *session_id* with the scan before. Answers through ``_signaller``."""
    known = _known.get(session_id)
    if known is not None:
        _signaller.answered.emit(session_id, known)
        return
    with _lock:
        if session_id in _reading:
            return
        _reading.add(session_id)
    threading.Thread(target=_read, args=(session_id,), name="scan-growth", daemon=True).start()


def _read(session_id: str) -> None:
    from app.services import scan_growth
    try:
        found = scan_growth.since_the_scan_before(session_id)
    except Exception:           # History does without it
        found = None
    if found is not None:
        _known.clear()
        _known[session_id] = found
    try:
        _signaller.answered.emit(session_id, found)
    except RuntimeError:        # the app is closing
        pass
    with _lock:                 # last: once it is done, the answer is out
        _reading.discard(session_id)


def _when(started: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(started))


class GrowthSection(QWidget):
    folder_clicked = Signal(str)        # its path
    filled = Signal()                   # it is there now, and takes room

    def __init__(self, title: QLabel, parent=None):
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 2, 0, 2)
        lay.setSpacing(4)
        lay.addWidget(title)
        self._dates = QLabel()
        self._dates.setObjectName("Muted")
        self._dates.setStyleSheet("font-size: 10px;")
        lay.addWidget(self._dates)
        self._rows = QWidget()
        lay.addWidget(self._rows)
        self._note = QLabel()
        self._note.setObjectName("Muted")
        self._note.setStyleSheet("font-size: 10px;")
        self._note.setWordWrap(True)
        lay.addWidget(self._note)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self._session = ""
        self.hide()
        _signaller.answered.connect(self._on_answered)

    def show_for(self, session_id: str):
        """Show what grew up to this scan, as soon as it is known; "" for none."""
        if session_id != self._session:
            self.hide()
        self._session = session_id
        if session_id:
            ask(session_id)

    def _on_answered(self, session_id: str, growth: Growth | None):
        if session_id != self._session or growth is None:
            return
        self._dates.setText(f"{_when(growth.earlier)} → {_when(growth.later)}")
        rows = QWidget()
        grid = QGridLayout(rows)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setVerticalSpacing(4)
        grid.setHorizontalSpacing(12)
        grid.setColumnStretch(0, 1)
        for line, folder in enumerate(growth.folders[:SHOWN]):
            grew = f"+{_format_size(folder.bytes)}"
            name = ElidedLabel(folder.name, mode=Qt.ElideMiddle)
            name.setStyleSheet(f"{_MONO} font-size: 10px;")
            name.setToolTip(folder.path)
            grid.addWidget(name, line, 0)
            new = QLabel(tr("new") if folder.new else "")
            new.setObjectName("Muted")
            new.setStyleSheet("font-size: 10px;")
            grid.addWidget(new, line, 1)
            size = QLabel(grew)
            size.setStyleSheet(f"{_MONO} font-size: 10px; font-weight: bold;")
            grid.addWidget(size, line, 2, Qt.AlignRight)
            show = QPushButton(tr("Show"))
            show.setCursor(Qt.PointingHandCursor)
            show.setObjectName("Subtle")
            show.setStyleSheet("padding: 1px 10px; font-size: 10px; min-height: 16px;")
            show.setAccessibleName(f"{tr('Show')}: {folder.name}, {grew}")
            show.clicked.connect(lambda _=False, path=folder.path: self.folder_clicked.emit(path))
            grid.addWidget(show, line, 3)
        self.layout().replaceWidget(self._rows, rows)
        self._rows.hide()               # or it paints until it is deleted
        self._rows.deleteLater()
        self._rows = rows
        rows.setVisible(bool(growth.folders))
        more = len(growth.folders) - SHOWN
        self._note.setText(
            tr("No folder grew by {size} or more.", size=_format_size(LEAST))
            if not growth.folders else tr("+{n} more", n=more) if more > 0 else "")
        self._note.setVisible(bool(self._note.text()))
        self.show()
        self.filled.emit()
