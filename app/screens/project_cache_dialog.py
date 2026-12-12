"""On-demand cache inspection inside one protected development project."""
from __future__ import annotations

import threading

from PySide6.QtCore import QObject, Signal, Qt
from PySide6.QtWidgets import (QDialog, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
                               QTreeWidget, QTreeWidgetItem, QHeaderView)

from app.i18n import tr, cleanup_reason
from app.models.finding import _format_size
from app.services import project_cache


def label(kind):
    return {"python": tr("Python bytecode"), "flutter_tests": tr("Flutter test cache"),
            "flutter_build": tr("Flutter build cache"), "android_libs": tr("Android libraries")}[kind]


class InspectionWorker(QObject):
    completed = Signal(object, str)

    def __init__(self, path, guard, keepers):
        super().__init__()
        self.path, self.guard, self.keepers = path, guard, keepers
        self.cancel = threading.Event()

    def start(self):
        threading.Thread(target=self.run, name="project-inspection", daemon=True).start()

    def run(self):
        try:
            view = project_cache.inspect(self.path, self.guard, self.keepers, self.cancel.is_set)
            issue = ""
        except Exception as exc:
            view, issue = None, project_cache._reason(exc)
        if not self.cancel.is_set():
            self.completed.emit(view, issue)


class ProjectCacheDialog(QDialog):
    def __init__(self, path, state, parent=None):
        super().__init__(parent)
        self.path, self.state = path, state
        self.worker = self.view = None
        self.units = {}
        self.setWindowTitle(tr("Inspect project cache"))
        self.resize(740, 460)
        layout = QVBoxLayout(self)
        self.title = QLabel()
        self.title.setTextFormat(Qt.PlainText)
        self.title.setWordWrap(True)
        self.title.setText(str(path))
        layout.addWidget(self.title)
        self.info = QLabel(tr("The project stays protected. The next build or test may take longer."))
        self.info.setWordWrap(True)
        layout.addWidget(self.info)
        self.tree = QTreeWidget()
        self.tree.setColumnCount(3)
        self.tree.setHeaderLabels([tr("Cache"), tr("Size"), tr("Status")])
        self.tree.header().setSectionResizeMode(0, QHeaderView.Stretch)
        self.tree.header().setSectionResizeMode(1, QHeaderView.ResizeToContents)
        self.tree.setColumnWidth(2, 220)
        self.tree.setUniformRowHeights(True)
        self.tree.itemChanged.connect(self.update_selection)
        self.tree.itemExpanded.connect(self.expand_unit)
        layout.addWidget(self.tree)
        self.summary = QLabel()
        self.summary.setWordWrap(True)
        layout.addWidget(self.summary)
        buttons = QHBoxLayout()
        self.again = QPushButton(tr("Check again"))
        self.again.clicked.connect(self.start)
        buttons.addWidget(self.again)
        buttons.addStretch()
        close = QPushButton(tr("Cancel"))
        close.clicked.connect(self.reject)
        buttons.addWidget(close)
        self.move = QPushButton()
        self.move.setObjectName("Primary")
        self.move.clicked.connect(self.confirm)
        buttons.addWidget(self.move)
        layout.addLayout(buttons)
        self.start()

    def start(self):
        self.view = self.state.project_inspection = None
        self.units.clear()
        self.tree.clear()
        self.move.setEnabled(False)
        self.move.setText(tr("Move to Recycle Bin"))
        self.again.setEnabled(False)
        self.summary.setText(tr("Checking what will be removed…"))
        self.revoked = threading.Event()
        active = self.state.cleanup_guard()
        revoked = self.revoked
        self.worker = InspectionWorker(self.path, lambda: active() and not revoked.is_set(),
                                       self.state.project_keepers())
        self.worker.completed.connect(self.display)
        self.worker.start()

    def display(self, view, issue):
        self.worker = None
        self.again.setEnabled(True)
        if not view or not view.current():
            self.summary.setText(cleanup_reason(issue or "changed"))
            return
        self.view = self.state.project_inspection = view
        self.tree.blockSignals(True)
        categories = {}
        for index, group in enumerate(view.groups):
            key = (group.kind, bool(group.reason))
            if key not in categories:
                title = label(group.kind)
                if group.reason:
                    title += " · " + tr("Protected")
                parent = QTreeWidgetItem(self.tree, [title])
                categories[key] = parent, 0, 0
                if not group.reason:
                    parent.setFlags(parent.flags() | Qt.ItemIsAutoTristate | Qt.ItemIsUserCheckable)
                    parent.setCheckState(0, Qt.Unchecked)
            parent, size, count = categories[key]
            members = group.files
            n = sum(e.size for e in members) if members else group.total
            status = cleanup_reason(group.reason) if group.reason else tr("Optional")
            item = QTreeWidgetItem(parent, [str(group.folder.relative_to(view.root)),
                                            _format_size(n) if n is not None else "—", status])
            item.setToolTip(0, str(group.folder))
            item.setToolTip(2, status)
            if group.entries:
                item.setData(0, Qt.UserRole, index)
                item.setChildIndicatorPolicy(QTreeWidgetItem.ShowIndicator)
            if members:
                item.setCheckState(0, Qt.Unchecked)
                self.units[index] = item
            total = size + n if size is not None and n is not None else None
            categories[key] = parent, total, count + len(members)
        for (kind, blocked), (parent, size, count) in categories.items():
            parent.setText(1, _format_size(size) if size is not None else "—")
            parent.setText(2, tr("Review") if blocked else tr("Files: {n}", n=count))
            if blocked:
                parent.setExpanded(True)
        self.tree.blockSignals(False)
        self.update_selection()

    def expand_unit(self, item):
        index = item.data(0, Qt.UserRole)
        if index is None or item.childCount():
            return
        group = self.view.groups[index]
        self.tree.blockSignals(True)
        for entry in group.entries:
            status = tr("Optional") if entry.selectable and not group.reason else tr("Protected")
            child = QTreeWidgetItem(item, [entry.path.name, _format_size(entry.size), status])
            child.setToolTip(0, str(entry.path))
        self.tree.blockSignals(False)

    def selected(self):
        return [self.view.groups[i] for i, item in self.units.items() if item.checkState(0) == Qt.Checked]

    def update_selection(self):
        if not self.view:
            return
        available = sum(e.size for i in self.units for e in self.view.groups[i].files)
        members = [e for group in self.selected() for e in group.files]
        size = _format_size(sum(e.size for e in members))
        self.summary.setText(tr("Available: {total} · Selected: {size}", total=_format_size(available),
                                size=size) if self.view.groups else tr("No supported cache found."))
        self.move.setText(tr("Recycle {n} files · {size}", n=len(members), size=size))
        self.move.setEnabled(bool(members) and self.view.current())

    def confirm(self):
        from app.screens.cleanup_dialog import CleanupConfirmDialog
        if (not self.view or not self.view.current() or self.state.project_inspection is not self.view
                or not self.selected()):
            return
        rows = [group.row(self.view.id) for group in self.selected()]
        dialog = CleanupConfirmDialog(rows, scan_state=self.state, parent=self)
        dialog.exec()
        self.revoked.set()
        self.state.project_inspection = None
        if dialog.cleanup_result() is not None:
            self.accept()
        else:
            self.start()

    def done(self, result):
        self.revoked.set()
        if self.worker:
            self.worker.cancel.set()
        if self.state.project_inspection is self.view:
            self.state.project_inspection = None
        super().done(result)
