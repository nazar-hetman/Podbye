"""Text that fits its window: one rule set for every dialog and popup.

Qt leaves three gaps that clipped text in Podbye's dialogs:

* A path, URL or id has no spaces, so word wrap cannot break it. The label
  then demands its whole width and pushes the window wider than the screen,
  or is cut off. breakable() gives such runs invisible break points.
* A window is sized when it opens. Text that arrives later — the Ask AI
  error, a result summary — wraps onto more lines, but the window does not
  grow, so the last line is cut off. fit_to_content() resizes a window to
  what its layout needs at its current width.
* A window taller than the screen pushes its buttons out of reach.
  fit_to_content() never makes a window taller than the screen's free area;
  the part that can grow goes in a ScrollBody, which scrolls once the screen
  is full while the buttons stay outside it.

TextFitGuard applies the same rules to every QMessageBox (which Podbye does
not lay out itself) and wraps long tooltips, which Qt otherwise draws as one
line however wide.
"""
from __future__ import annotations

import html
import re

from PySide6.QtCore import QEvent, QObject, QRect, QSize, Qt, QTimer
from PySide6.QtGui import QGuiApplication, QKeySequence
from PySide6.QtGui import Qt as _GuiQt  # mightBeRichText lives on QtGui's Qt
from PySide6.QtWidgets import (
    QFrame, QLabel, QMessageBox, QScrollArea, QSizePolicy, QToolTip, QVBoxLayout, QWidget,
)

ZWSP = "\u200b"  # zero-width space: a line-break opportunity that draws nothing

_LONG_RUN = re.compile(r"[^\s\u200b]{24,}")
_BREAK_AFTER = re.compile(r"([\\/._\-:?&=,;|)\]}·])")
_CHUNK = 20


def _chunks(piece: str) -> str:
    if len(piece) <= _CHUNK:
        return piece
    return ZWSP.join(piece[i:i + _CHUNK] for i in range(0, len(piece), _CHUNK))


def breakable(text: str) -> str:
    """*text* with break opportunities inside long unbroken runs.

    Only runs of 24+ characters without a space change. They may then break
    after a path or URL separator, and anything still longer than 20
    characters (a hash, a package id) every 20 characters. Plain text only:
    callers keep rich text and text the user copies away from it.
    """
    if not text:
        return text or ""

    def fix(match):
        run = _BREAK_AFTER.sub(lambda m: m.group(1) + ZWSP, match.group(0))
        return ZWSP.join(_chunks(part) for part in run.split(ZWSP))

    return _LONG_RUN.sub(fix, text)


def unbreakable(text: str) -> str:
    """breakable() undone: the text as the user should copy it."""
    return (text or "").replace(ZWSP, "")


def available_geometry(widget: QWidget):
    screen = widget.screen() if widget is not None else None
    screen = screen or QGuiApplication.primaryScreen()
    return screen.availableGeometry()


def _frame_extra(window: QWidget) -> tuple[int, int]:
    """Width and height the window frame adds (title bar, borders)."""
    if window.isVisible():
        frame, inner = window.frameGeometry(), window.geometry()
        return frame.width() - inner.width(), frame.height() - inner.height()
    return 16, 40  # before the first show: a typical Windows dialog frame


def fit_to_content(window: QWidget, *, shrink: bool = True) -> None:
    """Resize *window* to the height its layout needs at its current width.

    Never taller than the screen's free area (a ScrollBody inside takes the
    difference) and never wider. With shrink=False it only grows. A window
    that would hang off the bottom of the screen moves up.
    """
    layout = window.layout()
    if layout is None:
        return
    # A label that just changed only *posts* its layout request, so caches
    # above it still hold the old height. Drop them now, not on the next
    # event loop turn, or the window is fitted to the text it used to show.
    for body in window.findChildren(ScrollBody):
        inner = body.widget().layout() if body.widget() is not None else None
        if inner is not None:
            inner.invalidate()
            inner.activate()
        body.updateGeometry()
    layout.invalidate()
    layout.activate()
    avail = available_geometry(window)
    extra_w, extra_h = _frame_extra(window)
    width = min(window.width(), max(window.minimumWidth(), avail.width() - extra_w))
    if layout.hasHeightForWidth():
        need = layout.totalHeightForWidth(width)
    else:
        need = layout.totalSizeHint().height()
    need = max(need, layout.totalMinimumSize().height())
    cap = max(window.minimumHeight(), avail.height() - extra_h)
    target = min(max(need, window.minimumHeight()), cap)
    if window.maximumHeight() < target:
        target = window.maximumHeight()
    if width != window.width() or target > window.height() or (shrink and target < window.height()):
        window.resize(width, target)
    keep_on_screen(window)


