"""Home shows free and used space for each drive, without ever waiting for one."""
import ctypes
import os
import threading
import time
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QEvent
from PySide6.QtWidgets import QApplication, QLabel, QVBoxLayout, QWidget

from app import i18n
from app.screens.home import HomeScreen
from app.services import bin_emptier, drives
from app.services.drives import DriveInfo
from app.themes.theme_manager import THEME_KEYS, build_qss, get_palette
from app.widgets import drive_space

GB = 1 << 30
_real_ask = drive_space.ask


def drive(mount, total, free, kind="Fixed", place=""):
    return DriveInfo(mountpoint=mount, device=mount, fstype="NTFS", kind=kind, place=place,
                     total=total * GB, used=(total - free) * GB, free=free * GB)


DRIVES = [drive("C:\\", 500, 200), drive("D:\\", 1000, 40)]
MANY = [drive("C:\\", 1000, 222), drive("D:\\", 999, 333, place="usb"),
        drive("E:\\", 888, 444, place="network"),
        drive("F:\\", 777, 66)]


def _until(condition, seconds=5.0):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        QApplication.processEvents()
        if condition():
            return True
        time.sleep(0.005)
    return False


@pytest.fixture
def pc(monkeypatch):
    """The drives this PC pretends to have, by letter. A value may be a function,
    which then runs on the reading thread. The reading itself is the real one."""
    now = {d.mountpoint: d for d in DRIVES}

    def space_of(root):
        found = now.get(root)
        return found() if callable(found) else found

    monkeypatch.setattr(drives, "drive_roots", lambda: list(now))
    monkeypatch.setattr(drives, "space_of", space_of)
    monkeypatch.setattr(drive_space, "ask", _real_ask)
    yield now
    assert _until(lambda: not drive_space._reading)


@pytest.fixture
def home(qapp):
    screen = HomeScreen()
    screen.resize(1100, 800)
    yield screen
    screen.hide()
    screen.deleteLater()


@pytest.fixture
def answers():
    """Every (root, answer) as it arrives."""
    seen = []

    def note(root, found):
        seen.append((root, found))
    drive_space._signaller.answered.connect(note)
    yield seen
    drive_space._signaller.answered.disconnect(note)


def _texts(home):
    return [label.text() for label in home._drives.findChildren(QLabel)
            if not label.isHidden()]


def _cells(home):
    return home._drives._grid._cells


def _names(home):
    return [cell._name.text() for cell in _cells(home)]


def test_every_drive_is_listed_with_free_and_used_space(pc, home):
    home.show()
    assert _until(lambda: _names(home) == ["C:", "D:"])
    texts = _texts(home)
    assert texts[0] == "DRIVES"
    assert f"{drive_space._format_size(200 * GB)} free" in texts
    assert (f"{drive_space._format_size(300 * GB)} used of "
            f"{drive_space._format_size(500 * GB)}") in texts
    assert home._drives.isVisible()
    assert _cells(home)[0].accessibleName().startswith("C: 200")


def test_there_is_no_empty_card(pc, home, answers):
    pc.update({"C:\\": None, "D:\\": None})
    home.show()
    assert home._drives.isHidden()                  # before the first answer
    assert _until(lambda: len(answers) >= 2) and not any(found for _, found in answers)
    assert home._drives.isHidden()                  # and when there is none


def test_a_drive_that_hangs_holds_up_neither_the_window_nor_the_others(pc, home):
    """A network drive out of reach takes up to a minute to say so."""
    answer, asked_on = threading.Event(), []

    def out_of_reach():
        asked_on.append(threading.current_thread())
        answer.wait(10)
        return drive("N:\\", 4000, 1000, kind="Network")

    pc["N:\\"] = out_of_reach
    try:
        home.show()
        assert _until(lambda: _names(home) == ["C:", "D:"])
        pc["C:\\"] = drive("C:\\", 500, 111)
        for _ in range(5):                          # asked again while it waits
            drive_space.ask()
        assert _until(lambda: _cells(home)[0]._free.text().startswith("111"))
        assert asked_on[0] is not threading.main_thread()
        assert len(asked_on) == 1                   # threads do not pile up
    finally:
        answer.set()
    assert _until(lambda: _names(home) == ["C:", "D:", "N:"])
    assert _until(lambda: len(asked_on) == 2)       # the later calls got an answer too


