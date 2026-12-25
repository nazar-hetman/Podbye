"""Quick Cleanup may only offer what it can do, and report what it did.

Found while reviewing for 1.0:

* **Three categories could never run.** Windows Temp, the Windows Update
  cache and the thumbnail cache all live under a folder named ``Windows``,
  and the cleanup engine refuses every path with that segment. The screen
  measured them, offered them as Safe and counted them in the total, and the
  worker then skipped every item.
* **A skipped category read "already clean".** The per-category result was
  built from succeeded/in-use/failed counts only; protected, kept and
  bin-refused items were not passed in, so a category whose every item was
  refused had all three counters at zero.
* **Per-category "freed" was invented.** The run's total was divided by item
  count, so a category of one 4 GB folder and one of a thousand tiny files
  split the bytes by the thousand.
* **Temp had no age limit.** Everything at the top of %TEMP% was taken,
  including a file created a second earlier by an installer that is still
  running.
* **Temp could be counted twice.** %TEMP% is often the 8.3 short form of
  the same folder %LOCALAPPDATA%\\Temp names in full; the de-duplication
  compared strings.
* **History saved every item's size as 0.**
"""
import os
import time

import pytest

from app.services import quick_cleanup_detector as qcd
from app.services.cleanup_engine import CleanupResult, _is_protected_for_delete
from app.services.cleanup_result_classifier import STATE_ALREADY_CLEAN

DAY = 86400


def _cat(key, label, paths, size=0):
    return qcd.QuickCleanupCategory(key=key, label=label, subtitle="",
                                    paths=list(paths), size_bytes=size,
                                    file_count=len(paths))


# ── only categories the engine will actually clean ────────────────

def test_no_offered_category_is_one_the_engine_refuses():
    names = {fn.__name__ for fn in qcd._SCANNERS}
    assert names.isdisjoint({"_scan_windows_temp", "_scan_windows_update",
                             "_scan_thumbnail_cache"})
    for label in ("Windows Temp", "Windows Update Cache", "Thumbnail Cache"):
        assert label not in qcd.CATEGORY_LABELS


def test_every_path_a_scanner_offers_passes_the_delete_time_guard(tmp_path, monkeypatch):
    local = tmp_path / "Local"
    temp = local / "Temp"
    temp.mkdir(parents=True)
    old = temp / "old.tmp"
    old.write_bytes(b"x" * 10)
    os.utime(old, (time.time() - 30 * DAY,) * 2)
    cache = local / "Google" / "Chrome" / "User Data" / "Default" / "Cache"
    cache.mkdir(parents=True)
    (cache / "f_000001").write_bytes(b"x" * 10)
    monkeypatch.setenv("LOCALAPPDATA", str(local))
    monkeypatch.setenv("TEMP", str(temp))
    monkeypatch.setenv("TMP", str(temp))
    monkeypatch.setenv("APPDATA", str(tmp_path / "Roaming"))

    offered = [p for fn in qcd._SCANNERS for c in [fn()] if c for p in c.paths]

    assert offered, "the fixture produced nothing to check"
    assert [p for p in offered if _is_protected_for_delete(p)] == []


# ── Temp: old items only, each folder once ────────────────────────

@pytest.fixture
def temp_dir(tmp_path, monkeypatch):
    local = tmp_path / "Local"
    temp = local / "Temp"
    temp.mkdir(parents=True)
    monkeypatch.setenv("LOCALAPPDATA", str(local))
    monkeypatch.setenv("TEMP", str(temp))
    monkeypatch.setenv("TMP", str(temp))
    return temp


def _aged(path, days):
    t = time.time() - days * DAY
    os.utime(path, (t, t))


def test_a_file_written_moments_ago_is_not_offered(temp_dir):
    fresh = temp_dir / "installer_in_progress.tmp"
    fresh.write_bytes(b"x" * 100)
    old = temp_dir / "leftover.tmp"
    old.write_bytes(b"x" * 100)
    _aged(old, 30)

    cat = qcd._scan_user_temp()

    assert [os.path.basename(p) for p in cat.paths] == ["leftover.tmp"]
    assert cat.size_bytes == 100


