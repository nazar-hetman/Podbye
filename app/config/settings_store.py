"""Persistent settings store — %APPDATA%\\Podbye\\config.json.

Simple JSON-based config with defaults. Loads at startup, saves on change.
No cloud, no telemetry.
"""
from __future__ import annotations

import json
import ntpath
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
    # long background/overnight runs.
    "ai_findings_enabled": False,
    "ai_startups_enabled": True,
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

    # Paths the user marked Keep — never selected, never deleted. Listed here
    # because load() only restores keys it knows about, so a setting missing
    # from this table is written to config.json and then read back as absent.
    # See app/services/keep_list.py.
    "kept_paths": [],
    "cleanup_settings_version": 1,
    "sync_roots": [],
    "cleanup_disabled_actions": [],
    "cleanup_disabled_profiles": [],
}

_ACTION_IDS = frozenset({"recycle", "permanent_retry", "empty_bin"})
_PROFILE_IDS = frozenset({"temp_file", "dep_nuget", "dep_node", "dep_venv",
                          "duplicates", "browser_cache", "crash_dumps", "gpu_cache", "project_cache"})
_SAFETY_KEYS = ("kept_paths", "sync_roots", "cleanup_disabled_actions",
                "cleanup_disabled_profiles", "cleanup_settings_version")


def _absolute_path(value) -> bool:
    if not isinstance(value, str) or not value or value.strip() != value or "\0" in value:
        return False
    drive, tail = ntpath.splitdrive(value.replace("/", "\\"))
    if not drive:
        return os.name != "nt" and value.startswith("/")
    if any(ch in tail for ch in '*?:"<>|'):
        return False
    if drive.startswith("\\\\"):
        return len(drive.split("\\")) >= 4 and not drive.startswith("\\\\.\\")
    return drive[0].isalpha() and ntpath.isabs(value)


def _safety_issues(raw: dict) -> tuple[str, ...]:
    """Validate original data before filtering invalid entries for display.

    Beta settings predate all the safety fields except kept_paths. A partially
    written *new* file must never look like a fresh install.
    """
    if not any(k in raw for k in _SAFETY_KEYS[1:]):
        raw = {**_fresh_defaults(), **raw}
    issues = []
    version = raw.get("cleanup_settings_version")
    if type(version) is not int or version != 1:
        issues.append("disabled")
    for key, valid in (("kept_paths", _absolute_path),
                       ("cleanup_disabled_actions", _ACTION_IDS.__contains__),
                       ("cleanup_disabled_profiles", _PROFILE_IDS.__contains__),
                       ("sync_roots", _absolute_path)):
        values = raw.get(key)
        if not isinstance(values, list) or any(not isinstance(v, str) or not valid(v)
                                              for v in values):
            issues.append("sync_unknown" if key == "sync_roots" else "disabled")
    return tuple(dict.fromkeys(issues))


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
    if key in ("kept_paths", "sync_roots") and isinstance(value, list):
        return [path for path in value if _absolute_path(path)]
    valid = type(value) is type(default)
    if key == "ai_timeout" and valid:
        valid = 60 <= value <= 300
    elif key == "ai_max_concurrent" and valid:
        valid = 1 <= value <= 8
    choices = {
        "ai_endpoint_mode": ("local", "server"),
        "close_behavior": ("ask", "background", "quit"),
        "theme": ("forest", "amber", "mono", "paper"),
    }
    if valid and key in choices:
        valid = value in choices[key]
    if valid:
        return value
    logging.getLogger(__name__).warning("Invalid setting %s; using its default", key)
    return list(default) if isinstance(default, list) else default


class SettingsStore:
    """Singleton-style settings manager. Load/save from config.json."""

    def __init__(self):
        self._data: dict = _fresh_defaults()
        self._path = _config_path()
        self._last_save_error = ""
        self._save_lock = threading.RLock()
        self._load_issues = ()
        self._disk_policy = None
        self._known_file = False
        self.load()

    def _read_policy(self):
        """Read only trusted preferences. Distinguish an absent file from lost settings."""
        try:
            with self._path.open("r", encoding="utf-8") as f:
                self._known_file = True
                saved = json.load(f)
        except FileNotFoundError:
            if not self._known_file:
                return {}, None, ()
        except (OSError, ValueError, RecursionError):
            self._known_file = True
        else:
            if isinstance(saved, dict):
                policy = {k: saved.get(k, _DEFAULTS[k]) for k in _SAFETY_KEYS}
                return saved, policy, _safety_issues(saved)
        return {}, None, ("disabled", "sync_unknown")

    def load(self):
        with self._save_lock:
            saved, policy, self._load_issues = self._read_policy()
            if policy is not None:
                self._disk_policy = policy
            self._data = _fresh_defaults()
            for key in _DEFAULTS:
                if key in saved:
                    self._data[key] = _validated_setting(key, saved[key])

    def _check_policy(self) -> tuple[str, ...]:
        if self._load_issues:
            return self._load_issues
        _, policy, issues = self._read_policy()
        if issues:
            return issues
        if policy != self._disk_policy:
            return ("disabled",)
        return _safety_issues(self._data)

    def cleanup_issues(self) -> tuple[str, ...]:
        """Never trust a stale settings snapshot while a cleanup is in flight."""
        with self._save_lock:
            issues = self._check_policy()
            if issues:
                return issues
            # Pending edits cannot authorize an operation before a durable save.
            baseline = self._disk_policy or _DEFAULTS
            if self._last_save_error or any(self._data[k] != baseline[k] for k in _SAFETY_KEYS):
                return ("disabled",)
            return ()

    def save(self) -> bool:
        """Persist current settings to disk and report whether it succeeded.

        Settings apply immediately in memory, but that is not a substitute for
        durable storage.  Callers that have a UI can now tell the user when a
        permissions, disk, or file-system error means the choice will be lost
        on the next launch.
        """
        with self._save_lock:
            if self._check_policy():
                self._last_save_error = "Cleanup settings could not be verified."
                return False
            temporary = None
            try:
                self._path.parent.mkdir(parents=True, exist_ok=True)
                with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8",
                        dir=self._path.parent, prefix="config-", suffix=".tmp",
                        delete=False) as f:
                    temporary = f.name
                    json.dump(self._data, f, indent=2)
                    f.flush()
                    os.fsync(f.fileno())
                os.replace(temporary, self._path)
                self._known_file = True
                self._disk_policy = {k: self.get(k) for k in _SAFETY_KEYS}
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
            previous = self.get(key)
            self.set(key, value)
            if self.save():
                return True
            if key in _SAFETY_KEYS:
                self.set(key, previous)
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
        """
        with self._save_lock:
            retained = {k: self.get(k) for k in _SAFETY_KEYS}
            self._data = {**_fresh_defaults(), **retained}
            return self.save()
