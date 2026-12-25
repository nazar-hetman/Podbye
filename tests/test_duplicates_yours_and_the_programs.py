"""Duplicates are the user's files, or copies that programs brought with them.

The two stood in one list, so "Keep one copy" offered libraries that a program
does not start without. Copies inside programs and builds are now a part of
their own, closed to begin with, and nothing in it can be selected.
"""
import pytest
from PySide6.QtWidgets import QMessageBox

from app.models import finding_case
from app.models.deletion_scope import deletion_scope_bytes
from app.models.duplicate_copies import in_programs, program_path
from app.models.smart_entity import SmartEntity
from app.screens import findings_dashboard as fd
from app.screens.cleanup_dialog import _cleanup_targets_for_item
from app.services import duplicate_detector as dd
from app.services import still_there
from app.state import scan_state as ss

MB = 1024 ** 2


def group(*paths, size=11 * MB):
    return dd.build_group([
        dd._File(path, size, 1_700_000_000 + 60 * n, path[:3], None, (path, 0, 0))
        for n, path in enumerate(paths)])


@pytest.mark.parametrize("path", [
    "C:\\Program Files\\Contoso\\data.bin",
    "C:/Program Files (x86)/Contoso/setup.exe",
    "C:\\Program Files\\WindowsApps\\Contoso_1.0\\a.png",
    "C:\\Users\\me\\AppData\\Local\\Programs\\Contoso\\icudtl.dat",
    "C:\\Users\\me\\AppData\\Local\\Packages\\Contoso_8we\\a.jpg",
    "C:\\Users\\me\\AppData\\Local\\Contoso\\app-1.0\\contoso.exe",
    "C:\\ProgramData\\Package Cache\\{1}\\setup.msi",
    "D:\\code\\site\\node_modules\\esbuild\\esbuild.exe",
    "D:\\code\\tool\\.venv\\Scripts\\python.exe",
    "D:\\code\\tool\\env\\Lib\\site-packages\\cv2\\cv2.pyd",
    "D:\\code\\tool\\build\\tool.zip", "D:\\code\\tool\\bin\\Debug\\a.pdf",
    "D:\\code\\tool\\obj\\a.png", "D:\\code\\tool\\Dist\\tool.exe",
    "D:\\Tools\\Contoso\\Qt6Core.DLL",
])
def test_a_program_or_a_build_put_it_there(path):
    assert program_path(path)


@pytest.mark.parametrize("path", [
    "C:\\Users\\me\\Documents\\report.pdf", "C:/Users/me/Downloads/setup.exe",
    "D:\\Installers\\contoso.msi", "D:\\Photos\\2024\\a.jpg", "E:\\Backup\\old.zip",
    "D:\\Photos\\building\\a.jpg", "D:\\Docs\\build", "D:\\Docs\\bin.txt",
    "C:\\Users\\me\\AppData\\Local\\Temp\\setup.exe", "", None,
])
def test_the_user_put_it_there(path):
    assert not program_path(path)


def test_nothing_of_a_programs_copies_is_offered():
    found = group("D:\\a\\node_modules\\x\\x.exe", "D:\\b\\node_modules\\x\\x.exe")
    for entity in (found, ss._entity_from_dict(found.to_dict())):    # new, and saved
        shown = finding_case.prepare(entity.to_dict())
        assert in_programs(shown) and shown["risk"] == "Review"
        assert shown["actionability"] == "review_only"
        assert not finding_case.can_tick(shown)
        assert shown["removable_duplicate_paths"] == []
        assert (shown["dup_reclaimable"], deletion_scope_bytes(shown)) == (0, 0)
        assert _cleanup_targets_for_item(shown, measure=False) == []


def test_one_copy_in_a_program_holds_back_the_whole_group():
    """The newest stays, so the extra could be the program's."""
    found = group("C:\\Program Files\\Contoso\\a.pdf", "D:\\Docs\\a.pdf", "D:\\Docs\\b.pdf")
    assert in_programs(found) and found.removable_duplicate_paths == []


def test_a_group_saved_before_this_is_held_back_when_it_is_opened():
    old = group("D:\\Docs\\a.pdf", "D:\\Docs\\b.pdf").to_dict()
    old.pop("in_programs")
    for row in old["duplicate_locations"]:
        row["path"] = row["path"].replace("Docs", "code\\dist")
    old["path"] = old["path"].replace("Docs", "code\\dist")
    old["removable_duplicate_paths"] = ["D:\\code\\dist\\a.pdf"]
    assert not finding_case.can_tick(old), "refused even before it is read again"
    assert ss._entity_from_dict(old).removable_duplicate_paths == []


def test_it_stays_held_back_when_the_programs_copy_is_gone():
    shown = group("C:\\Program Files\\Contoso\\a.pdf", "D:\\Docs\\a.pdf",
                  "D:\\Docs\\b.pdf").to_dict()
    left = still_there._copies_left(shown, still_there.Presence(
        gone=frozenset({"C:\\Program Files\\Contoso\\a.pdf"}), left_bytes=22 * MB))
    assert len(left["duplicate_locations"]) == 2
    assert in_programs(left) and not finding_case.can_tick(left)


