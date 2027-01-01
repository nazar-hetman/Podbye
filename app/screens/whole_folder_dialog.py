"""The first of two questions before a folder of several projects goes as a whole.

It names what is inside, with sizes, and what stays. When the Recycle Bin can't
hold the folder it says so here, before anything is checked or started. Saying
yes removes nothing: the usual cleanup or permanent-deletion question follows,
after every file has been checked.
"""
from __future__ import annotations

import os

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog, QHBoxLayout, QLabel, QPlainTextEdit, QPushButton, QVBoxLayout

from app.i18n import tr, tr_count
from app.models import detail_actions, whole_folder
from app.models.detail_actions import BIN_OFF, NO_BIN, ONLY_PERMANENT, BinOutlook
from app.models.finding import _format_size
from app.models.whole_folder import WholeFolder
from app.services import folder_look
from app.services.workers import stop_worker
from app.themes.theme_manager import get_palette
from app.widgets.detail import style_button

_SHOWN = 200        # lines in a list before "+n more"


def bin_warning(whole: WholeFolder, outlook: BinOutlook, may_not_fit: bool = False) -> str:
    """Why this can't be restored afterwards, or "" when the Recycle Bin has room."""
    drive = os.path.splitdrive(os.path.normpath(whole.item["path"]))[0]
    final = tr("It can only be deleted permanently, and that can't be undone.")
    if outlook.fit == BIN_OFF:
        return tr("The Recycle Bin is turned off for {drive}.", drive=drive) + " " + final
    if outlook.fit == NO_BIN:
        return tr("{drive} has no Recycle Bin.", drive=drive) + " " + final
    if outlook.fit in ONLY_PERMANENT:
        return tr("This folder does not fit in the Recycle Bin. It is {size}, and the bin on "
                  "{drive} holds {limit}.", drive=drive, size=_format_size(whole.size),
                  limit=_format_size(outlook.limit_bytes)) + " " + final
    if may_not_fit:
        return tr("This folder may not fit in the Recycle Bin on {drive}. If it does not, "
                  "Podbye moves nothing and asks whether to delete it permanently.", drive=drive)
    return ""


def _why(one) -> str:
    return {
        folder_look.LINK: tr("a link"),
        folder_look.SYSTEM_NAME: tr("named like a Windows folder"),
        folder_look.UNREADABLE: tr("could not be read"),
        folder_look.CHANGED: tr("changed since the scan, or could not be checked"),
    }.get(one.why) or tr("protected, kept or has an uninstaller")


