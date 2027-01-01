"""A program Windows does not list, with an uninstaller Podbye can recognise.

Real: PyCharm, whose registry entry is gone and whose bin/Uninstall.exe works.
The files here are made up and nothing is ever started.
"""
import os

import pytest
from PySide6.QtWidgets import QMessageBox

import app.screens.findings_dashboard as fd
from app.models import finding_case as fc
from app.services import own_uninstaller as own, uninstall_lookup as ul, uninstaller

INNO_LOG = b"Inno Setup Uninstall Log (b)" + b"\0" * 100
NSIS = b"MZ" + b"\0" * 500 + b"\x01\0\0\0" + b"\xef\xbe\xad\xdeNullsoftInst" + b"\0" * 50
NSIS_INSTALLER = NSIS.replace(b"\x01\0\0\0\xef", b"\0\0\0\0\xef")


@pytest.fixture(autouse=True)
def nothing_listed(monkeypatch):
    monkeypatch.setattr(ul, "_read_registry", lambda: [ul._make("Other", "D:/o/u.exe", "user", "D:/o")])
    monkeypatch.setattr(ul, "_ENTRIES", None)
    monkeypatch.setattr(fc, "_known_to_windows", lambda _path: False)
    own._remembered.cache_clear()
    yield
    ul.reset_cache()
    own._remembered.cache_clear()


def _program(root, **files):
    """A program folder with *files*: {"bin__x.exe": bytes}."""
    (root / "app.exe").write_bytes(b"MZ")
    for name, data in files.items():
        place = root.joinpath(*name.split("__"))
        place.parent.mkdir(parents=True, exist_ok=True)
        place.write_bytes(data)
    return str(root)


def _entity(path, **over):
    return {"path": path, "name": "Acme", "entity_type": "application", "risk": "Review",
            "category": "Applications", "size_bytes": 10, "size": "10 B",
            "confidence_label": "Likely", "ai_status": "none", **over}


def _write(path, data):
    with open(path, "wb") as file:
        file.write(data)


def _recognise(folder):
    return own.recognise_now(folder, fc.own_uninstaller(folder))


def test_inno_and_nsis_are_recognised(tmp_path):
    inno, nsis = tmp_path / "i", tmp_path / "n"
    inno.mkdir(), nsis.mkdir()
    _program(inno), _program(nsis, bin__placeholder=b"")
    _write(inno / "unins000.exe", b"MZ")
    _write(inno / "unins000.dat", INNO_LOG)
    _write(nsis / "bin" / "Uninstall.exe", NSIS)
    found = _recognise(str(inno)), _recognise(str(nsis))
    assert [f.kind for f in found] == [own.INNO, own.NSIS]
    assert found[1].command == f'"{nsis / "bin" / "Uninstall.exe"}"'


@pytest.mark.parametrize("files", [
    {"Uninstall.exe": b"MZ" + b"\0" * 900},                     # anything may have the name
    {"Uninstall.exe": NSIS_INSTALLER},                          # made by NSIS, but it installs
    {"unins000.exe": b"MZ"},                                    # Inno Setup without its log
    {"unins000.exe": b"MZ", "unins000.dat": b"something else"},
    {"unins000.exe": b"MZ", "unins000.dat": INNO_LOG, "unins001.exe": b"MZ"},
    {"setup.exe": NSIS},                                        # not called an uninstaller
], ids=["unknown", "installer", "no log", "false log", "two of them", "setup"])
def test_what_is_not_plain_is_not_run(tmp_path, monkeypatch, files):
    monkeypatch.setattr(own, "_signer", lambda _path: "")
    folder = _program(tmp_path)
    for name, data in files.items():
        _write(tmp_path / name, data)
    assert _recognise(folder) is None
    shown = fc.prepare(_entity(folder))
    assert not shown["own_command"] and not fc.runs_own_uninstaller(shown)


def test_a_signed_one_has_to_match_the_program(tmp_path, monkeypatch):
    folder = _program(tmp_path)
    _write(tmp_path / "Uninstall.exe", b"MZ")
    signed = {"uninstall.exe": "Acme Ltd", "app.exe": "Acme Ltd"}
    trusted = {"uninstall.exe", "app.exe"}
    monkeypatch.setattr(own, "_signer", lambda p: signed.get(os.path.basename(p).lower(), ""))
    monkeypatch.setattr(own, "_is_trusted", lambda p: os.path.basename(p).lower() in trusted)
    found = _recognise(folder)
    assert (found.kind, found.publisher) == (own.SIGNED, "Acme Ltd")
    signed["app.exe"] = "Somebody Else"
    assert _recognise(folder) is None
    signed["app.exe"] = "Acme Ltd"
    trusted.discard("uninstall.exe")            # changed after it was signed
    assert _recognise(folder) is None


def test_an_msi_counts_only_while_windows_has_it_installed(tmp_path, monkeypatch):
    folder, code = _program(tmp_path), "{1851460E-0E63-4117-B5BA-25A2F045801B}"
    _write(tmp_path / "acme.msi", b"x")
    monkeypatch.setattr(own, "_product_code", lambda _path: code)
    installed = [True]
    monkeypatch.setattr(own, "_installed_here", lambda c, f: installed[0] and f == folder)
    found = _recognise(folder)
    assert found.kind == own.MSI and found.command.endswith(f'msiexec.exe" /x {code}')
    assert uninstaller.split_uninstall_command(found.command)[1] == f"/x {code}"
    installed[0] = False
    assert _recognise(folder) is None
    installed[0] = True
    _write(tmp_path / "other.msi", b"x")        # which of the two is the program?
    assert _recognise(folder) is None


