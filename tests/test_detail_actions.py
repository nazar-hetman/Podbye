"""The rules behind the detail panel, without the panel.

The headline button follows the verdict, "Can be rebuilt" needs proof, and
nothing promises the Recycle Bin for something the bin cannot hold.
"""
from types import SimpleNamespace

import pytest

from app.models import detail_actions as da
from app.services.folder_sample import sample_folder
from app.services.startup_detector import REMOTE_ACCESS_REASON, _classify_risk

GB = 1024 ** 3


def _entity(**over):
    return {"path": "C:/thing", "name": "thing", "entity_type": "cache_folder",
            "risk": "Safe", "confidence_label": "Verified", "size_bytes": GB,
            "file_count": 10, **over}


# ── the headline follows the verdict ──────────────────────────────

@pytest.mark.parametrize("entity,extra,expected", [
    ({"risk": "Safe"}, {}, da.PRIMARY_RECYCLE),
    ({"risk": "Optional"}, {}, da.PRIMARY_RECYCLE),
    ({"risk": "Review"}, {}, da.PRIMARY_NONE),
    ({"risk": "Safe", "confidence_label": "Uncertain"}, {}, da.PRIMARY_NONE),
    ({"risk": "Review", "entity_type": "unknown_folder"}, {}, da.PRIMARY_NONE),
    ({"risk": "Review", "entity_type": "dev_project"}, {"generated": 3},
     da.PRIMARY_REVIEW_PARTS),
    ({"risk": "Review", "entity_type": "dev_project"}, {}, da.PRIMARY_NONE),
    # Whatever it is rated, a project is never one click from the bin.
    ({"risk": "Safe", "entity_type": "dev_project"}, {}, da.PRIMARY_NONE),
    ({"risk": "Safe"}, {"bin_fit": da.TOO_LARGE}, da.PRIMARY_OPEN_BIN),
    ({"risk": "Review"}, {"bin_fit": da.TOO_LARGE}, da.PRIMARY_NONE),
    ({"risk": "Safe"}, {"bin_fit": da.FOLDER_TOO_LARGE}, da.PRIMARY_OPEN_BIN),
    # Ticking files is the review.
    ({"risk": "Review"}, {"files_chosen": True}, da.PRIMARY_RECYCLE),
])
def test_the_primary_action_follows_the_verdict(entity, extra, expected):
    assert da.primary_action(_entity(**entity), destructive="recycle",
                             **extra) == expected


def test_a_program_windows_can_uninstall_leads_there_not_to_the_bin():
    for risk in ("Safe", "Optional", "Review"):
        assert da.primary_action(_entity(risk=risk), destructive="recycle",
                                 through_windows=True) == da.PRIMARY_WINDOWS_APPS


def test_a_group_leads_with_its_parts():
    assert da.primary_action(_entity(is_group=True),
                             destructive="parts") == da.PRIMARY_RECYCLE_PARTS


def test_a_groups_button_takes_the_safe_parts_or_exactly_the_ticked_ones():
    safe, unsure, review, kept = (
        _entity(path="C:/a"), _entity(path="C:/b", confidence_label="Uncertain"),
        _entity(path="C:/c", risk="Review"), _entity(path="C:/d"))
    parts = [safe, unsure, review, kept]

    def may(part):
        return part is not kept
    assert da.parts_to_remove(parts, [], may) == ([safe], False)
    assert da.parts_to_remove(parts, [review], may) == ([review], True)
    # A tick that cannot be acted on is still a choice, not an invitation to
    # remove something else.
    assert da.parts_to_remove(parts, [kept], may) == ([], True)
    assert da.parts_to_remove(parts, [], may, "cleared") == ([], True)
    assert da.parts_to_remove(parts, [], may, "reset") == ([], True)


def test_nothing_destructive_is_led_with_when_none_is_offered():
    assert da.primary_action(_entity(), destructive="") == da.PRIMARY_NONE


