from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from PIL import Image

from baby_monitor.retention import (
    DISK_SPACE_FLOOR_BYTES,
    RetentionManager,
    resolve_archive_path,
)


def make_source(tmp_path: Path) -> Path:
    source = tmp_path / "source.png"
    Image.new("RGB", (80, 40), "white").save(source)
    return source


def test_only_with_text_discards_empty_frames(tmp_path):
    source = make_source(tmp_path)
    manager = RetentionManager(
        tmp_path / "archive",
        save_screenshots=True,
        save_policy="ONLY_WITH_TEXT",
        image_format="webp",
    )
    result = manager.archive(source, datetime.now(timezone.utc), "NO_TEXT")
    assert result.saved is False
    assert result.relative_path is None
    assert source.exists()
    assert not (tmp_path / "archive").exists()


def test_text_is_archived_with_date_layout_and_webp(tmp_path):
    source = make_source(tmp_path)
    archive = tmp_path / "archive"
    manager = RetentionManager(
        archive,
        save_screenshots=True,
        save_policy="ONLY_WITH_TEXT",
        image_format="webp",
        webp_quality=80,
    )
    captured_at = datetime(2026, 12, 4, 18, 22, tzinfo=timezone.utc)

    result = manager.archive(source, captured_at, "TEXT_FOUND")
    assert result.saved is True
    assert result.relative_path is not None
    path = resolve_archive_path(archive, result.relative_path)
    assert path.exists()
    assert path.parents[3] == archive
    assert path.name.startswith("capture_20261204T182200Z_")
    assert path.suffix == ".webp"
    with Image.open(path) as saved:
        assert saved.format == "WEBP"
        assert saved.size == (80, 40)


def test_save_all_archives_no_text_as_png(tmp_path):
    source = make_source(tmp_path)
    archive = tmp_path / "archive"
    manager = RetentionManager(
        archive,
        save_screenshots=True,
        save_policy="ALL",
        image_format="png",
    )
    result = manager.archive(source, datetime.now(timezone.utc), "NO_TEXT")
    assert result.saved is True
    path = resolve_archive_path(archive, result.relative_path)
    assert path.exists()
    assert path.suffix == ".png"
    assert path.read_bytes() == source.read_bytes()


def test_disabled_retention_does_nothing(tmp_path):
    source = make_source(tmp_path)
    manager = RetentionManager(
        tmp_path / "archive",
        save_screenshots=False,
        save_policy="ALL",
    )
    result = manager.archive(source, datetime.now(timezone.utc), "TEXT_FOUND")
    assert result.saved is False
    assert result.reason == "not_saved"
    assert source.exists()


def test_capture_errors_are_never_archived(tmp_path):
    source = make_source(tmp_path)
    manager = RetentionManager(
        tmp_path / "archive",
        save_screenshots=True,
        save_policy="ALL",
    )
    result = manager.archive(source, datetime.now(timezone.utc), "CAPTURE_ERROR")
    assert result.saved is False


def test_low_disk_space_falls_back_to_discard(tmp_path, monkeypatch):
    source = make_source(tmp_path)
    manager = RetentionManager(
        tmp_path / "archive",
        save_screenshots=True,
        save_policy="ALL",
        disk_space_floor=DISK_SPACE_FLOOR_BYTES,
    )
    monkeypatch.setattr(manager, "free_space", lambda: 1024)
    result = manager.archive(source, datetime.now(timezone.utc), "TEXT_FOUND")
    assert result.saved is False
    assert result.reason == "low_disk"
    assert "Low disk space" in (result.error_message or "")
    assert source.exists()


def test_absolute_paths_and_relative_paths_resolve(tmp_path):
    absolute = tmp_path / "absolute.png"
    assert resolve_archive_path(tmp_path / "archive", absolute) == absolute
    assert resolve_archive_path(tmp_path / "archive", "2026/01/02/a.webp") == (
        tmp_path / "archive" / "2026" / "01" / "02" / "a.webp"
    )
