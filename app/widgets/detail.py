"""The parts both detail panels are built from.

Findings and Startups each styled their own boxes, buttons and text, and drifted
until they no longer read as one product (docs/ui-audit-detail-panels.md). The
rule they share now: one column, read top to bottom. Facts have no frame, the
reasons and the action each get one card, and everything that can be done about
the verdict is inside the action card.
"""
from __future__ import annotations

from PySide6.QtCore import QPoint, QRect, QSize, Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QFrame, QHBoxLayout, QLabel, QLayout, QPushButton, QSizePolicy, QTextEdit,
    QVBoxLayout, QWidget)

from app.i18n import tr
from app.models.ai_answers import DETAILED, IN_PROGRESS, QUICK
from app.themes.theme_manager import get_palette
from app.widgets.controls import ElidedLabel, ask_ai_button_qss
from app.widgets.pills import Badge

# Space around a panel, between its blocks, and between lines of one block.
PANEL_MARGINS = (12, 10, 12, 12)
# As wide as either panel gets: about 95 characters of its body text. Findings
# gave its panel 7/11 of any window, which is 1,470px of mostly nothing at 1440p.
PANEL_MAX_WIDTH = 680
BLOCK_GAP = 12
LINE_GAP = 5
# Between one button with its line and the next. Wider than the gap inside such
# a pair, so a line can only be read as belonging to the button above it.
ACTION_GAP = 14

_MONO = "font-family: 'JetBrains Mono'; "
# Named, because the app-wide rule for text boxes is monospace.
_BODY = "font-family: 'Inter'; "

# role -> (font, palette colour)
_TEXT = {
    "title":   (_BODY + "font-size: 16px; font-weight: 700;", "text"),
    "bottom":  (_BODY + "font-size: 13px; font-weight: 500;", "text"),
    "kind":    (_MONO + "font-size: 11px;", "text"),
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


class FactsRow(FlowRow):
    """The type as one small label, then the figures, wrapping when narrow."""

    def __init__(self, parent=None):
        super().__init__(10, parent)
        self.kind = ElidedLabel("")
        self.figures = ElidedLabel("")
        for label in (self.kind, self.figures):
            # Ignored, their own policy, counts as no width at all in a row
            # that asks each item how wide it wants to be.
            label.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Preferred)
        self.add(self.kind, self.figures)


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
class ActionStep(QWidget):
    """One button and, right under it, what pressing it does.

    One line used to serve the whole card. Above two buttons it described the
    first and read as if it were about both. When the button is off, its line
    says why.
    """

    def __init__(self, button: QPushButton, parent=None):
        super().__init__(parent)
        self.button = button
        self.note = QLabel("")
        self.note.setWordWrap(True)
        self._column = QVBoxLayout(self)
        self._column.setContentsMargins(0, 0, 0, 0)
        self._column.setSpacing(4)
        self._column.addWidget(button)
        self._column.addWidget(self.note)
        self.offer(False)

    def offer(self, shown: bool, note: str = "", tone: str = "text_dim",
              shrink: bool = False):
        """*shrink* keeps a button that is off from being the widest thing."""
        self.button.setVisible(shown)
        self.note.setText(note if shown else "")
        self.note.setVisible(bool(shown and note))
        self.note.setStyleSheet(text_qss("note", tone))
        self._column.setAlignment(
            self.button, Qt.AlignLeft if shrink else Qt.Alignment())
        self.setVisible(shown)


