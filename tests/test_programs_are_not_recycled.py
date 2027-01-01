"""Installed software leaves through its uninstaller, not through a checkbox.

Real, in Findings > Applications: 52 programs with an uninstaller had no
checkbox and all 53 without one had. So the programs Podbye knew least about, among
them FortiClient with two running services, were the ones that could be
recycled in bulk. Nothing here deletes: cleanup is a recorder.
"""
from types import SimpleNamespace

import pytest
from PySide6.QtWidgets import QMessageBox

import app.screens.findings_dashboard as fd
from app.models import finding_case as fc
from app.models.entity_contents import walk_contents
from app.models.item_key import item_key
from app.services import uninstall_lookup as ul
from tests.test_detail_panel import PARTS, PROJECT, _above, _entity, panel  # noqa: F401
from tests.test_finding_cases import _open, view  # noqa: F401

PF = "C:/Program Files/"
LOCAL = "C:/Users/n/AppData/Local/"


def _program(path, kind="application", **over):
    return _entity(**{**dict(path=path, name=path.rpartition("/")[2], entity_type=kind,
                             risk="Review", category="Applications",
                             entity_type_label="Installed Application",
                             confidence_label="Likely"), **over})


@pytest.fixture(autouse=True)
def nothing_registered(monkeypatch):
    monkeypatch.setattr(ul, "installed_entries", lambda: [])
    monkeypatch.setattr(fc, "_known_to_windows", lambda _path: False)


# ── the checkbox ──────────────────────────────────────────────────

@pytest.mark.parametrize("kind", sorted(fc.PROGRAM_TYPES))
@pytest.mark.parametrize("known", [
    {}, {"uninstall_string": "x"}, {"listed_in_windows": True},
    {"programs_inside": 3}, {"own_uninstaller": "C:/x/unins000.exe"}])
@pytest.mark.parametrize("path", [PF + "Acme", LOCAL + "Acme", "D:/tools/Acme"])
def test_no_program_has_a_checkbox(kind, known, path, monkeypatch):
    """Whether or not an uninstaller was found, and wherever it lies."""
    monkeypatch.setattr("app.services.uninstaller.uninstaller_is_runnable", bool)
    assert not fc.can_tick(_program(path, kind, **known), kept=False)


def test_the_list_says_why_the_boxes_are_missing(view):  # noqa: F811
    _open(view, _program(PF + "Acme"), _program(PF + "Other"))
    assert not view._no_box_lbl.isHidden()
    assert all(not thing["tickable"] for thing in view._things())
    view.set_category("Cache & Temp", [_entity()])
    assert view._no_box_lbl.isHidden()


# ── ticking several at once ───────────────────────────────────────

BULK = [_program(PF + "Acme", uninstall_string="x"),
        _program(PF + "Fortinet"),
        _program("C:/ffmpeg", listed_in_windows=True),
        _program(LOCAL + "Discord", "portable_app"),
        _program("D:/steamapps/common/Game", "game", category="Games"),
        _program("D:/tools/sdk", "development_environment")]


@pytest.fixture
def bulk(view, monkeypatch):  # noqa: F811
    """Programs Podbye calls Safe, so only their being programs can stop it."""
    cache = _entity()
    _open(view, cache, *(dict(e, risk="Safe") for e in BULK))
    monkeypatch.setattr(QMessageBox, "question", lambda *a: pytest.fail("asked"))
    view.program_rows = {row for row in range(view._model.rowCount())
                         if fc.is_program(view._model.get_entity(row))}
    assert len(view.program_rows) == len(BULK)
    yield view


def _ticked(view):  # noqa: F811
    return [e["path"] for e in view._model.checked_entities()]


def test_select_all_never_takes_a_program_even_a_safe_one(bulk):
    assert bulk._btn_select_all.text() == "Select 1 safe item"
    bulk._select_all_visible()
    assert _ticked(bulk) == [_entity()["path"]]
    bulk._btn_clean.click()
    assert [[e["path"] for e in items] for items in bulk.cleaned] == [[_entity()["path"]]]


def test_no_row_group_or_part_box_takes_a_program(bulk):
    for thing in bulk._things():
        bulk._toggle_thing(thing["key"])
        bulk._select_thing(thing["key"])
        bulk._select_all_parts()
    assert not bulk.program_rows & {
        row for row in range(bulk._model.rowCount()) if bulk._model.is_checked(row)}