def test_an_installed_program_leads_with_its_own_uninstaller():
    assert da.primary_action(_entity(risk="Review"),
                             destructive="uninstall") == da.PRIMARY_UNINSTALL


# ── bigger than the bin ───────────────────────────────────────────

@pytest.fixture
def bin_says(monkeypatch):
    def set_to(refusal, limit=GB):
        monkeypatch.setattr(da, "_policy", lambda _p: SimpleNamespace(
            max_bytes=limit, refuses=lambda _size: refusal))
    return set_to


@pytest.mark.parametrize("refusal,entity,expected", [
    ("", {}, da.FITS),
    ("too_large", {"is_dir": False}, da.TOO_LARGE),
    ("too_large", {"path": "C:/a.iso", "removable_file_paths": ["C:/a.iso"]},
     da.TOO_LARGE),
    ("bin_disabled", {}, da.BIN_OFF),
    ("too_large", {}, da.FOLDER_TOO_LARGE),
    ("too_large", {"removable_file_paths": ["C:/thing/a", "C:/thing/b"]},
     da.TOGETHER_TOO_LARGE),
    ("too_large", {"entity_type": "duplicate_group"}, da.TOGETHER_TOO_LARGE),
    # Not knowing is not a fit. It used to look exactly like one.
    ("policy_unknown", {}, da.BIN_UNKNOWN),
])
def test_what_the_bin_would_do(bin_says, refusal, entity, expected):
    bin_says(refusal)
    outlook = da.bin_outlook(_entity(**entity))
    assert outlook.fit == expected
    # Too large only together is no refusal: they go one by one while there is room.
    assert outlook.refused == (expected not in (da.FITS, da.TOGETHER_TOO_LARGE))
    text = da.refusal_text(outlook)
    assert bool(text) == outlook.refused
    assert "permanent" not in text.lower()


def test_a_drive_podbye_cannot_recycle_on_is_not_a_fit(bin_says, monkeypatch):
    bin_says("")
    monkeypatch.setattr(da, "_drive_refusal", lambda _p: "filesystem_unsupported")
    assert da.bin_outlook(_entity()).fit == da.UNSUPPORTED


def test_each_drive_has_a_bin_of_its_own(monkeypatch):
    """One limit was read from the first item and applied to all of them."""
    limits = {"c:": 3 * GB, "d:": GB}
    monkeypatch.setattr(da, "_policy", lambda p: SimpleNamespace(
        max_bytes=limits[p[:2].lower()],
        refuses=lambda size: "too_large" if size > limits[p[:2].lower()] else ""))
    on_c = [_entity(path=f"C:/{n}", size_bytes=GB) for n in "abc"]
    on_d = _entity(path="D:/x", size_bytes=GB)
    assert not da.together_outlook([*on_c, on_d]).refused
    outlook = da.together_outlook([*on_c, on_d, _entity(path="D:/y", size_bytes=1)])
    assert (outlook.fit, outlook.limit_bytes) == (da.TOGETHER_TOO_LARGE, GB)
    assert not outlook.refused and "one by one" in da.in_turns_text(outlook)


def test_copies_of_a_duplicate_are_weighed_on_their_own_drives(monkeypatch):
    monkeypatch.setattr(da, "_policy", lambda p: SimpleNamespace(
        max_bytes=GB, refuses=lambda size: "too_large" if size > GB else ""))
    paths = ["C:/a", "D:/a"]
    copies = _entity(entity_type="duplicate_group", removable_duplicate_paths=paths,
                     duplicate_locations=[{"path": p, "size_bytes": GB} for p in paths])
    assert not da.bin_outlook(copies).refused


def test_an_item_the_bin_refuses_does_not_count_against_the_others(monkeypatch):
    """Cleanup keeps it on disk, so it pushes nothing out."""
    monkeypatch.setattr(da, "_policy", lambda _p: SimpleNamespace(
        max_bytes=GB, refuses=lambda size: "too_large" if size > GB else ""))
    big, small = _entity(path="C:/big", size_bytes=9 * GB), _entity(path="C:/s", size_bytes=5)
    assert not da.together_outlook([big, small]).refused
    assert da.together_outlook([big]).fit == da.FOLDER_TOO_LARGE


