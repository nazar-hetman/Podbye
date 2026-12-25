"""The list of installed apps is read again when "Run uninstaller" is pressed.

Results can be hours old by then. A program removed or replaced since would
have had its old command run, elevated, under a "verified" label.
"""
import pytest
from PySide6.QtWidgets import QMessageBox

import app.screens.findings_dashboard as fd
from app.services import uninstall_lookup as ul, uninstaller

pytestmark = pytest.mark.qt


@pytest.fixture
def desk(qapp, monkeypatch, tmp_path):
    """A program Windows lists, on screen, with nothing real behind it."""
    exe = tmp_path / "unins000.exe"
    exe.write_bytes(b"MZ")
    view = fd.CategoryDetailView()
    view._app_index_cache = {}
    view.registry, view.started, view.told = [], [], []
    monkeypatch.setattr(ul, "_read_registry", lambda: list(view.registry))
    monkeypatch.setattr(ul, "_ENTRIES", None)
    monkeypatch.setattr(uninstaller, "launch_uninstaller",
                        lambda command, elevate=True: view.started.append(
                            (command, elevate)) or (uninstaller.CANCELLED, ""))
    monkeypatch.setattr(QMessageBox, "question", lambda *a: QMessageBox.Yes)
    monkeypatch.setattr(QMessageBox, "information", lambda *a: view.told.append(a[2]))

    def listed(command=f'"{exe}"', scope="machine", place=str(tmp_path)):
        return ul._make("Acme Studio", command, scope, place)
    view.listed = listed
    view.registry = [listed()]
    view.set_category("Applications", [{
        "path": str(tmp_path), "name": "Acme", "entity_type": "application",
        "category": "Applications", "risk": "Review", "size_bytes": 10, "size": "10 B",
        "confidence_label": "Likely", "ai_status": "none"}])
    view.shown = lambda: view._model.get_entity(0)
    yield view
    ul.reset_cache()
    view.stop_background_work()
    view.deleteLater()
    qapp.processEvents()


def test_the_registered_uninstaller_runs(desk):
    assert desk.shown()["confidence_label"] == "Verified"
    desk._handle_deep_uninstall(desk.shown())
    assert desk.started == [(desk.registry[0].command, True)] and not desk.told


@pytest.mark.parametrize("change", ["removed", "another command", "another folder"])
def test_a_changed_registration_starts_nothing(desk, change, tmp_path):
    before = desk.shown()
    other = tmp_path / "other.exe"
    other.write_bytes(b"MZ")
    desk.registry = {"removed": [],
                     "another command": [desk.listed(f'"{other}"')],
                     "another folder": [desk.listed(place="D:/Elsewhere")]}[change]
    desk._handle_deep_uninstall(before)
    assert desk.started == []
    assert len(desk.told) == 1 and "Installed apps" in desk.told[0]
    now = desk.shown()
    assert now["uninstall_string"] == (
        f'"{other}"' if change == "another command" else "")


def test_who_it_was_installed_for_is_read_again_too(desk):
    before = desk.shown()
    desk.registry = [desk.listed(scope="user")]
    desk._handle_deep_uninstall(before)
    assert desk.started == [(before["uninstall_string"], False)]