def test_a_program_cannot_be_ticked_one_by_one_either(bulk):
    for entity in BULK:
        bulk._arm_item(item_key(entity), True)
    assert _ticked(bulk) == []


@pytest.mark.parametrize("program", BULK, ids=lambda e: e["name"])
def test_a_program_that_got_ticked_anyway_stops_the_cleanup(qapp, monkeypatch, program):
    """The last door: nothing is moved, not even the rest of the selection."""
    v = fd.CategoryDetailView()
    v._scan_state = SimpleNamespace(session_context=("s", 1), cleanup_blocked_reason="")
    went_on = []
    monkeypatch.setattr(v, "_fits_the_bin", lambda items: went_on.append(items))
    v.set_category("Applications", [_entity(), program])
    v._model.set_checked_rows([v._model.row_for_key(item_key(_entity()))], True)
    v._show_cleanup()
    assert len(went_on) == 1, "without the program it does go on"
    v._model.set_checked_rows(range(v._model.rowCount()), True)
    assert len(v._model.checked_entities()) == 2
    v._show_cleanup()
    v.deleteLater()
    assert len(went_on) == 1


# ── the exception: nothing is left that could run ─────────────────

@pytest.fixture
def program_files(tmp_path, monkeypatch):
    """A stand-in for Program Files, so real folders can be looked into."""
    root = tmp_path / "AppData" / "Local" / "Programs"
    root.mkdir(parents=True)
    return root


def _leftover(folder):
    (folder / "log").mkdir(parents=True)
    (folder / "log" / "run.log").write_text("x")
    (folder / "lang.ini").write_text("x")
    return _program(str(folder).replace("\\", "/"))


def test_a_folder_with_no_program_left_can_be_ticked(program_files):
    shown = fc.prepare(_leftover(program_files / "Gone Tool"))
    assert fc.is_leftover(shown) and fc.can_tick(shown, kept=False)
    assert shown["entity_type_label"] == "Program Leftovers"
    assert shown["risk"] == "Review", "it may hold a database; never pre-selected"
    # The label says there is no program in it; the Why adds what Windows knows.
    assert fc.describe(shown)[0] == "Windows lists no program for this folder either."


@pytest.mark.parametrize("name", ["tool.exe", "helper.dll", "start.bat", "main.py", "app.jar"])
def test_one_file_that_can_run_means_it_is_not_a_leftover(program_files, name):
    folder = program_files / "Tool"
    entity = _leftover(folder)
    deep = folder / "a" / "b"
    deep.mkdir(parents=True)
    (deep / name).write_text("x")
    assert not fc.is_leftover(fc.prepare(entity))


def test_a_name_windows_knows_is_not_a_leftover(program_files, monkeypatch):
    """Real: NuGet's folder holds only settings, which Visual Studio reads."""
    entity = _leftover(program_files / "NuGet")
    monkeypatch.setattr(fc, "_known_to_windows", lambda path: path.endswith("NuGet"))
    assert not fc.is_leftover(fc.prepare(entity))
    monkeypatch.setattr(fc, "_known_to_windows", lambda _path: False)
    listed = [ul._make("NuGet Tools", "MsiExec.exe /X{1}", "machine", "")]
    monkeypatch.setattr(ul, "installed_entries", lambda: listed)
    assert not fc.is_leftover(fc.prepare(entity))


def test_what_could_not_be_checked_is_not_a_leftover(program_files, tmp_path, monkeypatch):
    entity = _leftover(program_files / "Tool")
    monkeypatch.setattr(fc, "_LEFTOVER_LOOK", 2)
    assert not fc.is_leftover(fc.prepare(entity)), "too much to look through"
    monkeypatch.undo()
    # A data folder without programs is normal anywhere else.
    assert not fc.holds_no_program(str(_mk(tmp_path / "ProgramData" / "obs")))
    assert not fc.holds_no_program(str(program_files / "not there"))


def _mk(folder):
    folder.mkdir(parents=True)
    (folder / "settings.ini").write_text("x")
    return folder