def test_only_what_is_too_large_by_itself_can_go_for_good(monkeypatch):
    monkeypatch.setattr(da, "_policy", lambda _p: SimpleNamespace(
        max_bytes=GB, refuses=lambda size: "too_large" if size > GB else ""))
    big = _entity(path="C:/big", size_bytes=2 * GB)
    fits = [_entity(path=f"C:/{n}", size_bytes=GB) for n in "ab"]
    assert da.only_permanently([big])
    assert not da.only_permanently(fits) and not da.only_permanently([big, *fits])


def test_a_folder_with_something_kept_inside_is_left_for_the_check_to_weigh(bin_says):
    """What the user keeps is part of the recorded size, not of what would go."""
    from app.services.keep_list import keep
    bin_says("too_large")
    assert da.bin_outlook(_entity()).refused
    assert keep("C:/thing/mine")
    assert not da.bin_outlook(_entity()).refused


def test_the_bin_is_asked_about_what_would_really_move(monkeypatch):
    asked = []
    monkeypatch.setattr(da, "_policy", lambda _p: SimpleNamespace(
        max_bytes=GB, refuses=lambda size: asked.append(size) or ""))
    da.bin_outlook(_entity(size_bytes=5, contained_bytes=99 * GB,
                           contained_paths=["C:/thing/x"]))
    assert asked == [5]


def test_an_unreadable_policy_promises_nothing_and_does_not_raise(monkeypatch):
    def broken(_path):
        raise OSError("no registry")
    monkeypatch.setattr(da, "_policy", broken)
    assert da.bin_outlook(_entity()).fit == da.BIN_UNKNOWN


# ── generated parts ───────────────────────────────────────────────

def _part(path, kind="node_modules", size=GB, risk="Safe", **over):
    return {"path": path, "name": path.rsplit("/", 1)[-1], "entity_type": kind,
            "risk": risk, "size_bytes": size, **over}


def test_only_separately_listed_tool_output_counts_as_generated():
    project = _entity(path="C:/dev/app", entity_type="dev_project")
    modules = _part("C:/dev/app/node_modules", size=5)
    venv = _part("C:/dev/app/.venv", "venv", size=9)
    world = [project, modules, venv,
             _part("C:/dev/app/node_modules/x/.cache", "cache_folder"),
             _part("C:/dev/app/data", "document_folder"),
             _part("C:/dev/app/models", "dev_artifacts", risk="Review"),
             _part("C:/dev/app-two/node_modules")]
    assert da.generated_parts(project, world) == [venv, modules]
    assert da.generated_parts(modules, world) == []


@pytest.mark.parametrize("files,folder,expected", [
    (["package.json"], "node_modules", True),
    ([], "node_modules", False),
    (["requirements.txt", ".venv/pyvenv.cfg"], ".venv", True),
    (["pyproject.toml", "env/pyvenv.cfg"], "env", True),
    ([".venv/pyvenv.cfg"], ".venv", False),
    (["requirements.txt"], ".venv", False),       # not shown to be a venv
    (["Cargo.toml"], "target", True),
    (["App.csproj"], "obj", True),
    ([], "obj", False),
    (["build.gradle"], "build", True),
    (["package.json"], "build", False),           # a build script is not shown
    (["package.json"], "dist", False),
])
def test_can_be_rebuilt_needs_what_rebuilds_it(tmp_path, files, folder, expected):
    (tmp_path / folder).mkdir()
    for name in files:
        target = tmp_path / name
        target.parent.mkdir(exist_ok=True)
        target.write_text("x", encoding="utf-8")
    assert da.rebuild_confirmed(str(tmp_path / folder)) is expected


# ── the detailed look ─────────────────────────────────────────────

