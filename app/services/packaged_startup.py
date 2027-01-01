r"""Read the startup tasks of installed app packages (Store and MSIX).

A packaged app has no Run value and no shortcut. It declares a StartupTask in
its AppxManifest.xml, and Windows keeps whether the task is on under

    HKCU\Software\Classes\Local Settings\Software\Microsoft\Windows\
    CurrentVersion\AppModel\SystemAppData\<PackageFamilyName>\<TaskId>\State

Only reading: this module has no way to change a task. startup_control does that.
"""
from __future__ import annotations

import ctypes
import os
import xml.etree.ElementTree as ET
from functools import lru_cache
from typing import NamedTuple

_APPMODEL = (r"Software\Classes\Local Settings\Software\Microsoft\Windows"
             r"\CurrentVersion\AppModel")
_PACKAGES = _APPMODEL + r"\Repository\Packages"
TASK_STATES = _APPMODEL + r"\SystemAppData"

# Windows.ApplicationModel.StartupTaskState: 0 off, 1 turned off by the user,
# 2 on, 3 off by policy, 4 on by policy.
TASK_ON = {0: False, 1: False, 2: True, 3: False, 4: True}

_ERROR_INSUFFICIENT_BUFFER = 122


class PackagedTask(NamedTuple):
    family: str          # PackageFamilyName
    task_id: str
    name: str            # what Windows calls it in its own list
    publisher: str       # PublisherDisplayName, "" when it cannot be read
    path: str            # the program, "" when no file was found for it
    arguments: str
    enabled: bool


class _Declared(NamedTuple):
    """One StartupTask as the manifest has it; names may be ms-resource links."""
    task_id: str
    names: tuple         # in the order Windows takes them
    publisher: str
    executable: str
    arguments: str
    enabled: bool


def _winreg():
    """Imported through a function so tests can substitute a fake registry."""
    import winreg
    return winreg


# ── Windows' package functions ───────────────────────────────────

def _current_packages(family: str) -> list[str]:
    """Full names of the packages of *family* installed for this user.

    The registry also lists versions that were replaced long ago (456 names for
    192 packages on one PC), so it cannot answer this.
    """
    from ctypes import wintypes
    kernel32 = ctypes.windll.kernel32
    count, size = wintypes.UINT(0), wintypes.UINT(0)
    if (kernel32.GetPackagesByPackageFamily(
            ctypes.c_wchar_p(family), ctypes.byref(count), None,
            ctypes.byref(size), None) != _ERROR_INSUFFICIENT_BUFFER
            or not count.value):
        return []
    names = (wintypes.LPWSTR * count.value)()
    buffer = ctypes.create_unicode_buffer(size.value)
    if kernel32.GetPackagesByPackageFamily(
            ctypes.c_wchar_p(family), ctypes.byref(count), names,
            ctypes.byref(size), buffer):
        return []
    return [name for name in names if name]


def _package_folder(full_name: str) -> str:
    from ctypes import wintypes
    kernel32 = ctypes.windll.kernel32
    size = wintypes.UINT(0)
    if kernel32.GetPackagePathByFullName(
            ctypes.c_wchar_p(full_name), ctypes.byref(size),
            None) != _ERROR_INSUFFICIENT_BUFFER:
        return ""
    buffer = ctypes.create_unicode_buffer(size.value)
    if kernel32.GetPackagePathByFullName(
            ctypes.c_wchar_p(full_name), ctypes.byref(size), buffer):
        return ""
    return buffer.value


def _load_resource(full_name: str, uri: str) -> str:
    buffer = ctypes.create_unicode_buffer(1024)
    if ctypes.windll.shlwapi.SHLoadIndirectString(
            ctypes.c_wchar_p(f"@{{{full_name}?{uri}}}"), buffer, 1024, None):
        return ""
    return buffer.value.strip()


# ── Registry ─────────────────────────────────────────────────────

def _registered_packages() -> dict[str, str]:
    """{full name: folder in the registry} for every package ever registered.

    The folder is not always the package's own: a package can keep its programs
    elsewhere, and then it is that place.
    """
    winreg = _winreg()
    found: dict[str, str] = {}
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _PACKAGES) as key:
            for index in range(winreg.QueryInfoKey(key)[0]):
                name = winreg.EnumKey(key, index)
                folder = ""
                try:
                    with winreg.OpenKey(key, name) as package:
                        folder = str(winreg.QueryValueEx(package, "PackageRootFolder")[0] or "")
                except OSError:
                    pass
                found[name] = folder
    except OSError:
        pass
    return found


def task_key(family: str, task_id: str) -> str:
    """Where Windows keeps whether this task is on, under HKCU."""
    return f"{TASK_STATES}\\{family}\\{task_id}"


def _state(family: str, task_id: str) -> bool | None:
    """On or off as Windows has it, None when nothing is recorded."""
    winreg = _winreg()
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, task_key(family, task_id)) as key:
            value, _ = winreg.QueryValueEx(key, "State")
    except OSError:
        return None
    return TASK_ON.get(value)


