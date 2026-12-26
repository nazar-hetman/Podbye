"""Free and used space of each drive, as a card on Home.

The question is asked off the UI thread: a drive that has gone to sleep, or
that is failing, can take seconds to answer. Until it does the card keeps what
it showed before, and before the first answer it is not there at all.
"""
from __future__ import annotations

import threading

from PySide6.QtCore import QObject, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import (QGridLayout, QHBoxLayout, QLabel, QSizePolicy,
                               QVBoxLayout, QWidget)

from app.i18n import tr
from app.models.finding import _format_size
from app.themes.theme_manager import get_palette, theme_signaller
from app.widgets.controls import ElidedLabel
from app.widgets.panels import Panel, apply_tactical_label

# Windows marks a drive the same way, at the same point.
LOW_SPACE = 0.10
_MONO = "font-family: 'JetBrains Mono';"


# ── Reading ──────────────────────────────────────────────────────
#
# A plain daemon thread and a broadcaster nobody owns, as in bin_emptier: the
# answer may come after the screen that asked has been rebuilt or closed.

class _Signaller(QObject):
    measured = Signal(object)       # list[DriveInfo]


_signaller = _Signaller()
_reading = threading.Lock()         # held while a thread is asking
_ask_again = threading.Event()


def ask() -> None:
    """Read the drives. The answer arrives through ``_signaller.measured``."""
    _ask_again.set()
    if _reading.acquire(blocking=False):
        threading.Thread(target=_read, name="drive-space", daemon=True).start()


def _read() -> None:
    from app.services import drives
    try:
        while _ask_again.is_set():
            _ask_again.clear()
            # A disc is always "full", and nothing on it can be cleaned.
            _signaller.measured.emit(
                [d for d in drives.list_drives() if d.kind != "Optical"])
    except RuntimeError:            # the app is closing
        pass
    finally:
        _reading.release()
    if _ask_again.is_set():         # asked between the last check and the release
        ask()


# ── Showing ──────────────────────────────────────────────────────

def is_low(drive) -> bool:
    return drive.free < drive.total * LOW_SPACE


class _UsedBar(QWidget):
    """How much of the drive is used. Painted, so a theme change costs nothing."""

    def __init__(self):
        super().__init__()
        self.setFixedHeight(6)
        self._used, self._low = 0.0, False

    def set_used(self, share: float, low: bool):
        self._used, self._low = min(max(share, 0.0), 1.0), low
        self.update()

    def paintEvent(self, _event):
        p = get_palette()
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor(p["border"]))
        painter.fillRect(QRectF(0, 0, self.width() * self._used, self.height()),
                         QColor(p["risk" if self._low else "accent"]))
        painter.end()


class _DriveCell(QWidget):
    def __init__(self):
        super().__init__()
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(5)
        top = QHBoxLayout()
        top.setSpacing(8)
        # A volume can be mounted in a folder; that path gives way, the number
        # does not.
        self._name = ElidedLabel(mode=Qt.ElideMiddle)
        self._name.setStyleSheet(f"{_MONO} font-size: 13px; font-weight: bold;")
        top.addWidget(self._name, 1)
        self._free = QLabel()
        top.addWidget(self._free)
        lay.addLayout(top)
        self._bar = _UsedBar()
        lay.addWidget(self._bar)
        self._used = QLabel()
        self._used.setObjectName("Muted")
        self._used.setStyleSheet("font-size: 10px;")
        lay.addWidget(self._used)
        self._low = False

    def show_drive(self, drive):
        self._low = is_low(drive)
        name = drive.mountpoint.rstrip("\\/") or drive.mountpoint
        free = tr("{free} free", free=_format_size(drive.free))
        used = tr("{used} used of {total}", used=_format_size(drive.used),
                  total=_format_size(drive.total))
        self._name.setText(name)
        self._free.setText(free)
        self._used.setText(used)
        self._bar.set_used(drive.used / drive.total, self._low)
        self.setAccessibleName(f"{name} {free}, {used}")
        self.restyle()

    def restyle(self):
        color = f" color: {get_palette()['risk']};" if self._low else ""
        self._free.setStyleSheet(f"{_MONO} font-size: 13px;{color}")

    def minimumSizeHint(self) -> QSize:
        """The width at which nothing but a long folder name is shortened."""
        hint = super().minimumSizeHint()
        name = min(self._name.fontMetrics().horizontalAdvance(self._name.full_text()), 60)
        hint.setWidth(max(hint.width(), name + 8 + self._free.sizeHint().width()))
        return hint


class _DriveGrid(QWidget):
    """As many drives side by side as fit without cutting a number."""

    GAP = 24

    def __init__(self):
        super().__init__()
        self._grid = QGridLayout(self)
        self._grid.setContentsMargins(0, 0, 0, 0)
        self._grid.setHorizontalSpacing(self.GAP)
        self._grid.setVerticalSpacing(12)
        self._cells: list[_DriveCell] = []
        self._columns = 0

    def set_drives(self, drives: list):
        while len(self._cells) > len(drives):
            cell = self._cells.pop()
            self._grid.removeWidget(cell)
            cell.hide()             # see HomeScreen._drop
            cell.deleteLater()
        while len(self._cells) < len(drives):
            self._cells.append(_DriveCell())
        for cell, drive in zip(self._cells, drives):
            cell.show_drive(drive)
        self._columns = 0
        self._arrange()

    def restyle(self):
        for cell in self._cells:
            cell.restyle()

    def _cell_width(self) -> int:
        return max((c.minimumSizeHint().width() for c in self._cells), default=0)

    def _arrange(self):
        if not self._cells:
            return
        fits = (self.width() + self.GAP) // (self._cell_width() + self.GAP)
        columns = max(1, min(fits, len(self._cells)))
        if columns == self._columns:
            return
        for index, cell in enumerate(self._cells):
            self._grid.addWidget(cell, index // columns, index % columns)
        for column in range(max(columns, self._grid.columnCount())):
            self._grid.setColumnStretch(column, int(column < columns))
        self._columns = columns
        self.updateGeometry()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._arrange()

    def minimumSizeHint(self) -> QSize:
        """One column: the side-by-side width must not hold the window open."""
        hint = super().minimumSizeHint()
        hint.setWidth(self._cell_width())
        return hint


class DriveSpacePanel(Panel):
    def __init__(self, parent=None):
        super().__init__(parent)
        lay = self.with_layout(vertical=True, margins=(14, 12, 14, 12), spacing=8)
        title = QLabel(tr("DRIVES"))
        title.setObjectName("SectionHeader")
        apply_tactical_label(title, font_size=9, letter_spacing=2)
        lay.addWidget(title)
        self._grid = _DriveGrid()
        lay.addWidget(self._grid)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.hide()
        _signaller.measured.connect(self.set_drives)
        theme_signaller().theme_changed.connect(self._restyle)

    def set_drives(self, drives: list):
        self._grid.set_drives(drives)
        self.setVisible(bool(drives))

    def _restyle(self, _theme: str = ""):
        self._grid.restyle()
