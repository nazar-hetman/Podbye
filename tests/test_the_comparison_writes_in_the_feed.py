"""The feed says what a duplicate comparison reads, and is never flooded by it.

The banner that named the file is gone. The feed keeps a thousand lines, so a
line for each of ten thousand files would push out the scan's own.
"""
import json
from pathlib import Path

import pytest

from app import i18n
from app.models.finding import Finding
from app.services import duplicate_detector as dd
from app.services import duplicate_log as log
from app.services.duplicate_detector import Progress


@pytest.fixture
def feed():
    """(lines, clock, log) with a clock the test moves."""
    lines, now = [], [100.0]
    return lines, now, log.ComparisonLog(lines.append, clock=lambda: now[0])


def _at(name, files=0, total=10_000, drive="F:\\"):
    return Progress(dd.MATCHING, drive, drive + name, files, total)


def test_one_folder_gets_a_line_every_three_seconds_at_most(feed):
    lines, now, writer = feed
    for i in range(10_000):                     # 100 seconds, 100 files a second
        writer.reading(_at(f"Photos\\{i}.jpg", i))
        now[0] += .01
    assert 33 <= len(lines) <= 34
    assert lines[0] == "[dedup] Step 1 of 2 · file 1 of 10,000 · F:\\Photos\\0.jpg"


def test_a_new_top_level_folder_does_not_wait_the_three_seconds(feed):
    lines, now, writer = feed
    writer.reading(_at("Photos\\a.jpg"))
    now[0] += 1.1
    writer.reading(_at("Photos\\2024\\b.jpg", 1))
    assert len(lines) == 1, "the same top-level folder"
    writer.reading(_at("Video\\c.mp4", 2))
    assert len(lines) == 2 and lines[1].endswith("file 3 of 10,000 · F:\\Video\\c.mp4")
    now[0] += 1.1
    writer.reading(_at("Photos\\d.jpg", 3))
    assert len(lines) == 2, "it was entered before"
    writer.reading(_at("Photos\\d.jpg", 3, drive="C:\\"))
    assert len(lines) == 3, "another drive is another folder"


def test_hundreds_of_folders_in_a_moment_do_not_flood(feed):
    lines, now, writer = feed
    for i in range(1000):                       # a new folder every 10 ms
        writer.reading(_at(f"folder{i}\\a.jpg", i))
        now[0] += .01
    assert len(lines) <= 11


def test_the_second_step_says_how_much_and_how_long(feed):
    lines, now, writer = feed
    file = type("File", (), {"size_bytes": 4 * 1024**3})()
    writer.ends_compared([[file, file, file], [file, file]])
    writer.reading(Progress(dd.READING, "F:\\", "F:/RGB/DSC1.JPG", 1, 9,
                            20 * 1024**3, 80 * 1024**3, 1500))
    group = type("Group", (), {"dup_reclaimable": 1024**3})()
    writer.finished([group, group])
    assert lines == [
        "[dedup] Step 1 of 2 finished · candidates left: 5 · possible groups: 2 · "
        "up to 12.0 GB reclaimable",
        "[dedup] Step 2 of 2 · file 2 of 9 · 20.0 GB of 80.0 GB read · about 25 min left · "
        "F:\\RGB\\DSC1.JPG",
        "[dedup] Step 2 of 2 finished · duplicate groups: 2 · reclaimable: 2.0 GB"]


def test_a_long_path_keeps_its_drive_and_its_file_name():
    path = "F:\\" + "\\".join(["a rather long folder name"] * 9) + "\\holiday.jpg"
    short = log.shorten_middle(path)
    assert len(short) == log._PATH_CHARS and "…" in short
    assert short.startswith("F:\\a rather") and short.endswith("\\holiday.jpg")
    assert log.shorten_middle("F:\\a.jpg") == "F:\\a.jpg"


# ── one name, one line ────────────────────────────────────────────

@pytest.fixture
def screen_feed(qapp):
    """(what the feed shows, clock, log) for a log connected as Analyze does it."""
    from app.widgets.feeds import OperatorFeed
    widget, now = OperatorFeed(), [100.0]

    def shown():
        widget._flush()
        return widget._text.toPlainText().split("\n")
    yield shown, now, log.ComparisonLog(widget.add_line, widget.replace_line,
                                        clock=lambda: now[0]), widget
    widget.deleteLater()