def test_a_folder_with_anything_recent_inside_is_not_offered(temp_dir):
    busy = temp_dir / "setup_job"
    busy.mkdir()
    (busy / "old_part.bin").write_bytes(b"x")
    _aged(busy / "old_part.bin", 30)
    (busy / "new_part.bin").write_bytes(b"x")
    _aged(busy, 30)

    cat = qcd._scan_user_temp()

    assert cat is None or all("setup_job" not in p for p in cat.paths)


def test_temp_holding_only_empty_items_is_not_a_category(temp_dir):
    """Twenty empty folders were offered as "0 items, 0 B"."""
    for n in range(3):
        (temp_dir / f"empty_{n}").mkdir()
        _aged(temp_dir / f"empty_{n}", 30)
    (temp_dir / "zero.tmp").write_bytes(b"")
    _aged(temp_dir / "zero.tmp", 30)
    assert qcd._scan_user_temp() is None

    (temp_dir / "leftover.tmp").write_bytes(b"x" * 100)
    _aged(temp_dir / "leftover.tmp", 30)
    assert qcd._scan_user_temp().size_bytes == 100


@pytest.mark.parametrize("content", [None, b""])
def test_a_browser_cache_with_nothing_in_it_is_not_a_category(temp_dir, monkeypatch, content):
    monkeypatch.setenv("APPDATA", str(temp_dir))
    cache = temp_dir.parent / "Google" / "Chrome" / "User Data" / "Default" / "Cache"
    cache.mkdir(parents=True)
    if content is not None:
        (cache / "f_000001").write_bytes(content)
    assert qcd._scan_browser_cache() is None
    (cache / "f_000002").write_bytes(b"x" * 10)
    assert qcd._scan_browser_cache().size_bytes == 10


def test_the_same_temp_folder_is_counted_once(temp_dir, tmp_path, monkeypatch):
    """A second spelling must not double-count the same Temp directory.

    A junction stands in for an 8.3 name on Windows without requiring the
    symlink privilege. Keep the real path first: link paths are deliberately
    refused by the release's safety checks.
    """
    item = temp_dir / "leftover.tmp"
    item.write_bytes(b"x" * 100)
    _aged(item, 30)
    alias = tmp_path / "SHORTN~1"
    if os.name == "nt":
        import subprocess
        result = subprocess.run([
            "powershell", "-NoProfile", "-Command",
            "New-Item -ItemType Junction -Path $env:PODBYE_TEST_LINK -Target $env:PODBYE_TEST_TARGET | Out-Null",
        ], env={**os.environ, "PODBYE_TEST_LINK": str(alias), "PODBYE_TEST_TARGET": str(temp_dir)},
           capture_output=True, text=True)
        assert result.returncode == 0, result.stderr
    else:
        alias.symlink_to(temp_dir, target_is_directory=True)
    monkeypatch.setenv("TMP", str(alias))

    cat = qcd._scan_user_temp()

    assert len(cat.paths) == 1
    assert cat.size_bytes == 100


# ── the per-category result ───────────────────────────────────────

def test_a_category_whose_items_were_all_refused_is_not_already_clean(qapp):
    from app.screens.quick_cleanup import category_outcomes
    browser = _cat("browser_cache", "Browser Cache", ["C:/b/1", "C:/b/2"])
    result = CleanupResult(skipped_kept=["C:/b/1"],
                           skipped_not_recyclable={"C:/b/2": "bin_disabled"})

    [(cat, moved, assessment)] = category_outcomes([browser], result)

    assert assessment.state != STATE_ALREADY_CLEAN
    assert moved == 0