class WholeFolderDialog(QDialog):
    """*findings* are the scan's. ``whole`` is what was agreed to, once it was."""

    def __init__(self, whole: WholeFolder, findings=(), *, parent=None):
        super().__init__(parent)
        self.whole = whole
        self.setWindowTitle(tr("Delete whole folder?"))
        self.setModal(True)
        self.resize(640, 480)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 22, 24, 22)
        layout.setSpacing(10)

        def say(text, style=""):
            label = QLabel(text)
            label.setTextFormat(Qt.PlainText)
            label.setWordWrap(True)
            label.setStyleSheet(style)
            layout.addWidget(label)
            return label

        self._head = say("", "font-size: 15px; font-weight: 600;")
        self._inside = say("")
        self._going = self._list()
        layout.addWidget(self._going, stretch=3)
        self._stays_text = say(tr("Stays, with the folders around it:"))
        self._staying = self._list()
        layout.addWidget(self._staying, stretch=1)
        self._warning = say("")
        self._next = say("")

        row = QHBoxLayout()
        row.setSpacing(10)
        row.addStretch()
        self._cancel = QPushButton(tr("Cancel"))
        self._cancel.setDefault(True)
        self._cancel.clicked.connect(self.reject)
        row.addWidget(self._cancel)
        self._continue = QPushButton()
        style_button(self._continue, "danger")
        self._continue.setAutoDefault(False)
        self._continue.clicked.connect(self.accept)
        row.addWidget(self._continue)
        layout.addLayout(row)
        self._show(whole)
        self._continue.setEnabled(False)
        self._next.setText(tr("Looking through the folder…"))
        self._cancel.setFocus()
        self._fit()
        self._look = folder_look.LookWorker(
            whole.item["path"], tuple(whole.item["contained_paths"]), findings)
        self._look.progress.connect(self._on_progress)
        self._look.looked.connect(self._on_looked)
        self._look.start()

    def _on_progress(self, entries: int):
        self._next.setText(tr("Looking through the folder…") + " " + f"{entries:,}")

    def _on_looked(self, found):
        if found is None or found.cancelled:
            self._next.setText(tr("Podbye could not look through this folder, so nothing "
                                  "can be removed. Scan this location again."))
            return
        self.whole = whole_folder.with_look(self.whole, found)
        self._show(self.whole)
        self._continue.setEnabled(True)
        self._next.setText(tr("Nothing is removed yet. Podbye checks every file first and then "
                              "asks once more."))
        self._fit()

    def done(self, code):
        stop_worker(self._look)
        super().done(code)

    def _show(self, whole: WholeFolder):
        outlook = detail_actions.bin_outlook(whole.item)
        self._head.setText(os.path.normpath(whole.item["path"]) + "  ·  "
                           + _format_size(whole.size))
        projects = sum(one.project for one in whole.going)
        others = len(whole.going) - projects
        counted = [tr_count("{n} projects", projects, singular="{n} project", n=f"{projects:,}")
                   ] if projects else []
        if others:
            counted.append(tr_count("{n} other items", others, singular="{n} other item",
                                    n=f"{others:,}"))
        what = " · ".join(counted)
        if whole.staying:
            inside = (tr("Everything listed here goes: {what}.", what=what)
                      if counted else tr("Everything in it goes, except what is listed below."))
        else:
            inside = (tr("Everything in it goes: {what}.", what=what) if counted else
                      tr("Everything in it goes. This scan listed nothing in it separately."))
        self._inside.setText(inside)
        lines = self._lines(whole.going, whole.item["path"])
        if whole.loose and whole.going:
            lines.append(f"{_format_size(whole.loose)}  ·  " + tr("files that belong to none of these"))
        self._going.setPlainText("\n".join(lines))
        self._going.setVisible(bool(lines))
        self._staying.setPlainText("\n".join(
            self._lines(whole.staying, whole.item["path"], _why)))
        for widget in (self._stays_text, self._staying):
            widget.setVisible(bool(whole.staying))

        warning = bin_warning(whole, outlook, detail_actions.may_not_fit(whole.item))
        self._warning.setText(
            warning or tr("Moves to the Recycle Bin. You can usually restore it from "
                          "there, but Windows may remove old items when the bin is full."))
        self._warning.setStyleSheet(
            f"color: {get_palette().get('risk', '#d68a78')}; font-weight: 600;" if warning else "")
        self._continue.setText(tr("Continue to permanent deletion…")
                               if outlook.fit in ONLY_PERMANENT else tr("Continue…"))

    def _fit(self):
        """Tall enough for every line of text, whatever the language."""
        layout = self.layout()
        for label in self.findChildren(QLabel):
            label.ensurePolished()
        layout.activate()
        self.resize(self.width(), max(self.height(), layout.totalHeightForWidth(self.width())))

    @staticmethod
    def _lines(rows: list, root: str, why=None) -> list[str]:
        """Each by where it is in the folder: names repeat, places don't."""
        root = os.path.normpath(root)
        lines = []
        for one in rows[:_SHOWN]:
            path = os.path.normpath(one.path)
            if path.lower().startswith(root.lower() + os.sep):
                path = path[len(root) + 1:]
            lines.append((f"{_format_size(one.size)}  ·  " if one.size else "") + path
                         + (f"  ·  {why(one)}" if why else ""))
        if len(rows) > _SHOWN:
            lines.append(tr("+{n} more", n=f"{len(rows) - _SHOWN:,}"))
        return lines

    @staticmethod
    def _list() -> QPlainTextEdit:
        box = QPlainTextEdit()
        box.setReadOnly(True)
        box.setMinimumHeight(64)
        return box