class AnswerBox(QWidget):
    """The AI's half of the Why card: a quick answer, a detailed one, or both.

    Quick and Detailed are views. Pressing one never runs anything; it shows
    the answer that is there, or says what that analysis would read. The button
    beside them is the only thing that starts one, and it is named for what it
    does: "Ask AI" and "Run detailed analysis" where there is no answer yet,
    "Ask again" where pressing it replaces the one on screen.
    """

    # depth, and whether this replaces a saved answer
    asked = Signal(str, bool)

    def __init__(self, parent=None, quick_reads: str = ""):
        super().__init__(parent)
        self._quick_reads = quick_reads or tr(
            "Goes by the name, place and size only. Says what this is and "
            "what happens if you remove it.")
        column = QVBoxLayout(self)
        column.setContentsMargins(0, 6, 0, 0)
        column.setSpacing(LINE_GAP)
        self.rule = QFrame()
        self.rule.setFixedHeight(1)
        column.addWidget(self.rule)

        self._answers: dict = {}
        self._deep = False
        self._can_ask = True
        self._subject = None
        # subject -> the view last chosen for it, for as long as the app runs.
        self._views: dict = {}
        self.view = QUICK

        self.tabs = {QUICK: QPushButton(tr("Quick")),
                     DETAILED: QPushButton(tr("Detailed"))}
        for depth, tab in self.tabs.items():
            tab.setCheckable(True)
            tab.setCursor(Qt.PointingHandCursor)
            tab.clicked.connect(lambda _on=False, d=depth: self.show_view(d))
        self.title = QLabel(tr("AI ANALYSIS"))
        self.button = QPushButton(tr("Ask AI"))
        self.button.setCursor(Qt.PointingHandCursor)
        self.button.clicked.connect(self._on_button)
        header = FlowRow()
        header.add(self.title, *self.tabs.values(), self.button)
        column.addWidget(header)

        self.caption = QLabel("")
        self.caption.setWordWrap(True)
        column.addWidget(self.caption)
        # What a note says is Podbye's; what the text box holds is the model's.
        self.note = QLabel("")
        self.note.setWordWrap(True)
        column.addWidget(self.note)
        # How this answer stands to Podbye's own rule, when the two differ.
        self.stance = QLabel("")
        self.stance.setWordWrap(True)
        column.addWidget(self.stance)
        self._stance = ""
        self.text = QTextEdit()
        self.text.setReadOnly(True)
        self.text.document().setDocumentMargin(0)
        self.text.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.text.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.text.setFrameShape(QFrame.NoFrame)
        self.text.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.text.document().documentLayout().documentSizeChanged.connect(
            self.fit_text)
        column.addWidget(self.text)
        self.restyle()

    # ── state ─────────────────────────────────────────────────────

    def set_answers(self, subject, answers: dict, *, deep: bool,
                    can_ask: bool = True):
        """Show *subject*'s answers. *deep* offers the detailed view at all."""
        self._answers = answers
        self._deep = bool(deep) or bool(self._state(DETAILED).get("text"))
        self._can_ask = bool(can_ask)
        self._subject = subject
        view = self._views.get(subject)
        if view is None:
            only_detailed = (self._state(DETAILED).get("text")
                             and not self._state(QUICK).get("text"))
            view = DETAILED if only_detailed else QUICK
        self.view = view if self._deep else QUICK
        self._render()

    def set_stance(self, text: str):
        """Say that this item's answer and Podbye's rules differ, or "" ."""
        self._stance = text
        self._render()

    def show_view(self, depth: str):
        self.view = depth
        if self._subject is not None:
            self._views[self._subject] = depth
        self._render()

    def _state(self, depth: str) -> dict:
        return self._answers.get(depth) or {}

    def _has_answer(self, depth: str) -> bool:
        state = self._state(depth)
        return state.get("status") in ("ready", "done") and bool(state.get("text"))

    def _on_button(self):
        self.asked.emit(self.view, self._has_answer(self.view))

    # ── drawing ───────────────────────────────────────────────────

    def _render(self):
        state = self._state(self.view)
        status = state.get("status") or "none"
        answered = self._has_answer(self.view)
        busy = status in IN_PROGRESS
        detailed = self.view == DETAILED
        for depth, tab in self.tabs.items():
            tab.setVisible(self._deep)
            tab.setChecked(depth == self.view)
            tab.setToolTip("" if self._has_answer(depth) else tr("Not run yet"))

        self.button.setVisible(self._can_ask or busy)
        self.button.setEnabled(not busy)
        self.button.setText(
            tr("Asking AI…") if busy else tr("Ask again") if answered
            else tr("Run detailed analysis") if detailed else tr("Ask AI"))
        self.button.setToolTip(
            tr("Generate a new explanation and replace the saved one")
            if answered and not busy else "")

        caption = note = ""
        tone = ""
        if busy:
            tone = "review"
            caption = (tr("Analyzing") if status in ("analyzing", "running")
                       else tr("Stopping") if status == "stopping" else tr("Queued"))
            note = (tr("Stopping… waiting for the AI server to finish the request it is "
                       "already working on.") if status == "stopping"
                    else tr("Reasoning will appear when analysis finishes."))
        elif answered:
            language = (state.get("language") or "").strip()
            caption = " · ".join(filter(None, (
                tr("AI answer · {lang}").format(lang=tr(language)) if language
                else tr("AI answer · original language unknown"),
                "" if not self._deep else tr("from what is on the disk") if detailed
                else tr("from the name, place and size"))))
            if state.get("error"):
                note = (tr("Stopped. This is still the saved answer.")
                        if state["error"] == "cancelled" else
                        tr("The new answer failed, so this is still the saved one.")
                        + " " + _ai_error(state["error"]))
        elif status in ("failed", "error"):
            tone = "risk"
            caption = tr("Unavailable")
            note = _ai_error(state.get("error") or tr("Unknown error"))
        elif status == "cancelled":
            tone = "risk"
            caption = tr("Stopped")
            note = tr("Analysis was cancelled.")
        elif status == "unconfigured":
            caption = tr("No AI model configured · not analyzed")
        elif self._deep and self._can_ask:
            note = (tr("Measures the folder first. Says what takes the space and which "
                       "of it can be made again.") if detailed else
                    self._quick_reads)
        self.caption.setText(caption)
        self.caption.setVisible(bool(caption))
        self.caption.setStyleSheet(text_qss("caption", tone))
        self.note.setText(note)
        self.note.setVisible(bool(note))
        self.note.setStyleSheet(text_qss("note", tone))
        self.stance.setText(self._stance)
        self.stance.setVisible(bool(self._stance) and answered)
        self.stance.setStyleSheet(text_qss("note", "review"))
        if answered and self.text.toPlainText() != state["text"]:
            self.text.setPlainText(state["text"])
        self.text.setVisible(answered)
        if answered:
            self.fit_text()
        self.setVisible(self._can_ask or busy or answered or bool(caption))

    def fit_text(self, _size=None):
        """As tall as the text, so the panel is the only thing that scrolls.

        Two lines at least, so a short answer replacing a long one does not
        collapse the card. The chrome is measured: a QTextEdit's padding and
        frame are not in its document's height.
        """
        edit = self.text
        doc = edit.document()
        doc.setTextWidth(max(1, edit.viewport().width()))
        chrome = edit.height() - edit.viewport().height()
        if not 0 <= chrome <= 64:
            chrome = 0
        edit.setFixedHeight(max(int(doc.size().height()),
                                int(edit.fontMetrics().lineSpacing() * 2))
                            + chrome + 2)

    def restyle(self):
        p = get_palette()
        self.rule.setStyleSheet(f"background: {p.get('border', '#213028')}; border: none;")
        self.title.setStyleSheet(text_qss("sub"))
        self.text.setStyleSheet(f"QTextEdit {{ {text_qss('prose')} }}")
        self.button.setStyleSheet(ask_ai_button_qss())
        for tab in self.tabs.values():
            tab.setStyleSheet(
                "QPushButton { background: transparent; border: none; "
                "border-bottom: 2px solid transparent; border-radius: 0px; "
                "min-height: 22px; max-height: 22px; padding: 0px 6px; "
                f"font-size: 11px; color: {p.get('text_dim', '#8a9b8f')}; }}"
                f"QPushButton:hover {{ color: {p.get('text', '#d6e2da')}; }}"
                f"QPushButton:checked {{ color: {p.get('text', '#d6e2da')}; "
                f"font-weight: 600; border-bottom-color: {p.get('accent', '#7cc596')}; }}"
                f"QPushButton:focus {{ color: {p.get('accent', '#7cc596')}; }}")
        self._render()


def _ai_error(error: str) -> str:
    from app.services.ai_explainer import explain_ai_error
    return explain_ai_error(error)
