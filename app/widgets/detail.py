"""The parts both detail panels are built from.

Findings and Startups each styled their own boxes, buttons and text, and drifted
until they no longer read as one product (docs/ui-audit-detail-panels.md). The
rule they share now: one column, read top to bottom. Facts have no frame, the
reasons and the action each get one card, and everything that can be done about
the verdict is inside the action card.
"""
from __future__ import annotations

from PySide6.QtCore import QPoint, QRect, QSize, Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QFrame, QHBoxLayout, QLabel, QLayout, QPushButton, QSizePolicy, QVBoxLayout,
    QWidget)

from app.themes.theme_manager import get_palette
from app.widgets.pills import Badge

# Space around a panel, between its blocks, and between lines of one block.
PANEL_MARGINS = (12, 10, 12, 12)
BLOCK_GAP = 12
LINE_GAP = 5

_MONO = "font-family: 'JetBrains Mono'; "
# Named, because the app-wide rule for text boxes is monospace.
_BODY = "font-family: 'Inter'; "

# role -> (font, palette colour)
_TEXT = {
    "title":   (_BODY + "font-size: 16px; font-weight: 700;", "text"),
    "kind":    (_MONO + "font-size: 11px;", "text_dim"),
    "path":    (_MONO + "font-size: 11px;", "text_faint"),
    "caption": (_MONO + "font-size: 11px;", "text_dim"),
    "sub":     (_MONO + "font-size: 10px; letter-spacing: 1px;", "text_dim"),
    "state":   (_MONO + "font-size: 18px; font-weight: 700;", "text"),
    "reason":  (_BODY + "font-size: 13px; font-weight: 650;", "text"),
    "advice":  (_BODY + "font-size: 12px;", "text_dim"),
    "prose":   (_BODY + "font-size: 12px;", "text"),
    "note":    (_BODY + "font-size: 11px;", "text_dim"),
}


def text_qss(role: str, tone: str = "") -> str:
    """The one style for *role*; *tone* is a palette key that overrides its colour."""
    font, colour = _TEXT[role]
    return (f"background: transparent; border: none; padding: 0; {font} "
            f"color: {get_palette().get(tone or colour, '#8a9b8f')};")


def _soft(colour: str, alpha: int) -> str:
    c = QColor(colour)
    return f"rgba({c.red()}, {c.green()}, {c.blue()}, {alpha})"


def style_button(button: QPushButton, kind: str) -> None:
    """Dress *button* as one of the four a detail panel has.

    "main"    the one action the verdict supports: accent, full width
    "other"   another action on the same card
    "danger"  removal the verdict does not suggest: outlined, never filled
    "small"   the everyday actions under the cards
    """
    p = get_palette()
    text = p.get("text", "#d6e2da")
    border = p.get("border_alt", "#2b3d33")
    fill, colour, line = p.get("panel_alt", "#18241e"), text, border
    hover_fill, hover_line = p.get("panel_hover", "#1d2c25"), p.get(
        "border_hover", "#3a5648")
    weight = 500
    if kind == "main":
        fill = line = p.get("accent", "#7cc596")
        hover_fill = hover_line = p.get("accent_hover", fill)
        colour, weight = p.get("on_accent", "#080d0a"), 600
    elif kind == "danger":
        colour = p.get("risk", "#d68a78")
        fill, line = "transparent", _soft(colour, 110)
        hover_fill, hover_line = p.get("risk_soft", "#2e1f1c"), colour
    size, height, pad = (11, 24, 10) if kind == "small" else (12, 32, 12)
    # min-height is stated because the app-wide button rule sets one of 28px,
    # which padding is then added to: 5px of padding came out 40px tall.
    button.setStyleSheet(
        f"QPushButton {{ font-size: {size}px; font-weight: {weight}; "
        f"min-height: {height}px; max-height: {height}px; padding: 0px {pad}px; "
        f"color: {colour}; background: {fill}; border: 1px solid {line}; "
        f"border-radius: 2px; }}"
        f"QPushButton:hover {{ background: {hover_fill}; border-color: {hover_line}; }}"
        f"QPushButton:focus {{ border-color: {text}; }}"
        f"QPushButton:disabled {{ color: {p.get('text_faint', '#57685e')}; "
        f"background: transparent; border: 1px solid {p.get('border', '#213028')}; }}")


