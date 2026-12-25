"""Per-file labels that a real four-drive scan showed to be wrong.

A classification audit of 6.5 million findings found rows whose label said
something the file is not, while the risk level was right:

* 16,745 ".ts" files were "Videos"; 7 were video. The rest were TypeScript
  declarations, node_modules sources, project sources and Qt translations.
* 59,210 ".dll" files outside the Windows folder said "system file" - project
  build output, NuGet packages, games, editor extensions.
* Registry applications without a Publisher value had a reason ending in a
  bare colon.

Only what the row says it is changes. Every risk level below is the one the
row had before, and each test asserts it. (Verdict changes from the same
audit are in test_installed_components_are_not_safe.py.)
"""
import os

import pytest

from app.models.finding import Finding, assign_risk, categorize

MB = 1024 * 1024


def _finding(path, size, is_dir=False):
    name = os.path.basename(path)
    return Finding(path=path, name=name, is_dir=is_dir, size_bytes=size,
                   extension="" if is_dir else os.path.splitext(name)[1],
                   modified=1, accessed=1, parent=os.path.dirname(path))


# ── .ts: TypeScript is not video ─────────────────────────────────────
#
# Evidence, not a size cut-off: a transport stream is whole 188-byte packets.
PACKET = 188


@pytest.mark.parametrize("path,size", [
    # declarations and package trees, whatever their size
    ("E:/proj/web/node_modules/@types/node/fs.d.ts", 40_000),
    ("E:/proj/web/src/types/global.d.ts", 2 * MB),
    ("E:/proj/web/node_modules/zod/src/types.ts", 90_000),
    ("E:/proj/web/node_modules/big/dist/bundle.ts", PACKET * 50_000),  # aligned
    # a project's own source, and a Qt Linguist translation source
    ("D:/work/app/src/lib/utils/format.ts", 3_000),
    ("D:/work/robot/resources/translations/app_de.ts", 120_000),
    # no folder evidence either way: a part-packet size is not a stream
    ("D:/work/mlt-wasm/js/vectortile.ts", 12_345),
])
def test_typescript_is_source_code_not_video(path, size):
    assert size % PACKET or "/node_modules/" in path or path.endswith(".d.ts")
    f = _finding(path, size)
    assert f.category == "Dev Artifacts"
    assert f.source_rule == "source code: .ts"
    assert f.semantic_label == "Source Code"
    # Same tier as before: Videos was Review, source code is Review.
    assert f.risk == "Review"


@pytest.mark.parametrize("path,size", [
    ("D:/video/2025-04-08/recording.ts", PACKET * 3_000_000),
    ("D:/data/cam/short.ts", PACKET * 2_426),          # 445 KB, a real one
    ("E:/archive/2019/match.ts", PACKET * 60_000),     # no folder hint needed
    # cut off mid-packet, but kept where videos are kept
    ("C:/Users/u/Videos/capture.ts", 11_960_942),
    ("D:/data/video/cars/chase.ts", 11_960_942),
])
def test_transport_stream_video_stays_video(path, size):
    f = _finding(path, size)
    assert f.category == "Videos"
    assert f.source_rule == "video file: .ts"
    assert f.risk == "Review"


def test_ts_of_unknown_size_keeps_the_video_reading():
    """A cloud placeholder reports 0 bytes; size says nothing, so nothing changes."""
    f = _finding("C:/Users/u/OneDrive/Videos/match.ts", 0)
    assert f.category == "Videos"


def test_other_video_extensions_are_untouched():
    f = _finding("C:/Users/u/Videos/tiny.mp4", 10_001)
    assert f.category == "Videos"


# ── .dll: a program library outside the Windows tree ─────────────────

