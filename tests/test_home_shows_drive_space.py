"""Home shows free and used space for each drive, without ever waiting for one."""
import threading
import time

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


def drive(mount, total, free, kind="Fixed"):
    return DriveInfo(mountpoint=mount, device=mount, fstype="NTFS", kind=kind,
                     total=total * GB, used=(total - free) * GB, free=free * GB)


DRIVES = [drive("C:\\", 500, 200), drive("D:\\", 1000, 40)]
MANY = [drive("C:\\", 1000, 222), drive("D:\\", 999, 333), drive("E:\\", 888, 444),
        drive("F:\\Archive\\Everything from the old computer\\", 777, 66)]


def _until(condition, seconds=5.0):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        QApplication.processEvents()
        if condition():
            return True
        time.sleep(0.005)
    return False


@pytest.fixture
def listed(monkeypatch):
    """The drives this PC pretends to have; the reading itself is the real one."""
    now = list(DRIVES)
    monkeypatch.setattr(drives, "list_drives", lambda: list(now))
    monkeypatch.setattr(drive_space, "ask", _real_ask)
    yield now
    assert drive_space._reading.acquire(timeout=5)
    drive_space._reading.release()


@pytest.fixture
def home(qapp):
    screen = HomeScreen()
    screen.resize(1100, 800)
    yield screen
    screen.hide()
    screen.deleteLater()


def _texts(home):
    return [label.text() for label in home._drives.findChildren(QLabel)
            if not label.isHidden()]


def _cells(home):
    return home._drives._grid._cells


def test_every_drive_is_listed_with_free_and_used_space(listed, home):
    home.show()
    assert _until(lambda: len(_cells(home)) == 2)
    texts = _texts(home)
    assert texts[0] == "DRIVES"
    assert "C:" in texts and "D:" in texts
    assert f"{drive_space._format_size(200 * GB)} free" in texts
    assert (f"{drive_space._format_size(300 * GB)} used of "
            f"{drive_space._format_size(500 * GB)}") in texts
    assert home._drives.isVisible()
    assert _cells(home)[0].accessibleName().startswith("C: 200")


def test_there_is_no_empty_card(listed, home):
    listed.clear()
    seen = []
    drive_space._signaller.measured.connect(seen.append)
    try:
        home.show()
        assert home._drives.isHidden()              # before the first answer
        assert _until(lambda: seen) and not any(seen)
        assert home._drives.isHidden()              # and when there is none
    finally:
        drive_space._signaller.measured.disconnect(seen.append)


def test_a_disc_is_not_a_full_drive(listed, home):
    listed.append(drive("G:\\", 4, 0, kind="Optical"))
    home.show()
    assert _until(lambda: _cells(home))
    assert [c._name.full_text() for c in _cells(home)] == ["C:", "D:"]


def test_a_drive_that_does_not_answer_never_holds_the_window(listed, home, monkeypatch):
    answer, asked_on = threading.Event(), []

    def slow():
        asked_on.append(threading.current_thread())
        answer.wait(10)
        return list(listed)

    home._drives.set_drives([drive("C:\\", 500, 111)])
    monkeypatch.setattr(drives, "list_drives", slow)
    try:
        home.show()
        for _ in range(5):                          # asked again while it waits
            drive_space.ask()
        assert _until(lambda: asked_on)
        assert asked_on[0] is not threading.main_thread()
        assert len(asked_on) == 1                   # threads do not pile up
        assert _cells(home)[0]._free.text().startswith("111")   # the old answer stays
    finally:
        answer.set()
    assert _until(lambda: len(_cells(home)) == 2)
    assert _until(lambda: len(asked_on) == 2)       # the later calls got one of their own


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
    home._drives.set_drives(DRIVES[:1])
    assert [c._name.full_text() for c in _cells(home)] == ["C:"]
    assert cells[1].isHidden()


def test_a_drive_plugged_in_joins_the_same_column(qapp):
    card = drive_space.DriveSpacePanel()
    card.set_drives(MANY[:1])
    card.resize(360, 400)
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
        for width in (1400, 860, 640, 360, 1400):
            window.resize(width, 800)
            window.show()
            for _ in range(4):
                qapp.processEvents()
            columns.append(card._grid._columns)
            assert card.width() == width            # it never holds the window open
            cells = card._grid._cells
            for cell in cells:
                assert cell.mapTo(card, cell.rect().bottomRight()).y() <= card.height()
                for label in (cell._free, cell._used):
                    assert label.width() >= label.sizeHint().width(), (width, label.text())
                    assert label.height() >= label.fontMetrics().height()
            for cell in cells[:3]:
                assert cell._name.text() == cell._name.full_text()
            used = max(c.mapTo(card, c.rect().topRight()).x() for c in cells)
            assert used >= width - 20               # no empty columns beside them
        assert columns[0] == columns[-1] == 4 and columns[3] == 1
        assert columns[:4] == sorted(columns[:4], reverse=True)
        if language != "English":
            words = {w for label in card.findChildren(QLabel) for w in label.text().split()}
            assert not words & {"free", "used", "DRIVES"}
    finally:
        window.hide()
        window.deleteLater()
        i18n.set_language(before)
        qapp.setStyleSheet(sheet)
