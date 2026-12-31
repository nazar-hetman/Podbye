r"""Apps installed as packages (Store, MSIX) are on the Startups list.

They have no Run value and no shortcut, so Podbye missed every one of them
while Task Manager showed 12 on one PC, Codex among them.

The registry, Windows' package functions and the manifests are all made up
here. Nothing reads the packages of the PC that runs the tests.
"""
import ast
from pathlib import Path

import pytest

from app.services import packaged_startup as ps
from app.services import startup_control as sc
from app.services import startup_detector as sd

CODEX = "OpenAI.Codex_26.1.0.0_x64__2p2nqsd0c76g0"
CODEX_FAMILY = "OpenAI.Codex_2p2nqsd0c76g0"


class _Key:
    def __init__(self, path):
        self.path = path

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakeRegistry:
    """Reading only: anything that writes fails on the missing attribute."""

    HKEY_CURRENT_USER = "HKCU"

    def __init__(self):
        self.keys = {ps._PACKAGES: {}}

    def OpenKey(self, parent, path, *_):
        full = path if parent == "HKCU" else f"{parent.path}\\{path}"
        if full not in self.keys:
            raise FileNotFoundError(full)
        return _Key(full)

    def _children(self, key):
        start = key.path + "\\"
        return [k[len(start):] for k in self.keys
                if k.startswith(start) and "\\" not in k[len(start):]]

    def QueryInfoKey(self, key):
        return len(self._children(key)), 0, 0

    def EnumKey(self, key, index):
        return self._children(key)[index]

    def QueryValueEx(self, key, name):
        if name not in self.keys[key.path]:
            raise FileNotFoundError(name)
        return self.keys[key.path][name], 4


class Pc:
    """A made-up PC with app packages."""

    def __init__(self, tmp_path):
        self.root, self.registry = tmp_path, FakeRegistry()
        self.folders, self.resources, self.current = {}, {}, {}
        self.reads = []

    def install(self, full_name, body, programs=(), registry_folder=None,
                properties="<DisplayName>Pkg</DisplayName>"
                           "<PublisherDisplayName>OpenAI</PublisherDisplayName>"):
        folder = self.root / full_name
        folder.mkdir()
        (folder / "AppxManifest.xml").write_text(
            '<?xml version="1.0" encoding="utf-8"?>'
            '<Package xmlns="http://schemas.microsoft.com/appx/manifest/foundation/windows10"'
            ' xmlns:uap="http://schemas.microsoft.com/appx/manifest/uap/windows10"'
            ' xmlns:uap5="http://schemas.microsoft.com/appx/manifest/uap/windows10/5"'
            ' xmlns:uap10="http://schemas.microsoft.com/appx/manifest/uap/windows10/10"'
            ' xmlns:desktop="http://schemas.microsoft.com/appx/manifest/desktop/windows10">'
            f"<Properties>{properties}</Properties>"
            f"<Applications>{body}</Applications></Package>", encoding="utf-8")
        for program in programs:
            path = folder / program
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"MZ")
        self.folders[full_name] = str(folder)
        self.current.setdefault(ps._family_of(full_name), []).append(full_name)
        self.registry.keys[f"{ps._PACKAGES}\\{full_name}"] = {
            "PackageRootFolder": str(registry_folder or folder)}
        return folder

    def set_state(self, family, task_id, state):
        self.registry.keys[f"{ps._STATES}\\{family}\\{task_id}"] = {"State": state}


@pytest.fixture
def pc(tmp_path, monkeypatch):
    made_up = Pc(tmp_path)
    monkeypatch.setattr(ps, "_winreg", lambda: made_up.registry)
    monkeypatch.setattr(ps, "_current_packages",
                        lambda family: made_up.current.get(family, []))
    monkeypatch.setattr(ps, "_package_folder",
                        lambda full_name: made_up.folders.get(full_name, ""))
    monkeypatch.setattr(ps, "_load_resource",
                        lambda full_name, uri: made_up.resources.get(uri, ""))
    ps._tasks_in.cache_clear()
    yield made_up
    ps._tasks_in.cache_clear()