@pytest.mark.parametrize("path", [
    "E:/proj/app/build/Release/engine.dll",
    "C:/Users/u/.nuget/packages/sqlite/3.0/runtimes/win-x64/native/e_sqlite3.dll",
    "E:/Steam/steamapps/common/Game/Game_Data/Plugins/x86_64/steam_api64.dll",
    "C:/Users/u/AppData/Local/Programs/Tool/libcrypto-3.dll",
])
def test_dll_outside_windows_is_a_program_library(path):
    f = _finding(path, 5 * MB)
    assert f.category == "System"                     # category unchanged
    assert f.semantic_label == "Program Library"
    assert f.source_rule == "program library: .dll"
    assert f.risk == "Review"                         # risk unchanged
    assert "system file" not in f.risk_reason
    assert f.risk_reason.startswith("program library")


def test_dll_in_windows_is_still_a_protected_system_file():
    f = _finding("C:/Windows/System32/kernel32.dll", 800_000)
    assert f.semantic_label == "System File"
    assert f.source_rule == "system file: .dll"
    assert f.risk == "Protected"


def test_dll_in_a_previous_windows_install_is_still_a_system_file():
    f = _finding("C:/Windows.old/WINDOWS/System32/kernel32.dll", 800_000)
    assert f.semantic_label == "System File"
    assert f.risk_reason == "system file — verify before removing"
    assert f.risk == "Review"


def test_dll_in_program_files_keeps_its_installed_application_reading():
    f = _finding("C:/Program Files/Vendor/App/core.dll", 5 * MB)
    assert f.category == "Applications"
    assert f.risk == "Review"


@pytest.mark.parametrize("path,size", [
    ("E:/drivers/netkvm/netkvm.sys", 300_000),
    ("E:/proj/web/assets/fonts/Inter.ttf", 300_000),
])
def test_other_system_extensions_are_unchanged(path, size):
    f = _finding(path, size)
    assert f.semantic_label == "System File"
    assert f.risk_reason == "system file — verify before removing"
    assert f.risk == "Review"


def test_assign_risk_alone_gives_the_library_reason():
    """Session restore re-runs assign_risk with a stored category."""
    risk, reason = assign_risk("System", "D:\\Games\\X\\bin\\x.dll", 1000)
    assert risk == "Review"
    assert reason.startswith("program library")


def test_categorize_signature_is_unchanged():
    cat, rule, label, conf = categorize(
        "E:/w/src/a.ts", "a.ts", ".ts", False, 1000)
    assert (cat, rule, label, conf) == (
        "Dev Artifacts", "source code: .ts", "Source Code", "heuristic")


# ── registry applications without a publisher ────────────────────────

def _registry(monkeypatch, publisher):
    from app.services import entity_detector as ed
    reg = {"c:/toolx": {"name": "ToolX", "publisher": publisher,
                        "version": "1.0", "install_date": "",
                        "uninstall_string": "C:/ToolX/uninstall.exe"}}
    monkeypatch.setattr(ed, "_get_installed_programs", lambda *a, **k: reg)
    findings = [_finding("C:/ToolX", 0, is_dir=True)]
    findings += [_finding(f"C:/ToolX/bin/m{i}.dll", 40 * MB) for i in range(3)]
    findings += [_finding("C:/ToolX/bin", 0, is_dir=True)]
    ents = ed.detect_entities(findings, "C:/", log_fn=lambda _m: None)
    return [e for e in ents
            if e.path.replace("\\", "/").lower() == "c:/toolx"]


@pytest.mark.parametrize("publisher", ["", "   ", None])
def test_registry_app_without_publisher_has_no_dangling_colon(monkeypatch, publisher):
    (app,) = _registry(monkeypatch, publisher)
    assert app.entity_type == "application"
    reason = str(app.risk_reason)
    assert reason == "Installed application from registry"
    assert not reason.rstrip().endswith(":")


def test_registry_app_with_publisher_names_it(monkeypatch):
    (app,) = _registry(monkeypatch, "Example Corp")
    assert str(app.risk_reason) == "Installed application from registry: Example Corp"
