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
