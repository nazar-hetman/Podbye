# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for the Podbye windowed Windows bundle.

Build:  .venv\\Scripts\\python.exe -m PyInstaller --noconfirm podbye.spec
Output: dist\\Podbye\\Podbye.exe
"""
import os
import sys

# Resolve native dependencies from Windows and the selected Python, not from
# unrelated tools on PATH (e.g. Poppler's incompatible versioned ICU DLL).
os.environ["PATH"] = os.pathsep.join([
    os.path.join(os.environ["SystemRoot"], "System32"),
    os.path.dirname(sys.executable), sys.base_prefix,
])

block_cipher = None

# Data files loaded at runtime via __file__-relative paths. Each tuple is
# (source, destination-dir-inside-bundle); destinations mirror the source tree
# so Path(__file__).parent / ... resolves the same way when frozen.
datas = [
    ("app/services/classification_rules.json", "app/services"),
    ("app/assets/logo.svg", "app/assets"),
    ("app/assets/podbye.ico", "app/assets"),
    # Licensing must travel with the binary: the LGPL and the OFL both
    # require their text to accompany every distribution.
    ("LICENSE", "."),
    ("THIRD-PARTY-NOTICES.md", "."),
    ("DEPENDENCY-SOURCES.md", "."),
    ("README.md", "."),
]


def _bundle_dir(src_dir: str, suffix: str):
    """Bundle every *suffix* file in *src_dir*.

    Globbed rather than listed file-by-file so a newly added locale/theme/font
    ships automatically — a hardcoded list silently drops new files from the
    build and they only fail on someone else's machine.
    """
    for name in sorted(os.listdir(src_dir)):
        if name.lower().endswith(suffix):
            datas.append((f"{src_dir}/{name}", src_dir))


_bundle_dir("app/locales", ".json")   # translations (uk.json, …)
_bundle_dir("app/themes", ".qss")     # themes (forest, amber, mono, paper, …)
_bundle_dir("app/fonts", ".ttf")      # shipped fonts
_bundle_dir("licenses", ".txt")       # LGPL/GPL/OFL/BSD texts

_icon = "app/assets/podbye.ico" if os.path.exists("app/assets/podbye.ico") else None


def _version_resource():
    """The Windows version resource: what Properties > Details, Task Manager
    and SmartScreen show for Podbye.exe.

    Every value comes from a file that already holds it - the version from
    app/version.py (through tools/release_version.py, as the installer gets
    it), the copyright from LICENSE - so the resource adds no copy to bump.
    """
    import importlib.util
    import re
    from PyInstaller.utils.win32.versioninfo import (
        FixedFileInfo, StringFileInfo, StringStruct, StringTable,
        VarFileInfo, VarStruct, VSVersionInfo)

    spec = importlib.util.spec_from_file_location(
        "release_version", os.path.join("tools", "release_version.py"))
    release_version = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(release_version)
    version = release_version.read_version()
    # The fixed part holds four numbers only; the pre-release label is in the
    # string fields, which are what Windows displays.
    numbers = tuple(int(n) for n in version.split("-", 1)[0].split(".")) + (0,)
    with open("LICENSE", encoding="utf-8") as fh:
        copyright_ = next(line.strip() for line in fh
                          if re.match(r"Copyright \(c\) ", line))
    strings = [
        StringStruct("CompanyName", "Nazar Hetman"),
        StringStruct("FileDescription", "Podbye"),
        StringStruct("FileVersion", version),
        StringStruct("InternalName", "Podbye"),
        StringStruct("LegalCopyright", copyright_),
        StringStruct("OriginalFilename", "Podbye.exe"),
        StringStruct("ProductName", "Podbye"),
        StringStruct("ProductVersion", version),
    ]
    return VSVersionInfo(
        ffi=FixedFileInfo(filevers=numbers, prodvers=numbers),
        kids=[StringFileInfo([StringTable("040904B0", strings)]),
              VarFileInfo([VarStruct("Translation", [0x0409, 1200])])])

a = Analysis(
    ["app/main.py"],
    pathex=["."],
    binaries=[],
    datas=datas,
    # The Windows COM recycling API imports pywin32 explicitly; PyInstaller
    # analyzes these imports and its hooks collect the matching native DLLs.
    hiddenimports=[],
    hookspath=[],
    runtime_hooks=[],
    excludes=["tkinter", "matplotlib", "numpy", "PySide6.QtQuick",
              "PySide6.QtQml", "PySide6.Qt3D", "PySide6.QtWebEngineCore",
              "PySide6.QtWebEngineWidgets"],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)
# Podbye displays SVG/PNG assets and uses the Windows widgets platform. Other
# automatically collected plugins introduce unused QtPdf/VirtualKeyboard/QML
# libraries with additional distribution obligations.
#
# qico.dll is the only reader Qt has for .ico files, and logo_icon() loads
# app/assets/podbye.ico. Without it that icon loads empty: the title bar, the
# dialogs and the tray fall back to the generic Windows application icon.
# It is part of qtbase, so it adds no library and no licence.
_plugins = {"qwindows.dll", "qsvg.dll", "qsvgicon.dll", "qmodernwindowsstyle.dll",
            "qico.dll"}
#
# qt6network.dll carries only the local pipe app/single_instance.py uses to
# bring an open Podbye forward (QLocalServer/QLocalSocket, same Windows user
# only). It is part of qtbase, so its notices and source are already shipped.
# Its plugins stay out: without a TLS backend ("tls") Qt cannot open an
# encrypted connection, and without "networkinformation" it does not watch
# the network. Podbye's own network use is the local AI client, in Python.
_qt_dlls = {"qt6core.dll", "qt6gui.dll", "qt6widgets.dll", "qt6svg.dll",
            "qt6network.dll"}
a.binaries = [entry for entry in a.binaries
              if ("/plugins/" not in entry[0].replace("\\", "/").lower()
                  or os.path.basename(entry[0].replace("/", os.sep)).lower() in _plugins)
              and (not os.path.basename(entry[0]).lower().startswith("qt6")
                   or os.path.basename(entry[0]).lower() in _qt_dlls)
              # Widgets use raster painting; Podbye has no OpenGL/Quick view.
              # Do not distribute the unused Mesa/LLVM software renderer.
              and os.path.basename(entry[0]).lower() not in {"icuuc.dll", "icuin.dll", "opengl32sw.dll"}]
pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,      # binaries live beside the exe, see COLLECT
    name="Podbye",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=_icon,
    version=_version_resource(),
)

# The Qt DLLs land here as replaceable files rather than inside the exe.
coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="Podbye",
)
