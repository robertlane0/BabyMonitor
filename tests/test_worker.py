from __future__ import annotations

import copy
import threading
from pathlib import Path

from PIL import Image

from baby_monitor.capture import CaptureResult
from baby_monitor.config import default_config
from baby_monitor.database import DatabaseManager
from baby_monitor.ocr import OcrResult
from baby_monitor.worker import CaptureController


def test_worker_runs_pipeline_and_cleans_temporary_file(tmp_path):
    config = default_config()
    config["capture"]["interval_seconds"] = 2
    config["capture"]["skip_duplicate_frames"] = False
    config["storage"]["save_screenshots"] = False

    db = DatabaseManager(tmp_path / "captures.db")
    db.initialize()

    results = []
    states = []
    result_event = threading.Event()
    capture_paths: list[Path] = []

    def fake_capture(mode):
        path = tmp_path / f"capture_{len(capture_paths)}.png"
        Image.new("RGB", (120, 40), "white").save(path)
        capture_paths.append(path)
        return CaptureResult(True, path, 5)

    def fake_ocr(image, **kwargs):
        return OcrResult("TEXT_FOUND", True, "Hello capture", 13, 2, 88.0)

    def on_result(outcome):
        results.append(outcome)
        result_event.set()

    controller = CaptureController(
        lambda: copy.deepcopy(config),
        db,
        on_result=on_result,
        on_state=states.append,
        own_window_active=lambda: False,
        screen_lock_checker=lambda: False,
        capture_func=fake_capture,
        ocr_func=fake_ocr,
    )
    controller.start()
    try:
        assert result_event.wait(5), "capture pipeline did not produce a result"
    finally:
        controller.stop()

    assert len(results) == 1
    outcome = results[0]
    assert outcome.record is not None
    assert outcome.record["ocr_status"] == "TEXT_FOUND"
    assert outcome.record["ocr_text"] == "Hello capture"
    assert outcome.record["image_saved"] == 0
    assert db.get_capture(outcome.record["id"]) is not None
    assert capture_paths and not capture_paths[0].exists()
    assert "CAPTURING" in states


def test_worker_records_capture_error(tmp_path):
    config = default_config()
    config["capture"]["interval_seconds"] = 2
    config["capture"]["skip_duplicate_frames"] = False

    db = DatabaseManager(tmp_path / "captures.db")
    db.initialize()
    result_event = threading.Event()
    results = []

    controller = CaptureController(
        lambda: copy.deepcopy(config),
        db,
        on_result=lambda outcome: (results.append(outcome), result_event.set()),
        own_window_active=lambda: False,
        screen_lock_checker=lambda: False,
        capture_func=lambda mode: CaptureResult(False, None, 4, "no portal"),
        ocr_func=lambda *args, **kwargs: None,
    )
    controller.start()
    try:
        assert result_event.wait(5)
    finally:
        controller.stop()

    row = db.query_captures()[0]
    assert row["ocr_status"] == "CAPTURE_ERROR"
    assert row["error_message"] == "no portal"
    assert row["has_text"] == 0


def test_worker_archives_saved_screenshot_and_persists_path(tmp_path):
    config = default_config()
    config["capture"]["interval_seconds"] = 2
    config["capture"]["skip_duplicate_frames"] = False
    config["storage"]["save_screenshots"] = True
    config["storage"]["save_policy"] = "ONLY_WITH_TEXT"
    config["storage"]["archive_directory"] = str(tmp_path / "archive")
    config["storage"]["image_format"] = "png"

    db = DatabaseManager(tmp_path / "captures.db")
    db.initialize()
    event = threading.Event()
    source_paths: list[Path] = []

    def fake_capture(mode):
        path = tmp_path / f"source_{len(source_paths)}.png"
        Image.new("RGB", (60, 30), "white").save(path)
        source_paths.append(path)
        return CaptureResult(True, path, 3)

    controller = CaptureController(
        lambda: copy.deepcopy(config),
        db,
        on_result=lambda outcome: event.set(),
        own_window_active=lambda: False,
        screen_lock_checker=lambda: False,
        capture_func=fake_capture,
        ocr_func=lambda *args, **kwargs: OcrResult(
            "TEXT_FOUND", True, "archived text", 13, 2, 90.0
        ),
    )
    controller.start()
    try:
        assert event.wait(5)
    finally:
        controller.stop()

    row = db.query_captures()[0]
    assert row["image_saved"] == 1
    assert row["image_path"] is not None
    archived = tmp_path / "archive" / row["image_path"]
    assert archived.is_file()
    assert source_paths and not source_paths[0].exists()