def keep_on_screen(window: QWidget) -> None:
    """Move a visible window up/left until it is inside the screen's free area."""
    if not window.isVisible():
        return
    avail = available_geometry(window)
    frame = window.frameGeometry()
    dx = min(0, avail.right() - frame.right())
    dy = min(0, avail.bottom() - frame.bottom())
    if dx or dy:
        x = max(avail.left(), frame.left() + dx)
        y = max(avail.top(), frame.top() + dy)
        window.move(x, y)


class ScrollBody(QScrollArea):
    """Content that sizes its window until the screen runs out, then scrolls.

    Reports the content's full height-for-width as its own, so a window
    fitted with fit_to_content() is exactly as tall as the content; when
    the screen cannot fit that, this is the part that gives way. Put the
    buttons outside it so they always stay visible.
    """

    MIN_LINES = 3

    def __init__(self, parent=None, *, max_height: int = 0):
        super().__init__(parent)
        self._max_height = max_height
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Preferred)
        self.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        content = QWidget()
        content.setObjectName("ScrollBodyContent")
        content.setAttribute(Qt.WA_TranslucentBackground)
        self.body = QVBoxLayout(content)
        self.body.setContentsMargins(0, 0, 0, 0)
        self.setWidget(content)
        self.viewport().setAutoFillBackground(False)
        # Text changing inside the content (a label growing a line) reaches
        # the content's own layout, not the layout this area sits in, which
        # keeps the height it cached for us and leaves the window too short.
        content.installEventFilter(self)

    def eventFilter(self, obj, event):
        if obj is self.widget() and event.type() == QEvent.LayoutRequest:
            self.updateGeometry()
        return super().eventFilter(obj, event)

    def addWidget(self, widget, stretch: int = 0):
        self.body.addWidget(widget, stretch)

    def setSpacing(self, spacing: int):
        self.body.setSpacing(spacing)

    def set_max_height(self, value: int):
        self._max_height = value
        self.updateGeometry()

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, width: int) -> int:
        content = self.widget()
        inner = max(0, width - 2 * self.frameWidth())
        if content.layout() is not None and content.layout().hasHeightForWidth():
            need = content.layout().totalHeightForWidth(inner)
        else:
            need = content.sizeHint().height()
        need += 2 * self.frameWidth()
        return min(need, self._max_height) if self._max_height else need

    def sizeHint(self) -> QSize:
        width = self.widget().sizeHint().width() + 2 * self.frameWidth()
        return QSize(width, self.heightForWidth(width))

    def minimumSizeHint(self) -> QSize:
        width = self.widget().minimumSizeHint().width() + 2 * self.frameWidth()
        lines = self.fontMetrics().lineSpacing() * self.MIN_LINES
        return QSize(width, min(self.heightForWidth(max(width, 200)), lines))


# ── Every QMessageBox and tooltip ─────────────────────────────────

_TOOLTIP_LINE = 80  # characters: longer plain lines are wrapped


def wrapped_tooltip(text: str) -> str:
    """A plain tooltip as rich text, which Qt word-wraps; "" if it fits as is."""
    if not text or _GuiQt.mightBeRichText(text):
        return ""
    if all(len(line) <= _TOOLTIP_LINE for line in text.split("\n")):
        return ""
    body = html.escape(breakable(text)).replace("\n", "<br>")
    return f"<p style='white-space:pre-wrap'>{body}</p>"


