"""Identical files on two drives are shown and never proposed for removal.

A comparison that included a USB disk kept the newer copy there and named the
one on the internal disk as the extra, so following it left the backup as the
only copy. Both came out as "…/Year/May/mine.jpg" in the panel.
"""
import pytest

import app.screens.findings_dashboard as fd
from app.models import duplicate_copies, finding_case
from app.models.deletion_scope import covers, deletion_scope_bytes
from app.models.smart_entity import SmartEntity
from app.screens.cleanup_dialog import _cleanup_targets_for_item
from app.services import duplicate_detector as dd
from app.state import scan_state as ss

MB = 1024 ** 2
HERE, BACKUP = "E:\\Photos\\Year\\May\\mine.jpg", "F:\\Backup\\Year\\May\\mine.jpg"


def _file(path, modified, drive=None, file_id=None):
    return dd._File(path, 11 * MB, modified, drive or path[:3], file_id, (path, 0, 0))


def _group(*files):
    return dd.build_group([_file(path, 1_700_000_000 + 60 * n)
                           for n, path in enumerate(files)])


def _proposes_nothing(group):
    shown = finding_case.prepare(group.to_dict())
    assert shown["risk"] == "Review" and shown["actionability"] == "review_only"
    assert (group.dup_reclaimable, shown["reclaimable_bytes"],
            deletion_scope_bytes(shown)) == (0, 0, 0)
    assert shown["removable_duplicate_paths"] == []
    assert _cleanup_targets_for_item(shown, measure=False) == []
    assert not finding_case.can_tick(shown)
    assert not any(covers(shown, row["path"]) for row in shown["duplicate_locations"])
    return shown


def test_a_newer_backup_does_not_make_the_original_an_extra():
    shown = _proposes_nothing(_group(HERE, BACKUP))
    assert [(r["path"], r["role"]) for r in shown["duplicate_locations"]] == [
        (BACKUP, "newest copy"), (HERE, "older copy")]


def test_two_internal_drives_count_as_well():
    _proposes_nothing(_group("C:\\a.iso", "D:\\a.iso"))


def test_a_spare_copy_beside_the_original_is_not_offered_either():
    """Two on E:, one on F:. The whole group is only shown."""
    _proposes_nothing(_group(HERE, "E:\\Photos\\copy.jpg", BACKUP))


def test_one_drive_keeps_its_offer():
    group = _group("E:\\a\\mine.jpg", "E:\\b\\mine.jpg")
    assert group.risk == "Optional" and group.dup_reclaimable == 11 * MB
    assert group.removable_duplicate_paths == ["E:\\a\\mine.jpg"]
    assert finding_case.can_tick(group.to_dict())


def test_a_drive_mounted_in_a_folder_is_a_drive_of_its_own():
    group = dd.build_group([_file("C:\\data\\a.iso", 1), _file("C:\\usb\\a.iso", 2, "C:\\usb\\")])
    _proposes_nothing(group)
    assert duplicate_copies.drives_of(group) == ["C:\\usb", "C:"]


def test_protected_stays_protected():
    group = _group("C:\\Windows\\System32\\a.dll", "F:\\Backup\\a.dll")
    assert group.risk == "Protected" and group.to_dict()["actionability"] == "protected"
    assert group.removable_duplicate_paths == [] and group.dup_reclaimable == 0


# ── groups from a saved scan ──────────────────────────────────────

def _saved(*paths, **over):
    """As earlier versions saved one: the first is kept, the rest are offered."""
    return {"path": paths[0], "name": "mine.jpg · 2 copies", "entity_type": "duplicate_group",
            "risk": "Optional", "size_bytes": 11 * MB * len(paths), "file_count": len(paths),
            "dup_reclaimable": 11 * MB * (len(paths) - 1),
            "duplicate_locations": [{"path": p, "size_bytes": 11 * MB, "modified": 9 - n,
                                     "role": "extra copy candidate"}
                                    for n, p in enumerate(paths)],
            "removable_duplicate_paths": list(paths[1:]), **over}


def test_a_restored_group_loses_its_offer():
    shown = _proposes_nothing(ss._entity_from_dict(_saved(BACKUP, HERE)))
    assert [r["role"] for r in shown["duplicate_locations"]] == ["newest copy", "older copy"]