def test_a_leftover_on_the_panel(program_files, view):  # noqa: F811
    entity = _leftover(program_files / "Gone Tool")
    shown = _open(view, entity)
    assert shown._btn_primary.isHidden() and not shown._btn_recycle.isHidden()
    assert shown._btn_recycle.text().startswith("Move to Recycle Bin")
    assert shown._bottom_lbl.text().startswith("No program is left in this folder.")
    assert view._no_box_lbl.isHidden(), "this row has its box"


# ── the Recycle Bin button ────────────────────────────────────────

@pytest.mark.parametrize("path,kind,known", [
    (PF + "Fortinet", "application", {}),                       # nothing found at all
    (PF + "NVIDIA Corporation", "application", {"programs_inside": 6}),
    (PF + "Epic/Game", "game", {}),
    (PF + "Microsoft SDKs", "development_environment", {}),
    (LOCAL + "Programs/Python", "application", {"listed_in_windows": True}),
    ("E:/Steam", "portable_app", {"programs_inside": 4}),
    ("C:/PyCharm", "portable_app", {"own_uninstaller": "C:/PyCharm/bin/Uninstall.exe"}),
])
def test_a_program_with_a_way_out_is_never_recycled(panel, path, kind, known):  # noqa: F811
    panel._windows_apps_cb = lambda: None
    panel.populate(_program(path, kind, **known))
    assert panel._btn_recycle.isHidden() and panel._recycle_step.isHidden()
    assert panel._btn_open.isEnabled(), "whoever insists still has the folder"


@pytest.mark.parametrize("path,kind,known", [
    (LOCAL + "Discord", "portable_app", {}),
    ("C:/ffmpeg", "application", {"listed_in_windows": True}),
    ("D:/tools/Thing", "portable_app", {}),
    ("D:/tools/Thing", "application", {}),
    ("D:/tools/sdk", "development_environment", {}),
    (PF + "Fortinet", "application", {}),
    (PF + "SDK", "development_environment", {}),
])
def test_no_uninstaller_is_said_and_the_way_out_is_named(panel, path, kind, known):  # noqa: F811
    """A row without a checkbox leads somewhere."""
    panel._windows_apps_cb = lambda: None
    panel.populate(_program(path, kind, **known))
    said = panel._rec_text_lbl.text() + " " + panel._rec_evidence_lbl.text()
    assert "uninstaller" in said and "registered" in said
    assert "Windows Settings > Apps" in said
    assert panel._btn_primary.text() == "Uninstall in Settings…" or "remove the folder" in said
    assert panel._btn_open.isEnabled() and not panel._btn_open.isHidden()


# ── the folder of a portable program ──────────────────────────────

PORTABLE = [
    (LOCAL + "Discord", "portable_app", {}, "This is not an uninstall."),
    ("C:/ffmpeg", "application", {"listed_in_windows": True}, "This is not an uninstall."),
    ("D:/tools/Thing", "portable_app", {}, "Removes the program and everything saved"),
    ("D:/tools/sdk", "development_environment", {}, "Removes the program and everything"),
]


@pytest.mark.parametrize("path,kind,known,says", PORTABLE)
def test_a_portable_program_can_go_by_its_folder(panel, path, kind, known, says):  # noqa: F811
    panel.populate(_program(path, kind, **known))
    assert panel._btn_recycle.text().startswith("Remove program folder… · ")
    assert panel._btn_recycle.isEnabled() and not panel._btn_recycle.isHidden()
    assert says in panel._recycle_step.note.text()
    assert "Recycle Bin" in panel._recycle_step.note.text()
    assert not fc.can_tick(_program(path, kind, **known), kept=False), "still no checkbox"


@pytest.mark.parametrize("path,kind,known", [
    ("D:/tools/Thing", "application", {"uninstall_string": "x"}),
    ("D:/tools/Thing", "portable_app", {"own_uninstaller": "D:/tools/Thing/unins000.exe"}),
    ("D:/tools/Thing", "portable_app", {"programs_inside": 2}),
    (LOCAL + "Programs/Thing", "application", {"listed_in_windows": True}),
    (PF + "Fortinet", "application", {}),
    ("D:/Games/Thing", "game", {}),
    ("D:/tools/Thing", "portable_app", {"risk": "Protected", "actionability": "protected"}),
    ("D:/tools/Thing", "portable_app", {"actionability": "kept"}),
    ("D:/tools/Thing", "portable_app", {"gone": "missing"}),
])
def test_no_other_program_can(panel, monkeypatch, path, kind, known):  # noqa: F811
    monkeypatch.setattr("app.services.uninstaller.uninstaller_is_runnable", bool)
    panel.populate(_program(path, kind, **known))
    assert panel._btn_recycle.isHidden() and panel._recycle_step.isHidden()


