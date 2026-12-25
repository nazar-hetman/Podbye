"""What a finished duplicate comparison left out, and how to go on with it.

While it runs, Analyze shows how far it is and the operator feed what it reads.
Afterwards this says which drives were not compared and offers to read them: on
Analyze under the stage it belongs to, on Findings as a strip on top.
"""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFrame, QHBoxLayout, QPushButton, QVBoxLayout

from app.i18n import tr, tr_count
from app.models.finding import _format_size
from app.services.duplicate_detector import (
    DONE, DRIVE_LOST, FAILED, OFF, READING, SKIPPED, Progress, Result)
from app.themes.theme_manager import theme_signaller
from app.widgets.detail import WrapLabel, style_button, text_qss

# Where a finished comparison still has something to say.
_RESULT_SCREENS = ("Analyze", "Findings")


def drive_name(drive: str) -> str:
    """"F:" for "F:\\", and a share or a mounted folder as it is."""
    return drive.rstrip("\\/")


def _is_a(kind: str) -> str:
    return {
        "usb": tr("It is a USB drive."),
        "network": tr("It is a network drive."),
        "card": tr("It is a memory card."),
        "removable": tr("It is a removable drive."),
        "optical": tr("It is an optical disc."),
    }.get(kind, tr("Windows does not say how it is connected."))


def stage_figure(progress: Progress | None) -> str:
    """The few characters that fit a pipeline stage."""
    if progress is None:
        return ""
    if progress.phase == READING:
        return f"{drive_name(progress.drive)} {int(100 * share(progress))}%"
    return f"{progress.files:,}/{progress.total_files:,}"


def result_line(result: Result, asked: str, added: int) -> str:
    """What a finished comparison has to say, or "" when there is nothing.

    *asked* is the drive the user asked for in that run, *added* how many
    groups it brought.
    """
    parts = []
    if result.outcome == DRIVE_LOST:
        parts.append(tr("{drive} was disconnected, so the duplicate comparison stopped. "
                        "Your scan results are kept, and nothing from {drive} was added.",
                        drive=drive_name(result.lost)))
    elif result.outcome == FAILED:
        parts.append(tr("The duplicate comparison could not finish. "
                        "Your scan results are kept."))
    elif result.outcome == OFF:
        if result.held:            # else there is nothing to ask for
            parts.append(tr("Duplicate comparison is turned off in Settings. You can still "
                            "compare a drive here; the fast drives are compared with it."))
    elif result.outcome == SKIPPED:
        parts.append(tr("Duplicate comparison skipped. Your scan results are kept, "
                        "and so are the duplicates found so far."))
    elif result.outcome != DONE:
        parts.append(tr("Duplicate comparison stopped. Your scan results are kept, "
                        "and so are the duplicates found so far."))
    elif asked:
        parts.append(tr("{drive} compared.", drive=drive_name(asked)) + " " + (
            tr_count("{n:,} duplicate groups added or updated.", added,
                     singular="1 duplicate group added or updated.", n=added)
            if added else tr("No more duplicates found.")))
    for drive, held in sorted(result.held.items()):
        parts.append(
            tr("{drive} was not checked for duplicates.", drive=drive_name(drive))
            + " " + _is_a(held.kind) + " "
            + tr("{n:,} of its files share a size with another file, "
                 "up to {size} to read.", n=held.files, size=_format_size(held.size_bytes)))
    return "\n".join(parts)


