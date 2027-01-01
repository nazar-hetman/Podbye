"""Is the uninstaller lying in a program's folder one Podbye may run?

For a program Windows does not list. A file called "uninstall.exe" can be
anything, so its name opens nothing: what is run is told by what it is. Four
kinds are, and everything else is only shown in Explorer, as before.

Reads files and, for an MSI, Windows Installer's own records. Starts nothing.
"""
from __future__ import annotations

import ctypes
import os
import re
from dataclasses import dataclass
from functools import lru_cache

INNO, NSIS, MSI, SIGNED = "inno", "nsis", "msi", "signed"

_INNO_NAME = re.compile(r"unins\d{3}\.exe", re.IGNORECASE)
_INNO_LOG = b"Inno Setup Uninstall Log"
# The header NSIS puts before its data: flags, a fixed number, a fixed text.
_NSIS_MARK = b"\xef\xbe\xad\xdeNullsoftInst"
_NSIS_IS_UNINSTALLER = 1
_HEADER_LOOK = 4 * 1024 * 1024      # an NSIS stub is well under one megabyte
_PRODUCT_CODE = re.compile(r"\{[0-9A-F]{8}(-[0-9A-F]{4}){3}-[0-9A-F]{12}\}", re.IGNORECASE)


@dataclass(frozen=True)
class Own:
    """An uninstaller that was recognised, and the command that starts it."""

    kind: str
    path: str               # the file it was recognised by
    command: str
    publisher: str = ""     # for SIGNED: who signed it and the program


def recognise(folder: str, uninstaller: str) -> Own | None:
    """recognise_now(), once for each state of the folder and the file.

    A list asks for its programs again each time it is filled.
    """
    def state(path):
        try:
            found = os.stat(path)
            return found.st_mtime_ns, found.st_size
        except (OSError, ValueError):
            return None
    return _remembered(folder, uninstaller, state(folder),
                       state(uninstaller) if uninstaller else None)


@lru_cache(maxsize=256)
def _remembered(folder: str, uninstaller: str, _folder_state, _file_state) -> Own | None:
    return recognise_now(folder, uninstaller)


def recognise_now(folder: str, uninstaller: str) -> Own | None:
    """What *uninstaller* in the program folder *folder* is, or None.

    *uninstaller* is what finding_case.own_uninstaller() found, or "". None
    for anything that is not plainly one of the four kinds.
    """
    try:
        if uninstaller:
            if _INNO_NAME.fullmatch(os.path.basename(uninstaller)):
                return _inno(uninstaller)
            if _is_nsis_uninstaller(uninstaller):
                return Own(NSIS, uninstaller, f'"{uninstaller}"')
        if found := _msi(folder):
            return found
        if uninstaller and (publisher := _same_publisher(folder, uninstaller)):
            return Own(SIGNED, uninstaller, f'"{uninstaller}"', publisher)
    except (OSError, ValueError, AttributeError):
        pass
    return None


def _inno(path: str) -> Own | None:
    """Inno Setup's, with the log it works from. Without the log it does nothing,
    and with two of them in one folder each belongs to another program."""
    folder = os.path.dirname(path)
    if sum(bool(_INNO_NAME.fullmatch(name)) for name in os.listdir(folder)) != 1:
        return None
    with open(os.path.splitext(path)[0] + ".dat", "rb") as log:
        if not log.read(len(_INNO_LOG)) == _INNO_LOG:
            return None
    return Own(INNO, path, f'"{path}"')


def _is_nsis_uninstaller(path: str) -> bool:
    """True for an uninstaller made by NSIS. Its installers have the same mark
    and differ in one bit, and running one of those would install."""
    with open(path, "rb") as file:
        head = file.read(_HEADER_LOOK)
    at = head.find(_NSIS_MARK)
    return at >= 4 and bool(
        int.from_bytes(head[at - 4:at], "little") & _NSIS_IS_UNINSTALLER)


# ── MSI ───────────────────────────────────────────────────────────