def test_a_kept_portable_program_is_left_alone(panel, monkeypatch):  # noqa: F811
    monkeypatch.setattr(fd, "is_kept", lambda _path: True)
    panel.populate(_program("D:/tools/Thing", "portable_app"))
    assert panel._btn_recycle.isHidden()


@pytest.mark.parametrize("answer,moved", [(QMessageBox.No, 0), (QMessageBox.Yes, 1)])
def test_the_question_names_the_folder_and_its_size(view, monkeypatch, answer, moved):  # noqa: F811
    asked = []
    monkeypatch.setattr(QMessageBox, "question",
                        lambda *args: asked.append(args) or answer)
    shown = _open(view, _program("C:/ffmpeg", "application", size_bytes=3 * 1024 ** 3))
    shown._btn_recycle.click()
    assert len(asked) == 1 and len(view.cleaned) == moved
    assert "C:\\ffmpeg" in asked[0][2] and "3.0 GB" in asked[0][2]
    assert "Removes the program and everything" in asked[0][2]
    assert asked[0][-1] == QMessageBox.No


@pytest.fixture
def planned(qapp, monkeypatch, tmp_path):
    """A list whose cleanup dialog only records what it was given."""
    import app.state.result_freshness as fresh
    seen, context = [], ("s", 1)

    class Recorder:
        for_good, pick_files = (), None

        def __init__(self, items, **_kw):
            seen.append([e["path"] for e in items])

        def exec(self):
            return 0

        def cleanup_result(self):
            return None

    monkeypatch.setattr(fd, "CleanupConfirmDialog", Recorder)
    monkeypatch.setattr(fresh, "cleanup_gate", lambda _s: "")
    monkeypatch.setattr(fresh, "cleanup_block_reason", lambda _s: "")
    v = fd.CategoryDetailView()
    v._scan_state, v._session_context = SimpleNamespace(session_context=context), context
    v.seen, v.mark = seen, lambda *es: [dict(e, _session_context=context) for e in es]
    yield v
    v.deleteLater()


def test_a_program_folder_goes_by_itself_or_not_at_all(planned):
    portable, cache = planned.mark(_program("C:/ffmpeg"), _entity())
    planned._run_cleanup([portable, cache])
    assert planned.seen == []
    planned._run_cleanup([portable])
    planned._run_cleanup([cache])
    assert planned.seen == [["C:/ffmpeg"], [cache["path"]]]


def test_the_engine_moves_that_folder_and_nothing_beside_it(tmp_path, monkeypatch, qapp):
    """The whole way down, with the last call to Windows recorded instead."""
    from types import SimpleNamespace as NS
    import app.services.cleanup_engine as engine
    tool, other = tmp_path / "tool", tmp_path / "other"
    for folder in (tool, other):
        folder.mkdir()
        (folder / "run.exe").write_bytes(b"x")
    moved = []
    monkeypatch.setattr(engine, "_refuses_to_recycle", lambda *_a: "")
    monkeypatch.setattr(engine, "recycle_batch", lambda paths, _verify, _expected: (
        moved.extend(paths) or NS(confirmed=list(paths), uncertain=[], stopped_at="",
                                  codes={}, mismatched=[], error=None, refused=False)))
    worker = engine.CleanupWorker(
        [str(tool)], selection_scopes=[_program(str(tool), "portable_app")],
        approved_scope=engine.capture_cleanup_scope([str(tool)]))
    results = []
    worker.finished.connect(results.append)
    worker.run()
    assert [p.lower() for p in moved] == [str(tool / "run.exe").lower()]
    assert not results[0].failed and not results[0].skipped_protected


def test_a_reason_the_scan_stored_does_not_hide_that(panel):  # noqa: F811
    panel.populate(_program("D:/tools/Thing", "portable_app",
                            reason_key="Something the scan noticed", reason_args={}))
    assert panel._rec_text_lbl.text() == "No registered uninstaller found for this program."