def test_an_answer_from_a_drive_that_is_gone_is_dropped(pc, home, answers):
    answer = threading.Event()
    pc["F:\\"] = lambda: answer.wait(10) and drive("F:\\", 900, 300, kind="Removable")
    try:
        home.show()
        assert _until(lambda: _names(home) == ["C:", "D:"])
        waiting = pc.pop("F:\\")
        drive_space.ask()                           # unplugged meanwhile
        assert waiting
    finally:
        answer.set()
    assert _until(lambda: "F:\\" in dict(answers))
    assert _names(home) == ["C:", "D:"]
    # Not even until the next answer about it.
    home._drives._on_answered("F:\\", drive("F:\\", 900, 300))
    assert _names(home) == ["C:", "D:"]


def test_drives_come_and_go(pc, home):
    """A USB disk plugged in and pulled out, a card put in, a drive locked again."""
    home.show()
    assert _until(lambda: _names(home) == ["C:", "D:"])
    for change, names in (({"F:\\": drive("F:\\", 900, 300, kind="Removable")}, ["C:", "D:", "F:"]),
                          ({"E:\\": drive("E:\\", 64, 30, kind="Removable")}, ["C:", "D:", "E:", "F:"]),
                          ({"E:\\": None}, ["C:", "D:", "F:"]),       # the card was taken out
                          ({"D:\\": None}, ["C:", "F:"])):            # locked by BitLocker
        pc.update(change)
        drive_space.ask()
        assert _until(lambda: _names(home) == names), names
    del pc["F:\\"]
    drive_space.ask()
    assert _names(home) == ["C:"]                   # at once, without asking it


def test_an_unexpected_error_does_not_end_the_reading(pc, home):
    def broken():
        raise ValueError("not a drive")
    pc["D:\\"] = broken
    home.show()
    assert _until(lambda: _names(home) == ["C:"] and not drive_space._reading)
    pc["D:\\"] = DRIVES[1]
    drive_space.ask()
    assert _until(lambda: _names(home) == ["C:", "D:"])


# ── what Windows says about each kind of drive ───────────────────

NOT_READY, LOCKED, NO_NETWORK_PATH, NO_NETWORK_NAME = 21, -2144272384, 53, 67


@pytest.fixture
def windows(monkeypatch):
    """Answer for GetDriveTypeW and for the question about free space."""
    def pretend(drive_type, answer):
        def usage(_root):
            asked.append(drives_mode())
            if isinstance(answer, int):
                raise OSError(None, "Windows said no", "X:\\", answer)
            return SimpleNamespace(total=answer[0], free=answer[1], used=answer[0] - answer[1])
        asked = []
        monkeypatch.setattr(drives, "_drive_type", lambda _root: drive_type)
        monkeypatch.setattr(drives.shutil, "disk_usage", usage)
        return asked

    def drives_mode():
        return ctypes.windll.kernel32.GetThreadErrorMode()

    if os.name != "nt":
        pytest.skip("asks Windows for the thread's error mode")
    before = drives_mode()
    yield pretend
    ctypes.windll.kernel32.SetThreadErrorMode(before, None)


@pytest.mark.parametrize("what,drive_type,error", [
    ("an empty card reader", 2, NOT_READY),
    ("a drive locked by BitLocker", 3, LOCKED),
    ("a USB drive locked by BitLocker", 2, LOCKED),
    ("a network drive whose server is off", 4, NO_NETWORK_PATH),
    ("a network drive whose share is gone", 4, NO_NETWORK_NAME),
    ("a drive that refuses", 3, 5),
])
def test_a_drive_without_an_answer_is_left_out(windows, what, drive_type, error):
    asked = windows(drive_type, error)
    assert drives.space_of("X:\\") is None, what
    assert len(asked) == 1
    assert asked[0] & 1                             # and Windows shows no box about it


@pytest.mark.parametrize("drive_type,kind", [
    (2, "Removable"), (3, "Fixed"), (4, "Network"), (6, "RAM disk")])
def test_a_connected_drive_is_shown_whatever_its_kind(windows, drive_type, kind):
    windows(drive_type, (900 * GB, 300 * GB))
    found = drives.space_of("X:\\")
    assert (found.kind, found.total, found.used, found.free) == (
        kind, 900 * GB, 600 * GB, 300 * GB)


