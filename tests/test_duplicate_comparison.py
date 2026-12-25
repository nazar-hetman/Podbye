"""Duplicate comparison reads as little as it can, and says what it reads.

Real: a scan of C: to F: went on to read 25,012 files whole, 1,741 GB, a third
of it from a USB disk that Windows calls "Fixed". Nothing named the drive and
nothing stopped it. Folders stand in for drives here; "unplugging" renames one.
"""
import os
from types import SimpleNamespace

import pytest

from app.models.finding import Finding
from app.services import drives
from app.services import duplicate_detector as dd
from app.services.duplicate_log import time_left
from app.state.scan_state import ScanState
from app.widgets import duplicate_strip as ds

BIG = 300_000


class World:
    """Two "drives": c, always read, and f, a USB disk."""

    def __init__(self, root, monkeypatch):
        self.root, self.findings = root, []
        self.full, self.sampled = [], []
        self.on_full = lambda path: None
        for name in "cf":
            (root / name).mkdir()
        self.c, self.f = str(root / "c"), str(root / "f")
        monkeypatch.setattr(dd, "volume_root",
                            lambda path: self.f if path.startswith(self.f) else self.c)
        monkeypatch.setattr(dd, "slow_kind", lambda drive: "usb" if drive == self.f else "")
        hash_file, sample_file = dd._hash_file, dd._sample_file

        def full(path, *args):
            self.full.append(self.short(path))
            self.on_full(path)
            return hash_file(path, *args)

        def sample(path, size):
            self.sampled.append(self.short(path))
            return sample_file(path, size)

        monkeypatch.setattr(dd, "_hash_file", full)
        monkeypatch.setattr(dd, "_sample_file", sample)

    def short(self, path):
        return os.path.relpath(path, self.root).replace("\\", "/")

    def put(self, name, fill=b"x", size=BIG, middle=b"", age=0, inside=""):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        data = bytearray(fill * size)
        data[size // 2:size // 2 + len(middle)] = middle
        path.write_bytes(data)
        os.utime(path, (1_700_000_000 - age, 1_700_000_000 - age))
        self.note(path, size)
        return path

    def note(self, path, size=BIG):
        self.findings.append(Finding(
            path=str(path), name=os.path.basename(path), is_dir=False, size_bytes=size,
            extension="", modified=0, accessed=0, parent=os.path.dirname(path)))

    def detector(self, include=(), known=None):
        worker = dd.DuplicateDetector(self.findings, threshold_mb=0,
                                      include=include, known=known)
        worker.results = []
        worker.finished_with.connect(worker.results.append)
        return worker

    def run(self, include=(), known=None):
        self.full.clear()
        self.sampled.clear()
        worker = self.detector(include, known)
        worker.run()
        return worker.results[0]

    def paths(self, result):
        return sorted(sorted(self.short(row["path"]) for row in group.duplicate_locations)
                      for group in result.groups)


@pytest.fixture
def world(tmp_path, monkeypatch):
    return World(tmp_path, monkeypatch)


# ── reading no more than needed ───────────────────────────────────

def test_a_size_nobody_shares_is_never_opened(world):
    world.put("c/one", size=BIG)
    world.put("c/two", size=BIG + 1)
    assert world.run().groups == [] and world.sampled == world.full == []


def test_different_ends_are_never_read_whole(world):
    world.put("c/one", b"a")
    world.put("c/two", b"b")
    result = world.run()
    assert len(world.sampled) == 2 and world.full == [] and result.groups == []
    assert result.bytes_read == 4 * dd._SAMPLE


def test_matching_ends_alone_do_not_make_a_duplicate(world):
    world.put("c/one")
    world.put("c/two", middle=b"different")
    result = world.run()
    assert len(world.full) == 2 and result.groups == []


def test_the_newest_copy_is_kept_as_before(world):
    world.put("c/old", age=500)
    world.put("c/new")
    world.put("c/older", age=900)
    group, = world.run().groups
    assert world.short(group.path) == "c/new" and group.risk == "Optional"
    assert [world.short(p) for p in group.removable_duplicate_paths] == ["c/old", "c/older"]
    assert group.dup_reclaimable == 2 * BIG and group.file_count == 3


# ── slow drives ───────────────────────────────────────────────────

def test_a_usb_drive_is_not_touched_until_asked(world, monkeypatch):
    world.put("c/a", age=5)
    world.put("c/b")
    world.put("f/a", age=9)
    looked, stat = [], os.stat
    monkeypatch.setattr(dd.os, "stat", lambda p, *a, **k: looked.append(str(p)) or stat(p, *a, **k))
    result = world.run()
    assert world.paths(result) == [["c/a", "c/b"]]
    assert not [p for p in looked + world.full + world.sampled if p.startswith(("f/", world.f))]
    held = result.held[world.f]
    assert (held.kind, held.files, held.size_bytes) == ("usb", 1, BIG)


def test_asking_for_it_reads_only_what_was_not_read(world):
    world.put("c/a", age=5)
    world.put("c/b")
    world.put("c/alone", b"z")
    world.put("f/a", age=9)
    known = {}
    world.run(known=known)
    result = world.run(include={world.f}, known=known)
    assert world.full == ["f/a"] and world.sampled == ["f/a"]
    assert world.paths(result) == [["c/a", "c/b", "f/a"]] and result.held == {}


def test_the_larger_group_replaces_the_smaller_one(world, qapp):
    world.put("c/a", age=5)
    world.put("c/b")
    world.put("f/a", age=9)
    world.put("c/x", b"q", size=BIG + 7)
    world.put("c/y", b"q", size=BIG + 7, age=1)
    state = ScanState()
    first = world.run()
    assert state.set_duplicate_groups(first.groups, first.sizes) == 2
    same = next(e for e in state.entities if e.path.endswith("x"))
    second = world.run(include={world.f})
    assert state.set_duplicate_groups(second.groups, second.sizes) == 1
    assert len(state.entities) == 2
    assert same in state.entities, "an unchanged group keeps its AI answer"


def test_what_a_drive_is_comes_from_how_it_is_connected(monkeypatch):
    """The reported disk: DriveType Fixed, bus USB."""
    import ctypes
    kind = SimpleNamespace(value=3)
    monkeypatch.setattr(ctypes.windll.kernel32, "GetDriveTypeW", lambda _root: kind.value)
    for bus, expected in ((17, ""), (11, ""), (7, "usb"), (12, "card"), (None, "unknown")):
        monkeypatch.setattr(drives, "_bus_type", lambda _root, bus=bus: bus)
        assert drives.slow_kind("X:\\") == expected
    kind.value = 4
    assert drives.slow_kind("X:\\") == "network"
    assert drives.slow_kind("\\\\server\\share\\") == "network"


# ── stopping and pausing ──────────────────────────────────────────

def test_a_stop_keeps_what_was_already_settled(world):
    for name in "ab":
        world.put(f"c/large-{name}", size=2 * BIG)
        world.put(f"c/small-{name}")
    worker = world.detector()
    world.on_full = lambda path: "small" in path and worker.halt()
    worker.run()
    result = worker.results[0]
    assert result.outcome == dd.STOPPED
    assert world.paths(result) == [["c/large-a", "c/large-b"]]
    assert result.sizes == {2 * BIG}, "nothing is claimed about the rest"


def test_continuing_reads_only_the_rest(world):
    world.put("c/a")
    world.put("c/b")
    known = {}
    worker = world.detector(known=known)
    world.on_full = lambda path: path.endswith("b") and worker.halt()
    worker.run()
    world.on_full = lambda path: None
    result = world.run(known=known)
    assert world.full == ["c/b"] and world.paths(result) == [["c/a", "c/b"]]


def test_pause_stops_reading_and_stop_works_while_paused(world, qapp):
    world.put("c/a")
    world.put("c/b")
    worker = world.detector()
    worker.pause()
    worker.start()
    try:
        assert not worker.wait(100) and world.full == world.sampled == []
        assert worker.is_paused
        worker.resume()
        assert worker.wait(5000)
        qapp.processEvents()
        assert world.paths(worker.results[0]) == [["c/a", "c/b"]]
        second = world.detector()
        second.pause()
        second.start()
        assert not second.wait(50)
    finally:
        worker.halt()
        second.halt()
    assert second.wait(5000)
    qapp.processEvents()
    assert second.results[0].outcome == dd.STOPPED


# ── a drive that goes away ────────────────────────────────────────

def _unplug(world):
    os.rename(world.f, world.f + "-gone")


@pytest.mark.destructive
@pytest.mark.parametrize("when", ["sampling", "reading", "after the last read"])
def test_an_unplugged_drive_ends_it_without_half_results(world, monkeypatch, when):
    for name in ("c/a", "c/b", "f/a"):
        world.put(name, size=2 * BIG)
    for name in ("c/p", "c/q"):
        world.put(name, b"p", size=3 * BIG)
    if when == "sampling":
        sample = dd._sample_file
        monkeypatch.setattr(dd, "_sample_file", lambda path, size: (
            _unplug(world) if path.startswith(world.f) else None) or sample(path, size))
    elif when == "reading":
        world.on_full = lambda path: path.startswith(world.f) and _unplug(world)
    else:
        finish = dd.DuplicateDetector._finish
        monkeypatch.setattr(dd.DuplicateDetector, "_finish",
                            lambda *args: _unplug(world) or finish(*args))
    result = world.run(include={world.f})
    assert (result.outcome, result.lost) == (dd.DRIVE_LOST, world.f)
    assert 2 * BIG not in result.sizes
    assert world.paths(result) == ([] if when == "sampling" else [["c/p", "c/q"]])


@pytest.mark.destructive
def test_losing_the_drive_leaves_the_earlier_groups(world, qapp):
    for name in ("c/a", "c/b", "f/a"):
        world.put(name)
    state = ScanState()
    first = world.run()
    state.set_duplicate_groups(first.groups, first.sizes)
    before = list(state.entities)
    world.on_full = lambda path: path.startswith(world.f) and _unplug(world)
    lost = world.run(include={world.f})
    assert state.set_duplicate_groups(lost.groups, lost.sizes) == 0
    assert state.entities == before and len(before) == 1


@pytest.mark.destructive
def test_asking_for_a_drive_that_is_not_there(world):
    world.put("c/a")
    world.put("f/a")
    _unplug(world)
    result = world.run(include={world.f})
    assert (result.outcome, result.groups) == (dd.DRIVE_LOST, [])


def test_another_drive_under_the_same_letter_is_not_the_same_drive(world, monkeypatch):
    world.put("c/a")
    world.put("f/a")
    stat, serial = os.stat, [1]

    def other(path, *args, **kwargs):
        if str(path) == world.f:
            return SimpleNamespace(st_dev=serial[0])
        return stat(path, *args, **kwargs)

    monkeypatch.setattr(dd.os, "stat", other)
    world.on_full = lambda path: serial.__setitem__(0, 2)
    assert world.run(include={world.f}).outcome == dd.DRIVE_LOST


def test_one_unreadable_file_is_only_one_file(world):
    world.put("c/a")
    world.put("c/b")
    world.note(world.root / "c" / "deleted since")
    result = world.run()
    assert result.outcome == dd.DONE and world.paths(result) == [["c/a", "c/b"]]


# ── nothing becomes easier to delete ──────────────────────────────

def test_a_copy_that_was_not_read_still_counts_for_safety(world):
    """With the USB copy read this group was Protected; it stays so without."""
    world.put("c/a")
    world.put("c/b")
    world.put("f/Windows/System32/a")
    assert world.run().groups[0].risk == "Protected"
    assert world.run(include={world.f}).groups[0].risk == "Protected"


def test_two_names_of_one_file_are_not_two_copies(world):
    first = world.put("c/a")
    os.link(first, world.root / "c" / "b")
    world.note(world.root / "c" / "b")
    result = world.run()
    assert len(world.sampled) == 1 and world.full == [] and result.groups == []


def test_the_other_name_of_a_file_counts_for_safety_and_is_not_offered(world):
    linked = world.put("c/a", age=50)
    (world.root / "c/Windows").mkdir()
    os.link(linked, world.root / "c/Windows/a")
    world.note(world.root / "c/Windows/a")
    world.put("c/new")
    assert world.run().groups == [], "deleting one name of a file frees nothing"
    world.put("c/older", age=90)
    group, = world.run().groups
    assert [world.short(p) for p in group.removable_duplicate_paths] == ["c/older"]
    assert group.risk == "Protected"


def test_a_file_now_only_in_the_cloud_is_not_downloaded(world, monkeypatch):
    world.put("c/a")
    world.put("c/b")
    monkeypatch.setattr(dd, "_CLOUD_PLACEHOLDER_MASK", 0xFFFFFFFF)
    assert world.run().groups == [] and world.sampled == []


def test_a_skip_keeps_whole_groups_and_no_half_made_one(world):
    """Two sizes. The bigger is settled, the other is skipped after one copy."""
    for name in ("c/big1", "c/big2"):
        world.put(name, b"b", size=2 * BIG)
    for name in ("c/a", "c/b", "c/d"):
        world.put(name)
    worker = world.detector()
    world.on_full = lambda path: world.short(path) == "c/b" and worker.skip()
    worker.run()
    result, = worker.results
    assert result.outcome == dd.SKIPPED
    assert world.paths(result) == [["c/big1", "c/big2"]]
    assert result.sizes == {2 * BIG}, "nothing is claimed about the other size"
    state = ScanState()
    state.set_duplicate_groups(result.groups, result.sizes)
    assert [entity.file_count for entity in state.entities] == [2]


def test_a_skip_wakes_a_paused_comparison(world):
    world.put("c/a")
    world.put("c/b")
    worker = world.detector()
    worker.pause()
    worker.skip()
    assert not worker.is_paused, "it would wait for Resume for ever"
    worker.run()
    assert worker.results[0].outcome == dd.SKIPPED and world.full == []


def test_a_skip_after_a_stop_is_still_a_stop(world):
    world.put("c/a")
    world.put("c/b")
    worker = world.detector()
    worker.halt()
    worker.skip()
    worker.run()
    assert worker.results[0].outcome == dd.STOPPED


# ── the strip ─────────────────────────────────────────────────────

class Analyze:
    """The part of the Analyze screen the strip reads."""

    def __init__(self):
        self.worker = SimpleNamespace(cancel_requested=False, is_paused=False)
        self.progress = self.result = None
        self.asked, self.added, self.calls = "", 0, []

    duplicate_activity = lambda self: "busy" if self.worker else ""  # noqa: E731
    duplicate_work = lambda self: (self.worker, self.progress)       # noqa: E731
    duplicate_result = lambda self: (self.result, self.asked, self.added)  # noqa: E731
    can_compare = lambda self: True                                  # noqa: E731

    def __getattr__(self, name):
        return lambda *args: self.calls.append((name, *args))


@pytest.fixture
def strip(qapp):
    made = ds.DuplicateStrip(Analyze())
    yield made
    made.deleteLater()


@pytest.mark.parametrize("screen", ["Analyze", "Findings", "History"])
def test_it_is_not_shown_while_files_are_compared(strip, screen):
    strip._analyze.result = dd.Result(held={"F:\\": dd.Held("usb", 2, 9)})
    in_pipeline = ds.DuplicateStrip(strip._analyze, stage=True)
    strip.show_on(screen)
    in_pipeline.refresh()
    assert strip.isHidden() and in_pipeline.isHidden()
    in_pipeline.deleteLater()


def _finished(strip, result, asked="", added=0):
    strip._analyze.worker = None
    strip._analyze.result, strip._analyze.asked, strip._analyze.added = result, asked, added
    strip.show_on("Findings")
    return strip.line.text()


def test_a_drive_left_out_is_named_and_offered(strip):
    said = _finished(strip, dd.Result(held={"F:\\": dd.Held("usb", 5454, 197 * 1024**3)}))
    assert said.startswith("F: was not checked for duplicates. It is a USB drive.")
    assert "5,454" in said and "197.0 GB" in said
    button, = strip._offers
    assert button.text() == "Compare F: too"
    button.click()
    assert strip._analyze.calls == [("compare_drive", "F:\\")]
    strip.btn_close.click()
    assert strip.isHidden()
    for screen in ("Analyze", "Home"):
        strip.show_on(screen)
        assert strip.isHidden()
    in_pipeline = ds.DuplicateStrip(strip._analyze, stage=True)
    in_pipeline.refresh()
    assert not in_pipeline.isHidden(), "closed on Findings, still to be found on Analyze"
    assert in_pipeline.btn_close.isHidden()
    in_pipeline.deleteLater()


def test_a_lost_drive_is_said_as_that(strip):
    said = _finished(strip, dd.Result(outcome=dd.DRIVE_LOST, lost="F:\\"), "F:\\")
    assert said.startswith("F: was disconnected") and "scan results are kept" in said
    assert strip.btn_again.text() == "Try again" and not strip.btn_again.isHidden()


def test_a_comparison_with_nothing_left_out_says_nothing(strip):
    _finished(strip, dd.Result())
    assert strip.isHidden()


@pytest.mark.parametrize("seconds,said", [
    (None, ""), (20, "less than a minute left"), (600, "about 10 min left"),
    (4 * 3600, "about 4 h left")])
def test_time_left_is_rough_on_purpose(seconds, said):
    assert time_left(seconds) == said


# ── in the window ─────────────────────────────────────────────────

def test_from_the_scan_to_the_usb_drive_in_the_window(world, qapp, monkeypatch):
    import time

    from app.main import PodbyeWindow
    from app.screens.settings import SettingsScreen
    monkeypatch.setattr(SettingsScreen, "_auto_test_connection", lambda self: None)
    monkeypatch.setattr(SettingsScreen, "_refresh_model_facts", lambda self: None)
    for name in ("c/a", "c/b", "f/a"):
        world.put(name)
    window = PodbyeWindow()

    def settle(check):
        end = time.monotonic() + 30
        while not check() and time.monotonic() < end:
            qapp.processEvents()
            time.sleep(.005)
        assert check()

    try:
        window._settings_store.set("scan/dedup_threshold_mb", 0)
        window._scan_state._findings = world.findings
        analyze, strip = window._screens["Analyze"], window._duplicate_strip
        window._navigate("Findings")
        analyze._start_duplicate_detection()
        analyze.pause_duplicates(True)
        assert "paused" in window._sidebar._status_lbl.text() and strip.isHidden()
        analyze.pause_duplicates(False)
        settle(lambda: analyze._dup_worker is None)
        assert [e.file_count for e in window._scan_state.entities] == [2]
        button, = strip._offers
        button.click()
        settle(lambda: analyze._dup_worker is None)
        assert [e.file_count for e in window._scan_state.entities] == [3]
        assert strip.line.text() == f"{world.f} compared. 1 duplicate group added or updated."
        window._scan_state.clear()
        strip.refresh()
        assert strip.isHidden(), "other results, nothing to say about them"
    finally:
        window._force_quit = True
        window.close()
        window.deleteLater()
        qapp.processEvents()
