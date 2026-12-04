"""Pillow preprocessing, Tesseract invocation, and the text-presence heuristic."""

from __future__ import annotations

import hashlib
import logging
import math
import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from PIL import Image, ImageOps

log = logging.getLogger(__name__)

TEXT_FOUND = "TEXT_FOUND"
NO_TEXT = "NO_TEXT"
OCR_ERROR = "OCR_ERROR"

_WHITESPACE_RE = re.compile(r"\s+", flags=re.UNICODE)


@dataclass(frozen=True)
class OcrResult:
    status: str
    has_text: bool
    text: str | None
    char_count: int
    word_count: int
    avg_confidence: float | None
    error_message: str | None = None


def _normalize_token(value: Any) -> str:
    return _WHITESPACE_RE.sub(" ", str(value)).strip()


def classify_ocr_tokens(
    tokens: Iterable[tuple[str, float]],
    *,
    min_confidence: float = 40.0,
    min_alnum_chars: int = 3,
) -> OcrResult:
    """Filter noisy OCR tokens and decide whether meaningful text is present."""
    accepted: list[str] = []
    confidences: list[float] = []
    threshold = max(0.0, min(100.0, float(min_confidence)))
    minimum_chars = max(1, int(min_alnum_chars))

    for raw_text, raw_confidence in tokens:
        try:
            confidence = float(raw_confidence)
        except (TypeError, ValueError):
            continue
        if not math.isfinite(confidence) or confidence < threshold:
            continue
        text = _normalize_token(raw_text)
        if not text:
            continue
        accepted.append(text)
        confidences.append(confidence)

    if not accepted:
        return OcrResult(NO_TEXT, False, None, 0, 0, None)

    cleaned = " ".join(accepted).strip()
    compact = _WHITESPACE_RE.sub("", cleaned)
    alphanumeric_count = sum(1 for char in compact if char.isalnum())
    has_text = len(compact) >= minimum_chars and alphanumeric_count >= 1
    if not has_text:
        return OcrResult(NO_TEXT, False, None, 0, 0, None)

    avg_confidence = sum(confidences) / len(confidences) if confidences else None
    if avg_confidence is not None:
        avg_confidence = round(avg_confidence, 2)
    return OcrResult(
        status=TEXT_FOUND,
        has_text=True,
        text=cleaned,
        char_count=len(compact),
        word_count=len(accepted),
        avg_confidence=avg_confidence,
    )


def preprocess_image(image: Image.Image, upscale_factor: float = 1.0) -> Image.Image:
    """Convert to grayscale and optionally upscale small UI text."""
    grayscale = ImageOps.grayscale(image)
    factor = max(1.0, float(upscale_factor))
    if factor > 1.0:
        width = max(1, int(round(grayscale.width * factor)))
        height = max(1, int(round(grayscale.height * factor)))
        if (width, height) != grayscale.size:
            grayscale = grayscale.resize((width, height), Image.Resampling.LANCZOS)
    return grayscale


def perceptual_hash(image: Image.Image) -> str:
    """Compute a compact hash from a downscaled 8x8 grayscale representation.

    Downscaling suppresses anti-aliasing noise while SHA-256 keeps the result
    deterministic and collision-resistant enough for duplicate-frame checks.
    """
    grayscale = ImageOps.grayscale(image).resize((8, 8), Image.Resampling.LANCZOS)
    return hashlib.sha256(grayscale.tobytes()).hexdigest()[:16]


def _tesseract_config(psm_mode: int) -> str:
    return f"--oem 3 --psm {max(0, min(13, int(psm_mode)))}"


def extract_text(
    image: Image.Image,
    *,
    language: str = "eng",
    min_confidence: float = 40.0,
    min_alnum_chars: int = 3,
    upscale_factor: float = 1.0,
    psm_mode: int = 3,
) -> OcrResult:
    """Run Tesseract on an image and apply the meaningful-text heuristic."""
    try:
        import pytesseract
        from pytesseract import Output
    except Exception as exc:  # pragma: no cover - runtime dependency
        return OcrResult(OCR_ERROR, False, None, 0, 0, None, f"pytesseract unavailable: {exc}")

    try:
        prepared = preprocess_image(image, upscale_factor)
        data = pytesseract.image_to_data(
            prepared,
            lang=language or "eng",
            config=_tesseract_config(psm_mode),
            output_type=Output.DICT,
        )
    except Exception as exc:
        message = _WHITESPACE_RE.sub(" ", str(exc)).strip() or exc.__class__.__name__
        if len(message) > 500:
            message = message[:497] + "..."
        return OcrResult(OCR_ERROR, False, None, 0, 0, None, message)

    texts = data.get("text", []) if isinstance(data, dict) else []
    confidences = data.get("conf", []) if isinstance(data, dict) else []
    tokens = [
        (text, confidence)
        for text, confidence in zip(texts, confidences, strict=False)
    ]
    return classify_ocr_tokens(
        tokens,
        min_confidence=min_confidence,
        min_alnum_chars=min_alnum_chars,
    )


def extract_text_from_path(
    image_path: str,
    *,
    language: str = "eng",
    min_confidence: float = 40.0,
    min_alnum_chars: int = 3,
    upscale_factor: float = 1.0,
    psm_mode: int = 3,
) -> OcrResult:
    """Convenience wrapper that opens an image from disk."""
    try:
        with Image.open(image_path) as image:
            image.load()
            return extract_text(
                image,
                language=language,
                min_confidence=min_confidence,
                min_alnum_chars=min_alnum_chars,
                upscale_factor=upscale_factor,
                psm_mode=psm_mode,
            )
    except Exception as exc:
        message = _WHITESPACE_RE.sub(" ", str(exc)).strip() or exc.__class__.__name__
        return OcrResult(OCR_ERROR, False, None, 0, 0, None, message)