def test_a_restored_group_without_its_locations_loses_it_too():
    _proposes_nothing(ss._entity_from_dict(_saved(BACKUP, HERE, duplicate_locations=[
        {"path": BACKUP, "size_bytes": 11 * MB}])))


def test_a_restored_group_is_asked_about_mounted_drives(monkeypatch):
    monkeypatch.setattr("app.services.drives.confirmed_volume",
                        lambda path: "C:\\usb\\" if "usb" in path else "C:\\")
    _proposes_nothing(ss._entity_from_dict(_saved("C:\\usb\\a.iso", "C:\\a.iso")))
    assert ss._entity_from_dict(_saved("C:\\b\\a.iso", "C:\\a.iso")).dup_reclaimable


# ── saved rows that do not tell the whole story ───────────────────

def _row(path, **over):
    return {"path": path, "size_bytes": 11 * MB, "modified": 5, **over}


def _incomplete(shown):
    _proposes_nothing_dict(shown)
    assert shown["copies_incomplete"]


def _proposes_nothing_dict(shown):
    assert _cleanup_targets_for_item(shown, measure=False) == []
    assert deletion_scope_bytes(shown) == 0 and not finding_case.can_tick(shown)


@pytest.mark.parametrize("rows", [[], [_row(HERE)]], ids=["no rows", "only the extra"])
def test_a_keeper_missing_from_the_rows_is_not_overlooked(rows):
    """The review's two fixtures: kept on F:, offered on E:."""
    group = ss._entity_from_dict(_saved(BACKUP, HERE, duplicate_locations=rows))
    shown = _proposes_nothing(group)
    assert shown["copies_incomplete"] and shown["spans_volumes"]
    assert {r["path"] for r in shown["duplicate_locations"]} == {HERE, BACKUP}
    # Nor by a planner handed the saved dict as it was written.
    _proposes_nothing_dict(_saved(BACKUP, HERE, duplicate_locations=rows))


ONE, TWO = "C:\\a\\x.iso", "C:\\b\\x.iso"


@pytest.mark.parametrize("over", [
    dict(duplicate_locations=[]),
    dict(duplicate_locations=[_row(TWO)]),
    dict(duplicate_locations=[_row(ONE)]),
    dict(file_count=3),
    dict(path=""),
    dict(path=TWO),
    dict(duplicate_locations=[_row(ONE), TWO]),
    dict(duplicate_locations=[_row(ONE), _row(TWO), {"size_bytes": 1}]),
    dict(duplicate_locations=[_row(ONE), _row(TWO, volume="F:\\")]),
], ids=["no rows", "no keeper", "no extra", "one more was counted", "no keeper named",
        "the keeper is the extra", "a bare path", "a row without a path",
        "a volume that is not the path's"])
def test_an_incomplete_group_on_one_drive_is_only_shown(over):
    shown = _proposes_nothing(ss._entity_from_dict(_saved(ONE, TWO, **over)))
    assert shown["copies_incomplete"]


def test_a_drive_that_cannot_be_confirmed_is_not_assumed(monkeypatch):
    monkeypatch.setattr("app.services.drives.confirmed_volume", lambda _path: "")
    shown = _proposes_nothing(ss._entity_from_dict(_saved("Q:\\a\\x", "Q:\\b\\x")))
    assert shown["copies_incomplete"] and not shown["spans_volumes"]
    # What the comparison itself recorded needs no second look.
    rows = [_row(p, volume="Q:\\") for p in ("Q:\\a\\x", "Q:\\b\\x")]
    assert ss._entity_from_dict(_saved("Q:\\a\\x", "Q:\\b\\x",
                                       duplicate_locations=rows)).dup_reclaimable


def test_windows_does_not_confirm_a_drive_that_is_not_there():
    from app.services import drives
    free = next(f"{letter}:\\" for letter in "QWYZXVUTSR"
                if not drives.os.path.exists(f"{letter}:\\"))
    assert drives.confirmed_volume(free + "a\\b") == ""
    assert drives.confirmed_volume("C:\\a\\b") == "C:\\"


def test_saving_it_again_does_not_make_it_whole():
    group = ss._entity_from_dict(_saved(ONE, TWO, duplicate_locations=[_row(TWO)]))
    saved = group.to_dict()
    # As a version that kept offering would have left it.
    saved.update(risk="Optional", removable_duplicate_paths=[TWO], dup_reclaimable=11 * MB)
    _incomplete(_proposes_nothing(ss._entity_from_dict(saved)))


