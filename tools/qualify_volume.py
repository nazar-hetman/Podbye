"""Real cleanups through Podbye's own code on a small test disk.

    python tools/qualify_volume.py X:\\ NTFS --json result.json

Started by tools/qualify_volumes.ps1, which creates the disk and removes it.
Everything here really deletes, so it runs only on a volume labelled PODBYETEST
that is smaller than 8 GB, and only inside one folder it makes there.

Each check prints what was promised, what happened, and ok or DIFFERENT. A
DIFFERENT line is a finding about that file system, not a crash of this script.
"known" is a limit that Podbye's confirmation names for that file system.
The disk's own Recycle Bin settings are set for the checks and removed after.
"""
from __future__ import annotations

import argparse
import faulthandler
import json
import os
import shutil
import sys
import tempfile
import time

LABEL = "PODBYETEST"
MB = 1024 * 1024
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))


def volume(root):
    import win32api
    name, _serial, _length, flags, system = win32api.GetVolumeInformation(root)
    return name, system.upper(), flags


def refuse_other_disks(root, expected):
    label, system, _flags = volume(root)
    size = shutil.disk_usage(root).total
    if label != LABEL or size > 8 * 1024 * MB or root[:2].upper() == os.environ["SystemDrive"].upper():
        sys.exit(f"{root} is not a test disk (label {label!r}, {size // MB} MB). Nothing was touched.")
    if system != expected.upper():
        sys.exit(f"{root} is {system}, not {expected}. Nothing was touched.")


class Checks:
    def __init__(self):
        self.rows = []

    def add(self, name, promised, happened, ok=None, known=False):
        """*known*: a limit Podbye tells the user about before they confirm."""
        ok = promised == happened if ok is None else ok
        known = known and not ok
        self.rows.append({"check": name, "promised": str(promised),
                          "happened": str(happened), "ok": bool(ok), "known": known})
        print(f"  {'ok       ' if ok else 'known    ' if known else 'DIFFERENT'} {name}: promised {promised}, happened {happened}",
              flush=True)


class Policy:
    """This volume's Recycle Bin settings, as its Properties dialog writes them."""

    def __init__(self, root):
        from app.services import recycle_bin
        self._key = recycle_bin._BITBUCKET + "\\" + recycle_bin._volume_guid(root)

    def set(self, *, off=False, max_mb=1024):
        import winreg
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, self._key) as key:
            winreg.SetValueEx(key, "NukeOnDelete", 0, winreg.REG_DWORD, int(off))
            winreg.SetValueEx(key, "MaxCapacity", 0, winreg.REG_DWORD, max_mb)

    def forget(self):
        import winreg
        try:
            winreg.DeleteKey(winreg.HKEY_CURRENT_USER, self._key)
        except FileNotFoundError:
            pass


def scan(folder):
    from app.services.scanner import ScanWorker
    found = []
    worker = ScanWorker(folder)
    worker.batch_ready.connect(found.extend)
    worker.run()
    return found


def clean(paths, found, *, scopes=None, between=None, capture=None):
    """Approve *paths* against the scan, then clean them. Returns the result."""
    from app.services import cleanup_engine as engine
    capture = capture or engine.capture_cleanup_scope(paths, observations=found)
    if between:
        between()
    results = []
    worker = engine.CleanupWorker(list(paths), approved_scope=capture, selection_scopes=scopes)
    worker.finished.connect(results.append)
    worker.run()
    return capture, results[0]


def for_good(result, *, between=None):
    from app.services import cleanup_engine as engine
    results = []
    worker = engine.CleanupWorker.for_permanent_retry(result.permanent_candidates)
    if between:
        between()
    worker.finished.connect(results.append)
    worker.run()
    return results[0]


def settled(root):
    """Free bytes once earlier deletions are counted. ReFS returns their space
    seconds later, which would be credited to the next check."""
    if volume(root)[1] == "REFS":
        since, last = time.time(), free(root)
        for _ in range(150):
            time.sleep(1)
            if (now := free(root)) != last:
                since, last = time.time(), now
            elif time.time() - since > 40:
                break
    return free(root)