def _app(task='TaskId="App" Enabled="false" DisplayName="ChatGPT"',
         extension='Executable="app/ChatGPT.exe"', app='Executable="app/ChatGPT.exe"',
         visual='DisplayName="ChatGPT app"', prefix="desktop"):
    return (f'<Application Id="App" {app}><uap:VisualElements {visual}/><Extensions>'
            f'<{prefix}:Extension Category="windows.startupTask" {extension}>'
            f"<{prefix}:StartupTask {task}/></{prefix}:Extension>"
            "</Extensions></Application>")


def _one(pc):
    [entry] = sd._read_packaged_apps()
    return entry


def test_a_packaged_app_is_listed_with_its_publisher_and_program(pc):
    folder = pc.install(CODEX, _app(), ["app/ChatGPT.exe"])
    pc.set_state(CODEX_FAMILY, "App", 2)
    entry = _one(pc)
    assert (entry.name, entry.publisher, entry.source) == ("ChatGPT", "OpenAI", "packaged_app")
    assert entry.enabled, "Windows' own state counts, not the manifest's default"
    assert Path(entry.path) == folder / "app" / "ChatGPT.exe"
    assert entry.target_modified


@pytest.mark.parametrize("state,enabled", [
    (0, False), (1, False), (2, True), (3, False), (4, True)])
@pytest.mark.parametrize("default", ["true", "false"])
def test_every_state_windows_writes(pc, state, enabled, default):
    pc.install(CODEX, _app(f'TaskId="App" Enabled="{default}" DisplayName="ChatGPT"'))
    pc.set_state(CODEX_FAMILY, "App", state)
    assert _one(pc).enabled is enabled


@pytest.mark.parametrize("default,enabled", [("true", True), ("false", False)])
@pytest.mark.parametrize("recorded", [None, 9, "2"])
def test_without_a_usable_state_the_package_default_counts(pc, default, enabled, recorded):
    pc.install(CODEX, _app(f'TaskId="App" Enabled="{default}" DisplayName="ChatGPT"'))
    if recorded is not None:
        pc.set_state(CODEX_FAMILY, "App", recorded)
    assert _one(pc).enabled is enabled


def test_a_replaced_version_is_not_listed_a_second_time(pc):
    """The registry keeps the names of versions that are long gone."""
    pc.install(CODEX, _app(), ["app/ChatGPT.exe"])
    old = "OpenAI.Codex_25.0.0.0_x64__2p2nqsd0c76g0"
    pc.install(old, _app())
    pc.current[CODEX_FAMILY] = [CODEX]
    assert CODEX in _one(pc).path


def test_an_uninstalled_package_is_not_listed(pc):
    pc.install(CODEX, _app())
    pc.current.clear()
    assert sd._read_packaged_apps() == []


def test_a_package_without_a_startup_task_is_not_listed(pc):
    pc.install(CODEX, '<Application Id="App" Executable="a.exe"/>')
    assert sd._read_packaged_apps() == []


@pytest.mark.parametrize("prefix", ["desktop", "uap5"])
def test_desktop_and_store_apps_declare_it_in_different_namespaces(pc, prefix):
    pc.install(CODEX, _app(prefix=prefix))
    assert _one(pc).name == "ChatGPT"


def test_the_program_of_the_app_counts_when_the_task_names_none(pc):
    pc.install(CODEX, _app(extension="", app='Executable="Todo.exe"'), ["Todo.exe"])
    assert _one(pc).path.endswith("Todo.exe")


def test_a_program_outside_the_package_is_found(pc, tmp_path):
    """Copilot's package holds the manifest, its programs are elsewhere."""
    outside = tmp_path / "Copilot" / "Application"
    outside.mkdir(parents=True)
    (outside / "copilot.exe").write_bytes(b"MZ")
    pc.install(CODEX, _app(extension='Executable="copilot.exe"'), registry_folder=outside)
    assert Path(_one(pc).path) == outside / "copilot.exe"


def test_a_program_that_is_not_found_is_not_called_uninstalled(pc):
    pc.install(CODEX, _app())
    entry = _one(pc)
    assert entry.path == "" and entry.command == f"{CODEX_FAMILY}!App"