def test_worker_crops_region_before_ocr_and_retention(tmp_path):
    config = default_config()
    config["capture"]["interval_seconds"] = 2
    config["capture"]["skip_duplicate_frames"] = False
    config["capture"]["mode"] = "REGION"
    config["capture"]["region"] = {"x": 10, "y": 5, "width": 30, "height": 20}
    config["storage"]["save_screenshots"] = True
    config["storage"]["save_policy"] = "ALL"
    config["storage"]["archive_directory"] = str(tmp_path / "archive")
    config["storage"]["image_format"] = "png"

    db = DatabaseManager(tmp_path / "captures.db")
    db.initialize()
    event = threading.Event()
    seen_modes: list[str] = []
    seen_sizes: list[tuple[int, int]] = []
    source_paths: list[Path] = []

    def fake_capture(mode):
        seen_modes.append(mode)
        path = tmp_path / f"fullscreen_{len(source_paths)}.png"
        image = Image.new("RGB", (100, 50), "white")
        image.paste((255, 0, 0), (10, 5, 40, 25))
        image.save(path)
        source_paths.append(path)
        return CaptureResult(True, path, 3)

    def fake_ocr(image, **kwargs):
        seen_sizes.append(image.size)
        return OcrResult("TEXT_FOUND", True, "region text", 11, 2, 91.0)

    controller = CaptureController(
        lambda: copy.deepcopy(config),
        db,
        on_result=lambda outcome: event.set(),
        own_window_active=lambda: False,
        screen_lock_checker=lambda: False,
        capture_func=fake_capture,
        ocr_func=fake_ocr,
    )
    controller.start()
    try:
        assert event.wait(5)
    finally:
        controller.stop()

    assert seen_modes == ["FULLSCREEN"]
    assert seen_sizes == [(30, 20)]
    row = db.query_captures()[0]
    assert row["capture_mode"] == "REGION"
    assert row["ocr_text"] == "region text"
    assert row["image_saved"] == 1
    archived = tmp_path / "archive" / row["image_path"]
    with Image.open(archived) as saved:
        assert saved.size == (30, 20)
    assert source_paths and not source_paths[0].exists()


def test_worker_rejects_region_mode_without_bbox(tmp_path):
    config = default_config()
    config["capture"]["interval_seconds"] = 2
    config["capture"]["skip_duplicate_frames"] = False
    config["capture"]["mode"] = "REGION"
    config["capture"]["region"] = {"x": 0, "y": 0, "width": 0, "height": 0}

    db = DatabaseManager(tmp_path / "captures.db")
    db.initialize()
    event = threading.Event()
    capture_calls: list[str] = []

    controller = CaptureController(
        lambda: copy.deepcopy(config),
        db,
        on_result=lambda outcome: event.set(),
        own_window_active=lambda: False,
        screen_lock_checker=lambda: False,
        capture_func=lambda mode: capture_calls.append(mode),
        ocr_func=lambda *args, **kwargs: None,
    )
    controller.start()
    try:
        assert event.wait(5)
    finally:
        controller.stop()

    assert capture_calls == []
    row = db.query_captures()[0]
    assert row["capture_mode"] == "REGION"
    assert row["ocr_status"] == "CAPTURE_ERROR"
    assert "screen region" in (row["error_message"] or "").lower()