# ── the list ──────────────────────────────────────────────────────

MINE = ("D:\\Docs\\a.pdf", "D:\\Docs\\Old\\a.pdf"), ("D:\\Photos\\b.jpg", "D:\\Photos\\2\\b.jpg")
THEIRS = (("D:\\one\\node_modules\\x\\x.exe", "D:\\two\\node_modules\\x\\x.exe"),
          ("D:\\one\\q.dll", "D:\\two\\q.dll"), ("D:\\one\\r.dll", "D:\\two\\r.dll"))


@pytest.fixture
def view(qapp):
    made = fd.CategoryDetailView()
    made._app_index_cache = {}
    made.resize(904, 640)
    yield made
    made.close()
    made.deleteLater()


def show(view, *groups):
    entities = [group(*paths, size=(20 - n) * MB).to_dict() for n, paths in enumerate(groups)]
    view.set_category("Duplicates", entities, len(entities))
    return entities


def listed(view):
    """What stands in the list, from top to bottom."""
    out = []
    for n in range(view._list_layout.count()):
        widget = view._list_layout.itemAt(n).widget()
        if widget is view._apps_header and not widget.isHidden():
            out.append("header")
        elif isinstance(widget, fd.ThingRow) and not widget.isHidden():
            out += ["theirs" if in_programs(part) else "mine"
                    for part in widget.thing()["parts"]]
    return out


def test_the_programs_copies_are_closed_and_below(view):
    show(view, *THEIRS, *MINE)                 # theirs are the larger ones
    assert listed(view) == ["mine", "mine", "header"]
    assert view._list_title_lbl.text() == "YOUR FILES"
    assert view._list_count_lbl.text() == "// 2 visible"
    assert view._apps_header.count.text().startswith("3 groups · ")
    assert "stop a program from starting" in view._apps_header.note.text()

    view._apps_header.button.click()
    assert listed(view) == ["mine", "mine", "header", "theirs", "theirs", "theirs"]
    for row in view._row_pool:
        if not row.isHidden():
            theirs = in_programs(row.thing()["parts"][0])
            assert row._check.isHidden() is theirs
            assert bool(row.thing()["tickable"]) is not theirs
    view._apps_header.button.click()
    assert listed(view) == ["mine", "mine", "header"]


def test_one_folder_with_both_kinds_is_not_one_row(view):
    show(view, ("D:\\one\\a.pdf", "D:\\one\\b.pdf"), ("D:\\one\\q.dll", "D:\\one\\r.dll"))
    view._apps_header.button.click()
    assert listed(view) == ["mine", "header", "theirs"]


def test_keep_one_copy_takes_only_the_users(view, monkeypatch):
    entities = show(view, *THEIRS, *MINE)
    view._apps_header.button.click()
    monkeypatch.setattr(QMessageBox, "question", lambda *a: QMessageBox.Yes)
    view._btn_keep_one.click()
    ticked = [e for n, e in enumerate(entities) if view._model.is_checked(n)]
    assert len(ticked) == 2 and not any(map(in_programs, ticked))


def test_only_the_programs_copies_were_found(view):
    show(view, *THEIRS)
    assert listed(view) == ["header"]
    assert view._list_empty_lbl.text() == "No duplicates among your files."
    assert not view._list_empty_lbl.isHidden() and not view._btn_keep_one.isEnabled()
    view._apps_header.button.click()
    assert listed(view) == ["header"] + ["theirs"] * 3
    view._search.setText("nothing like it")
    view._apply_search_now()
    assert listed(view) == [] and "current search" in view._list_empty_lbl.text()


def test_opening_one_of_them_from_elsewhere_opens_the_part(view):
    entities = show(view, *MINE, *THEIRS)
    assert view.select_item(entities[-1])
    assert "theirs" in listed(view)
    show(view, *MINE, *THEIRS)
    assert "theirs" in listed(view), "a refresh in the background closes nothing"
    view.set_category("Archives", [])
    show(view, *MINE, *THEIRS)
    assert "theirs" not in listed(view), "closed again on the next visit"


def test_other_categories_have_neither_the_intro_nor_the_part(view):
    show(view, *MINE, *THEIRS)
    assert view._dup_header.isVisibleTo(view)
    assert "exactly the same contents" in view._dup_intro.text()
    view.set_category("Archives", [SmartEntity(
        path="D:\\code\\dist\\a.zip", name="a.zip", entity_type="archive",
        size_bytes=9, file_count=1).to_dict()])
    assert not view._dup_header.isVisibleTo(view) and view._apps_header.isHidden()
    assert view._list_title_lbl.text() == "APPS & FOLDERS"
    assert not view._row_pool[0].isHidden()
