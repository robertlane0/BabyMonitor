from __future__ import annotations

import json
from pathlib import Path

from baby_monitor.config import (
    ConfigManager,
    default_config,
    validate_config,
)


def test_defaults_are_created_on_first_use(tmp_path):
    path = tmp_path / "nested" / "config.json"
    manager = ConfigManager(path)
    assert path.exists()
    data = json.loads(path.read_text())
    assert data["capture"]["interval_seconds"] == 30
    assert data["capture"]["halt_after_no_text_minutes"] == 0
    assert data["capture"]["region"] == {"x": 0, "y": 0, "width": 0, "height": 0}
    assert data["storage"]["save_screenshots"] is False
    assert data["ui"]["minimize_to_tray"] is True
    assert manager.get("capture.mode") == "FULLSCREEN"


def test_invalid_json_falls_back_to_defaults(tmp_path):
    path = tmp_path / "config.json"
    path.write_text("{not json")
    manager = ConfigManager(path)
    assert manager.get("capture.interval_seconds") == 30
    assert manager.get("ocr.language") == "eng"


def test_unknown_keys_are_removed_and_values_clamped(tmp_path):
    path = tmp_path / "config.json"
    path.write_text(
        json.dumps(
            {
                "capture": {
                    "interval_seconds": 0,
                    "mode": "BOGUS",
                    "halt_after_no_text_minutes": -5,
                    "region": {"x": -10, "y": 20, "width": 300, "height": -5},
                    "ignore_own_window": "false",
                    "unknown": True,
                },
                "ocr": {
                    "min_confidence": 500,
                    "min_alnum_chars": -3,
                    "upscale_factor": 99,
                    "psm_mode": 99,
                },
                "storage": {
                    "image_format": "GIF",
                    "webp_quality": 1000,
                },
                "unknown_section": {"a": 1},
            }
        )
    )
    manager = ConfigManager(path)
    assert manager.get("capture.interval_seconds") == 2
    assert manager.get("capture.mode") == "FULLSCREEN"
    assert manager.get("capture.halt_after_no_text_minutes") == 0
    assert manager.get("capture.region") == {"x": 0, "y": 20, "width": 300, "height": 0}
    assert manager.get("capture.ignore_own_window") is False
    assert "unknown" not in manager.get("capture")
    assert manager.get("ocr.min_confidence") == 100
    assert manager.get("ocr.min_alnum_chars") == 1
    assert manager.get("ocr.upscale_factor") == 8.0
    assert manager.get("ocr.psm_mode") == 3
    assert manager.get("storage.image_format") == "webp"
    assert manager.get("storage.webp_quality") == 100
    assert "unknown_section" not in manager.snapshot()


def test_set_validates_and_persists_atomically(tmp_path):
    path = tmp_path / "config.json"
    manager = ConfigManager(path)
    manager.set("capture.interval_seconds", 1)
    assert manager.get("capture.interval_seconds") == 2
    manager.set("capture.interval_seconds", 120)
    reloaded = ConfigManager(path)
    assert reloaded.get("capture.interval_seconds") == 120
    assert not list(tmp_path.glob("*.tmp"))


def test_paths_are_expanded(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    manager = ConfigManager(tmp_path / "config.json")
    manager.set("storage.archive_directory", "~/screens")
    assert manager.archive_directory() == tmp_path / "screens"


def test_region_mode_and_bbox_round_trip(tmp_path):
    manager = ConfigManager(tmp_path / "config.json")
    manager.update_section(
        "capture",
        {
            "mode": "REGION",
            "halt_after_no_text_minutes": 45,
            "region": {"x": 120, "y": 80, "width": 640, "height": 480},
        },
    )
    reloaded = ConfigManager(tmp_path / "config.json")
    assert reloaded.get("capture.mode") == "REGION"
    assert reloaded.get("capture.halt_after_no_text_minutes") == 45
    assert reloaded.get("capture.region") == {
        "x": 120,
        "y": 80,
        "width": 640,
        "height": 480,
    }


def test_validate_default_round_trip():
    data = default_config()
    assert validate_config(data) == data
    assert Path(validate_config(data)["storage"]["database_path"]).is_absolute()


def test_no_text_timeout_is_clamped_to_supported_range(tmp_path):
    from baby_monitor.config import MAX_NO_TEXT_MINUTES

    manager = ConfigManager(tmp_path / "config.json")
    manager.set("capture.halt_after_no_text_minutes", MAX_NO_TEXT_MINUTES + 1)
    assert manager.get("capture.halt_after_no_text_minutes") == MAX_NO_TEXT_MINUTES
    manager.set("capture.halt_after_no_text_minutes", -1)
    assert manager.get("capture.halt_after_no_text_minutes") == 0
