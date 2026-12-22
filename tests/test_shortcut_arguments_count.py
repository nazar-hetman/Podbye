"""A Startup-folder shortcut is its program and its arguments.

Only the program was read. A shortcut edited from "--tray" to "--vpn" stayed
Optional, kept the answer written about the old one, took a late one as well,
and its switch passed the check made at the click.

Everything here goes through the real folder reader. The .lnk files are real
ones, written to tmp_path; the switch itself is stubbed.
"""
import struct
from types import SimpleNamespace

import pytest

import app.screens.startups as st
import app.services.startup_detector as det
from app.models.ai_answers import stand_in
from app.services import startup_control as sc

TARGET = r"C:\Program Files\Acme Updater\acme.exe"


def lnk_bytes(target=TARGET, arguments="", wide=True, name="Acme"):
    """A minimal .lnk: header, LinkInfo with the target, then the strings."""
    flags = 0x02 | 0x04 | (0x20 if arguments else 0) | (0x80 if wide else 0)
    base = target.encode("mbcs") + b"\0"
    info = struct.pack("<7I", 28 + len(base), 28, 1, 0, 28, 0, 28 + len(base) - 1) + base

    def text(value):
        return struct.pack("<H", len(value)) + value.encode("utf-16-le" if wide else "mbcs")
    return (struct.pack("<I", 0x4C) + b"\0" * 16 + struct.pack("<I", flags)
            + b"\0" * (0x4C - 24) + info + text(name) + (text(arguments) if arguments else b""))


@pytest.fixture
def startup(tmp_path, monkeypatch):
    """A Startup folder with one shortcut, read as Windows' own would be."""
    folder = tmp_path / "Startup"
    folder.mkdir()
    file = folder / "Acme Updater.lnk"
    monkeypatch.setattr(det, "_get_publisher", lambda _exe: "Acme")
    monkeypatch.setattr(det, "_get_product_name", lambda _exe, name: name)
    monkeypatch.setattr(st, "_target_missing", lambda _entry: False)

    def point(arguments="", **over):
        file.write_bytes(lnk_bytes(arguments=arguments, **over))

    def read():
        return det._read_startup_folder(str(folder), "startup_folder", "User startup folder")
    monkeypatch.setattr(det, "detect_startup_entries", read)
    return SimpleNamespace(file=file, point=point, read=lambda: read()[0])


@pytest.fixture
def no_com(monkeypatch):
    import win32com.client

    def refuse(*_a):
        raise OSError("no scripting host")
    monkeypatch.setattr(win32com.client, "Dispatch", refuse)


@pytest.fixture
def com(monkeypatch):
    """What the scripting host says about any shortcut."""
    import win32com.client
    said = SimpleNamespace(TargetPath=TARGET, Arguments="")
    monkeypatch.setattr(win32com.client, "Dispatch",
                        lambda _name: SimpleNamespace(CreateShortcut=lambda _path: said))
    return said


# ── reading ───────────────────────────────────────────────────────

@pytest.mark.parametrize("wide", [True, False])
def test_the_file_gives_its_arguments_without_com(startup, no_com, wide):
    startup.point('--tray "C:\\some folder\\x.cfg"', wide=wide)
    entry = startup.read()
    assert entry.path == TARGET, "spaces do not cut the program short"
    assert entry.command == f'"{TARGET}" --tray "C:\\some folder\\x.cfg"'
    assert entry.unread == ""


def test_windows_reads_a_real_shortcut_the_same_way(startup):
    """One written by Windows itself, read by both readers."""
    client = pytest.importorskip("win32com.client")
    try:
        link = client.Dispatch("WScript.Shell").CreateShortcut(str(startup.file))
    except Exception:
        pytest.skip("no scripting host here")
    link.TargetPath, link.Arguments = r"C:\Windows\notepad.exe", "--profile work --vpn"
    link.WorkingDirectory, link.Description = r"C:\Windows", "words before the arguments"
    link.Save()
    assert det._lnk_arguments_binary(str(startup.file)) == "--profile work --vpn"
    assert det._read_lnk(str(startup.file)) == (
        r"C:\Windows\notepad.exe", "--profile work --vpn", "")


def test_a_shortcut_without_arguments_reads_as_before(startup, no_com):
    startup.point()
    assert (startup.read().command, startup.read().unread) == (TARGET, "")


def test_the_scripting_host_is_believed_too(startup, com):
    startup.point()
    com.Arguments = "--vpn"
    assert startup.read().command == f'"{TARGET}" --vpn'