def test_a_game_without_an_uninstaller_goes_to_its_launcher(panel):  # noqa: F811
    panel.populate(_program("D:/Games/Thing", "game"))
    assert panel._rec_text_lbl.text().startswith("No registered uninstaller found.")
    assert "launcher" in panel._bottom_lbl.text() and panel._btn_recycle.isHidden()


def test_cleanup_refuses_an_installed_program_however_it_got_there(qapp):
    v = fd.CategoryDetailView()
    v._scan_state = SimpleNamespace(session_context=None)
    for path in (PF + "Fortinet", "D:/tools/Thing"):
        assert v._run_cleanup([_entity(), _program(path)]) is False
    assert v._run_cleanup([_program(PF + "Fortinet")]) is False
    v.deleteLater()


def test_an_unlisted_game_is_sent_to_its_launcher(panel):  # noqa: F811
    panel._windows_apps_cb = lambda: None
    panel.populate(_program("D:/Epic/Game", "game"))
    # It has no checkbox, so it needs a way on. Its launcher is in Windows' list.
    assert panel._btn_primary.text() == "Uninstall in Settings…"
    assert "uninstall it in its launcher" in panel._bottom_lbl.text()
    assert panel._check_btn.isHidden() and panel._btn_recycle.isHidden()
    panel.populate(_program("D:/steamapps/common/Game", "game", listed_in_windows=True))
    assert panel._btn_primary.text() == "Uninstall in Settings…"


# ── each line belongs to one button ───────────────────────────────

def _gap(panel, upper, lower):  # noqa: F811
    top = lower.mapTo(panel, lower.rect().topLeft()).y()
    return top - upper.mapTo(panel, upper.rect().bottomLeft()).y()


@pytest.mark.parametrize("entity,first,second", [
    (_entity(path=LOCAL + "Packages/Clip", entity_type="application_data", risk="Review"),
     "Opens Windows' own list", "Only resets the app"),
    (PROJECT, "Opens the generated parts", "Moves to the Recycle Bin."),
])
def test_two_buttons_have_a_line_each_right_under_them(panel, qapp, entity, first, second):  # noqa: F811
    panel._windows_apps_cb = lambda: None
    panel.state.world = [PROJECT, *PARTS]
    panel.populate(entity)
    qapp.processEvents()
    one, two = panel._primary_step, panel._recycle_step
    assert one.note.text().startswith(first) and two.note.text().startswith(second)
    assert _above(panel, one.button, one.note) and _above(panel, one.note, two.button)
    assert _above(panel, two.button, two.note)
    assert _gap(panel, one.button, one.note) < _gap(panel, one.note, two.button), (
        "a line is nearer to its own button than to the next one")


def test_a_rescan_is_said_only_at_the_button_it_stops(panel):  # noqa: F811
    panel._windows_apps_cb = lambda: None
    panel.state.blocked = "Scan first."
    panel.populate(_entity(path=LOCAL + "Packages/Clip", entity_type="application_data",
                           risk="Review"))
    assert panel._btn_primary.isEnabled() and not panel._btn_recycle.isEnabled()
    assert panel._primary_step.note.text().startswith("Opens Windows' own list")
    assert panel._recycle_step.note.text() == "Scan first."


# ── what is inside a folder that holds one folder ─────────────────

def _fill(folder, **sizes):
    for name, size in sizes.items():
        (folder / name).mkdir(parents=True)
        (folder / name / "f").write_bytes(b"x" * size)


def test_a_single_subfolder_is_passed_through(tmp_path):
    """Real: gstreamer listed "1.0, 4.5 GB" and nothing else."""
    _fill(tmp_path / "1.0" / "msvc", bin=700, lib=300)
    found = walk_contents(str(tmp_path))
    assert [(r.label, r.size_bytes) for r in found.rows] == [("bin", 700), ("lib", 300)]
    assert found.inside == "1.0/msvc" and found.total_bytes == 1000
    assert all((tmp_path / r.path[len(str(tmp_path)) + 1:]).is_dir() for r in found.rows)