def test_the_sample_names_the_largest_folders_and_types(tmp_path):
    for name, size in (("big/deep/a.mp4", 9000), ("small/b.txt", 100), ("c.iso", 3000)):
        target = tmp_path / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"x" * size)
    text = sample_folder(str(tmp_path))
    assert text.startswith("Measured contents")
    assert text.index("big (") < text.index("small (")
    assert text.index(".mp4") < text.index(".iso") < text.index(".txt")


def test_a_sample_cut_short_says_so(tmp_path):
    (tmp_path / "a").mkdir()
    (tmp_path / "f.bin").write_bytes(b"x" * 10)
    assert sample_folder(str(tmp_path), should_stop=lambda: True) == ""
    calls = iter([False, True])
    assert "Partial" in sample_folder(str(tmp_path), should_stop=lambda: next(calls))
    assert sample_folder(str(tmp_path / "missing")) == ""


def test_detailed_and_quick_answers_do_not_share_a_cache_slot():
    from app.services.ai_explainer import _depth
    assert _depth({}, "detailed") == ("detailed", "detailed")
    prompt_length, slot = _depth({"detailed": True}, "compact")
    assert prompt_length == "compact", "how long an answer is stays the user's setting"
    assert slot not in ("compact", "standard", "detailed")


# ── remote access is not a convenience ────────────────────────────

@pytest.mark.parametrize("name,path", [
    ("Tailscale", "C:/Program Files/Tailscale/tailscale-ipn.exe"),
    ("AnyDesk", "C:/Program Files (x86)/AnyDesk/AnyDesk.exe"),
    ("RustDesk", "C:/Program Files/RustDesk/rustdesk.exe"),
])
def test_remote_access_goes_to_review(name, path):
    assert _classify_risk(name, path, "Vendor Inc.", "") == (
        "Review", REMOTE_ACCESS_REASON)


@pytest.mark.parametrize("name,path,publisher,command", [
    # Each also matches a helper, update, sync or game word.
    ("Acme VPN Helper", "C:/Program Files/Acme/helper.exe", "Acme Inc.", ""),
    ("AcmeVPNUpdate", "C:/Program Files/Acme/update.exe", "Acme Inc.", ""),
    ("Steam Remote Desktop", "C:/Program Files/X/x.exe", "Acme Inc.", ""),
    ("Contoso Sync", "C:/Program Files/Contoso/Remote Support/agent.exe", "Contoso", ""),
    ("tightvncserver", "C:/Program Files/T/t.exe", "GlavSoft", ""),
    # Nothing in the name; the evidence is what it is started with.
    ("Updater", "C:/Program Files/U/u.exe", "Acme Inc.",
     '"C:/Program Files/U/u.exe" --start-service rdp'),
    ("Office helper", "C:/Program Files/O/o.exe", "Acme Tunnel Ltd", ""),
])
def test_any_sign_of_remote_access_keeps_an_entry_at_review(name, path, publisher, command):
    risk, reason = _classify_risk(name, path, publisher, "", command)
    assert risk == "Review"
    assert "disable only if you never connect to this PC remotely" in reason


@pytest.mark.parametrize("name,path,command,risk", [
    ("Google Chrome", "C:/Program Files/Google/chrome.exe",
     "chrome.exe --remote-debugging-port=9222", "Review"),
    ("Dropbox", "C:/Program Files/Dropbox/Dropbox.exe", "", "Optional"),
])
def test_ordinary_programs_are_not_called_remote_access(name, path, command, risk):
    found, reason = _classify_risk(name, path, "Vendor", "", command)
    assert found == risk and "remotely" not in reason


def test_a_word_that_says_nothing_about_the_purpose_is_not_a_convenience():
    for name in ("Contoso Agent", "Contoso Helper", "contoso daemon"):
        assert _classify_risk(name, "C:/Program Files/C/c.exe", "Contoso", "")[0] == "Review"


def test_a_vpn_client_goes_to_review():
    assert _classify_risk("OpenVPN-GUI", "C:/Program Files/OpenVPN/bin/openvpn-gui.exe",
                          "OpenVPN Inc.", "")[0] == "Review"