def test_only_where_an_administrator_is_needed_is_one_asked_for():
    assert own.needs_administrator("C:\\Program Files\\Acme")
    assert own.needs_administrator("C:/ProgramData/Acme")
    assert not own.needs_administrator("C:/PyCharm Community Edition 2024.1")
    assert not own.needs_administrator("C:/Users/me/AppData/Local/Programs/Acme")


def test_things_of_the_users_own_are_noticed(tmp_path):
    _program(tmp_path, projects__game__main=b"1", lib__readme=b"1", docs__thesis=b"1")
    _write(tmp_path / "lib" / "Budget.xlsx", b"1")
    (tmp_path / "saves").mkdir()                # empty, so nothing to lose
    assert sorted(own.user_data_in(str(tmp_path))) == ["lib\\Budget.xlsx", "projects"]


# ── on the panel ──────────────────────────────────────────────────

@pytest.fixture
def desk(qapp, monkeypatch, tmp_path):
    _program(tmp_path)
    _write(tmp_path / "Uninstall.exe", NSIS)
    view = fd.CategoryDetailView()
    view._app_index_cache = {}
    view.started, view.told, view.asked, view.left = [], [], [], []
    view.answer, view.outcome = QMessageBox.Yes, uninstaller.LAUNCHED
    monkeypatch.setattr(uninstaller, "launch_uninstaller",
                        lambda command, elevate=True: view.started.append(
                            (command, elevate)) or (view.outcome, ""))
    monkeypatch.setattr(QMessageBox, "question",
                        lambda *a: view.asked.append(a[2]) or view.answer)
    monkeypatch.setattr(QMessageBox, "information", lambda *a: view.told.append(a[2]))
    view.leaving.connect(view.left.append)
    view.set_category("Applications", [_entity(str(tmp_path))])
    view.shown = lambda: view._model.get_entity(0)
    yield view
    view.stop_background_work()
    view.deleteLater()
    qapp.processEvents()


def test_it_runs_after_one_question(desk, tmp_path):
    shown = desk.shown()
    panel = desk._detail_widget
    desk.select_item(shown)
    assert panel._destructive_action(shown) == "uninstall"
    assert panel._btn_uninstall.isVisibleTo(panel)
    assert not panel._btn_recycle.isVisibleTo(panel), "its folder is not offered as well"
    desk._handle_deep_uninstall(shown)
    assert desk.started == [(f'"{tmp_path / "Uninstall.exe"}"', False)]
    assert len(desk.asked) == 1 and not desk.told
    assert "Uninstall.exe" in desk.asked[0] and "NSIS" in desk.asked[0]
    assert "Careful" not in desk.asked[0]
    assert [e["path"] for e in desk.left] == [str(tmp_path)], "what it does is waited for"


def test_no_means_no(desk):
    desk.answer = QMessageBox.No
    desk._handle_deep_uninstall(desk.shown())
    assert not desk.started and not desk.left


def test_the_question_names_what_may_be_the_users(desk, tmp_path):
    (tmp_path / "projects").mkdir()
    _write(tmp_path / "projects" / "mine.txt", b"1")
    desk._handle_deep_uninstall(desk.shown())
    assert "Careful" in desk.asked[0] and "projects" in desk.asked[0]


def test_one_that_was_swapped_since_is_not_started(desk, tmp_path):
    shown = desk.shown()
    _write(tmp_path / "Uninstall.exe", b"MZ something else")
    desk._handle_deep_uninstall(shown)
    assert not desk.started and not desk.asked and len(desk.told) == 1
    assert not fc.runs_own_uninstaller(desk.shown())


def test_an_unknown_one_is_still_only_shown(desk, tmp_path, monkeypatch):
    monkeypatch.setattr(own, "_signer", lambda _path: "")
    # The temporary folder is in AppData, where installers put programs.
    monkeypatch.setattr(fc, "in_install_root", lambda _path: False)
    _write(tmp_path / "Uninstall.exe", b"MZ something else")
    desk.update_entity(_entity(str(tmp_path)))
    shown = desk.shown()
    assert shown["own_uninstaller"].endswith("Uninstall.exe")
    assert desk._detail_widget._destructive_action(shown) == ""
    desk.select_item(shown)
    assert desk._detail_widget._primary == fd.PRIMARY_SHOW_UNINSTALLER


@pytest.mark.parametrize("over", [{"risk": "Protected"}, {"actionability": "protected"}])
def test_a_protected_program_has_no_such_button(desk, tmp_path, over):
    shown = fc.prepare(_entity(str(tmp_path), **over))
    assert desk._detail_widget._destructive_action(shown) == ""


def test_a_kept_program_has_no_such_button(desk, tmp_path, monkeypatch):
    monkeypatch.setattr(fd, "_entity_actionability", lambda _e: "kept")
    assert desk._detail_widget._destructive_action(desk.shown()) == ""