def _msi(folder: str) -> Own | None:
    """The one package in *folder* that Windows has installed from or to it."""
    found = []
    with os.scandir(folder) as entries:
        for entry in entries:
            if entry.name.lower().endswith(".msi") and entry.is_file():
                code = _product_code(entry.path)
                if code and _installed_here(code, folder):
                    found.append(Own(MSI, entry.path, f'"{_msiexec()}" /x {code}'))
    return found[0] if len(found) == 1 else None


def _msiexec() -> str:
    """Windows' own, by its full path: never one lying in some other folder."""
    return os.path.join(os.environ.get("SystemRoot") or r"C:\Windows",
                        "System32", "msiexec.exe")


def _product_code(path: str) -> str:
    """The ProductCode written in the package at *path*, or ""."""
    msi = ctypes.windll.msi
    handles = []

    def opened(call, *args):
        handle = ctypes.c_ulong()
        if call(*args, ctypes.byref(handle)):
            raise OSError("not a package")
        handles.append(handle)
        return handle

    try:
        base = opened(msi.MsiOpenDatabaseW, ctypes.c_wchar_p(path), None)   # read-only
        view = opened(msi.MsiDatabaseOpenViewW, base, ctypes.c_wchar_p(
            "SELECT `Value` FROM `Property` WHERE `Property`='ProductCode'"))
        if msi.MsiViewExecute(view, 0):
            return ""
        row = opened(msi.MsiViewFetch, view)
        text, size = ctypes.create_unicode_buffer(64), ctypes.c_ulong(64)
        if msi.MsiRecordGetStringW(row, 1, text, ctypes.byref(size)):
            return ""
        return text.value if _PRODUCT_CODE.fullmatch(text.value) else ""
    except OSError:
        return ""
    finally:
        for handle in reversed(handles):
            msi.MsiCloseHandle(handle)


def _product_info(code: str, name: str) -> str:
    text, size = ctypes.create_unicode_buffer(1024), ctypes.c_ulong(1024)
    failed = ctypes.windll.msi.MsiGetProductInfoW(
        ctypes.c_wchar_p(code), ctypes.c_wchar_p(name), text, ctypes.byref(size))
    return "" if failed else text.value


def _installed_here(code: str, folder: str) -> bool:
    """True when product *code* is installed and is the program in *folder*.

    A package may have been kept beside another program, so where Windows gives
    no place for the product its name has to match the folder's.
    """
    if ctypes.windll.msi.MsiQueryProductStateW(ctypes.c_wchar_p(code)) != 5:
        return False            # INSTALLSTATE_DEFAULT: installed for this user
    place = _product_info(code, "InstallLocation")
    if place:
        return _norm(place) == _norm(folder)

    def plain(text):
        return "".join(ch for ch in text.lower() if ch.isalnum())
    leaf = plain(_norm(folder).rpartition("/")[2])
    return len(leaf) >= 3 and leaf in plain(_product_info(code, "InstalledProductName"))


def _norm(path: str) -> str:
    return os.path.normpath(path.strip().strip('"')).replace("\\", "/").rstrip("/").lower()


# ── signed by the program's publisher ─────────────────────────────

_LARGEST_SIGNED = 64 * 1024 * 1024      # Windows reads all of it to check it


def _same_publisher(folder: str, uninstaller: str) -> str:
    """Who signed both *uninstaller* and a program beside it, or "".

    The uninstaller's signature is checked in full: the file is unchanged and
    Windows trusts who signed it. A signature alone is not enough, somebody
    else's signed tool may lie there too.
    """
    if os.path.getsize(uninstaller) > _LARGEST_SIGNED:
        return ""
    signer = _signer(uninstaller)
    if not signer or not _is_trusted(uninstaller):
        return ""
    for place in dict.fromkeys((folder, os.path.join(folder, "bin"),
                                os.path.dirname(uninstaller))):
        try:
            names = sorted(os.listdir(place))
        except OSError:
            continue
        for name in [n for n in names if n.lower().endswith(".exe")][:20]:
            path = os.path.join(place, name)
            if (_norm(path) != _norm(uninstaller) and "unins" not in name.lower()
                    and _signer(path) == signer and os.path.getsize(path) <= _LARGEST_SIGNED * 4
                    and _is_trusted(path)):
                return signer
    return ""