def test_per_category_bytes_are_what_that_category_moved(qapp):
    from app.screens.quick_cleanup import category_outcomes
    temp = _cat("user_temp", "Temp Files", ["C:/t/big"])
    browser = _cat("browser_cache", "Browser Cache",
                   [f"C:/b/{i}" for i in range(1000)])
    result = CleanupResult(
        succeeded=["C:/t/big"] + [f"C:/b/{i}" for i in range(1000)],
        bytes_by_path={"C:/t/big": 4_000_000_000,
                       **{f"C:/b/{i}": 1_000 for i in range(1000)}},
        total_bytes_freed=4_001_000_000)

    by_key = {c.key: moved for c, moved, _ in category_outcomes([temp, browser], result)}

    assert by_key == {"user_temp": 4_000_000_000, "browser_cache": 1_000_000}


def test_history_stays_compact_and_keeps_every_receipt():
    from types import SimpleNamespace
    from app.screens.quick_cleanup import QuickCleanupScreen
    from app.state import session_store

    temp = _cat("user_temp", "Temp Files", ["C:/t"])
    cache = _cat("browser_cache", "Browser Cache", ["c:\\t\\browser"])
    sizes = {f"C:/t/{i}": 2 for i in range(2000)}
    sizes["C:/T/browser/file"] = 3
    result = CleanupResult(
        succeeded=list(sizes), failed=["C:/t/failure"], unattempted=["C:/t/queued"],
        retained_folders=["C:/t"], bytes_by_path=sizes, total_bytes_freed=4003,
        errors_by_path={"C:/t/failure": "error"}, cancelled=True)
    screen = SimpleNamespace(_cleaning_plan=[(None, temp), (None, cache)])

    assert QuickCleanupScreen._write_history(screen, result)

    [record] = session_store.load_cleanup_records()
    [path] = session_store.sessions_dir().glob("cleanup_*.json")
    assert path.stat().st_size < 4096
    assert record["items"] == [] and "outcomes" not in record
    assert record["cleaned_categories"] == [
        {"category": "Temp Files", "count": 2000, "size": 4000},
        {"category": "Browser Cache", "count": 1, "size": 3},
    ]
    totals = session_store.cleanup_totals([record])
    assert totals["recycled_items"] == 2001
    assert totals["recycled_bytes"] == 4003
    detail = session_store.load_cleanup_detail(record)
    assert detail["items"] == [
        {"path": "C:/t", "category": "Temp Files"},
        {"path": "c:\\t\\browser", "category": "Browser Cache"},
    ]
    for key in ("succeeded", "failed", "retained_folders", "unattempted",
                "bytes_by_path", "errors_by_path"):
        assert detail["outcomes"][key] == getattr(result, key)


# ── too large only together ───────────────────────────────────────

@pytest.fixture
def small_bin(monkeypatch):
    """A bin that holds 15 bytes; what it takes is recorded, not moved."""
    from types import SimpleNamespace
    from app.models import detail_actions as da
    from app.services import cleanup_engine as engine
    from app.services.recycle_api import BatchReceipt
    moved = []

    def refuses(size):
        return "too_large" if size > 15 else ""
    monkeypatch.setattr(da, "_drive_refusal", lambda _p: "")
    monkeypatch.setattr(da, "_policy", lambda _p: SimpleNamespace(
        max_bytes=15, refuses=refuses))
    monkeypatch.setattr(engine, "_refuses_to_recycle", lambda _p, size: refuses(size))
    monkeypatch.setattr(engine, "_cloud_roots", lambda: {})
    monkeypatch.setattr(engine, "recycle_batch", lambda paths, *_: (
        moved.extend(paths) or BatchReceipt(tuple(paths))))
    monkeypatch.setattr(engine, "_recycle_one", lambda path, *_: moved.append(path))
    monkeypatch.setattr(engine, "_delete_one", lambda *_: pytest.fail("a permanent deletion"))
    return moved


def _clean(qapp, monkeypatch, *categories):
    """Run a cleanup of *categories* ({name: size} each); the screen and what it asked."""
    from PySide6.QtWidgets import QMessageBox
    from app.screens.quick_cleanup import _DONE, QuickCleanupScreen
    asked = []

    def agree(box):
        asked.append(box.informativeText())
        next(b for b in box.buttons() if b.text() == "Move to Recycle Bin").click()
    monkeypatch.setattr(QMessageBox, "exec", agree)
    screen = QuickCleanupScreen()
    for category in categories:
        screen._on_category_found(category)
    screen._on_scan_done()
    screen._on_clean_clicked()
    deadline = time.monotonic() + 20
    while screen._state != _DONE:
        assert time.monotonic() < deadline, "the cleanup did not finish"
        qapp.processEvents()
        time.sleep(0.01)
    screen._worker.wait()
    return screen, asked


