"""Screenshot retention policy, archive layout, and disk-space guardrail."""

from __future__ import annotations

import logging
import os
import shutil
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from PIL import Image

log = logging.getLogger(__name__)

DISK_SPACE_FLOOR_BYTES = 500 * 1024 * 1024


@dataclass(frozen=True)
class ArchiveResult:
    saved: bool
    relative_path: str | None = None
    reason: str | None = None
    error_message: str | None = None


def resolve_archive_path(archive_directory: str | Path, relative_path: str | Path) -> Path:
    """Resolve a DB-stored image path against the configured archive root."""
    root = Path(archive_directory)
    stored = Path(relative_path)
    if stored.is_absolute():
        return stored
    return root / stored


def _nearest_existing_directory(path: Path) -> Path:
    candidate = path
    while not candidate.exists() and candidate != candidate.parent:
        candidate = candidate.parent
    return candidate


class RetentionManager:
    """Move or transcode captured screenshots according to user settings."""

    def __init__(
        self,
        archive_directory: str | Path,
        *,
        save_screenshots: bool = False,
        save_policy: str = "ONLY_WITH_TEXT",
        image_format: str = "webp",
        webp_quality: int = 85,
        disk_space_floor: int = DISK_SPACE_FLOOR_BYTES,
    ) -> None:
        self.archive_directory = Path(archive_directory)
        self.save_screenshots = bool(save_screenshots)
        self.save_policy = save_policy if save_policy in ("ALL", "ONLY_WITH_TEXT") else "ONLY_WITH_TEXT"
        self.image_format = image_format if image_format in ("png", "webp") else "webp"
        self.webp_quality = max(1, min(100, int(webp_quality)))
        self.disk_space_floor = max(0, int(disk_space_floor))

    def should_retain(self, ocr_status: str) -> bool:
        if not self.save_screenshots or ocr_status == "CAPTURE_ERROR":
            return False
        if self.save_policy == "ALL":
            return True
        return ocr_status == "TEXT_FOUND"

    def free_space(self) -> int:
        probe = _nearest_existing_directory(self.archive_directory)
        try:
            return shutil.disk_usage(probe).free
        except OSError:
            return 0

    def archive(
        self,
        source_path: str | Path,
        captured_at: datetime,
        ocr_status: str,
    ) -> ArchiveResult:
        """Persist one screenshot and return its path relative to the archive root."""
        if not self.should_retain(ocr_status):
            return ArchiveResult(False, reason="not_saved")

        free_space = self.free_space()
        if free_space < self.disk_space_floor:
            log.warning(
                "Low disk space on archive partition (%d bytes free); discarding screenshot",
                free_space,
            )
            return ArchiveResult(
                False,
                reason="low_disk",
                error_message="Low disk space; screenshot was discarded to protect the system.",
            )

        source = Path(source_path)
        if not source.is_file():
            return ArchiveResult(False, reason="missing_source", error_message="Screenshot file is missing.")

        if captured_at.tzinfo is None:
            captured_at = captured_at.replace(tzinfo=timezone.utc)
        local_date = captured_at.astimezone()
        utc_stamp = captured_at.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        extension = "webp" if self.image_format == "webp" else "png"
        filename = f"capture_{utc_stamp}_{uuid.uuid4().hex[:8]}.{extension}"
        relative_path = (
            Path(f"{local_date.year:04d}")
            / f"{local_date.month:02d}"
            / f"{local_date.day:02d}"
            / filename
        )
        destination = self.archive_directory / relative_path
        temporary = destination.with_name(destination.name + ".part")

        try:
            destination.parent.mkdir(parents=True, exist_ok=True)
            if self.image_format == "webp":
                with Image.open(source) as image:
                    image.load()
                    if image.mode not in ("RGB", "RGBA"):
                        converted = image.convert("RGB")
                        try:
                            converted.save(
                                temporary,
                                format="WEBP",
                                quality=self.webp_quality,
                                method=6,
                            )
                        finally:
                            converted.close()
                    else:
                        image.save(
                            temporary,
                            format="WEBP",
                            quality=self.webp_quality,
                            method=6,
                        )
            else:
                shutil.copy2(source, temporary)
            os.replace(temporary, destination)
        except Exception as exc:
            temporary.unlink(missing_ok=True)
            destination.unlink(missing_ok=True)
            log.exception("Could not archive screenshot to %s", destination)
            return ArchiveResult(
                False,
                reason="write_error",
                error_message=f"Could not save screenshot: {exc}",
            )

        return ArchiveResult(True, relative_path.as_posix(), reason="saved")