def _copy(path, files, total=90):
    return Progress(dd.READING, path[:3], path, files, total, 1024**3, 4 * 1024**3)


def test_copies_of_one_file_share_a_line_that_counts_them(screen_feed):
    shown, now, writer, _widget = screen_feed
    writer._begin(2)
    for i in range(28):                     # a second each: due nine times
        writer.reading(_copy(f"D:\\work\\Notebye\\v{i}\\node.exe", i))
        now[0] += 1
    assert len(shown()) == 1
    assert shown()[0].startswith("[dedup] Step 2 of 2 · file 28 of 90 · 1.0 GB of 4.0 GB read")
    assert shown()[0].endswith("node.exe ×28 copies in D:\\work\\Notebye")
    now[0] += 3
    writer.reading(_copy("D:\\work\\other.bin", 28))
    assert [line.split(" · ")[-1] for line in shown()] == [
        "node.exe ×28 copies in D:\\work\\Notebye", "D:\\work\\other.bin"]


def test_copies_read_in_a_moment_are_counted_when_the_next_file_comes(screen_feed):
    shown, now, writer, _widget = screen_feed
    writer._begin(2)
    for i in range(28):
        writer.reading(_copy(f"D:\\a\\v{i}\\node.exe", i))
    assert shown()[0].endswith("D:\\a\\v0\\node.exe"), "nothing was due"
    now[0] += 3
    writer.reading(_copy("D:\\a\\other.bin", 28))
    assert shown()[0].endswith("node.exe ×28 copies in D:\\a") and len(shown()) == 2


def test_the_count_is_finished_with_the_step(screen_feed):
    shown, _now, writer, _widget = screen_feed
    for i in range(3):
        writer.reading(_at(f"app{i}\\index.js", i))
    writer.ends_compared([])
    assert shown() == [
        "[dedup] Step 1 of 2 · file 3 of 10,000 · index.js ×3 files in F:\\",
        "[dedup] Step 1 of 2 finished · no candidates left"]


def test_a_large_file_moves_on_in_its_own_line(screen_feed):
    shown, now, writer, _widget = screen_feed
    writer._begin(2)
    for read in (1, 2, 3):
        writer.reading(Progress(dd.READING, "D:\\", "D:\\big.iso", 0, 2, read * 1024**3, 4 * 1024**3))
        now[0] += 3
    assert len(shown()) == 1
    assert "3.0 GB of 4.0 GB read" in shown()[0] and shown()[0].endswith("D:\\big.iso")


def test_copies_on_two_drives_name_both(screen_feed):
    shown, _now, writer, _widget = screen_feed
    writer._begin(2)
    for path in ("C:\\one\\a.bin", "F:\\two\\a.bin", "F:\\two\\more\\A.BIN"):
        writer.reading(_copy(path, 0))
    writer.finished([])
    assert shown()[0].endswith("a.bin ×3 copies in C:\\one + F:\\two")


def test_lines_from_elsewhere_stay_where_they_are(screen_feed):
    shown, now, writer, widget = screen_feed
    widget.add_line("[scan] before")
    writer._begin(2)
    writer.reading(_copy("D:\\a\\x.bin", 0))
    widget.add_line("[ai] between")
    shown()
    now[0] += 3
    writer.reading(_copy("D:\\b\\x.bin", 1))
    widget.add_line("[ai] after")
    assert [line.split("]")[0] for line in shown()] == ["[scan", "[dedup", "[ai", "[ai"]
    assert shown()[1].endswith("x.bin ×2 copies in D:\\")


def test_a_line_that_is_gone_is_said_again(screen_feed):
    shown, now, writer, widget = screen_feed
    writer._begin(2)
    writer.reading(_copy("D:\\a\\x.bin", 0))
    widget.clear()
    widget.add_line("[scan] something else")
    now[0] += 3
    writer.reading(_copy("D:\\b\\x.bin", 1))
    assert shown()[0] == "[scan] something else" and shown()[1].endswith("x.bin ×2 copies in D:\\")


@pytest.mark.parametrize("at_end", [True, False])
def test_counting_up_leaves_the_scroll_position_alone(qapp, screen_feed, at_end):
    shown, now, writer, widget = screen_feed
    widget.resize(500, 200)
    widget.show()
    for i in range(80):
        widget.add_line(f"[scan] {i}")
    writer._begin(2)
    writer.reading(_copy("D:\\a\\x.bin", 0))
    shown()
    qapp.processEvents()
    bar = widget._text.verticalScrollBar()
    assert bar.value() == bar.maximum() > 20
    if not at_end:
        bar.setValue(10)
    now[0] += 3
    writer.reading(_copy("D:\\b\\x.bin", 1))
    qapp.processEvents()
    assert bar.value() == (bar.maximum() if at_end else 10)
    widget.close()