class WrapLabel(QLabel):
    """A wrapping label that asks for its one-line width.

    A plain wrapping QLabel hints at some squarish shape of its own, which a
    row that wraps cannot use to tell whether the text fits beside a badge.
    """

    def __init__(self, text: str = "", parent=None):
        super().__init__(text, parent)
        self.setWordWrap(True)

    def sizeHint(self) -> QSize:
        self.ensurePolished()
        width = self.fontMetrics().horizontalAdvance(self.text()) + 4
        return QSize(width, self.heightForWidth(width))

    def minimumSizeHint(self) -> QSize:
        self.ensurePolished()
        fm = self.fontMetrics()
        longest = max((fm.horizontalAdvance(w) for w in self.text().split()),
                      default=0)
        return QSize(longest + 4, fm.height())


class FlowLayout(QLayout):
    """Left to right, starting a new line when the next item does not fit."""

    def __init__(self, parent=None, spacing: int = 6):
        super().__init__(parent)
        self._items: list = []
        self.setContentsMargins(0, 0, 0, 0)
        self.setSpacing(spacing)

    def addItem(self, item):
        self._items.append(item)

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, index: int):
        return self._items[index] if 0 <= index < len(self._items) else None

    def takeAt(self, index: int):
        return self._items.pop(index) if 0 <= index < len(self._items) else None

    def expandingDirections(self):
        return Qt.Orientation(0)

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, width: int) -> int:
        return self._arrange(QRect(0, 0, width, 0), move=False)

    def setGeometry(self, rect: QRect):
        super().setGeometry(rect)
        self._arrange(rect, move=True)

    def sizeHint(self) -> QSize:
        shown = [i.sizeHint() for i in self._items if not i.isEmpty()]
        return QSize(sum(s.width() for s in shown)
                     + self.spacing() * max(0, len(shown) - 1),
                     max((s.height() for s in shown), default=0))

    def minimumSize(self) -> QSize:
        shown = [i.minimumSize() for i in self._items if not i.isEmpty()]
        return QSize(max((s.width() for s in shown), default=0),
                     max((s.height() for s in shown), default=0))

    def _arrange(self, rect: QRect, *, move: bool) -> int:
        gap = self.spacing()
        lines, line, used = [], [], 0
        for item in self._items:
            if item.isEmpty():
                continue
            width = min(item.sizeHint().width(), max(1, rect.width()))
            if line and used + gap + width > rect.width():
                lines.append(line)
                line, used = [], 0
            used += (gap if line else 0) + width
            line.append((item, width))
        if line:
            lines.append(line)

        y = rect.y()
        for line in lines:
            sized = [(item, width,
                      item.heightForWidth(width) if item.hasHeightForWidth()
                      else item.sizeHint().height()) for item, width in line]
            tallest = max(h for _i, _w, h in sized)
            x = rect.x()
            for item, width, height in sized:
                if move:
                    item.setGeometry(QRect(
                        QPoint(x, y + (tallest - height) // 2),
                        QSize(width, height)))
                x += width + gap
            y += tallest + min(gap, 6)
        return max(0, y - min(gap, 6) - rect.y()) if lines else 0


class FlowRow(QWidget):
    """A row of widgets that wraps instead of overflowing."""

    def __init__(self, spacing: int = 6, parent=None):
        super().__init__(parent)
        self.flow = FlowLayout(self, spacing)
        policy = QSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        policy.setHeightForWidth(True)
        self.setSizePolicy(policy)

    def add(self, *widgets):
        for widget in widgets:
            self.flow.addWidget(widget)


class VerdictLine(FlowRow):
    """The verdict, once: the shared badge and how sure Podbye is, or why."""

    def __init__(self, parent=None):
        super().__init__(10, parent)
        self.badge = Badge("", "info")
        self.caption = WrapLabel()
        self.add(self.badge, self.caption)

    def restyle(self):
        self.badge.refresh_style()
        self.caption.setStyleSheet(text_qss("caption"))


class DetailCard(QFrame):
    """The one framed block. Cards sit in the column and never in each other."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("DetailCard")
        self.body = QVBoxLayout(self)
        self.body.setContentsMargins(12, 10, 12, 12)
        self.body.setSpacing(LINE_GAP)

    def add_header(self, *widgets, trailing: QWidget | None = None) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(8)
        for widget in widgets:
            row.addWidget(widget, alignment=Qt.AlignVCenter)
        row.addStretch()
        if trailing is not None:
            row.addWidget(trailing, alignment=Qt.AlignVCenter)
        self.body.addLayout(row)
        return row

    def restyle(self):
        p = get_palette()
        self.setStyleSheet(
            f"QFrame#DetailCard {{ background: {p.get('panel', '#141d18')}; "
            f"border: 1px solid {p.get('border', '#213028')}; "
            "border-radius: 2px; }")
