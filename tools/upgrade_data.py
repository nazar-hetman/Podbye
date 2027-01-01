"""Make, or read back, what a user has in Podbye. For tools/upgrade_check.ps1.

    python upgrade_data.py fill FOLDER          run with the old version's source
    python upgrade_data.py read FOLDER OUT      run with either version's source
    python upgrade_data.py compare BEFORE AFTER

PYTHONPATH decides which version's code runs. "fill" makes the data the way the
program does: settings through its store, a real scan of FOLDER in its window, and
a cleanup record through its session store. It overwrites %APPDATA%\\Podbye, so
it runs only on GitHub's disposable machines.
"""
import json
import os
import sys
import time

SETTINGS = {"theme": "amber", "ui_language": "Ukrainian", "close_behavior": "quit",
            "duplicate_drives": "all", "ai_tone": "Technical", "ai_timeout": 240,
            "ai_endpoint_mode": "server", "ai_server_endpoint": "http://192.168.1.20:11434",
            "confirm_risky_cleanup": False}


def fill(folder):
    if os.environ.get("GITHUB_ACTIONS") != "true":
        sys.exit("Only on a disposable machine: this replaces Podbye's settings.")
    for index in range(3):
        for name, size in (("Kept project", 3), ("node_modules", 2), ("Photos ф", 4), ("old cache", 5)):
            path = os.path.join(folder, name, f"part {index}")
            os.makedirs(path, exist_ok=True)
            with open(os.path.join(path, f"файл {index}.bin"), "wb") as handle:
                handle.write(os.urandom(size * 1024 * 1024))
    from PySide6.QtWidgets import QApplication
    app = QApplication([])
    from app.config.settings_store import SettingsStore
    from app.services import keep_list
    from app.services.cleanup_engine import CleanupResult
    from app.state import session_store
    store = SettingsStore()
    for key, value in SETTINGS.items():
        if not store.set_and_save(key, value):
            sys.exit(f"could not save {key}")
    keep_list.set_store(store)
    for name in ("Kept project", "Photos ф"):
        keep_list.keep(os.path.join(folder, name))
    from app.main import PodbyeWindow
    windows = []        # kept: an old version can crash when a window goes while its threads run
    for number in range(2):
        window = PodbyeWindow()
        windows.append(window)
        window._screens["Analyze"].set_target(folder)
        until = time.time() + 120
        while len(session_store.load_history()) <= number or window._scan_state.is_analysis_active:
            app.processEvents()
            time.sleep(0.01)
            if time.time() > until:
                sys.exit("the scan did not finish")
        for _ in range(100):
            app.processEvents()
            time.sleep(0.01)
    session = session_store.load_history()[0]["session_id"]
    gone = os.path.join(folder, "old cache", "part 0", "файл 0.bin")
    size = os.path.getsize(gone)
    os.remove(gone)
    result = CleanupResult(succeeded=[gone], total_bytes_freed=size, bytes_by_path={gone: size})
    item = {"path": gone, "name": "файл 0.bin", "size_bytes": size, "risk": "Safe",
            "category": "Cache & Temp"}
    if not session_store.save_cleanup_record(session, [item], result, "recycle_bin"):
        sys.exit("could not save the cleanup")
    sys.stdout.flush()
    os._exit(0)         # the window is not closed the way a user would


def read(folder, out):
    from PySide6.QtCore import QCoreApplication
    _app = QCoreApplication([])
    from app.config.settings_store import SettingsStore
    from app.state import session_store as store
    settings = SettingsStore().all()
    scans = []
    for record in store.load_history():
        session = store.load_session_by_id(record["session_id"]) or {}
        scans.append({"id": record["session_id"], "target": record.get("target"),
                      "items": record.get("entities_count") or record.get("findings_count"),
                      "size": record.get("total_size"),
                      "results": sorted((e["path"], e["size_bytes"]) for e in session.get("entities") or ())})
    cleanups = [{"id": record.get("record_id") or record.get("timestamp"),
                 "freed": record.get("total_bytes_freed"), "mode": record.get("mode"),
                 "paths": sorted((store.load_cleanup_detail(record).get("outcomes") or {})
                                 .get("succeeded") or ())}
                for record in store.load_cleanup_records()]
    data = {"settings": settings, "scans": scans, "cleanups": cleanups,
            "last scan": (store.load_session_summary() or {}).get("session_id")}
    with open(out, "w", encoding="utf-8") as handle:
        json.dump(data, handle, ensure_ascii=False, indent=1)


def compare(before, after):
    old, new = (json.load(open(path, encoding="utf-8")) for path in (before, after))
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    lost = []
    for key, value in old["settings"].items():
        if new["settings"].get(key) != value:
            lost.append(f"setting {key}: {value!r} became {new['settings'].get(key)!r}")
    for key, value in SETTINGS.items():
        # beta.8 had no choice of drives for the comparison yet.
        if key in old["settings"] and old["settings"][key] != value:
            lost.append(f"the check itself: {key} was not set")
    if len(old["settings"]["kept_paths"]) != 2 or len(old["scans"]) != 2 \
            or len(old["cleanups"]) != 1 or not all(scan["results"] for scan in old["scans"]):
        lost.append("the check itself: the old version did not hold all the data")
    for name in ("scans", "cleanups", "last scan"):
        if old[name] != new[name]:
            lost.append(f"{name}:\n  before {json.dumps(old[name], ensure_ascii=False)[:1500]}"
                        f"\n  after  {json.dumps(new[name], ensure_ascii=False)[:1500]}")
    print("\n".join(lost) or f"Everything survived: {len(old['settings'])} settings, "
          f"{len(old['settings']['kept_paths'])} Keep marks, {len(old['scans'])} scans with "
          f"{sum(len(s['results']) for s in old['scans'])} results, {len(old['cleanups'])} cleanup.")
    return 1 if lost else 0


if __name__ == "__main__":
    command, *rest = sys.argv[1:]
    sys.exit({"fill": fill, "read": read, "compare": compare}[command](*rest))
