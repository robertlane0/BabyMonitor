from __future__ import annotations

from PIL import Image, ImageDraw

from baby_monitor.ocr import (
    NO_TEXT,
    TEXT_FOUND,
    classify_ocr_tokens,
    perceptual_hash,
    preprocess_image,
)


def test_filtering_drops_low_confidence_and_whitespace():
    result = classify_ocr_tokens(
        [
            ("Hello", 95),
            ("   ", 99),
            ("world", 50),
            ("garbage", 39),
            ("\n", 90),
        ],
        min_confidence=40,
        min_alnum_chars=3,
    )
    assert result.status == TEXT_FOUND
    assert result.has_text is True
    assert result.text == "Hello world"
    assert result.word_count == 2
    assert result.char_count == 10
    assert result.avg_confidence == 72.5


def test_noise_only_produces_no_text():
    result = classify_ocr_tokens(
        [("|", 99), (".", 95), ("---", 90), ("\x0c", 90)],
        min_confidence=40,
        min_alnum_chars=3,
    )
    assert result.status == NO_TEXT
    assert result.has_text is False
    assert result.text is None
    assert result.char_count == 0
    assert result.avg_confidence is None


def test_minimum_length_and_alphanumeric_requirement():
    short = classify_ocr_tokens([("ab", 99)], min_alnum_chars=3)
    assert short.status == NO_TEXT

    punctuation = classify_ocr_tokens([("###", 99)], min_alnum_chars=3)
    assert punctuation.status == NO_TEXT

    mixed = classify_ocr_tokens([("a##", 99)], min_alnum_chars=3)
    assert mixed.status == TEXT_FOUND


def test_whitespace_is_normalized_and_counts_ignore_spaces():
    result = classify_ocr_tokens(
        [("  Hello\t", 80), ("\n\nWorld  ", 80)],
        min_confidence=40,
        min_alnum_chars=3,
    )
    assert result.text == "Hello World"
    assert result.char_count == 10
    assert result.word_count == 2


def test_confidence_is_thresholded_inclusively_and_ignores_nan():
    result = classify_ocr_tokens(
        [("edge", 40), ("nan", float("nan")), ("also", 41)],
        min_confidence=40,
        min_alnum_chars=3,
    )
    assert result.text == "edge also"
    assert result.avg_confidence == 40.5


def test_perceptual_hash_is_stable_and_distinguishes_images():
    white = Image.new("RGB", (64, 64), "white")
    black = Image.new("RGB", (64, 64), "black")
    assert perceptual_hash(white) == perceptual_hash(white.copy())
    assert perceptual_hash(white) != perceptual_hash(black)
    assert len(perceptual_hash(white)) == 16


def test_perceptual_hash_detects_a_large_change():
    blank = Image.new("RGB", (64, 64), "white")
    changed = blank.copy()
    draw = ImageDraw.Draw(changed)
    draw.rectangle((0, 0, 64, 32), fill="black")
    assert perceptual_hash(blank) != perceptual_hash(changed)


def test_preprocess_converts_to_grayscale_and_upscales():
    source = Image.new("RGB", (20, 10), (255, 0, 0))
    processed = preprocess_image(source, upscale_factor=2.0)
    assert processed.mode == "L"
    assert processed.size == (40, 20)

    unchanged = preprocess_image(source, upscale_factor=1.0)
    assert unchanged.size == (20, 10)
