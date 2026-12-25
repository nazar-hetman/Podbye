"""Startups: a missing program does not "launch", and "TODO" made nothing.

Real entries: an enabled task whose program is gone was explained as
"launches at sign-in to manage hardware controls", and a vendor shipped its
file with the template's "TODO: <company name>" as the publisher.
"""
import re

import pytest

import app.screens.startups as st
from app.i18n import get_language, set_language
from app.models.startup_entry import StartupEntry
from app.services import startup_detector as sd


def _entry(path, **over):
    return StartupEntry(**{**dict(
        name="PowerAgent", command=path, path=path, publisher="", source="scheduled_task",
        source_label="Scheduled task (logon)", enabled=True, risk="Review",
        risk_reason="Hardware-sensitive utility — manages device or driver features",
        impact="Hardware utility"), **over})


# ── the program is gone ───────────────────────────────────────────

@pytest.mark.parametrize("source", ["scheduled_task", "run_hkcu"])
def test_a_missing_program_is_not_said_to_launch(tmp_path, source):
    entry = _entry(str(tmp_path / "gone.exe"), source=source)
    said = " ".join((st._why_title(entry), st._what_it_does(entry), st._bottom_line(entry)))
    for claim in ("launches", "sign-in", "login", "manages a device", "starts with Windows"):
        assert claim not in said
    assert "no file at this path" in said


def test_a_task_is_not_said_to_do_nothing(tmp_path):
    """It may have more actions than the one Podbye reads."""
    task, run = (_entry(str(tmp_path / "gone.exe"), source=s)
                 for s in ("scheduled_task", "run_hkcu"))
    assert "Task Scheduler" in st._bottom_line(task)
    assert "does nothing" not in st._bottom_line(task)
    assert "does nothing" in st._bottom_line(run)


def test_a_program_that_is_there_keeps_its_text(tmp_path):
    exe = tmp_path / "here.exe"
    exe.write_bytes(b"MZ")
    entry = _entry(str(exe))
    assert st._what_it_does(entry).startswith("PowerAgent launches at sign-in")


ROLES = ("Security component", "Hardware utility", "Background sync",
         "Remote access service", "Communication app", "Game launcher",
         "Creative helper", "Update helper", "Light utility", "Startup item")


@pytest.mark.parametrize("role", ROLES)
@pytest.mark.parametrize("risk", ["Safe", "Optional", "Review"])
def test_the_text_follows_the_language_the_app_is_in(tmp_path, role, risk):
    """It was built once, in English, and stayed so in every language."""
    exe = tmp_path / "here.exe"
    exe.write_bytes(b"MZ")
    entry = _entry(str(exe), name="X1", publisher="Y2", impact=role, risk=risk)
    before = get_language()
    try:
        set_language("English")
        english = st._what_it_does(entry)
        assert english.startswith("X1 from Y2 ")
        for language in ("Ukrainian", "German", "Spanish", "French", "Polish"):
            set_language(language)
            said = st._what_it_does(entry)
            assert "X1" in said and "Y2" in said
            assert not set(re.split(r"(?<=[.]) ", english)) & set(
                re.split(r"(?<=[.]) ", said)), language
    finally:
        set_language(before)


@pytest.mark.qt
def test_the_panel_shows_that_text(qapp, tmp_path):
    panel = st.StartupInspectorPanel()
    try:
        panel.set_entry(_entry(str(tmp_path / "gone.exe")))
        said = panel._explanation_lbl.toPlainText()
        assert "was set up to run it" in said and "sign-in" not in said
    finally:
        panel.deleteLater()


# ── nobody filled the publisher in ────────────────────────────────

def _file_says(monkeypatch, **values):
    monkeypatch.setattr(sd, "_read_version_value", lambda _p, field: values.get(field, ""))


@pytest.mark.parametrize("text", ["TODO: <公司名稱>", "TODO: <Company name>", "todo :x", "TODO"])
def test_a_placeholder_is_no_publisher(monkeypatch, text):
    _file_says(monkeypatch, CompanyName=text, ProductName=text, FileDescription=text)
    path = "C:/Program Files/ASUS/ArmouryCrate/Server.exe"
    assert sd._get_publisher(path) == "", "nor is one guessed from the folder"
    assert sd._get_product_name(path, "Server") == "Server"
    assert st._startup_unknown_publisher(_entry(path, publisher=sd._get_publisher(path)))


@pytest.mark.parametrize("name", ["Todoist Inc.", "ToDo Software", "ASUSTeK"])
def test_a_name_that_only_starts_like_one_is_kept(monkeypatch, name):
    _file_says(monkeypatch, CompanyName=name)
    assert sd._get_publisher("C:/x/a.exe") == name


def test_the_tasks_author_does_not_stand_in_for_it(monkeypatch):
    _file_says(monkeypatch, CompanyName="TODO: <公司名稱>")
    monkeypatch.setattr(sd, "_query_task_xml", lambda: (
        '<!-- \\ASUS\\Server --><Task><RegistrationInfo><Author>ASUS</Author>'
        '</RegistrationInfo><Triggers><LogonTrigger/></Triggers><Actions><Exec>'
        '<Command>C:\\Program Files\\ASUS\\Server.exe</Command></Exec></Actions></Task>'))
    [entry] = sd._read_scheduled_tasks()
    assert entry.publisher_display == "Unknown publisher"
