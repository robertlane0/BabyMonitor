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