def _family_of(full_name: str) -> str:
    """Name_Version_Architecture_ResourceId_PublisherId -> Name_PublisherId."""
    parts = full_name.split("_")
    return f"{parts[0]}_{parts[-1]}" if len(parts) == 5 else ""


# ── Manifest ─────────────────────────────────────────────────────

def _tag(element) -> str:
    return element.tag.rsplit("}", 1)[-1]


def _attribute(element, name: str) -> str:
    """An attribute whatever its namespace: Parameters is uap10:Parameters."""
    for key, value in element.attrib.items():
        if key.rsplit("}", 1)[-1] == name:
            return value.strip()
    return ""


def _declared_tasks(manifest: bytes) -> list[_Declared]:
    """The startup tasks an AppxManifest.xml declares."""
    if b"StartupTask" not in manifest:
        return []                       # nearly every package; saves the parsing
    try:
        root = ET.fromstring(manifest)
    except ET.ParseError:
        return []
    package_name = publisher = ""
    for child in root:
        if _tag(child) == "Properties":
            for item in child:
                if _tag(item) == "DisplayName":
                    package_name = (item.text or "").strip()
                elif _tag(item) == "PublisherDisplayName":
                    publisher = (item.text or "").strip()

    tasks: list[_Declared] = []
    for app in (e for e in root.iter() if _tag(e) == "Application"):
        app_name = next((_attribute(e, "DisplayName") for e in app
                         if _tag(e) == "VisualElements"), "")
        for extension in (e for e in app.iter() if _tag(e) == "Extension"):
            for task in (e for e in extension if _tag(e) == "StartupTask"):
                task_id = _attribute(task, "TaskId")
                if not task_id:
                    continue
                tasks.append(_Declared(
                    task_id=task_id,
                    names=(_attribute(task, "DisplayName"), app_name, package_name),
                    publisher=publisher,
                    executable=(_attribute(extension, "Executable")
                                or _attribute(app, "Executable")),
                    arguments=_attribute(extension, "Parameters"),
                    enabled=_attribute(task, "Enabled").lower() in ("true", "1"),
                ))
    return tasks


@lru_cache(maxsize=1024)
def _tasks_in(full_name: str) -> tuple:
    """The tasks of one package. The full name holds the version, and Windows
    does not change an installed version, so each manifest is read once.

    Raises OSError when it cannot be read; that is not remembered.
    """
    folder = _package_folder(full_name)
    if not folder:
        raise FileNotFoundError(full_name)
    with open(os.path.join(folder, "AppxManifest.xml"), "rb") as handle:
        return tuple(_declared_tasks(handle.read()))


def _text(full_name: str, value: str) -> str:
    """*value* itself, or what an ms-resource link stands for, "" if nothing."""
    if not value.lower().startswith("ms-resource:"):
        return value
    package = full_name.split("_", 1)[0]
    key = value[len("ms-resource:"):]
    if key.startswith("//") and not key.startswith("///"):
        return _load_resource(full_name, value)         # already a full address
    key = key.lstrip("/")
    # "AppName" is in the default group; "Group/AppName" names its own.
    addresses = [f"ms-resource://{package}/Resources/{key}"]
    if "/" in key:
        addresses.insert(0, f"ms-resource://{package}/{key}")
    for address in addresses:
        text = _load_resource(full_name, address)
        if text:
            return text
    return ""


def _program(executable: str, folders: tuple) -> str:
    """The declared program where it really is, or "".

    Empty rather than a guess: a path with nothing behind it would be shown as
    a program that was uninstalled.
    """
    if not executable:
        return ""
    for folder in folders:
        path = os.path.normpath(os.path.join(folder, executable)) if folder else ""
        if path and os.path.isfile(path):
            return path
    return ""


# ── Public API ───────────────────────────────────────────────────

def read_packaged_tasks() -> list[PackagedTask]:
    """Every startup task of the packages installed for this user."""
    registered = _registered_packages()
    families = {_family_of(name) for name in registered} - {""}
    found: list[PackagedTask] = []
    for family in sorted(families):
        for full_name in _current_packages(family):
            try:
                declared = _tasks_in(full_name)
            except OSError:
                continue
            # Asked again: a package can be moved to another drive.
            folder = _package_folder(full_name) if declared else ""
            for task in declared:
                state = _state(family, task.task_id)
                name = next(filter(None, (_text(full_name, n) for n in task.names if n)),
                            full_name.split("_", 1)[0])
                found.append(PackagedTask(
                    family=family,
                    task_id=task.task_id,
                    name=name,
                    publisher=_text(full_name, task.publisher),
                    path=_program(task.executable,
                                  (folder, registered.get(full_name, ""))),
                    arguments=task.arguments,
                    # Nothing recorded yet: the package's own default.
                    enabled=task.enabled if state is None else state,
                ))
    return found
