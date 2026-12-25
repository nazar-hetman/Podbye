"""Persistent settings store — %APPDATA%\\Podbye\\config.json.

Simple JSON-based config with defaults. Loads at startup, saves on change.
No cloud, no telemetry.
"""
from __future__ import annotations

import json
import os
import tempfile
import threading
import logging
from pathlib import Path
from typing import Any


def _config_dir() -> Path:
    """Return the Podbye config directory path."""
    appdata = os.environ.get("APPDATA", "")
    if appdata:
        return Path(appdata) / "Podbye"
    # Fallback for non-Windows
    return Path.home() / ".config" / "podbye"


def _config_path() -> Path:
    return _config_dir() / "config.json"


# ── Default settings ─────────────────────────────────────────────

_DEFAULTS = {
    # AI settings
    # ai_endpoint is the ACTIVE endpoint every AI call uses. ai_endpoint_mode
    # picks where it comes from: "local" (the built-in loopback address) or
    # "server" (a custom LAN address). ai_server_endpoint remembers the custom
    # address separately, so toggling back to Local never discards what the
    # user typed.
    "ai_endpoint": "http://127.0.0.1:11434",
    "ai_endpoint_mode": "local",
    "ai_server_endpoint": "",
    "ai_model": "",
    "ai_tone": "Neutral",
    "ai_length": "Standard",
    # Bulk AI is OFF by default: a scan can produce hundreds of entities and
    # explaining them all at once chokes a local model. Per-item "Ask AI" still
    # works (explain_item bypasses this toggle), and this can be switched on for
    # long background/overnight runs. Startups waits to be asked as well: opening
    # that screen should not start a model on its own.
    "ai_findings_enabled": False,
    "ai_startups_enabled": False,
    "ai_explain_risky_only": False,
    "ai_timeout": 180,
    "ai_max_concurrent": 3,
    "ai_explanation_language": "English",

    # Appearance
    "theme": "forest",

    # Language
    "ui_language": "English",

    # Window close behavior when background work (scan / cleanup / AI) is
    # running. One of:
    #   "ask"        — prompt with the close dialog (default)
    #   "background" — always minimize to the tray and keep working
    #   "quit"       — always stop the work and exit
    "close_behavior": "ask",

    # Scan behavior
    "confirm_risky_cleanup": True,
    # Permit other volumes where reachable without a link or junction.
    # Links/junctions remain skipped regardless of this preference.
    "scan_cross_volumes": False,
    # Which drives a scan compares for duplicates: "fast" leaves out the slow
    # ones (drives.slow_kind), "all" reads them too, "off" compares nothing.
    # A drive asked for by hand afterwards is read whatever this says.
    "duplicate_drives": "fast",

    # Paths the user marked Keep — never selected, never deleted. Listed here
    # because load() only restores keys it knows about, so a setting missing
    # from this table is written to config.json and then read back as absent.
    # See app/services/keep_list.py.
    "kept_paths": [],
}


def _fresh_defaults() -> dict:
    """A copy of the defaults that shares no mutable value with the table.

    ``dict(_DEFAULTS)`` is shallow, so every store would hand out the *same*
    list object for kept_paths and one instance mutating it would change them
    all.
    """
    return {k: (list(v) if isinstance(v, list) else v)
            for k, v in _DEFAULTS.items()}


def _validated_setting(key: str, value):
    default = _DEFAULTS[key]
    if key == "kept_paths" and isinstance(value, list):
        return [path for path in value if isinstance(path, str) and path.strip()]
    valid = type(value) is type(default)
    if key == "ai_timeout" and valid:
        valid = 60 <= value <= 300
    elif key == "ai_max_concurrent" and valid:
        valid = 1 <= value <= 8
    choices = {
        "ai_endpoint_mode": ("local", "server"),
        "close_behavior": ("ask", "background", "quit"),
        "theme": ("forest", "amber", "mono", "paper"),
        "duplicate_drives": ("fast", "all", "off"),
    }
    if valid and key in choices:
        valid = value in choices[key]
    if valid:
        return value
    logging.getLogger(__name__).warning("Invalid setting %s; using its default", key)
    return list(default) if isinstance(default, list) else default


