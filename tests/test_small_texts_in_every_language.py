"""Texts that stayed English, were cut, or used two words for one thing.

Found by going through the built app in all six languages.
"""
import json
import os
import re
import time
from pathlib import Path

import pytest
from PySide6.QtWidgets import QApplication, QTableWidget, QTableWidgetItem

from app import i18n
from app.widgets.tables import fit_header_widths

LOCALES = Path(__file__).resolve().parents[1] / "app" / "locales"


@pytest.fixture
def ukrainian(qapp):
    i18n.set_language("Ukrainian")
    yield
    i18n.set_language("English")


def test_ukrainian_has_one_word_for_a_folder_and_one_for_ai():
    texts = json.loads((LOCALES / "uk.json").read_text(encoding="utf-8")).values()
    assert not [t for t in texts if re.search(r"\bШІ\b", t)]
    assert not [t for t in texts if re.search(r"(?i)\b(під)?пап(к|ок|ці)", t)]


def test_a_duplicate_row_counts_its_copies_in_the_chosen_language(ukrainian):
    from app.screens.findings_dashboard import CategoryDetailView
    view = CategoryDetailView()
    rows = [{"path": f"T:/{n}/kit.zip", "name": "kit.zip", "size_bytes": 5, "volume": "T:\\"}
            for n in "abc"]
    view.set_category("Duplicates", [{
        "path": "T:/a/kit.zip", "name": "kit.zip · 3 copies", "entity_type": "duplicate_group",
        "category": "Duplicates", "risk": "Optional", "size_bytes": 15, "file_count": 3,
        "duplicate_locations": rows}])
    assert [thing["name"] for thing in view._things()] == ["kit.zip · копій: 3"]


def test_the_answer_names_its_language_in_the_chosen_one(ukrainian):
    from app.widgets.detail import AnswerBox
    box = AnswerBox()
    box.set_answers("a", {"quick": {"status": "ready", "text": "Так.",
                                    "language": "Ukrainian"}}, deep=False)
    from PySide6.QtWidgets import QLabel
    assert any("Українська" in label.text() for label in box.findChildren(QLabel))


def test_a_column_grows_to_its_longest_cell(qapp):
    table = QTableWidget(1, 2)
    table.setHorizontalHeaderLabels(["A", "B"])
    text = "Analyse de tous les fichiers"
    table.setItem(0, 0, QTableWidgetItem(text))
    for column in (0, 1):
        table.setColumnWidth(column, 40)
    fit_header_widths(table)
    assert table.columnWidth(0) == 40, "only where a table asks for it"
    fit_header_widths(table, cells=True)
    assert table.columnWidth(0) > table.fontMetrics().horizontalAdvance(text)


def test_a_dialog_writes_a_path_one_way(qapp):
    from app.screens.cleanup_dialog import CleanupConfirmDialog
    dialog = CleanupConfirmDialog([{"path": "T:/data\\Big\\cache", "name": "cache", "risk": "Safe",
                                    "size_bytes": 5}])
    try:
        shown = [label.toolTip() for _target, label in dialog._preview_rows]
        assert shown and all(os.path.normpath("T:/data/Big/cache") in text for text in shown)
    finally:
        dialog.reject()
        end = time.time() + 2
        while time.time() < end and dialog.isVisible():
            QApplication.processEvents()