def test_what_counts_beside_the_folder_stops_there(tmp_path):
    _fill(tmp_path / "1.0", bin=700, lib=300)
    (tmp_path / "data.bin").write_bytes(b"x" * 150)
    found = walk_contents(str(tmp_path))
    assert found.inside == "" and {r.label for r in found.rows} == {"1.0", "data.bin"}


def test_a_folder_with_nearly_everything_is_opened(tmp_path):
    """Real: Microvirt listed "MEmu, 40.1 GB" beside 78 MB."""
    _fill(tmp_path / "MEmu", VMs=890, image=90)
    (tmp_path / "MEmu" / "MEmu.exe").write_bytes(b"x" * 15)
    _fill(tmp_path, hypervisor=5)
    found = walk_contents(str(tmp_path))
    assert found.inside == "MEmu"
    assert [(r.label, r.size_bytes) for r in found.rows] == [
        ("VMs", 890), ("image", 90), ("MEmu.exe", 15), ("Outside MEmu", 5)]
    assert found.total_bytes == sum(r.size_bytes for r in found.rows) == 1000
    assert found.total_files == sum(r.file_count for r in found.rows) == 4
    assert found.rows[-1].residual and not found.rows[-1].path
    assert all((tmp_path / r.path[len(str(tmp_path)) + 1:]).exists() for r in found.rows[:-1])


def test_the_share_is_of_the_whole_at_every_level(tmp_path):
    """95% of 95% of 95% is 86%: too much would go into the last line."""
    here = tmp_path
    for size in (50, 48, 45):
        here.mkdir(exist_ok=True)
        (here / "beside").write_bytes(b"x" * size)
        here = here / "deeper"
    _fill(here, a=457, b=400)
    assert walk_contents(str(tmp_path)).inside == "deeper/deeper"


def test_a_folder_of_many_small_files_is_not_opened(tmp_path):
    """Real: "photos, 16.9 GB" would have become "Other, 15.9 GB"."""
    photos = tmp_path / "photos"
    photos.mkdir()
    for number in range(200):
        (photos / f"DSC{number}.JPG").write_bytes(b"x" * 10)
    (tmp_path / "list.txt").write_bytes(b"x")
    found = walk_contents(str(tmp_path))
    assert found.inside == "" and found.rows[0].label == "photos"


def test_a_named_part_is_never_opened(tmp_path):
    _fill(tmp_path / "steamapps" / "common" / "Game", data=990)
    _fill(tmp_path, logs=10)
    found = walk_contents(str(tmp_path), rules=(("steamapps/common", "Installed games"),))
    assert [r.label for r in found.rows] == ["Installed games", "logs"]


def test_a_walk_cut_short_opens_nothing(tmp_path):
    _fill(tmp_path / "big", a=900, b=90)
    _fill(tmp_path, other=5)
    calls = iter(range(100))
    found = walk_contents(str(tmp_path), should_stop=lambda: next(calls) >= 4)
    assert found.truncated and found.inside == ""


def test_a_finding_of_its_own_does_not_count_as_a_second_child(tmp_path):
    _fill(tmp_path / "1.0", bin=700, lib=300)
    _fill(tmp_path, cache=50)
    found = walk_contents(str(tmp_path), exclude=[str(tmp_path / "cache")])
    assert found.inside == "1.0" and found.total_bytes == 1000


def test_named_parts_keep_their_names_below_a_single_folder(tmp_path):
    _fill(tmp_path / "steamapps" / "common", Game=700, Other=300)
    found = walk_contents(str(tmp_path), rules=(("steamapps/common", "Installed games"),))
    assert [(r.label, r.size_bytes) for r in found.rows] == [("Installed games", 1000)]


def test_the_panel_says_which_folder_the_list_is_from(panel, tmp_path, qapp):  # noqa: F811
    _fill(tmp_path / "1.0" / "msvc", bin=700, lib=300)
    panel.populate(_entity(path=str(tmp_path), risk="Review", size_bytes=1000,
                           entity_type="mixed_folder"))
    panel._stop_contents_walk()
    panel._on_contents_measured(str(tmp_path), walk_contents(str(tmp_path)))
    qapp.processEvents()
    assert panel._contents_meta.full_text() == "in 1.0\\msvc"
    assert [r._name.full_text() for r in panel._content_row_pool
            if not r.isHidden()] == ["bin", "lib"]