def _folders(root, **sizes):
    paths = []
    for name, size in sizes.items():
        (root / name).mkdir()
        (root / name / "f").write_bytes(b"x" * size)
        paths.append(str(root / name))
    return paths


@pytest.mark.qt
def test_what_fits_goes_one_by_one_and_what_stays_is_named(
        qapp, tmp_path, monkeypatch, small_bin):
    a, b, c = _folders(tmp_path, a=10, b=9, c=5)
    screen, asked = _clean(qapp, monkeypatch, _cat("browser_cache", "Browser Cache", [a, b, c], 24))
    try:
        assert "Together these are larger" in asked[0] and "one by one" in asked[0]
        assert small_bin == [os.path.join(a, "f"), os.path.join(c, "f")], "b no longer fits"
        assert screen._last_result.skipped_not_recyclable == {b: "bin_full"}
        assert screen._btn_permanent.isHidden(), "it fits an emptied bin, so never for good"
        [row] = screen._rows
        assert "1 kept on disk" in row.assessment.item_label
        shown = screen._exp_text_lbl.text()
        assert not screen._exp_panel.isHidden(), "said without a click"
        assert "no room left" in shown
        assert f"• {b} · 9 B · no room left in the bin" in shown
        assert a not in shown.split("Still on disk:")[1]
    finally:
        screen.deleteLater()


@pytest.mark.qt
def test_a_category_that_found_the_bin_full_opens_by_itself(
        qapp, tmp_path, monkeypatch, small_bin):
    a, b = _folders(tmp_path, a=10, b=10)
    screen, _ = _clean(qapp, monkeypatch, _cat("user_temp_x", "Temp Files", [a], 10),
                       _cat("browser_cache", "Browser Cache", [b], 10))
    try:
        assert small_bin == [os.path.join(a, "f")]
        assert screen._expanded_index == 1 and b in screen._exp_text_lbl.text()
    finally:
        screen.deleteLater()


@pytest.mark.qt
def test_one_too_large_and_one_out_of_room_are_told_apart(
        qapp, tmp_path, monkeypatch, small_bin):
    a, b, big = _folders(tmp_path, a=10, b=10, big=40)
    screen, _ = _clean(qapp, monkeypatch, _cat("browser_cache", "Browser Cache", [a, b, big], 60))
    try:
        assert list(screen._last_result.permanent_candidates) == [big]
        text = screen._rows[0].assessment.explanation_text
        assert f"{b} · 10 B · no room left in the bin" in text
        assert f"{big} · 40 B · too large for the bin" in text
        assert "Nothing was deleted" not in text, "something was moved"
    finally:
        screen.deleteLater()


@pytest.mark.qt
def test_what_fits_together_is_asked_about_as_before(qapp, tmp_path, monkeypatch, small_bin):
    paths = _folders(tmp_path, a=7, b=8)
    screen, asked = _clean(qapp, monkeypatch, _cat("browser_cache", "Browser Cache", paths, 15))
    try:
        assert "Together these are larger" not in asked[0]
        assert len(small_bin) == 2 and not screen._last_result.skipped_not_recyclable
        assert "Still on disk" not in screen._rows[0].assessment.explanation_text
    finally:
        screen.deleteLater()


def test_a_long_list_of_what_stayed_is_cut_short():
    from app.services.cleanup_result_classifier import kept_on_disk_text
    text = kept_on_disk_text({f"C:/{n}": "bin_full" for n in range(11)}, {"C:/0": 5})
    lines = text.splitlines()
    assert lines[1] == "• C:/0 · 5 B · no room left in the bin"
    assert lines[2] == "• C:/1 · no room left in the bin" and lines[-1] == "+3 more"
    assert kept_on_disk_text({}, {}) == ""