def fit_message_box(box: QMessageBox) -> None:
    """Make a message box's text wrap, and scroll it when the screen is short.

    QMessageBox fixes its own size from its text, with no limit in height,
    so a long message pushed the buttons off the screen. The label moves
    into a ScrollBody capped to what the screen leaves for it.
    """
    for get, put in ((box.text, box.setText), (box.informativeText, box.setInformativeText)):
        text = get()
        if text and box.textFormat() != Qt.RichText and not (
                box.textFormat() == Qt.AutoText and _GuiQt.mightBeRichText(text)):
            fixed = breakable(text)
            if fixed != text:
                put(fixed)
    label = box.findChild(QLabel, "qt_msgbox_label")
    if label is None or box.property("podbye_text_fit"):
        return
    avail = available_geometry(box)
    room = avail.height() - 220  # title bar, icon row, informative text, buttons
    probe_width = min(max(label.sizeHint().width(), 300), max(300, avail.width() // 2))
    # Measured from the font: at Show time QMessageBox has not yet decided to
    # wrap the label, so the label itself still reports a single line.
    need = label.fontMetrics().boundingRect(
        QRect(0, 0, probe_width, 1 << 24), Qt.TextWordWrap, label.text()).height()
    if need <= room:
        return
    grid = box.layout()
    index = grid.indexOf(label)
    if index < 0:
        return
    row, col, rows, cols = grid.getItemPosition(index)
    grid.removeWidget(label)
    scroll = ScrollBody(max_height=max(room, label.fontMetrics().lineSpacing() * 4))
    scroll.setObjectName("qt_msgbox_scroll")
    # QMessageBox sizes itself from its layout's minimum width; inside a
    # scroll area the label no longer adds to that, so keep its width here.
    scroll.setMinimumWidth(probe_width)
    label.setWordWrap(True)
    scroll.addWidget(label)
    grid.addWidget(scroll, row, col, rows, cols)
    box.setProperty("podbye_text_fit", True)
    # The room above was an estimate of what the icon row and buttons leave.
    # Once the box is on screen its real height is known: hand the rest of
    # the screen to the text, so it scrolls only as much as it must.
    QTimer.singleShot(0, box, lambda: _use_spare_height(box, scroll))


def _use_spare_height(box: QMessageBox, scroll: ScrollBody) -> None:
    try:
        if not box.isVisible():
            return
        # QMessageBox's own sizing turns wrapping off while it measures and
        # leaves it off when the box is narrow enough; inside the scroll area
        # the text must wrap, or it is one line wider than the box.
        label = scroll.widget().findChild(QLabel, "qt_msgbox_label")
        if label is not None:
            label.setWordWrap(True)
        avail = available_geometry(box)
        # Negative when the estimate was short: a real title bar is taller
        # than the offscreen one, and the box then ran off the screen.
        spare = avail.height() - box.frameGeometry().height() - 8
        need = scroll.widget().layout().totalHeightForWidth(scroll.viewport().width())
        change = min(spare, max(0, need - scroll.height()))
        floor = label.fontMetrics().lineSpacing() * 4 if label is not None else 60
        change = max(change, floor - scroll.height())  # never below four lines
        if change == 0:
            return
        scroll.set_max_height(scroll.height() + change)
        # QMessageBox fixes its own size; move that fixed height by as much.
        box.setFixedHeight(box.height() + change)
        # QMessageBox sizes itself again later, from the cap: make the cap the
        # height the text really got, or that pass overshoots the screen.
        box.layout().activate()
        scroll.set_max_height(scroll.height())
        keep_on_screen(box)
    except RuntimeError:
        pass  # closed before the timer fired


def _clean_clipboard() -> None:
    """A copied path must not carry the break points this module added."""
    clipboard = QGuiApplication.clipboard()
    text = clipboard.text()
    if ZWSP in text:
        clipboard.setText(unbreakable(text))


class TextFitGuard(QObject):
    """Application-wide: every QMessageBox and every long tooltip fits."""

    def eventFilter(self, obj, event):
        kind = event.type()
        if kind == QEvent.Show and isinstance(obj, QMessageBox):
            try:
                fit_message_box(obj)
            except RuntimeError:
                pass
        elif (kind == QEvent.KeyPress and isinstance(obj, QMessageBox)
              and event.matches(QKeySequence.Copy)):
            # The box copies its own text on Ctrl+C, after this filter.
            QTimer.singleShot(0, self, _clean_clipboard)
        elif kind == QEvent.ToolTip and isinstance(obj, QWidget):
            rich = wrapped_tooltip(obj.toolTip())
            if rich:
                QToolTip.showText(event.globalPos(), rich, obj)
                return True
        return False


_GUARD: TextFitGuard | None = None


def install(app) -> TextFitGuard:
    """Install the guard once on *app*; returns it."""
    global _GUARD
    if _GUARD is None:
        _GUARD = TextFitGuard(app)
        app.installEventFilter(_GUARD)
    return _GUARD
