"""A Steam library inside the Steam folder is classified as games.

On a real scan the Games category never filled. E:/Steam holds steam.exe and
its library under steamapps/common, and Windows registers some of the games
there by folder (SteamVR, DeoVR, ... with "steam://uninstall/<id>"). Pass 2
claimed those registered games as plain applications, pass 2b then claimed
the rest of E:/Steam from steam.exe, and the games pass, which runs after
both, found every game folder already taken. The only "game" rows in a full
scan were pytest fixtures.

A game keeps what the registry knew about it, so Deep Uninstall still runs
Steam's own uninstall command for it.
"""
import pytest

import app.services.entity_detector as ed
from tests.treebuild import mkdir, mkfile

MB = 1024 * 1024
ROOT = "E:/"
STEAM = "E:/Steam"
COMMON = f"{STEAM}/steamapps/common"

_STEAM_VR_UNINSTALL = '"E:\\Steam\\steam.exe" steam://uninstall/250820'


@pytest.fixture
def registry(monkeypatch):
    reg = {
        f"{COMMON}/steamvr".lower(): {
            "name": "SteamVR",
            "publisher": "Valve Corporation",
            "path": f"{COMMON}/SteamVR",
            "uninstall_string": _STEAM_VR_UNINSTALL,
            "uninstall_scope": "user",
        },
    }
    monkeypatch.setattr(ed, "_get_installed_programs", lambda *a, **k: reg)
    return reg


def _steam_tree():
    f = [mkdir(ROOT), mkdir(STEAM),
         mkfile(f"{STEAM}/steam.exe", 4 * MB),
         mkfile(f"{STEAM}/Steam.dll", 2 * MB),
         mkfile(f"{STEAM}/SDL3.dll", 2 * MB),
         mkdir(f"{STEAM}/steamapps"), mkdir(COMMON)]
    for game, exe in (("FlatOut2", "FlatOut2.exe"), ("SteamVR", "vrmonitor.exe"),
                      ("Dawn of War Soulstorm", "Soulstorm.exe")):
        f += [mkdir(f"{COMMON}/{game}"),
              mkfile(f"{COMMON}/{game}/{exe}", 40 * MB),
              mkfile(f"{COMMON}/{game}/data.pak", 900 * MB)]
    return f


def _entities():
    return ed.detect_entities(_steam_tree(), ROOT, log_fn=lambda _m: None)


def _by_path(entities):
    return {e.path.replace("\\", "/").rstrip("/").lower(): e for e in entities}


def test_every_game_in_the_library_is_a_game(registry):
    by_path = _by_path(_entities())
    for game in ("flatout2", "steamvr", "dawn of war soulstorm"):
        e = by_path.get(f"{COMMON}/{game}".lower())
        assert e is not None, f"{game} has no row of its own: {sorted(by_path)}"
        assert e.entity_type == "game", (game, e.entity_type)
        assert e.category == "Games"


def test_a_registered_game_keeps_its_uninstaller(registry):
    e = _by_path(_entities())[f"{COMMON}/steamvr".lower()]
    assert e.uninstall_string == _STEAM_VR_UNINSTALL
    assert e.app_publisher == "Valve Corporation"
    # Where Windows registered it decides whether Deep Uninstall elevates.
    assert e.uninstall_scope == "user"


def test_an_unregistered_game_never_borrows_steams_uninstaller(monkeypatch):
    """A game inside a REGISTERED Steam folder must not inherit Steam's own
    uninstall command: Deep Uninstall on one game would remove Steam."""
    reg = {STEAM.lower(): {"name": "Steam", "publisher": "Valve",
                           "path": STEAM,
                           "uninstall_string": "E:\\Steam\\uninstall.exe"}}
    monkeypatch.setattr(ed, "_get_installed_programs", lambda *a, **k: reg)
    by_path = _by_path(_entities())
    game = by_path[f"{COMMON}/flatout2".lower()]
    assert game.entity_type == "game"
    assert game.uninstall_string == ""


def test_steam_itself_is_still_an_application(registry):
    steam = _by_path(_entities())[STEAM.lower()]
    assert steam.entity_type in ("portable_app", "application")


def test_the_games_are_not_counted_twice(registry):
    entities = _entities()
    total = sum(f.size_bytes for f in _steam_tree() if not f.is_dir)
    assert sum(e.size_bytes for e in entities) == total
