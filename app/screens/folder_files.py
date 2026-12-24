"""Choose a subset of one folder. Only the normal cleanup dialog can act on it."""
import os

from PySide6.QtCore import Qt, QAbstractListModel, QModelIndex
from PySide6.QtWidgets import QDialog, QHBoxLayout, QLabel, QListView, QPushButton, QVBoxLayout

from app.i18n import tr
from app.models.deletion_scope import excluded_paths, folder_members
from app.models.detail_actions import _drive_refusal, _policy
from app.models.finding import _format_size
from app.services.cleanup_engine import ScopeCaptureWorker, protected_by_name
from app.themes.theme_manager import get_palette


class FileChoices(QAbstractListModel):
    """Keep one model even for folders with thousands of members."""

    def __init__(self, root, sizes, checked, parent):
        super().__init__(parent)
        self.root = root
        self.sizes = sizes
        self.paths = sorted(sizes, key=lambda p: (-sizes[p], p))
        self.checked = set(checked or ()).intersection(sizes)
        self.total = sum(sizes[p] for p in self.checked)

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.paths)

    def flags(self, index):
        return super().flags(index) | Qt.ItemIsUserCheckable

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid():
            return None
        path = self.paths[index.row()]
        if role == Qt.DisplayRole:
            return f"{_format_size(self.sizes[path])}  ·  {os.path.relpath(path, self.root)}"
        if role == Qt.ToolTipRole:
            return path
        if role == Qt.CheckStateRole:
            return Qt.Checked if path in self.checked else Qt.Unchecked

    def setData(self, index, value, role=Qt.EditRole):
        if role != Qt.CheckStateRole or not index.isValid():
            return False
        path = self.paths[index.row()]
        checked = Qt.CheckState(value) == Qt.Checked
        if checked != (path in self.checked):
            if checked:
                self.checked.add(path)
                self.total += self.sizes[path]
            else:
                self.checked.remove(path)
                self.total -= self.sizes[path]
            self.dataChanged.emit(index, index, [role])
        return True

    def choose_fitting(self, limit):
        self.checked.clear()
        self.total = 0
        for path in self.paths:
            if self.total + self.sizes[path] <= limit:
                self.checked.add(path)
                self.total += self.sizes[path]
        self.dataChanged.emit(self.index(0), self.index(len(self.paths) - 1),
                              [Qt.CheckStateRole])


class FolderFileDialog(QDialog):
    def __init__(self, item, observations, checked, parent, *, fit=False):
        """*fit* starts with what fits the Recycle Bin already ticked."""
        super().__init__(parent)
        self.start_with_fit = fit
        self.item = item
        self.previous = checked
        self.files = None
        self.setWindowTitle(tr("Choose files…"))
        self.resize(640, 440)
        layout = QVBoxLayout(self)
        self.summary = QLabel(tr("Checking what will be removed…"))
        self.summary.setWordWrap(True)
        layout.addWidget(self.summary)
        self.view = QListView()
        self.view.setStyleSheet("""
            QListView {{
                background-color: {panel};
                color: {text};
                border: 1px solid {border_alt};
                selection-background-color: {accent_soft};
                selection-color: {text};
            }}
            QListView::item {{ padding: 5px; }}
            QListView::indicator:unchecked {{
                border: 1px solid {text_dim};
                background: {panel};
                width: 15px;
                height: 15px;
            }}
        """.format(**get_palette()))
        self.view.setUniformItemSizes(True)
        self.view.setTextElideMode(Qt.ElideMiddle)
        layout.addWidget(self.view)
        buttons = QHBoxLayout()
        layout.addLayout(buttons)
        self.fit = QPushButton(tr("Select what fits"))
        self.fit.hide()
        self.fit.clicked.connect(self._fit)
        buttons.addWidget(self.fit)
        buttons.addStretch()
        cancel = QPushButton(tr("Cancel"))
        cancel.clicked.connect(self.reject)
        buttons.addWidget(cancel)
        self.apply = QPushButton(tr("Apply"))
        self.apply.setEnabled(False)
        self.apply.clicked.connect(self.accept)
        buttons.addWidget(self.apply)
        cancel.setDefault(True)
        path = item["path"]
        self.worker = ScopeCaptureWorker([path], {path: excluded_paths(item)},
                                         observations=observations)
        self.worker.captured.connect(self._ready)
        self.worker.start()

    def done(self, result):
        self.worker.cancel()
        super().done(result)

    def _ready(self, capture):
        if capture.cancelled:
            return
        sizes = folder_members(self.item, (
            f for group in capture.files.values() for f in group
            if not protected_by_name(f.path)))
        if not sizes:
            self.summary.setText(tr("No verified files. Scan again."))
            return
        self.files = FileChoices(self.item["path"], sizes, self.previous, self)
        self.view.setModel(self.files)
        self.files.dataChanged.connect(self._update)
        # Capture already excluded kept descendants, so the ordinary whole-
        # folder estimate (which defers to verification for Keep) is stale.
        path = self.item["path"]
        self.limit = 0
        try:
            policy = _policy(path)
            if not _drive_refusal(path) and policy.refuses(sum(sizes.values())) == "too_large":
                self.limit = policy.max_bytes
        except OSError:
            pass
        fits = bool(self.limit and min(sizes.values()) <= self.limit)
        self.fit.setVisible(fits)
        if fits and self.start_with_fit:
            self._fit()
        self._update()

    def _fit(self):
        self.files.choose_fitting(self.limit)

    def _update(self):
        text = tr("{n} selected", n=len(self.files.checked)) + " · " + _format_size(self.files.total)
        if self.limit:
            text += " · " + tr("Bin limit: {size}", size=_format_size(self.limit))
        self.summary.setText(text + "\n" + tr("Only verified files are listed. Unselected files stay."))
        self.apply.setEnabled(bool(self.files.checked or self.previous))
