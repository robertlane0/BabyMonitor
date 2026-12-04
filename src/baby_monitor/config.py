"""XDG-compliant configuration loading, validation, and persistence."""

from __future__ import annotations

import copy
import json
import logging
import os
import tempfile
import threading
from pathlib import Path
from typing import Any

from . import __version__
from .region import CaptureRegion

log = logging.getLogger(__name__)

APP_NAME = "BabyMonitor"
APP_DISPLAY_NAME = "BabyMonitor"
CONFIG_FILENAME = "config.json"

MIN_INTERVAL_SECONDS = 2
MAX_INTERVAL_SECONDS = 86_400
MAX_NO_TEXT_MINUTES = 525_600

CAPTURE_MODES = ("FULLSCREEN", "CURRENT_SCREEN", "ACTIVE_WINDOW", "REGION")
SAVE_POLICIES = ("ALL", "ONLY_WITH_TEXT")
IMAGE_FORMATS = ("png", "webp")
OCR_PSM_MODES = tuple(range(0, 14))

CAPTURE_MODE_LABELS = {
    "FULLSCREEN": "Full Desktop",
    "CURRENT_SCREEN": "Current Monitor",
    "ACTIVE_WINDOW": "Active Window",
    "REGION": "Selected Region",
}
SAVE_POLICY_LABELS = {
    "ALL": "All screenshots",
    "ONLY_WITH_TEXT": "Only when text is detected",
}


def xdg_config_home() -> Path:
    """Return the XDG config root."""
    return Path(os.environ.get("XDG_CONFIG_HOME") or (Path.home() / ".config"))


def xdg_data_home() -> Path:
    """Return the XDG data root."""
    return Path(os.environ.get("XDG_DATA_HOME") or (Path.home() / ".local" / "share"))


def xdg_state_home() -> Path:
    """Return the XDG state root."""
    return Path(os.environ.get("XDG_STATE_HOME") or (Path.home() / ".local" / "state"))


def config_path() -> Path:
    """Default path of the JSON configuration file."""
    return xdg_config_home() / APP_NAME / CONFIG_FILENAME


def data_directory() -> Path:
    """Default application data directory."""
    return xdg_data_home() / APP_NAME


def default_database_path() -> Path:
    return data_directory() / "captures.db"


def default_archive_directory() -> Path:
    return data_directory() / "captures"


def expand_path(value: str | os.PathLike[str]) -> Path:
    """Expand ``~`` and environment variables in a configured path."""
    expanded = os.path.expandvars(os.path.expanduser(os.fspath(value)))
    return Path(expanded)


def default_config() -> dict[str, Any]:
    """Return a fresh copy of the documented default configuration."""
    return {
        "capture": {
            "interval_seconds": 30,
            "mode": "FULLSCREEN",
            "halt_after_no_text_minutes": 0,
            "region": {
                "x": 0,
                "y": 0,
                "width": 0,
                "height": 0,
            },
            "autostart_on_launch": False,
            "pause_when_screen_locked": True,
            "skip_duplicate_frames": True,
            "ignore_own_window": True,
        },
        "ocr": {
            "language": "eng",
            "min_confidence": 40,
            "min_alnum_chars": 3,
            "upscale_factor": 1.0,
            "psm_mode": 3,
        },
        "storage": {
            "database_path": str(default_database_path()),
            "save_screenshots": False,
            "save_policy": "ONLY_WITH_TEXT",
            "archive_directory": str(default_archive_directory()),
            "image_format": "webp",
            "webp_quality": 85,
        },
        "ui": {
            "minimize_to_tray": True,
            "start_minimized": False,
        },
    }


def _coerce(value: Any, default: Any) -> Any:
    """Best-effort conversion of a JSON value to the default's type."""
    if isinstance(default, bool):
        if isinstance(value, bool):
            return value
        if isinstance(value, str):
            lowered = value.strip().lower()
            if lowered in {"true", "yes", "on", "1"}:
                return True
            if lowered in {"false", "no", "off", "0"}:
                return False
        if isinstance(value, (int, float)):
            return bool(value)
        return default
    if isinstance(default, int):
        try:
            return int(value)
        except (TypeError, ValueError):
            return default
    if isinstance(default, float):
        try:
            return float(value)
        except (TypeError, ValueError):
            return default
    if isinstance(default, str):
        if value is None:
            return default
        converted = str(value)
        return converted if converted.strip() else default
    return value


def _clamp(value: Any, minimum: Any, maximum: Any) -> Any:
    return max(minimum, min(maximum, value))


def _merge_known(defaults: dict[str, Any], incoming: Any) -> dict[str, Any]:
    """Deep-merge incoming values over defaults, ignoring unknown keys."""
    if not isinstance(incoming, dict):
        incoming = {}
    result: dict[str, Any] = {}
    for section, section_defaults in defaults.items():
        if isinstance(section_defaults, dict):
            result[section] = _merge_known(section_defaults, incoming.get(section, {}))
        else:
            result[section] = _coerce(incoming.get(section), section_defaults)
    return result


