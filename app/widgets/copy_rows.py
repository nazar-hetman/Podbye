"""The copies of one file, each with its own way to its place.

One "Open in Explorer" under the list went to the first copy only, which is the
one that stays. To compare the copies, every other path had to be typed.
"""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFrame, QLabel, QPushButton, QVBoxLayout, QWidget

from app.i18n import tr
from app.widgets.controls import ElidedLabel
from app.widgets.detail import FlowRow, style_button, text_qss

PAGE = 10       # copies shown at first, and added by each click on "more"


class _CopyRow(QFrame):
    def __init__(self, open_cb, copy_cb):
        super().__init__()
        self._path = ""
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 4, 0, 6)
        lay.setSpacing(3)
        self.title = QLabel()
        self.title.setWordWrap(True)
        # Cut in the middle: the drive and the name are what tells copies apart.
        self.place = ElidedLabel("", mode=Qt.ElideMiddle)
        self.facts = QLabel()
        self.facts.setWordWrap(True)
        self.show_btn = QPushButton(tr("Show in Explorer"))
        self.copy_btn = QPushButton(tr("Copy path"))
        self.show_btn.clicked.connect(lambda: open_cb(self._path))
        self.copy_btn.clicked.connect(lambda: copy_cb(self._path))
        buttons = FlowRow()
        buttons.add(self.show_btn, self.copy_btn)
        for widget in (self.title, self.place, self.facts, buttons):
            lay.addWidget(widget)

    def bind(self, title: str, path: str, facts: str, reachable: bool):
        self._path = path
        self.title.setText(title)
        self.place.setText(path)
        self.facts.setText(facts)
        self.show_btn.setEnabled(reachable)
        # Every row has the same two buttons; a screen reader needs the place.
        self.show_btn.setAccessibleName(f"{tr('Show in Explorer')}: {path}")
        self.copy_btn.setAccessibleName(f"{tr('Copy path')}: {path}")
        self.restyle()

    def restyle(self):
        self.title.setStyleSheet(text_qss("reason"))
        self.place.setStyleSheet(text_qss("path"))
        self.facts.setStyleSheet(text_qss("caption"))
        for button in (self.show_btn, self.copy_btn):
            button.setCursor(Qt.PointingHandCursor)
            style_button(button, "small")


class CopyRows(QWidget):
    """A list of copies: ``(title, path, facts, can it be opened)`` each."""

    def __init__(self, open_cb, copy_cb, parent=None):
        super().__init__(parent)
        self._callbacks = open_cb, copy_cb
        self._copies: list[tuple] = []
        self._shown = PAGE
        self.rows: list[_CopyRow] = []
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(2)
        self._list = QVBoxLayout()
        self._list.setSpacing(2)
        lay.addLayout(self._list)
        self.nothing = QLabel(tr("No duplicate locations were captured for this saved group."))
        self.nothing.setWordWrap(True)
        lay.addWidget(self.nothing)
        self.more = QPushButton()
        self.more.setCursor(Qt.PointingHandCursor)
        self.more.clicked.connect(self._show_more)
        lay.addWidget(self.more, alignment=Qt.AlignLeft)

    def set_copies(self, copies: list[tuple]):
        if [c[1] for c in copies] != [c[1] for c in self._copies]:
            self._shown = PAGE
        self._copies = list(copies)
        self._render()

    def _show_more(self):
        self._shown += PAGE
        self._render()

    def _render(self):
        shown = self._copies[:self._shown]
        while len(self.rows) < len(shown):
            row = _CopyRow(*self._callbacks)
            self.rows.append(row)
            self._list.addWidget(row)
        for row, copy in zip(self.rows, shown):
            row.bind(*copy)
        for index, row in enumerate(self.rows):
            row.setVisible(index < len(shown))
        hidden = len(self._copies) - len(shown)
        self.more.setText(tr("+{n} more", n=hidden))
        self.more.setVisible(hidden > 0)
        self.nothing.setVisible(not self._copies)
        self.restyle()

    def restyle(self):
        self.nothing.setStyleSheet(text_qss("note"))
        style_button(self.more, "small")
        for row in self.rows:
            row.restyle()

    def text(self) -> str:
        """Everything the list says, whole paths included."""
        return "\n".join("\n".join(copy[:3]) for copy in self._copies)
