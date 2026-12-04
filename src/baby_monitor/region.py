"""Bounding-box geometry for region-based screen capture."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from PIL import Image

MIN_REGION_SIZE = 8
MAX_REGION_COORDINATE = 1_000_000


def _as_non_negative_int(value: Any) -> int:
    try:
        return max(0, min(MAX_REGION_COORDINATE, int(value)))
    except (TypeError, ValueError):
        return 0


@dataclass(frozen=True)
class CaptureRegion:
    """A rectangle in full-desktop screenshot pixel coordinates."""

    x: int = 0
    y: int = 0
    width: int = 0
    height: int = 0

    @classmethod
    def from_mapping(cls, raw: Any) -> CaptureRegion:
        if not isinstance(raw, Mapping):
            raw = {}
        return cls(
            x=_as_non_negative_int(raw.get("x", 0)),
            y=_as_non_negative_int(raw.get("y", 0)),
            width=_as_non_negative_int(raw.get("width", 0)),
            height=_as_non_negative_int(raw.get("height", 0)),
        )

    @property
    def is_usable(self) -> bool:
        return self.width > 0 and self.height > 0

    @property
    def meets_minimum(self) -> bool:
        return self.width >= MIN_REGION_SIZE and self.height >= MIN_REGION_SIZE

    @property
    def right(self) -> int:
        return self.x + self.width

    @property
    def bottom(self) -> int:
        return self.y + self.height

    def to_box(self) -> tuple[int, int, int, int]:
        return (self.x, self.y, self.right, self.bottom)

    def to_dict(self) -> dict[str, int]:
        return {
            "x": self.x,
            "y": self.y,
            "width": self.width,
            "height": self.height,
        }


def region_from_capture_config(capture_config: Mapping[str, Any] | None) -> CaptureRegion:
    if not isinstance(capture_config, Mapping):
        return CaptureRegion()
    return CaptureRegion.from_mapping(capture_config.get("region"))


def clamp_region_to_image(
    region: CaptureRegion, image_width: int, image_height: int
) -> CaptureRegion | None:
    """Return the intersection of ``region`` with the image, or ``None``."""
    if image_width <= 0 or image_height <= 0:
        return None
    left = max(0, region.x)
    top = max(0, region.y)
    right = min(image_width, region.right)
    bottom = min(image_height, region.bottom)
    if right <= left or bottom <= top:
        return None
    return CaptureRegion(left, top, right - left, bottom - top)


def crop_image_to_region(
    image: Image.Image, region: CaptureRegion
) -> tuple[Image.Image, CaptureRegion]:
    """Crop ``image`` to ``region``, clipping an out-of-bounds rectangle."""
    if not region.is_usable:
        raise ValueError("No screen region is configured.")
    clamped = clamp_region_to_image(region, image.width, image.height)
    if clamped is None:
        raise ValueError("The selected region lies outside the captured desktop.")
    return image.crop(clamped.to_box()), clamped
