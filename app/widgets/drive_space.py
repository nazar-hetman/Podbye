"""Free and used space of each drive, each in a card of its own on Home.

The drives are asked off the UI thread: one that has gone to sleep, that is
failing or that is a network drive out of reach can take long to answer. Until
it does its card keeps what it showed before; a drive that never answered, or
has nothing to tell, has none.
"""
from __future__ import annotations

import threading

from PySide6.QtCore import QObject, QRectF, QSize, Signal
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import (QGridLayout, QHBoxLayout, QLabel, QSizePolicy,
                               QVBoxLayout, QWidget)

from app.i18n import tr
from app.models.finding import _format_size
from app.themes.theme_manager import get_palette, theme_signaller
from app.widgets.panels import Panel, apply_tactical_label

# Windows marks a drive the same way, at the same point.
LOW_SPACE = 0.10
# What is worth saying about a drive. An internal one goes without.
_KIND = {"usb": "USB", "network": "Network", "card": "Memory card",
         "removable": "Removable", "optical": "Disc"}
_MONO = "font-family: 'JetBrains Mono';"


# ── Reading ──────────────────────────────────────────────────────
#
# Plain daemon threads and a broadcaster nobody owns, as in bin_emptier: an
# answer may come after the screen that asked has been rebuilt or closed. Each
# drive has a thread of its own, so one that hangs delays no other.

class _Signaller(QObject):
    listed = Signal(object)         # the roots in use now
    answered = Signal(str, object)  # root, DriveInfo or None


_signaller = _Signaller()
_lock = threading.Lock()
_reading: set[str] = set()          # roots a thread is asking
_ask_again: set[str] = set()        # and those asked for meanwhile


def ask() -> None:
    """Read the drives. The answers arrive through ``_signaller``."""
    from app.services import drives
    roots = drives.drive_roots()
    _signaller.listed.emit(roots)
    with _lock:
        idle = [root for root in roots if root not in _reading]
        _ask_again.update(_reading.intersection(roots))
        _reading.update(idle)
    for root in idle:
        threading.Thread(target=_read, args=(root,), name="drive-space", daemon=True).start()


def _read(root: str) -> None:
    from app.services import drives
    while True:
        try:
            found = drives.space_of(root)
        except Exception:           # whatever it was, the drive is asked again
            found = None
        try:
            _signaller.answered.emit(root, found)
        except RuntimeError:        # the app is closing
            pass
        with _lock:
            if root not in _ask_again:
                _reading.discard(root)
                return
            _ask_again.discard(root)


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


class _DriveCell(Panel):
    def __init__(self):
        super().__init__()
        lay = self.with_layout(vertical=True, margins=(14, 11, 14, 11), spacing=5)
        top = QHBoxLayout()
        top.setSpacing(8)
        self._name = QLabel()
        self._name.setStyleSheet(f"{_MONO} font-size: 13px; font-weight: bold;")
        top.addWidget(self._name)
        self._kind = QLabel()
        self._kind.setObjectName("Muted")
        self._kind.setStyleSheet("font-size: 10px;")
        top.addWidget(self._kind)
        top.addStretch(1)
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
        name = drive.mountpoint.rstrip("\\")
        free = tr("{free} free", free=_format_size(drive.free))
        used = tr("{used} used of {total}", used=_format_size(drive.used),
                  total=_format_size(drive.total))
        kind = tr(_KIND[drive.place]) if drive.place in _KIND else ""
        self._name.setText(name)
        self._kind.setText(kind)
        self._kind.setVisible(bool(kind))
        self._free.setText(free)
        self._used.setText(used)
        self._bar.set_used(drive.used / drive.total, self._low)
        self.setAccessibleName(" ".join(filter(None, (name, kind, f"{free}, {used}"))))
        self.restyle()

    def restyle(self):
        color = f" color: {get_palette()['risk']};" if self._low else ""
        self._free.setStyleSheet(f"{_MONO} font-size: 13px;{color}")


class _DriveGrid(QWidget):
    """As many cards side by side as fit without cutting a number."""

    GAP = 12
    WIDEST = 4          # more in a row are too narrow to compare at a glance

    def __init__(self):
        super().__init__()
        self._grid = QGridLayout(self)
        self._grid.setContentsMargins(0, 0, 0, 0)
        self._grid.setHorizontalSpacing(self.GAP)
        self._grid.setVerticalSpacing(self.GAP)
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
        columns = max(1, min(fits, len(self._cells), self.WIDEST))
        # Five as 3 + 2, not 4 + 1: a card alone in the last row looks left over.
        while columns > 2 and len(self._cells) % columns == 1:
            columns -= 1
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


class DriveSpacePanel(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)
        title = QLabel(tr("DRIVES"))
        title.setObjectName("SectionHeader")
        apply_tactical_label(title, font_size=9, letter_spacing=2)
        lay.addWidget(title)
        self._grid = _DriveGrid()
        lay.addWidget(self._grid)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.hide()
        self._present: set[str] = set()
        self._shown: list = []
        _signaller.listed.connect(self._on_listed)
        _signaller.answered.connect(self._on_answered)
        theme_signaller().theme_changed.connect(self._restyle)

    def _on_listed(self, roots: list):
        self._present = set(roots)
        self.set_drives([d for d in self._shown if d.mountpoint in self._present])

    def _on_answered(self, root: str, drive):
        if root not in self._present:
            return                  # unplugged while it was being asked
        others = [d for d in self._shown if d.mountpoint != root]
        self.set_drives(sorted(others + ([drive] if drive else []),
                               key=lambda d: d.mountpoint))

    def set_drives(self, drives: list):
        if drives == self._shown:
            return
        self._shown = list(drives)
        self._grid.set_drives(drives)
        self.setVisible(bool(drives))

    def _restyle(self, _theme: str = ""):
        self._grid.restyle()