def test_arguments_belong_to_the_command(pc):
    pc.install(CODEX, _app(extension='Executable="a.exe" uap10:Parameters="--quiet"'),
               ["a.exe"])
    entry = _one(pc)
    assert entry.command == f'"{entry.path}" --quiet'


@pytest.mark.parametrize("written,address", [
    ("ms-resource:AppName", "ms-resource://OpenAI.Codex/Resources/AppName"),
    ("ms-resource:Core/AppName", "ms-resource://OpenAI.Codex/Core/AppName"),
    ("ms-resource:///Core/AppName", "ms-resource://OpenAI.Codex/Core/AppName"),
    ("ms-resource://Other/Core/AppName", "ms-resource://Other/Core/AppName"),
])
def test_names_kept_in_the_package_resources_are_looked_up(pc, written, address):
    pc.install(CODEX, _app(f'TaskId="App" DisplayName="{written}"'))
    pc.resources[address] = "Phone Link"
    assert _one(pc).name == "Phone Link"


@pytest.mark.parametrize("task_name", ["", "ms-resource:Gone"])
def test_a_task_without_a_readable_name_takes_the_one_of_the_app(pc, task_name):
    """"Mobile devices" has an empty name; a raw ms-resource link is no name."""
    pc.install(CODEX, _app(f'TaskId="App" DisplayName="{task_name}"',
                           visual='DisplayName="Mobile devices"'))
    assert _one(pc).name == "Mobile devices"


def test_two_tasks_with_one_name_are_both_listed(pc):
    pc.install(CODEX, _app('TaskId="A" DisplayName="Agent"')
               + _app('TaskId="B" DisplayName="Agent"'))
    entries = sd._read_packaged_apps()
    assert [e.name for e in entries] == ["Agent", "Agent"]
    assert len({e.key for e in entries}) == 2


def test_the_folder_name_of_the_package_does_not_decide_the_role(pc):
    """"office" in Copilot's folder made it an update helper."""
    pc.install("Microsoft.MicrosoftOfficeHub_1.0.0.0_neutral__8wekyb3d8bbwe",
               _app('TaskId="A" DisplayName="Copilot"', extension='Executable="copilot.exe"'),
               ["copilot.exe"])
    assert _one(pc).impact == "Startup item"


@pytest.mark.parametrize("damage", ["missing", "broken"])
def test_one_unreadable_manifest_does_not_hide_the_others(pc, damage):
    folder = pc.install("Bad.App_1.0.0.0_x64__abc", _app())
    manifest = folder / "AppxManifest.xml"
    if damage == "missing":
        manifest.unlink()
    else:
        manifest.write_text("<Package><StartupTask", encoding="utf-8")
    pc.install(CODEX, _app())
    assert _one(pc).registration == f"{CODEX_FAMILY}!App"


def test_no_package_list_means_no_entries_and_no_error(pc):
    pc.registry.keys.clear()
    assert sd._read_packaged_apps() == []


def test_the_whole_list_includes_packaged_apps(pc, monkeypatch):
    monkeypatch.setattr(sd, "_read_run_key", lambda *_: [])
    monkeypatch.setattr(sd, "_read_startup_folder", lambda *_: [])
    monkeypatch.setattr(sd, "_read_scheduled_tasks", lambda: [])
    pc.install(CODEX, _app())
    assert [e.name for e in sd.detect_startup_entries()] == ["ChatGPT"]


def test_it_is_read_only(pc, monkeypatch):
    pc.install(CODEX, _app())
    entry = _one(pc)
    monkeypatch.setattr(sc, "_winreg", lambda: pytest.fail("the registry was opened"))
    assert not sc.is_supported(entry.source)
    assert sc.set_enabled(entry, False)[0] == sc.UNSUPPORTED
    assert "app package" in sc.describe_unsupported(entry.source)


def test_the_reader_has_no_way_to_write():
    tree = ast.parse(Path(ps.__file__).read_text(encoding="utf-8"))
    used = {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
    assert not used & {"SetValueEx", "SetValue", "CreateKey", "CreateKeyEx",
                       "DeleteKey", "DeleteValue", "KEY_SET_VALUE", "KEY_WRITE"}