def test_a_line_cut_short_by_windows_is_not_the_one_kept(startup, com):
    startup.point("x" * 1500 + " --vpn")
    com.Arguments = "x" * 1023
    assert startup.read().command.endswith(" --vpn")
    assert startup.read().risk == "Review"


# ── judging ───────────────────────────────────────────────────────

def test_the_arguments_decide_with_the_program(startup, no_com):
    startup.point("--tray")
    before = startup.read()
    startup.point("--vpn")
    after = startup.read()
    assert (before.risk, after.risk) == ("Optional", "Review")
    assert after.impact == "Remote access service"
    assert before.key == after.key and before.identity != after.identity


@pytest.mark.parametrize("damage", ["no target", "arguments cut off", "not a shortcut"])
def test_what_cannot_be_read_is_review_and_only_equals_itself(startup, no_com, damage):
    whole = lnk_bytes(arguments="--tray")
    broken = {"no target": lnk_bytes(target=""), "arguments cut off": whole[:-4],
              "not a shortcut": b"hello"}[damage]
    startup.file.write_bytes(broken)
    first, again = startup.read(), startup.read()
    assert first.risk == "Review" and first.unread
    assert first.identity == again.identity
    startup.file.write_bytes(broken + b"\1")
    assert startup.read().identity != first.identity, "it was edited"


def test_a_shortcut_that_cannot_be_opened_equals_nothing(startup, no_com, monkeypatch):
    startup.point("--tray")
    monkeypatch.setattr(det.Path, "read_bytes", lambda _self: (_ for _ in ()).throw(OSError()))
    monkeypatch.setattr(det, "_lnk_arguments_binary", lambda _path: None)
    assert startup.read().identity != startup.read().identity


# ── the review's case, from the file to the switch ────────────────

@pytest.fixture
def screen(qapp, startup, no_com, monkeypatch):
    startup.writes = []
    monkeypatch.setattr(sc, "set_enabled", lambda entry, on: (
        startup.writes.append((entry.command, on)) or (sc.OK, entry.name)))
    monkeypatch.setattr(sc, "read_state", lambda _entry: False)
    startup.point("--tray")
    entry = startup.read()
    entry.ai_status, entry.ai_explanation, entry.ai_language = "ready", "Harmlos.", "German"
    entry.ai_detailed = {"status": "ready", "text": "Harmlos, genauer."}
    screen = st.StartupsScreen()
    screen._entries = [entry]
    screen._show_results()
    screen._select_entry(entry.key)
    yield screen
    screen.deleteLater()
    qapp.processEvents()


@pytest.mark.qt
def test_new_arguments_drop_the_advice_and_late_answers(screen, startup):
    [old] = screen._entries
    late = stand_in(old)
    startup.point("--vpn")
    st.StartupsScreen._last_refresh = 0.0
    screen._refresh_entries()

    [new] = screen._entries
    panel = screen._right_sidebar.detail_widget
    assert new is not old and panel._current_entry is new
    assert panel._risk_badge.text().lower() == "review"
    assert "remotely" in panel._bottom_lbl.text()

    old.ai_explanation = "Quick, late."
    screen._on_ai_entry_updated(old)
    late.ai_status, late.ai_explanation = "ready", "Detailed, late."
    screen._on_ai_entry_updated(late)
    assert (new.ai_status, new.ai_explanation, new.ai_language, new.ai_detailed) == (
        "none", "", "", {})


@pytest.mark.qt
def test_the_switch_checks_the_arguments_before_it_acts(screen, startup):
    [old] = screen._entries
    startup.point("--vpn")          # edited while the page is open
    screen._on_toggle_startup(old, False)
    assert startup.writes == []
    panel = screen._right_sidebar.detail_widget
    assert panel._current_entry is screen._entries[0] is not old
    assert panel._risk_badge.text().lower() == "review"
    assert "Nothing was changed" in panel._change_note.text()


@pytest.mark.qt
def test_the_same_arguments_keep_the_answers_and_the_switch(screen, startup):
    [old] = screen._entries
    st.StartupsScreen._last_refresh = 0.0
    screen._refresh_entries()
    [again] = screen._entries
    assert again is not old and again.ai_explanation == "Harmlos."
    assert again.ai_detailed["text"] == "Harmlos, genauer."
    screen._on_toggle_startup(again, False)
    assert startup.writes == [(f'"{TARGET}" --tray', False)]