@pytest.mark.parametrize("root,drive_type", [
    ("X:\\", 0), ("X:\\", 1), ("X:\\", 5), ("A:\\", 2), ("B:\\", 2)])
def test_discs_floppies_and_letters_without_a_drive_are_not_asked(windows, root, drive_type):
    asked = windows(drive_type, (4 * GB, 0))
    assert drives.space_of(root) is None and not asked


def test_a_quota_on_a_share_never_shows_less_than_nothing_used(windows):
    """The total is then the user's own, and the free space the whole server's."""
    windows(4, (100 * GB, 4000 * GB))
    found = drives.space_of("X:\\")
    assert (found.total, found.used, found.free) == (100 * GB, 0, 100 * GB)


@pytest.mark.skipif(os.name != "nt", reason="asks Windows")
def test_windows_itself_is_asked_the_right_way():
    """The real calls, on the drive the tests run from and on a letter not in use."""
    here = os.path.splitdrive(os.path.abspath(__file__))[0].upper() + "\\"
    roots = drives.drive_roots()
    assert roots == os.listdrives()
    found = drives.space_of(here)
    assert found.total > 0 and found.used + found.free == found.total
    unused = next(f"{c}:\\" for c in "ZYXWVUTSRQPO" if f"{c}:\\" not in roots)
    assert drives.space_of(unused) is None


def test_it_is_read_again_when_the_user_comes_back(home, monkeypatch):
    asked = []
    monkeypatch.setattr(drive_space, "ask", lambda: asked.append(1))
    QApplication.sendEvent(home, QEvent(QEvent.WindowActivate))
    bin_emptier.signaller().finished.emit(True, "")
    assert not asked                                # nobody is looking at Home
    home.show()
    assert len(asked) >= 1
    for again in (lambda: QApplication.sendEvent(home, QEvent(QEvent.WindowActivate)),
                  lambda: bin_emptier.signaller().finished.emit(True, "")):
        before = len(asked)
        again()
        assert len(asked) == before + 1


def test_activating_the_window_reaches_home(qapp, monkeypatch):
    """Qt tells the window; Home is deep inside it."""
    window = QWidget()
    home = HomeScreen(window)
    window.show()
    asked = []
    monkeypatch.setattr(drive_space, "ask", lambda: asked.append(1))
    QApplication.sendEvent(window, QEvent(QEvent.WindowActivate))
    assert asked
    window.hide()
    window.deleteLater()


def test_the_card_survives_a_rebuild_and_follows_unplugging(home):
    home._drives.set_drives(DRIVES)
    cells = list(_cells(home))
    home.refresh()
    assert _cells(home) == cells and not home._drives.isHidden()
    home._drives._grid.set_drives, before = None, home._drives._grid.set_drives
    home._drives.set_drives(list(DRIVES))           # nothing new, nothing done
    home._drives._grid.set_drives = before
    home._drives.set_drives(DRIVES[:1])
    assert _names(home) == ["C:"]
    assert cells[1].isHidden()


def test_a_drive_plugged_in_joins_the_same_column(qapp):
    card = drive_space.DriveSpacePanel()
    card.set_drives(MANY[:3])
    narrow = card.minimumSizeHint().width()         # whatever font the tests have
    card.set_drives(MANY[:1])
    card.resize(narrow, 400)
    card.show()
    try:
        card.set_drives(MANY[:3])
        qapp.processEvents()
        cells = card._grid._cells
        assert all(c.isVisible() and card.isAncestorOf(c) for c in cells)
        assert len({c.y() for c in cells}) == 3
    finally:
        card.hide()
        card.deleteLater()


EIGHT = [drive("C:\\", 476, 118), drive("D:\\", 931, 60), drive("E:\\", 1863, 700),
         drive("F:\\", 7452, 2210, place="usb"), drive("G:\\", 119, 64, "Removable", "card"),
         drive("H:\\", 931, 402), drive("N:\\", 14900, 5120, "Network", "network"),
         drive("S:\\", 3725, 88, "Network", "network")]


@pytest.mark.parametrize("count,wide,middle", [
    (1, [1], [1]), (2, [2], [2]), (3, [3], [2, 1]), (5, [3, 2], [2, 2, 1]),
    (8, [4, 4], [2, 2, 2, 2])])
