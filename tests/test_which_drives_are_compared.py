"""Settings says which drives a scan compares for duplicates: fast, all, none.

A drive asked for by hand afterwards is compared whatever the setting is.
"""
import json

import pytest
from PySide6.QtGui import QFont

from app import i18n
from app.config import settings_store
from app.config.settings_store import SettingsStore
from app.fonts import FONT_UI, load_fonts
from app.screens.settings import SettingsScreen
from app.services import duplicate_detector as dd
from app.themes.theme_manager import build_qss
from tests.test_duplicate_comparison import World
from tests.test_duplicates_are_a_stage import _bar, _buttons, _feed, _skip, run  # noqa: F401


@pytest.fixture
def world(tmp_path, monkeypatch):
    made = World(tmp_path, monkeypatch)
    for name in ("c/a", "c/b", "f/a"):
        made.put(name)
    return made


def _compare(world, mode, include=(), known=None):
    world.full.clear()
    world.sampled.clear()
    worker = dd.DuplicateDetector(world.findings, threshold_mb=0, include=include,
                                  known=known, mode=mode)
    results, lines = [], []
    worker.finished_with.connect(results.append)
    worker.log_line.connect(lines.append)
    worker.run()
    return results[0], lines


# ── what each choice reads ────────────────────────────────────────

def test_fast_drives_only_leaves_the_usb_drive_out(world):
    result, _lines = _compare(world, "fast")
    assert world.paths(result) == [["c/a", "c/b"]] and list(result.held) == [world.f]


def test_all_drives_reads_the_usb_drive_as_well(world):
    result, _lines = _compare(world, "all")
    assert world.paths(result) == [["c/a", "c/b", "f/a"]] and not result.held
    assert result.read == {world.f}, "asking again must not leave it out"


def test_off_opens_no_file_and_still_names_the_drive(world):
    result, lines = _compare(world, "off")
    assert world.full == world.sampled == [] and result.groups == []
    assert result.outcome == dd.OFF and result.sizes == set() and not result.compared
    assert list(result.held) == [world.f]
    assert lines == ["[dedup] Skipped (by setting)"]


# ── the stage ─────────────────────────────────────────────────────

@pytest.mark.parametrize("stored, mode", [
    (None, "fast"), ("fast", "fast"), ("all", "all"), ("off", "off"), ("?", "fast")])
def test_the_scan_compares_as_the_setting_says(run, stored, mode):  # noqa: F811
    if stored:
        run.state._settings_store["duplicate_drives"] = stored
    run.group()
    assert run.screen._dup_worker._mode == mode


def test_off_is_said_on_the_card_and_the_bar_and_the_ai_goes_on(run):  # noqa: F811
    run.state._settings_store["duplicate_drives"] = "off"
    run.screen._show_duplicate_bar()
    assert _bar(run) == (0, "Skipped (by setting)"), "known before the stage begins"
    run.group()
    assert _skip(run).isHidden() and _buttons(run) == (None, None, "Stop scan", True)
    run.screen._dup_worker.says = dd.Result(outcome=dd.OFF)
    run.screen._dup_worker.let_go = True
    run.settle(lambda: run.screen._dup_worker is None)
    assert run.chip("duplicates")._metric.text().strip() == "Skipped (by setting)"
    assert _bar(run) == (0, "Skipped (by setting)")
    assert run.ai.is_running
    assert run.screen._duplicate_stage.isHidden(), "no slow drive, nothing to ask for"


@pytest.mark.parametrize("stored", ["fast", "off"])
def test_a_drive_asked_for_by_hand_is_compared_whatever_is_set(run, stored):  # noqa: F811
    run.state._settings_store.update(duplicate_drives=stored, ai_findings_enabled=False)
    run.group()
    run.screen._dup_worker.says = dd.Result(
        outcome=dd.OFF if stored == "off" else dd.DONE, held={"F:\\": dd.Held("usb", 2, 9)})
    run.screen._dup_worker.let_go = True
    run.settle(lambda: run.screen._dup_worker is None)
    stage = run.screen._duplicate_stage
    offer, = stage._offers
    assert not stage.isHidden() and offer.isEnabled() and offer.text() == "Compare F: too"
    assert stage.btn_again.isHidden()
    assert ("turned off in Settings" in stage.line.text()) == (stored == "off")
    offer.click()
    worker = run.screen._dup_worker
    assert worker._include == {"F:\\"} and worker._mode == "fast"
    assert _buttons(run) == ("Pause", True, "Stop", True)


def test_going_on_after_a_stop_keeps_all_drives(run):  # noqa: F811
    run.state._settings_store.update(duplicate_drives="all", ai_findings_enabled=False)
    run.group()
    run.screen._btn_scan.click()
    run.settle(lambda: run.screen._dup_worker is None)
    run.screen.compare_again()
    assert run.screen._dup_worker._mode == "all"


# ── the setting itself ────────────────────────────────────────────

@pytest.fixture
def store(tmp_path, monkeypatch, qapp):
    monkeypatch.setattr(settings_store, "_config_path", lambda: tmp_path / "config.json")
    monkeypatch.setattr(SettingsScreen, "_auto_test_connection", lambda self: None)
    monkeypatch.setattr(SettingsScreen, "_refresh_model_facts", lambda self: None)
    return SettingsStore


def test_the_choice_is_kept_and_shown_again(store):
    first = store()
    assert first.get("duplicate_drives") == "fast"
    screen = SettingsScreen(settings_store=first)
    combo = screen._duplicates_combo
    assert [combo.itemText(i) for i in range(combo.count())] == [
        "Fast drives only", "All drives", "Off"]
    assert combo.currentData() == "fast"
    for choice in ("all", "off", "fast", "off"):
        combo.setCurrentIndex(combo.findData(choice))
        assert store().get("duplicate_drives") == choice
    screen.deleteLater()
    again = SettingsScreen(settings_store=store())
    assert again._duplicates_combo.currentData() == "off"
    again.deleteLater()


def test_an_unknown_choice_is_the_default(store, tmp_path):
    (tmp_path / "config.json").write_text(json.dumps({"duplicate_drives": "some"}))
    assert store().get("duplicate_drives") == "fast"


@pytest.mark.parametrize("language", list(i18n.LANGUAGES))
def test_the_choices_fit_in_every_language(store, qapp, language):
    before, font, qss = i18n.get_language(), qapp.font(), qapp.styleSheet()
    load_fonts()
    qapp.setFont(QFont(FONT_UI, 10))
    qapp.setStyleSheet(build_qss("forest"))
    i18n.set_language(language)
    screen = SettingsScreen(settings_store=store())
    try:
        combo = screen._duplicates_combo
        combo.ensurePolished()
        for i in range(combo.count()):
            text = combo.itemText(i)
            assert combo.fontMetrics().horizontalAdvance(text) + 40 <= combo.width(), text
    finally:
        i18n.set_language(before)
        qapp.setFont(font)
        qapp.setStyleSheet(qss)
        screen.deleteLater()