def _unique_keys(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("Duplicate settings key")
    return obj


def _valid_cleanup_settings(data):
    kept = data.get("kept_paths", [])
    return (type(data.get("confirm_risky_cleanup", True)) is bool
            and isinstance(kept, list)
            and all(isinstance(p, str) and "\0" not in p and os.path.isabs(p)
                    and os.path.splitdrive(p)[0] for p in kept))


class SettingsStore:
    """Singleton-style settings manager. Load/save from config.json."""

    def __init__(self):
        self._data: dict = _fresh_defaults()
        self._path = _config_path()
        self._last_save_error = ""
        self._save_lock = threading.RLock()
        self._loaded_bytes = None
        self._saved_keep = ()
        self._valid = False
        self.load()

    def _read_bytes(self):
        try:
            return self._path.read_bytes()
        except FileNotFoundError:
            if self._loaded_bytes is not None:
                raise
            return None  # first launch

    def load(self):
        """Keep usable preferences for display even when cleanup cannot be authorized."""
        with self._save_lock:
            self._valid = False
            try:
                raw = self._read_bytes()
                saved = {} if raw is None else json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_keys)
                if not isinstance(saved, dict):
                    return
                self._loaded_bytes = raw
                self._data = _fresh_defaults()
                for key in _DEFAULTS:
                    if key in saved:
                        self._data[key] = _validated_setting(key, saved[key])
                self._valid = _valid_cleanup_settings(saved)
                self._saved_keep = tuple(self._data["kept_paths"])
            except (ValueError, OSError, RecursionError):
                logging.getLogger(__name__).warning("Cannot verify cleanup settings")

    def _disk_current(self):
        return (self._valid and _valid_cleanup_settings(self._data)
                and self._read_bytes() == self._loaded_bytes)

    def cleanup_settings_current(self):
        """Never treat a lost file or another instance's edits as an empty Keep list."""
        with self._save_lock:
            try:
                return self._disk_current() and tuple(self._data["kept_paths"]) == self._saved_keep
            except OSError:
                return False

    def save(self) -> bool:
        """Persist current settings to disk and report whether it succeeded.

        Settings apply immediately in memory, but that is not a substitute for
        durable storage.  Callers that have a UI can now tell the user when a
        permissions, disk, or file-system error means the choice will be lost
        on the next launch.
        """
        with self._save_lock:
            temporary = None
            try:
                if not self._disk_current():
                    raise ValueError("Settings changed or could not be verified")
                encoded = json.dumps(self._data, indent=2).encode("utf-8")
                self._path.parent.mkdir(parents=True, exist_ok=True)
                with tempfile.NamedTemporaryFile(mode="wb",
                        dir=self._path.parent, prefix="config-", suffix=".tmp",
                        delete=False) as f:
                    temporary = f.name
                    f.write(encoded)
                    f.flush()
                    os.fsync(f.fileno())
                if self._read_bytes() != self._loaded_bytes:
                    raise ValueError("Settings changed during save")
                os.replace(temporary, self._path)
                self._loaded_bytes = encoded
                self._saved_keep = tuple(self._data["kept_paths"])
            except (OSError, TypeError, ValueError) as exc:
                self._last_save_error = str(exc)
                return False
            finally:
                if temporary and os.path.exists(temporary):
                    try:
                        os.unlink(temporary)
                    except OSError:
                        pass
            self._last_save_error = ""
            return True

    def get(self, key: str, default: Any = None) -> Any:
        value = self._data.get(key, default if default is not None else _DEFAULTS.get(key))
        return list(value) if isinstance(value, list) else value

    def set(self, key: str, value: Any):
        with self._save_lock:
            self._data[key] = list(value) if isinstance(value, list) else value

    def set_and_save(self, key: str, value: Any) -> bool:
        """Set a value and immediately persist."""
        with self._save_lock:
            previous = self._data.get(key)
            self.set(key, value)
            if self.save():
                return True
            if key in ("kept_paths", "confirm_risky_cleanup"):
                self._data[key] = previous
            return False

    def all(self) -> dict:
        return {key: self.get(key) for key in self._data}

    @property
    def config_path(self) -> str:
        return str(self._path)

    @property
    def last_save_error(self) -> str:
        """The most recent persistence error, or an empty string."""
        return self._last_save_error

    def reset(self) -> bool:
        """Reset ordinary preferences while retaining durable exclusions.

        Kept paths are a standing cleanup safety instruction, not a cosmetic
        preference.  The Settings confirmation promises they survive a reset,
        and retaining them also prevents a reset from unexpectedly making
        previously excluded data eligible for cleanup.

        All or nothing: when the defaults cannot be saved, the previous values
        stay in effect. A reset that applied in memory but not on disk showed
        the defaults live (English, the default theme) while the old
        preferences stayed saved and came back on the next start.
        """
        with self._save_lock:
            previous = self._data
            kept_paths = list(previous.get("kept_paths", []) or [])
            self._data = _fresh_defaults()
            self._data["kept_paths"] = kept_paths
            if self.save():
                return True
            self._data = previous
            return False