def test_each_drive_has_a_card_and_the_cards_wrap(qapp, count, wide, middle):
    panel = drive_space.DriveSpacePanel()
    try:
        panel.set_drives(EIGHT[:count])
        cells = panel._grid._cells
        one = panel._grid._cell_width()
        for width, rows in ((1400, wide), (one * 2 + 40, middle)):
            panel.resize(width, panel.heightForWidth(width) if panel.hasHeightForWidth() else 600)
            panel.show()
            for _ in range(3):
                qapp.processEvents()
            by_row = {}
            for cell in cells:
                by_row.setdefault(cell.y(), []).append(cell)
            assert [len(by_row[y]) for y in sorted(by_row)] == rows
            assert len({c.width() for c in cells}) <= 2, "the same width, but for rounding"
            assert all(not a.geometry().intersects(b.geometry())
                       for a in cells for b in cells if a is not b)
        assert all(cell.objectName() == "Panel" for cell in cells)
    finally:
        panel.hide()
        panel.deleteLater()


def test_a_card_says_when_the_drive_is_not_in_the_pc(home):
    home._drives.set_drives(EIGHT)
    said = {c._name.text(): c._kind.text() for c in _cells(home) if not c._kind.isHidden()}
    assert said == {"F:": "USB", "G:": "Memory card", "N:": "Network", "S:": "Network"}
    assert _cells(home)[3].accessibleName().startswith("F: USB ")


def test_a_usb_disk_that_calls_itself_fixed_is_told_apart(windows, monkeypatch):
    windows(3, (900 * GB, 300 * GB))
    monkeypatch.setattr(drives, "slow_kind", lambda _root: "usb")
    found = drives.space_of("X:\\")
    assert (found.kind, found.place) == ("Fixed", "usb")


@pytest.mark.parametrize("free,low", [(49, True), (50, False), (0, True), (500, False)])
def test_a_drive_is_low_below_a_tenth(free, low):
    assert drive_space.is_low(drive("C:\\", 500, free)) is low


def test_a_low_drive_stands_out_in_every_theme(home):
    home._drives.set_drives(DRIVES)
    try:
        for theme in THEME_KEYS:
            build_qss(theme)                        # tells every screen
            fine, low = _cells(home)
            assert get_palette()["risk"] in low._free.styleSheet()
            assert get_palette()["risk"] not in fine._free.styleSheet()
    finally:
        build_qss(THEME_KEYS[0])


@pytest.mark.parametrize("language", list(i18n.LANGUAGES))
def test_nothing_is_cut_off_at_any_width(qapp, language):
    before, sheet = i18n.get_language(), qapp.styleSheet()
    i18n.set_language(language)
    qapp.setStyleSheet(build_qss(THEME_KEYS[0]))
    window = QWidget()
    lay = QVBoxLayout(window)
    lay.setContentsMargins(0, 0, 0, 0)
    card = drive_space.DriveSpacePanel()
    lay.addWidget(card)
    lay.addStretch()
    try:
        card.set_drives(MANY)
        columns = []
        qapp.processEvents()
        window.show()
        narrow = card.minimumSizeHint().width()
        for width in (1400, 860, 640, narrow, 1400):
            window.resize(width, 800)
            window.show()
            for _ in range(4):
                qapp.processEvents()
            columns.append(card._grid._columns)
            assert card.width() == width            # it never holds the window open
            cells = card._grid._cells
            for cell in cells:
                assert cell.mapTo(card, cell.rect().bottomRight()).y() <= card.height()
                for label in (cell._name, cell._kind, cell._free, cell._used):
                    assert label.width() >= label.sizeHint().width(), (width, label.text())
                    assert label.height() >= label.fontMetrics().height()
            used = max(c.mapTo(card, c.rect().topRight()).x() for c in cells)
            assert used >= width - 20               # no empty columns beside them
        # Two by two where the words leave room for three.
        assert columns[0] == columns[-1] in (2, 4) and columns[3] == 1
        assert columns[:4] == sorted(columns[:4], reverse=True)
        if language != "English":
            words = {w for label in card.findChildren(QLabel) for w in label.text().split()}
            assert not words & {"free", "used", "DRIVES"}
    finally:
        window.hide()
        window.deleteLater()
        i18n.set_language(before)
        qapp.setStyleSheet(sheet)