class DuplicateStrip(QFrame):
    """Reads everything it shows from the Analyze screen, which owns the work."""

    def __init__(self, analyze, parent=None, stage: bool = False):
        super().__init__(parent)
        self._analyze = analyze
        self._stage = stage           # the copy inside Analyze's pipeline
        self._screen = "Analyze" if stage else ""
        self._dismissed = None        # the result that was closed on Findings
        self._offers: list[QPushButton] = []
        self.setObjectName("PanelAlt")
        row = QHBoxLayout(self)
        row.setContentsMargins(*((12, 8, 12, 8) if stage else (22, 8, 22, 8)))
        row.setSpacing(8)
        words = QVBoxLayout()
        words.setSpacing(2)
        self.title = WrapLabel()
        self.line = WrapLabel()
        for label in (self.title, self.line):
            words.addWidget(label)
        row.addLayout(words, stretch=1)
        self._buttons = QHBoxLayout()
        self._buttons.setSpacing(8)
        row.addLayout(self._buttons)
        self.btn_again = self._button(tr("Continue"), lambda: self._analyze.compare_again())
        self.btn_close = self._button(tr("Close"), self._on_close)
        self.hide()
        theme_signaller().theme_changed.connect(self._restyle)
        self._restyle()

    def _button(self, text: str, slot, at: int = -1) -> QPushButton:
        button = QPushButton(text)
        button.setCursor(Qt.PointingHandCursor)
        button.clicked.connect(lambda _checked=False: slot())
        self._buttons.insertWidget(at, button, alignment=Qt.AlignVCenter)
        return button

    def _restyle(self, *_):
        self.title.setStyleSheet(text_qss("reason"))
        self.line.setStyleSheet(text_qss("advice"))
        for button in (self.btn_again, self.btn_close, *self._offers):
            style_button(button, "small")

    # ── what to show ──────────────────────────────────────────────

    def show_on(self, screen: str):
        self._screen = screen
        self.refresh()

    def refresh(self):
        on_top_of_analyze = self._screen == "Analyze" and not self._stage
        if on_top_of_analyze or self._analyze.duplicate_activity():
            self.hide()               # the pipeline there shows both
        else:
            self._show_result()

    def _show_result(self):
        result, asked, added = self._analyze.duplicate_result()
        text = result_line(result, asked, added) if result is not None else ""
        on_analyze = self._screen == "Analyze"
        if (not text or self._screen not in _RESULT_SCREENS
                or (result is self._dismissed and not on_analyze)):
            self.hide()
            return
        self.title.setText(tr("Duplicate comparison"))
        self.line.setText(text)
        if [b.property("drive") for b in self._offers] != sorted(result.held):
            for button in self._offers:
                self._buttons.removeWidget(button)
                button.hide()
                button.deleteLater()
            self._offers = []
            for drive in sorted(result.held):
                button = self._button(tr("Compare {drive} too", drive=drive_name(drive)),
                                      lambda drive=drive: self._analyze.compare_drive(drive),
                                      at=len(self._offers))
                button.setProperty("drive", drive)
                style_button(button, "small")
                self._offers.append(button)
        shown = list(self._offers)
        if result.outcome not in (DONE, OFF):
            shown.append(self.btn_again)
        self.btn_again.setText(tr("Try again") if result.outcome in (DRIVE_LOST, FAILED)
                               else tr("Continue"))
        if not on_analyze:            # always to be found again on Analyze
            shown.append(self.btn_close)
        self._only(*shown)
        free = self._analyze.can_compare()
        for button in (*self._offers, self.btn_again):
            button.setEnabled(free)
        self.show()

    def _only(self, *shown):
        for button in (*self._offers, self.btn_again, self.btn_close):
            button.setVisible(button in shown)

    def _on_close(self):
        self._dismissed = self._analyze.duplicate_result()[0]
        self.refresh()


def hashed_share(progress: Progress | None) -> float:
    """Files hashed out of files to hash, 0 to 1, over both steps.

    Until the first step ends, every file may still need the second one, so it
    counts twice. Those the first step rules out drop out of the total later:
    the figure can only go up.
    """
    if progress is None:
        return 0.0
    done, total = ((progress.sampled + progress.files, progress.sampled + progress.total_files)
                   if progress.phase == READING else (progress.files, 2 * progress.total_files))
    return min(1.0, done / total) if total else 0.0


def share(progress: Progress | None) -> float:
    """How much of the current step is done, 0 to 1."""
    if progress is None:
        return 0.0
    done, total = ((progress.bytes_read, progress.total_bytes)
                   if progress.phase == READING else (progress.files, progress.total_files))
    return min(1.0, done / total) if total else 0.0