# ── a real comparison ─────────────────────────────────────────────

def _compare(tmp_path, monkeypatch, files, while_reading=None):
    monkeypatch.setattr(dd, "slow_kind", lambda drive: "")
    findings = []
    for name, data in files.items():
        path = tmp_path / name
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(data)
        findings.append(Finding(path=str(path), name=path.name, extension="", is_dir=False,
                                size_bytes=len(data), modified=0, accessed=0,
                                parent=str(path.parent)))
    detector, lines = dd.DuplicateDetector(findings, threshold_mb=0), []
    detector.log_line.connect(lines.append)
    detector.log_instead.connect(lambda old, new: lines.__setitem__(lines.index(old), new))
    if while_reading:
        hash_file = dd._hash_file
        monkeypatch.setattr(dd, "_hash_file",
                            lambda *args: (while_reading(detector), hash_file(*args))[1])
    detector.run()
    assert all(line.startswith("[dedup] ") for line in lines)
    return [line.removeprefix("[dedup] ") for line in lines]


def test_the_whole_run_from_start_to_summary(qapp, tmp_path, monkeypatch):
    size = 200_000
    lines = _compare(tmp_path, monkeypatch, {
        "a/1": b"x" * size, "b/2": b"x" * size, "c/3": b"y" * size, "c/lonely": b"z"})
    kinds = [line.split(" · ")[0] for line in lines]
    assert kinds == ["3 files share a size with another", "Comparing in 2 steps",
                     "Step 1 of 2", "Step 1 of 2 finished", "Step 2 of 2",
                     "Step 2 of 2 finished", "done"]
    assert lines[1].endswith("files to compare: 3")
    assert "candidates left: 2 · possible groups: 1 · up to 195 KB" in lines[3]
    assert lines[5].endswith("duplicate groups: 1 · reclaimable: 195 KB")


def test_real_copies_of_one_name_are_one_line(qapp, tmp_path, monkeypatch):
    lines = _compare(tmp_path, monkeypatch,
                     {f"{n}/same.bin": b"x" * 200_000 for n in "abcde"})
    about = [line for line in lines if "same.bin" in line]
    assert len(about) == 2, "one for each step"
    assert "same.bin ×5 files in " in about[0] and "same.bin ×5 copies in " in about[1]


def test_a_finished_comparison_lets_go_of_the_file_list(qapp):
    """It holds every file of the scan, and the feed must not keep it alive."""
    import gc
    import weakref
    gc.disable()
    try:
        detector = dd.DuplicateDetector([], threshold_mb=0)
        detector.run()
        gone = weakref.ref(detector)
        del detector
        assert gone() is None
    finally:
        gc.enable()


def test_nothing_is_said_about_a_step_that_did_not_happen(qapp, tmp_path, monkeypatch):
    lines = _compare(tmp_path, monkeypatch, {"a/1": b"x" * 9, "b/2": b"y" * 9})
    assert lines[-2] == "Step 1 of 2 finished · no candidates left"
    assert not any(line.startswith("Step 2") for line in lines)


def test_a_stopped_step_has_no_summary(qapp, tmp_path, monkeypatch):
    lines = _compare(tmp_path, monkeypatch, {"a/1": b"x" * 9, "b/2": b"x" * 9},
                     while_reading=lambda detector: detector.halt())
    assert lines[-1].startswith("stopped · ")
    assert not any(line.startswith("Step 2 of 2 finished") for line in lines)


def test_the_lines_are_in_the_language_of_the_app(feed):
    lines, _now, writer = feed
    before = i18n.get_language()
    try:
        for language, code in i18n.LANGUAGES.items():
            if code == "en":
                continue
            i18n.set_language(language)
            words = json.loads(Path(f"app/locales/{code}.json").read_text(encoding="utf-8"))
            lines.clear()
            writer.started(1234)
            assert lines == [f"[dedup] {words['Comparing in 2 steps']} · "
                             + words["files to compare: {n:,}"].format(n=1234)]
    finally:
        i18n.set_language(before)