def gained(root, before, expected):
    """Bytes the disk got back, and the seconds it took. ReFS returns them late."""
    started = time.time()
    while free(root) - before < expected - MB and time.time() - started < 90:
        time.sleep(1)
    return free(root) - before, time.time() - started


def free(root):
    """Free bytes, once the volume has settled."""
    last = -1
    for _ in range(40):
        now = shutil.disk_usage(root).free
        if now == last:
            return now
        last = now
        time.sleep(0.25)
    return last


def write(path, size=0, data=None):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as handle:
        handle.write(os.urandom(size) if data is None else data)
        handle.flush()
        os.fsync(handle.fileno())
    return path


def about(freed, promised, slack=MB):
    """*slack*: what the file system writes for itself meanwhile."""
    return abs(freed - promised) <= slack


def run(root, checks):
    from app.services import recycle_bin
    from app.services.duplicate_detector import DuplicateDetector

    # No time of last change: an edit that restores the file's date is invisible.
    quiet = recycle_bin.quiet_edit_note([root]) != ""

    base = os.path.join(root, "Podbye — тест")
    policy = Policy(root)
    # ReFS writes its own records anew elsewhere, which moves the figure by 1-2 MB.
    slack = 4 * MB if volume(root)[1] == "REFS" else MB

    def folder(name):
        path = os.path.join(base, name)
        os.makedirs(path)
        return path

    def in_bin():
        return recycle_bin.recycle_bin_status(root)

    def empty():
        recycle_bin.empty_recycle_bin(root)
        return in_bin()

    print(f"{root} drive type {recycle_bin.drive_kind(root)}, "
          f"refusal {recycle_bin.filesystem_refusal(root)!r}")
    checks.add("a local disk with a file system Podbye accepts", "", recycle_bin.filesystem_refusal(root))

    # ── a disk Windows has never recycled on ──
    policy.forget()
    here = folder("new disk")
    path = write(os.path.join(here, "a.bin"), MB)
    _, result = clean([path], scan(here))
    checks.add("no Recycle Bin settings yet: refused and kept", ("policy_unknown", True),
               (result.skipped_not_recyclable.get(path), os.path.exists(path)))
    policy.set()

    # ── one file, and the space ──
    empty()
    here = folder("фото ünï")
    chosen, sibling = (write(os.path.join(here, name), 20 * MB) for name in ("фото.bin", "stays.bin"))
    original = open(chosen, "rb").read()
    capture, result = clean([chosen], scan(here))
    checks.add("one file is approved", (1, 20 * MB), (capture.file_count, capture.file_bytes))
    checks.add("it is recycled and confirmed", ([chosen], 20 * MB),
               (result.succeeded, result.total_bytes_freed))
    if result.errors_by_path:
        print("   ", result.errors_by_path)
    checks.add("the original is gone, its neighbour stays", (False, True),
               (os.path.exists(chosen), os.path.exists(sibling)))
    size, count = in_bin()
    checks.add("Windows counts it in this disk's bin", (1, True), (count, about(size, 20 * MB)))
    recycled = [os.path.join(where, name) for where, _, names in os.walk(os.path.join(root, "$RECYCLE.BIN"))
                for name in names if name.startswith("$R")]
    checks.add("the recycled bytes are the original ones", True,
               len(recycled) == 1 and open(recycled[0], "rb").read() == original)
    before = settled(root)
    empty()
    space, took = gained(root, before, 20 * MB)
    checks.add("emptying the bin gives the promised space", "20 MB", f"{space / MB:.1f} MB in {took:.0f} s",
               about(space, 20 * MB, slack))

    # ── a folder ──
    here = folder("folder")
    target = os.path.join(here, "cache")
    for index in range(12):
        write(os.path.join(target, "sub" * (index % 3), f"файл {index}.bin"), MB + index)
    write(os.path.join(target, "empty.bin"), 0)
    promised = sum(MB + index for index in range(12))
    capture, result = clean([target], scan(here))
    checks.add("every file of a folder is recycled", (13, promised),
               (len(result.succeeded), result.total_bytes_freed))
    if result.errors_by_path:
        print("   ", list(result.errors_by_path.items())[:3])
    checks.add("no file of it is left", 0, sum(len(names) for _, _, names in os.walk(target)))
    empty()

    # ── still the same file? ──
    def replaced(path, keep_time):
        info = os.stat(path)
        write(path + ".new", info.st_size)
        if keep_time:
            os.utime(path + ".new", ns=(info.st_atime_ns, info.st_mtime_ns))
        os.replace(path + ".new", path)

    def edited(path, keep_time):
        info = os.stat(path)
        with open(path, "r+b") as handle:
            handle.write(b"edited")
        if keep_time:
            os.utime(path, ns=(info.st_atime_ns, info.st_mtime_ns))

    for what, change in (("replaced", replaced), ("edited", edited)):
        for keep_time in (False, True):
            for when in ("after the scan", "after approval"):
                label = f"{what}{' with its old date' if keep_time else ''}, {when}"
                here = folder(label)
                path = write(os.path.join(here, "a.bin"), MB)
                time.sleep(2.1)         # FAT keeps times to two seconds
                found = scan(here)
                if when == "after the scan":
                    change(path, keep_time)
                    _, result = clean([path], found)
                else:
                    _, result = clean([path], found, between=lambda: change(path, keep_time))
                checks.add(f"a file {label}, is left alone", True,
                           os.path.exists(path) and not result.succeeded,
                           known=quiet and change is edited and keep_time)

    here = folder("held open")
    path = write(os.path.join(here, "a.bin"), MB)
    found = scan(here)
    import win32file
    handle = win32file.CreateFile(path, 0x80000000, 1, None, 3, 0, None)
    try:
        _, result = clean([path], found)
    finally:
        handle.Close()
    checks.add("a file in use stays and is not counted", (True, 0),
               (os.path.exists(path), result.total_bytes_freed))
    empty()

    # ── for good ──
    policy.set(off=True)
    here = folder("for good")
    target = os.path.join(here, "big")
    for index in range(4):
        write(os.path.join(target, "a", f"{index}.bin"), 5 * MB)
    _, result = clean([target], scan(here))
    checks.add("with the bin off nothing goes, and deletion for good is offered apart",
               ("bin_disabled", 4, [target]),
               (result.skipped_not_recyclable.get(target), sum(len(n) for _, _, n in os.walk(target)),
                list(result.permanent_candidates)))
    before = settled(root)
    final = for_good(result)
    checks.add("after that approval the folder is deleted", (False, 20 * MB),
               (os.path.exists(target), final.total_bytes_freed))
    if final.errors_by_path:
        print("   ", final.errors_by_path)
    space, took = gained(root, before, 20 * MB)
    checks.add("the disk gains the promised space", "20 MB", f"{space / MB:.1f} MB in {took:.0f} s",
               about(space, 20 * MB, slack))
    checks.add("nothing of it went to the bin", 0, in_bin()[1])
    for what, change in (("replaced", replaced), ("edited", edited)):
        for keep_time in (False, True):
            label = f"{what}{' with its old date' if keep_time else ''}"
            here = folder(f"for good, {label}")
            path = write(os.path.join(here, "a.bin"), MB)
            time.sleep(2.1)
            _, result = clean([path], scan(here))
            final = for_good(result, between=lambda: change(path, keep_time))
            checks.add(f"a file {label} after approval is not deleted for good", True,
                       os.path.exists(path) and not final.succeeded,
                       known=quiet and change is edited and keep_time)

    policy.set(max_mb=10)
    here = folder("too large")
    path = write(os.path.join(here, "a.bin"), 12 * MB)
    _, result = clean([path], scan(here))
    checks.add("larger than the bin: kept, deletion for good offered apart", ("too_large", True, [path]),
               (result.skipped_not_recyclable.get(path), os.path.exists(path),
                list(result.permanent_candidates)))
    policy.set()

    # ── another name of the same file ──
    policy.set(off=True)
    here = folder("second name")
    path = write(os.path.join(here, "a.bin"), 20 * MB)
    try:
        os.link(path, os.path.join(here, "b.bin"))
    except OSError:
        print("  (this file system has no second names for a file)")
    else:
        _, result = clean([path], scan(here))
        before = settled(root)
        final = for_good(result)
        space = settled(root) - before
        checks.add("deleting one of a file's two names frees and reports nothing", "0 MB, 0 MB",
                   f"{space / MB:.0f} MB, {final.total_bytes_freed / MB:.0f} MB",
                   abs(space) < slack and final.total_bytes_freed == 0)
    policy.set()

    # ── duplicates ──
    def copies(name):
        here = folder(name)
        data = os.urandom(8 * MB)
        for index, copy in enumerate(("old.bin", "new.bin")):
            write(os.path.join(here, copy), data=data)
            stamp = time.time() - 86_400 * (30 - index * 10)
            os.utime(os.path.join(here, copy), (stamp, stamp))
        write(os.path.join(here, "other.bin"), 8 * MB)
        found = scan(here)
        results = []
        worker = DuplicateDetector([f for f in found if not f.is_dir], threshold_mb=0, mode="all")
        worker.finished_with.connect(results.append)
        worker.run()
        return here, found, [group.to_dict() for group in results[0].groups]

    here, found, groups = copies("duplicates")
    old, new = (os.path.join(here, name) for name in ("old.bin", "new.bin"))
    extras = [os.path.normpath(p) for group in groups for p in group["removable_duplicate_paths"]]
    checks.add("the two copies are found, the newest is kept", [old], extras)
    _, result = clean(extras, found, scopes=groups)
    checks.add("only the extra copy is recycled", (False, True, 8 * MB),
               (os.path.exists(old), os.path.exists(new), result.total_bytes_freed))
    if result.errors_by_path:
        print("   ", result.errors_by_path)

    here, found, groups = copies("duplicates, kept copy edited")
    old, new = (os.path.join(here, name) for name in ("old.bin", "new.bin"))
    _, result = clean([old], found, scopes=groups, between=lambda: edited(new, True))
    checks.add("the extra copy stays when the kept one no longer matches", (True, True),
               (os.path.exists(old), os.path.exists(new)))
    empty()
    policy.forget()
    shutil.rmtree(base)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("root")
    parser.add_argument("filesystem")
    parser.add_argument("--json")
    args = parser.parse_args()
    root = args.root[:2] + "\\"
    refuse_other_disks(root, args.filesystem)
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    # A step that never ends says where it stands, and the disks are still removed.
    faulthandler.dump_traceback_later(900, exit=True, file=sys.stdout)
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    # Never the user's settings, Keep list or History.
    profile = tempfile.mkdtemp(prefix="podbye-qualify-")
    os.environ["APPDATA"] = os.environ["LOCALAPPDATA"] = profile
    from PySide6.QtCore import QCoreApplication
    _app = QCoreApplication([])
    checks = Checks()
    error = ""
    try:
        run(root, checks)
    except Exception as exc:
        import traceback
        traceback.print_exc()
        error = f"{type(exc).__name__}: {exc}"
    finally:
        Policy(root).forget()
        shutil.rmtree(profile, ignore_errors=True)
    if args.json:
        with open(args.json, "w", encoding="utf-8") as handle:
            json.dump({"filesystem": args.filesystem, "windows": sys.getwindowsversion().build,
                       "error": error, "checks": checks.rows}, handle, ensure_ascii=False, indent=1)
    different = [row["check"] for row in checks.rows if not row["ok"] and not row["known"]]
    print(f"{args.filesystem} summary: {sum(row['ok'] for row in checks.rows)} ok, "
          f"{sum(row['known'] for row in checks.rows)} known limits, {len(different)} different"
          + (f", stopped by {error}" if error else ""))
    return 1 if error or different else 0


if __name__ == "__main__":
    sys.exit(main())