def _is_trusted(path: str) -> bool:
    """WinVerifyTrust for the signature in the file. Asks no server."""
    from ctypes import wintypes

    class FileInfo(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("path", wintypes.LPCWSTR),
                    ("file", wintypes.HANDLE), ("subject", ctypes.c_void_p)]

    class TrustData(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("policy", ctypes.c_void_p),
                    ("sip", ctypes.c_void_p), ("ui", wintypes.DWORD),
                    ("revocation", wintypes.DWORD), ("choice", wintypes.DWORD),
                    ("info", ctypes.POINTER(FileInfo)), ("action", wintypes.DWORD),
                    ("state", wintypes.HANDLE), ("url", wintypes.LPCWSTR),
                    ("flags", wintypes.DWORD), ("context", wintypes.DWORD),
                    ("settings", ctypes.c_void_p)]

    # WINTRUST_ACTION_GENERIC_VERIFY_V2
    action = (ctypes.c_ubyte * 16).from_buffer_copy(bytes.fromhex(
        "6bc5aa0044cdd0118cc200c04fc295ee"))
    info = FileInfo(ctypes.sizeof(FileInfo), path, None, None)
    data = TrustData(size=ctypes.sizeof(TrustData), ui=2, revocation=0, choice=1,
                     info=ctypes.pointer(info), action=1,       # WTD_STATEACTION_VERIFY
                     flags=0x1000)                              # only what is cached here
    verify = ctypes.windll.wintrust.WinVerifyTrust
    verify.argtypes = [wintypes.HWND, ctypes.c_void_p, ctypes.c_void_p]
    verify.restype = ctypes.c_long
    result = verify(None, ctypes.byref(action), ctypes.byref(data))
    data.action = 2                                             # WTD_STATEACTION_CLOSE
    verify(None, ctypes.byref(action), ctypes.byref(data))
    return result == 0


def _signer(path: str) -> str:
    """The name on the certificate that signed *path*, or "". Checks nothing."""
    from ctypes import wintypes
    crypt = ctypes.windll.crypt32

    class Blob(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("data", ctypes.c_void_p)]

    class Algorithm(ctypes.Structure):
        _fields_ = [("oid", ctypes.c_char_p), ("parameters", Blob)]

    class BitBlob(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("data", ctypes.c_void_p),
                    ("unused", wintypes.DWORD)]

    class PublicKey(ctypes.Structure):
        _fields_ = [("algorithm", Algorithm), ("key", BitBlob)]

    class CertInfo(ctypes.Structure):
        _fields_ = [("version", wintypes.DWORD), ("serial", Blob),
                    ("signature", Algorithm), ("issuer", Blob),
                    ("not_before", wintypes.FILETIME), ("not_after", wintypes.FILETIME),
                    ("subject", Blob), ("key", PublicKey), ("issuer_id", BitBlob),
                    ("subject_id", BitBlob), ("extensions", wintypes.DWORD),
                    ("extension", ctypes.c_void_p)]

    class SignerInfo(ctypes.Structure):
        # The start of CMSG_SIGNER_INFO. What follows is not read.
        _fields_ = [("version", wintypes.DWORD), ("issuer", Blob), ("serial", Blob)]

    crypt.CryptQueryObject.argtypes = [
        wintypes.DWORD, ctypes.c_wchar_p, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD,
        ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p]
    crypt.CryptMsgGetParam.argtypes = [ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD,
                                       ctypes.c_void_p, ctypes.POINTER(wintypes.DWORD)]
    crypt.CertFindCertificateInStore.argtypes = [
        ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD,
        ctypes.c_void_p, ctypes.c_void_p]
    crypt.CertFindCertificateInStore.restype = ctypes.c_void_p
    crypt.CertGetNameStringW.argtypes = [ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD,
                                         ctypes.c_void_p, ctypes.c_wchar_p, wintypes.DWORD]
    crypt.CertFreeCertificateContext.argtypes = [ctypes.c_void_p]
    crypt.CryptMsgClose.argtypes = [ctypes.c_void_p]
    crypt.CertCloseStore.argtypes = [ctypes.c_void_p, wintypes.DWORD]

    store, message, certificate = ctypes.c_void_p(), ctypes.c_void_p(), None
    # A file with its signature inside, in binary form.
    if not crypt.CryptQueryObject(1, path, 0x400, 2, 0, None, None, None,
                                  ctypes.byref(store), ctypes.byref(message), None):
        return ""
    try:
        size = wintypes.DWORD()
        if not crypt.CryptMsgGetParam(message, 6, 0, None, ctypes.byref(size)):
            return ""
        raw = ctypes.create_string_buffer(size.value)
        if not crypt.CryptMsgGetParam(message, 6, 0, raw, ctypes.byref(size)):
            return ""
        signer = SignerInfo.from_buffer(raw)
        wanted = CertInfo(issuer=signer.issuer, serial=signer.serial)
        certificate = crypt.CertFindCertificateInStore(      # CERT_FIND_SUBJECT_CERT
            store, 0x10001, 0, 0xB0000, ctypes.byref(wanted), None)
        if not certificate:
            return ""
        name = ctypes.create_unicode_buffer(256)
        crypt.CertGetNameStringW(certificate, 4, 0, None, name, 256)
        return name.value
    finally:
        if certificate:
            crypt.CertFreeCertificateContext(certificate)
        crypt.CryptMsgClose(message)
        crypt.CertCloseStore(store, 0)