def validate_config(raw: Any) -> dict[str, Any]:
    """Normalize arbitrary JSON into a safe, schema-compatible config."""
    cfg = _merge_known(default_config(), raw)

    capture = cfg["capture"]
    capture["interval_seconds"] = _clamp(
        capture["interval_seconds"], MIN_INTERVAL_SECONDS, MAX_INTERVAL_SECONDS
    )
    capture["halt_after_no_text_minutes"] = _clamp(
        capture["halt_after_no_text_minutes"], 0, MAX_NO_TEXT_MINUTES
    )
    if capture["mode"] not in CAPTURE_MODES:
        capture["mode"] = "FULLSCREEN"
    capture["region"] = CaptureRegion.from_mapping(capture.get("region")).to_dict()

    ocr = cfg["ocr"]
    ocr["language"] = (ocr.get("language") or "eng").strip() or "eng"
    ocr["min_confidence"] = _clamp(ocr["min_confidence"], 0, 100)
    ocr["min_alnum_chars"] = _clamp(ocr["min_alnum_chars"], 1, 1000)
    ocr["upscale_factor"] = _clamp(round(ocr["upscale_factor"], 2), 1.0, 8.0)
    if ocr["psm_mode"] not in OCR_PSM_MODES:
        ocr["psm_mode"] = 3

    storage = cfg["storage"]
    if not str(storage.get("database_path", "")).strip():
        storage["database_path"] = str(default_database_path())
    if not str(storage.get("archive_directory", "")).strip():
        storage["archive_directory"] = str(default_archive_directory())
    if storage["save_policy"] not in SAVE_POLICIES:
        storage["save_policy"] = "ONLY_WITH_TEXT"
    storage["image_format"] = str(storage["image_format"]).lower()
    if storage["image_format"] not in IMAGE_FORMATS:
        storage["image_format"] = "webp"
    storage["webp_quality"] = _clamp(storage["webp_quality"], 1, 100)

    ui = cfg["ui"]
    ui["minimize_to_tray"] = bool(ui["minimize_to_tray"])
    ui["start_minimized"] = bool(ui["start_minimized"])
    return cfg


class ConfigManager:
    """Thread-safe wrapper around the JSON configuration file."""

    def __init__(self, path: str | os.PathLike[str] | None = None) -> None:
        self.path = Path(path) if path is not None else config_path()
        self._lock = threading.RLock()
        self._data = default_config()
        self.load()
        if not self.path.exists():
            try:
                self.save()
            except OSError:
                log.exception("Could not create configuration file at %s", self.path)

    def load(self) -> dict[str, Any]:
        """Load and validate the config, falling back to defaults on error."""
        data: Any = {}
        try:
            with self.path.open("r", encoding="utf-8") as handle:
                data = json.load(handle)
        except FileNotFoundError:
            log.info("Configuration file not found; using defaults")
        except (OSError, json.JSONDecodeError) as exc:
            log.warning("Could not read configuration %s: %s", self.path, exc)
        with self._lock:
            self._data = validate_config(data)
            return copy.deepcopy(self._data)

    def snapshot(self) -> dict[str, Any]:
        """Return a deep copy safe to hand to background threads."""
        with self._lock:
            return copy.deepcopy(self._data)

    def get(self, dotted_key: str, default: Any = None) -> Any:
        with self._lock:
            current: Any = self._data
            for part in dotted_key.split("."):
                if not isinstance(current, dict) or part not in current:
                    return default
                current = current[part]
            return copy.deepcopy(current)

    def set(self, dotted_key: str, value: Any, *, save: bool = True) -> None:
        """Set a nested key, validating the complete document afterwards."""
        with self._lock:
            data = copy.deepcopy(self._data)
            current = data
            parts = dotted_key.split(".")
            for part in parts[:-1]:
                child = current.get(part)
                if not isinstance(child, dict):
                    child = {}
                    current[part] = child
                current = child
            current[parts[-1]] = value
            self._data = validate_config(data)
            if save:
                self.save()

    def replace(self, data: dict[str, Any], *, save: bool = True) -> None:
        with self._lock:
            self._data = validate_config(data)
            if save:
                self.save()

    def update_section(self, section: str, values: dict[str, Any], *, save: bool = True) -> None:
        with self._lock:
            data = copy.deepcopy(self._data)
            target = data.setdefault(section, {})
            if not isinstance(target, dict):
                target = {}
                data[section] = target
            target.update(values)
            self._data = validate_config(data)
            if save:
                self.save()

    def save(self) -> None:
        """Atomically persist the configuration as pretty-printed JSON."""
        with self._lock:
            payload = copy.deepcopy(self._data)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, temporary_name = tempfile.mkstemp(
            prefix=f".{self.path.name}.", suffix=".tmp", dir=self.path.parent
        )
        temporary_path = Path(temporary_name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(payload, handle, indent=2, ensure_ascii=False)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary_path, self.path)
        except Exception:
            temporary_path.unlink(missing_ok=True)
            raise

    def resolve_path(self, dotted_key: str) -> Path:
        value = self.get(dotted_key)
        if not isinstance(value, (str, os.PathLike)):
            raise ValueError(f"{dotted_key} is not a path")
        return expand_path(value)

    def database_path(self) -> Path:
        return self.resolve_path("storage.database_path")

    def archive_directory(self) -> Path:
        return self.resolve_path("storage.archive_directory")

    def ensure_directories(self) -> None:
        self.database_path().parent.mkdir(parents=True, exist_ok=True)
        self.archive_directory().mkdir(parents=True, exist_ok=True)

    def app_version(self) -> str:
        return __version__
