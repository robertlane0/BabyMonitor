from __future__ import annotations

import pytest
from PIL import Image

from baby_monitor.region import (
    MIN_REGION_SIZE,
    CaptureRegion,
    clamp_region_to_image,
    crop_image_to_region,
    region_from_capture_config,
)


def test_region_mapping_clamps_invalid_values():
    region = CaptureRegion.from_mapping(
        {"x": -20, "y": "15", "width": 640, "height": -1}
    )
    assert region == CaptureRegion(0, 15, 640, 0)
    assert region.is_usable is False
    assert region.meets_minimum is False


def test_region_requires_minimum_size():
    assert CaptureRegion(0, 0, MIN_REGION_SIZE - 1, MIN_REGION_SIZE).meets_minimum is False
    assert CaptureRegion(0, 0, MIN_REGION_SIZE, MIN_REGION_SIZE).meets_minimum is True


def test_region_from_capture_config():
    assert region_from_capture_config(None) == CaptureRegion()
    assert region_from_capture_config(
        {"region": {"x": 10, "y": 20, "width": 300, "height": 200}}
    ) == CaptureRegion(10, 20, 300, 200)


def test_clamp_region_to_image_returns_intersection():
    assert clamp_region_to_image(CaptureRegion(80, 40, 40, 40), 100, 60) == (
        CaptureRegion(80, 40, 20, 20)
    )
    assert clamp_region_to_image(CaptureRegion(200, 200, 20, 20), 100, 60) is None
    assert clamp_region_to_image(CaptureRegion(0, 0, 20, 20), 0, 60) is None


def test_crop_image_to_region_uses_expected_pixels():
    image = Image.new("RGB", (100, 50), "white")
    for x in range(20, 50):
        for y in range(10, 30):
            image.putpixel((x, y), (255, 0, 0))

    cropped, applied = crop_image_to_region(image, CaptureRegion(20, 10, 30, 20))
    assert applied == CaptureRegion(20, 10, 30, 20)
    assert cropped.size == (30, 20)
    assert cropped.getpixel((0, 0)) == (255, 0, 0)


def test_crop_image_clips_out_of_bounds_region():
    image = Image.new("RGB", (100, 50), "white")
    cropped, applied = crop_image_to_region(image, CaptureRegion(80, 40, 40, 40))
    assert applied == CaptureRegion(80, 40, 20, 10)
    assert cropped.size == (20, 10)


def test_crop_image_rejects_empty_region():
    image = Image.new("RGB", (100, 50), "white")
    with pytest.raises(ValueError):
        crop_image_to_region(image, CaptureRegion(10, 10, 0, 0))