def still_installed(path: str, command: str) -> bool:
    """False once what recognise() found has done its work."""
    code = _PRODUCT_CODE.search(command)
    if code and "msiexec" in command.lower():
        # The package stays where it was kept. Windows knows if it is installed.
        return ctypes.windll.msi.MsiQueryProductStateW(ctypes.c_wchar_p(code.group())) == 5
    try:
        os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        return False
    except (OSError, ValueError):
        pass
    return True


def needs_administrator(folder: str) -> bool:
    """True where only an administrator may remove files. Elsewhere Windows still
    asks, if the uninstaller itself requires it."""
    place = _norm(folder)[2:]
    return place.startswith(("/program files/", "/program files (x86)/", "/programdata/"))


# ── is there something of the user's in there? ────────────────────

_USER_FOLDERS = frozenset({
    "project", "projects", "my projects", "workspace", "workspaces", "documents",
    "my documents", "my files", "save", "saves", "saved", "saved games", "savegames",
    "backup", "backups", "export", "exports", "output", "outputs", "recordings",
    "screenshots", "downloads", "userdata", "user data", "user_data", "notes"})
_USER_FILES = (".docx", ".doc", ".xlsx", ".xls", ".pptx", ".odt", ".ods", ".psd", ".blend",
               ".kdbx", ".sav", ".pst", ".dwg", ".prproj", ".aep")
_LOOK = 5000        # entries; a hint for a question, not a search


def user_data_in(folder: str, most: int = 4) -> list[str]:
    """What in a program's folder looks like the user's own, by name.

    Two levels deep and only so many entries: it runs when the button is
    pressed. An empty list proves nothing, and nothing is decided by it.
    """
    found: list[str] = []
    queue, seen = [(folder, "")], 0
    while queue:
        place, prefix = queue.pop(0)
        try:
            with os.scandir(place) as entries:
                for entry in entries:
                    seen += 1
                    if seen > _LOOK or len(found) >= most:
                        return found
                    name = prefix + entry.name
                    if not entry.is_dir(follow_symlinks=False):
                        if entry.name.lower().endswith(_USER_FILES):
                            found.append(name)
                    elif entry.name.lower() in _USER_FOLDERS and _has_entries(entry.path):
                        found.append(name)
                    elif not prefix and not entry.is_junction():
                        queue.append((entry.path, entry.name + "\\"))
        except OSError:
            continue
    return found


def _has_entries(folder: str) -> bool:
    try:
        with os.scandir(folder) as entries:
            return next(entries, None) is not None
    except OSError:
        return True             # it cannot be told, so it is mentioned