def test_a_whole_group_on_one_drive_keeps_its_offer():
    group = ss._entity_from_dict(_saved(ONE, TWO))
    shown = finding_case.prepare(group.to_dict())
    assert not shown["copies_incomplete"] and group.dup_reclaimable == 11 * MB
    assert [t["path"] for t in _cleanup_targets_for_item(shown, measure=False)] == [TWO]


def test_an_incomplete_group_is_not_down_to_its_last_copy():
    """One row left of an unknown number."""
    from app.services.still_there import Presence, overlay
    shown = ss._entity_from_dict(_saved(ONE, TWO, file_count=3)).to_dict()
    left = overlay(shown, Presence(gone=frozenset({TWO}), left_bytes=11 * MB))
    assert not left.get("gone") and left["dup_reclaimable"] == 0
    _proposes_nothing_dict(left)


def test_it_stays_so_when_only_one_drive_still_has_its_copies(tmp_path):
    from app.services.still_there import Presence, overlay
    shown = _group(HERE, "E:\\Photos\\copy.jpg", BACKUP).to_dict()
    left = overlay(shown, Presence(gone=frozenset({BACKUP}), left_bytes=22 * MB))
    assert not finding_case.can_tick(left)
    assert _cleanup_targets_for_item(left, measure=False) == []


# ── what the panel says ───────────────────────────────────────────

@pytest.mark.qt
def test_the_panel_names_every_copy_and_offers_nothing(qapp):
    panel = fd._PreallocDetailPanel(lambda *_: None, lambda *_: None,
                                    recycle_cb=lambda *_: None)
    try:
        panel.populate(finding_case.prepare(_group(HERE, BACKUP).to_dict()))
        text = panel._dup_text.toPlainText()
        assert "F: · newest copy" in text and "E: · older copy" in text
        assert "F:/Backup/Year/May/mine.jpg" in text and "E:/Photos/Year/May/mine.jpg" in text
        assert "backup" in panel._bottom_lbl.text()
        assert "F:, E:" in panel._rec_text_lbl.text()
        assert panel._destructive_action(panel._current_entity) == ""
        assert not panel._btn_recycle.isVisibleTo(panel) and not panel._tickable
        said = " ".join((panel._bottom_lbl.text(), panel._rec_text_lbl.text(),
                         panel._rec_evidence_lbl.text(), text))
        assert "extra" not in said and "reclaim" not in said
    finally:
        panel.stop_background_work()
        panel.deleteLater()
        qapp.processEvents()


@pytest.mark.qt
def test_the_panel_says_what_is_missing(qapp):
    panel = fd._PreallocDetailPanel(lambda *_: None, lambda *_: None,
                                    recycle_cb=lambda *_: None)
    try:
        group = ss._entity_from_dict(_saved(ONE, TWO, duplicate_locations=[_row(TWO)]))
        panel.populate(finding_case.prepare(group.to_dict()))
        text = panel._dup_text.toPlainText()
        assert "C: · details were not saved" in text and "C:/a/x.iso" in text
        assert "0 B" not in text
        assert "do not say where every copy is" in panel._bottom_lbl.text()
        assert panel._rec_text_lbl.text() == "Not every copy's place is recorded"
        assert panel._destructive_action(panel._current_entity) == ""
        assert not panel._btn_recycle.isVisibleTo(panel) and not panel._tickable
    finally:
        panel.stop_background_work()
        panel.deleteLater()
        qapp.processEvents()


def test_folders_that_differ_higher_up_are_told_apart():
    entity = {"duplicate_locations": [{"path": f"E:/{who}/Year/May/mine.jpg"}
                                      for who in ("Anna", "Ben")]}
    assert fd._duplicate_short_parents(entity) == ["E:/Anna/Year/May", "E:/Ben/Year/May"]
    other = {"duplicate_locations": [{"path": HERE}, {"path": BACKUP}]}
    assert fd._duplicate_short_parents(other) == ["E:/…/Year/May", "F:/…/Year/May"]


def test_smart_entity_applies_the_rule_whoever_builds_the_group():
    entity = SmartEntity(path=HERE, name="x", entity_type="duplicate_group", risk="Optional",
                         dup_reclaimable=5, duplicate_locations=[{"path": HERE}, {"path": BACKUP}],
                         removable_duplicate_paths=[BACKUP])
    _proposes_nothing(entity)
