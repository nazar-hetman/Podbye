"""Find text a window cuts off, measured the way Qt lays it out.

layout_problems(window) lists every visible label, button or check box whose
text needs more room than its widget has, every one placed outside the
window, and a window taller than the screen it is on. Widgets inside a scroll
area are exempt from the outside-the-window rule: being scrolled out of view
is what a scroll area is for.

Shared by the dialog regression tests and the visual audit script.
"""
from __future__ import annotations

from PySide6.QtCore import QPoint, QRect
from PySide6.QtWidgets import QAbstractButton, QAbstractScrollArea, QCheckBox, QLabel, QWidget

TOLERANCE = 1  # px: rounding at fractional scale factors


def _in_scroll_area(widget: QWidget, window: QWidget) -> bool:
    parent = widget.parentWidget()
    while parent is not None and parent is not window:
        if isinstance(parent, QAbstractScrollArea):
            return True
        parent = parent.parentWidget()
    return False


def _scrolls_needlessly(label: QLabel, window: QWidget) -> bool:
    """A label scrolled (partly) out of its scroll area while the window could
    still grow: scrolling is the fallback for a short screen, not a default.
    Only scroll areas that size themselves to their content (ScrollBody)
    promise that; list views with a fixed height do not."""
    area = label.parentWidget()
    while area is not None and area is not window and not isinstance(area, QAbstractScrollArea):
        area = area.parentWidget()
    if not isinstance(area, QAbstractScrollArea) or type(area).__name__ != "ScrollBody":
        return False
    viewport = area.viewport()
    top = label.mapTo(viewport, QPoint(0, 0)).y()
    if top >= 0 and top + label.height() <= viewport.height() + TOLERANCE:
        return False
    screen = window.screen()
    if screen is None:
        return False
    # Room for at least one more line: a window that stops a few pixels
    # short of the screen edge has done all it can.
    room = screen.availableGeometry().height() - window.frameGeometry().height()
    return room >= label.fontMetrics().lineSpacing()


def _label_problem(label: QLabel) -> str:
    if label.pixmap() is not None and not label.pixmap().isNull():
        return ""
    if not label.text():
        return ""
    if hasattr(label, "full_text"):
        # ElidedLabel: shortens on purpose and offers the full text as its
        # tooltip. Only the text it displays has to fit.
        shown = label.fontMetrics().horizontalAdvance(label.text())
        room = label.contentsRect().width()
        return (f"elided text still needs {shown}px width, has {room}"
                if shown > room + TOLERANCE else "")
    if label.wordWrap():
        need = label.heightForWidth(label.width())
        if need > label.height() + TOLERANCE:
            return f"wrapped text needs {need}px height, has {label.height()}"
        widest = label.minimumSizeHint().width()
        if widest > label.width() + TOLERANCE:
            return f"an unbreakable word needs {widest}px width, has {label.width()}"
        return ""
    hint = label.sizeHint()
    if hint.width() > label.width() + TOLERANCE:
        return f"single-line text needs {hint.width()}px width, has {label.width()}"
    if hint.height() > label.height() + TOLERANCE:
        return f"text needs {hint.height()}px height, has {label.height()}"
    return ""


def _button_problem(button: QAbstractButton) -> str:
    if not button.text():
        return ""
    hint = button.sizeHint()
    if hint.width() > button.width() + TOLERANCE:
        return f"button text needs {hint.width()}px width, has {button.width()}"
    if hint.height() > button.height() + TOLERANCE and not isinstance(button, QCheckBox):
        return f"button needs {hint.height()}px height, has {button.height()}"
    return ""


def describe(widget: QWidget) -> str:
    text = widget.text() if hasattr(widget, "text") else ""
    text = (text or "").replace("\n", " ")
    name = widget.objectName() or type(widget).__name__
    return f"{name} {text[:60]!r}"


def layout_problems(window: QWidget, *, check_screen: bool = True) -> list[str]:
    problems = []
    screen = window.screen()
    if check_screen and screen is not None:
        avail = screen.availableGeometry()
        if window.frameGeometry().height() > avail.height() + TOLERANCE:
            problems.append(f"window: {window.frameGeometry().height()}px tall, "
                            f"screen has {avail.height()}")
    bounds = window.rect().adjusted(-TOLERANCE, -TOLERANCE, TOLERANCE, TOLERANCE)
    for widget in window.findChildren(QWidget):
        if not widget.isVisibleTo(window) or not isinstance(widget, (QLabel, QAbstractButton)):
            continue
        if isinstance(widget, QLabel):
            why = _label_problem(widget)
        else:
            why = _button_problem(widget)
        if why:
            problems.append(f"{describe(widget)}: {why}")
        if isinstance(widget, QLabel) and _scrolls_needlessly(widget, window):
            problems.append(f"{describe(widget)}: scrolled out of view although the screen "
                            "has room for the window to grow")
        if not _in_scroll_area(widget, window):
            rect = QRect(widget.mapTo(window, QPoint(0, 0)), widget.size())
            if not bounds.contains(rect):
                problems.append(f"{describe(widget)}: outside the window ({rect.getRect()} "
                                f"not in {window.rect().getRect()})")
    return problems
