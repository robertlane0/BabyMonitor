"""Background capture controller: timer, OCR pipeline, retention, persistence."""

from __future__ import annotations

import copy
import logging
import threading
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from PIL import Image

from .capture import CaptureResult, capture_screenshot, is_screen_locked
from .config import (
    MAX_INTERVAL_SECONDS,
    MIN_INTERVAL_SECONDS,
    expand_path,
)
from .database import CaptureRecord, DatabaseManager
from .ocr import OcrResult, extract_text, perceptual_hash
from .region import MIN_REGION_SIZE, crop_image_to_region, region_from_capture_config
from .retention import ArchiveResult, RetentionManager, resolve_archive_path

log = logging.getLogger(__name__)

STATE_STOPPED = "STOPPED"
STATE_RUNNING = "RUNNING"
STATE_PAUSED = "PAUSED"
STATE_CAPTURING = "CAPTURING"


def utc_now_iso() -> str:
    return (
        datetime.now(timezone.utc)
        .isoformat(timespec="seconds")
        .replace("+00:00", "Z")
    )


@dataclass(frozen=True)
class CaptureOutcome:
    """Result handed back to the GUI thread after one capture cycle."""

    record: dict[str, Any] | None
    skipped: bool = False
    skip_reason: str | None = None
    warning: str | None = None


class CaptureController:
    """Interruptible capture timer that never touches wx widgets.

    The controller owns a daemon thread internally. All callbacks are invoked
    from that worker thread; the UI layer is responsible for marshalling them
    onto the wx main thread.
    """

    def __init__(
        self,
        config_getter: Callable[[], dict[str, Any]],
        database: DatabaseManager,
        *,
        on_result: Callable[[CaptureOutcome], None] | None = None,
        on_state: Callable[[str], None] | None = None,
        on_skip: Callable[[str], None] | None = None,
        on_warning: Callable[[str], None] | None = None,
        on_error: Callable[[str], None] | None = None,
        on_auto_stop: Callable[[str], None] | None = None,
        own_window_active: Callable[[], bool] | None = None,
        capture_func: Callable[..., CaptureResult] = capture_screenshot,
        ocr_func: Callable[..., OcrResult] = extract_text,
        screen_lock_checker: Callable[[], bool] = is_screen_locked,
        clock_func: Callable[[], float] = time.monotonic,
    ) -> None:
        self._config_getter = config_getter
        self._database = database
        self._on_result = on_result
        self._on_state = on_state
        self._on_skip = on_skip
        self._on_warning = on_warning
        self._on_error = on_error
        self._on_auto_stop = on_auto_stop
        self._own_window_active = own_window_active or (lambda: False)
        self._capture_func = capture_func
        self._ocr_func = ocr_func
        self._screen_lock_checker = screen_lock_checker
        self._clock = clock_func

        self._lock = threading.RLock()
        self._thread: threading.Thread | None = None
        self._stop_event = threading.Event()
        self._wake_event = threading.Event()
        self._manual_pending = False
        self._paused = False
        self._state = STATE_STOPPED
        self._next_capture_epoch: float | None = None
        self._next_capture_monotonic: float | None = None
        self._last_hash: str | None = None
        self._last_hash_had_text: bool | None = None
        self._last_text_monotonic: float | None = None
        self._auto_stopped = False

    # ------------------------------------------------------------------ state
    @property
    def state(self) -> str:
        with self._lock:
            return self._state

    @property
    def is_paused(self) -> bool:
        with self._lock:
            return self._paused

    @property
    def is_alive_running(self) -> bool:
        return self.is_alive() and self.state != STATE_STOPPED

    def is_alive(self) -> bool:
        with self._lock:
            return self._thread is not None and self._thread.is_alive()

    def join(self, timeout: float | None = None) -> None:
        with self._lock:
            thread = self._thread
        if thread is not None:
            thread.join(timeout)

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            now = time.time()
            seconds = None
            if self._next_capture_epoch is not None:
                seconds = max(0, int(round(self._next_capture_epoch - now)))
            return {
                "state": self._state,
                "paused": self._paused,
                "auto_stopped": self._auto_stopped,
                "next_capture_epoch": self._next_capture_epoch,
                "seconds_until_next": seconds,
            }

    def seconds_until_next(self) -> int | None:
        return self.snapshot()["seconds_until_next"]

    def _set_state(self, state: str) -> None:
        with self._lock:
            if self._state == state:
                return
            self._state = state
        callback = self._on_state
        if callback is not None:
            try:
                callback(state)
            except Exception:
                log.exception("Capture state callback failed")

    def _notify(self, callback: Callable[..., None] | None, *args: Any) -> None:
        if callback is None:
            return
        try:
            callback(*args)
        except Exception:
            log.exception("Capture worker callback failed")

    # ---------------------------------------------------------------- controls
    def start(self) -> None:
        with self._lock:
            if self.is_alive():
                if self._paused:
                    self._paused = False
                    self._last_text_monotonic = self._clock()
                    self._auto_stopped = False
                self._wake_event.set()
                return
            self._stop_event.clear()
            self._wake_event.clear()
            self._paused = False
            self._manual_pending = False
            self._next_capture_monotonic = time.monotonic()
            self._next_capture_epoch = time.time()
            self._last_text_monotonic = self._clock()
            self._auto_stopped = False
        try:
            self._last_hash, self._last_hash_had_text = self._database.latest_image_state()
        except Exception:
            log.debug("Could not read the previous image state", exc_info=True)
            self._last_hash = None
            self._last_hash_had_text = None
        self._set_state(STATE_RUNNING)
        with self._lock:
            self._thread = threading.Thread(
                target=self._run_loop,
                name="baby-monitor-capture",
                daemon=True,
            )
            self._thread.start()

    def pause(self) -> None:
        with self._lock:
            self._paused = True
            self._next_capture_epoch = None
            self._next_capture_monotonic = None
        if self.state != STATE_CAPTURING:
            self._set_state(STATE_PAUSED)
        self._wake_event.set()

    def resume(self) -> None:
        with self._lock:
            self._paused = False
            self._next_capture_monotonic = time.monotonic()
            self._next_capture_epoch = time.time()
            self._last_text_monotonic = self._clock()
            self._auto_stopped = False
        self._set_state(STATE_RUNNING)
        self._wake_event.set()

    def trigger_now(self) -> None:
        with self._lock:
            self._manual_pending = True
        if not self.is_alive():
            self.start()
        else:
            self._wake_event.set()

    def apply_settings(self) -> None:
        """Reset the countdown after interval/preferences changes."""
        config = self._config_getter()
        interval = self._interval_from(config)
        with self._lock:
            if not self._paused:
                self._next_capture_monotonic = time.monotonic() + interval
                self._next_capture_epoch = time.time() + interval
        self._wake_event.set()

    def stop(self, timeout: float = 10.0) -> None:
        self._stop_event.set()
        self._wake_event.set()
        if self.is_alive():
            self.join(timeout)
            if self.is_alive():
                log.warning("Capture worker did not stop within %.1f seconds", timeout)
        self._set_state(STATE_STOPPED)

    # -------------------------------------------------------------------- loop
    @staticmethod
    def _interval_from(config: dict[str, Any]) -> int:
        try:
            interval = int(config.get("capture", {}).get("interval_seconds", 30))
        except (TypeError, ValueError):
            interval = 30
        return max(MIN_INTERVAL_SECONDS, min(MAX_INTERVAL_SECONDS, interval))

    def _wait(self, timeout: float) -> None:
        # Clear before waiting so a wake-up raised after this point is observed.
        self._wake_event.clear()
        self._wake_event.wait(max(0.0, timeout))

    def _schedule_next(self, interval: int) -> None:
        with self._lock:
            if self._paused or self._stop_event.is_set():
                self._next_capture_monotonic = None
                self._next_capture_epoch = None
            else:
                self._next_capture_monotonic = time.monotonic() + interval
                self._next_capture_epoch = time.time() + interval

    def _run_loop(self) -> None:  # noqa: D401 - thread entry point
        try:
            while not self._stop_event.is_set():
                config = self._config_getter()
                with self._lock:
                    paused = self._paused
                    manual = self._manual_pending
                    if manual:
                        self._manual_pending = False
                    due = self._next_capture_monotonic is not None and (
                        time.monotonic() >= self._next_capture_monotonic
                    )

                if paused and not manual:
                    self._set_state(STATE_PAUSED)
                    self._wait(0.5)
                    continue

                if not manual:
                    self._set_state(STATE_RUNNING if not paused else STATE_PAUSED)
                    with self._lock:
                        if self._next_capture_monotonic is None:
                            self._next_capture_monotonic = time.monotonic()
                            self._next_capture_epoch = time.time()
                            due = True
                        else:
                            due = time.monotonic() >= self._next_capture_monotonic
                    if not due:
                        self._wait(0.5)
                        continue

                self._set_state(STATE_CAPTURING)
                try:
                    self._run_capture_cycle(config)
                except Exception as exc:
                    log.exception("Unexpected error in capture cycle")
                    self._notify(self._on_error, f"Capture cycle failed: {exc}")
                finally:
                    # Re-read the interval in case preferences changed mid-cycle.
                    latest_config = self._config_getter()
                    self._schedule_next(self._interval_from(latest_config))
                    if not self._stop_event.is_set():
                        self._set_state(STATE_PAUSED if self.is_paused else STATE_RUNNING)
        finally:
            with self._lock:
                self._next_capture_monotonic = None
                self._next_capture_epoch = None
            self._set_state(STATE_STOPPED)

    # ------------------------------------------------------------- auto-stop
    def _mark_text_seen(self) -> None:
        with self._lock:
            self._last_text_monotonic = self._clock()
            self._auto_stopped = False

    def _maybe_auto_stop(self, capture_config: dict[str, Any]) -> None:
        try:
            minutes = int(capture_config.get("halt_after_no_text_minutes", 0))
        except (TypeError, ValueError):
            minutes = 0
        if minutes <= 0:
            return
        now = self._clock()
        with self._lock:
            if self._last_text_monotonic is None:
                self._last_text_monotonic = now
                return
            if self._auto_stopped:
                return
            if now - self._last_text_monotonic < minutes * 60:
                return
            self._auto_stopped = True
            self._paused = True
            self._next_capture_monotonic = None
            self._next_capture_epoch = None
        unit = "minute" if minutes == 1 else "minutes"
        self._notify(
            self._on_auto_stop,
            f"No OCR text detected for {minutes} {unit}. "
            "Capture halted; press Start to resume.",
        )

    # ------------------------------------------------------------- one capture
    def _skip(self, reason: str) -> None:
        log.debug("Skipping capture: %s", reason)
        self._notify(self._on_skip, reason)

    def _run_capture_cycle(self, config: dict[str, Any]) -> None:
        capture_config = copy.deepcopy(config.get("capture", {}))
        ocr_config = copy.deepcopy(config.get("ocr", {}))
        storage_config = copy.deepcopy(config.get("storage", {}))

        if capture_config.get("ignore_own_window", True) and self._own_window_active():
            self._skip("BabyMonitor is focused; capture skipped")
            return
        if capture_config.get("pause_when_screen_locked", True):
            try:
                if self._screen_lock_checker():
                    self._skip("Screen is locked; capture skipped")
                    return
            except Exception:
                log.debug("Screen-lock check failed", exc_info=True)

        mode = str(capture_config.get("mode", "FULLSCREEN"))
        selected_region = region_from_capture_config(capture_config)
        captured_at = datetime.now(timezone.utc)
        started = time.perf_counter()
        if mode == "REGION" and not selected_region.meets_minimum:
            self._persist_error(
                captured_at,
                mode,
                "CAPTURE_ERROR",
                "No usable screen region is selected. Choose a region of at least "
                f"{MIN_REGION_SIZE}×{MIN_REGION_SIZE} pixels.",
                0,
            )
            return
        spectacle_mode = "FULLSCREEN" if mode == "REGION" else mode
        capture_result = self._capture_func(spectacle_mode)

        if not capture_result.success or capture_result.path is None:
            processing_ms = max(0, int(round((time.perf_counter() - started) * 1000)))
            self._persist_error(
                captured_at,
                mode,
                "CAPTURE_ERROR",
                capture_result.error_message or "Screenshot capture failed.",
                processing_ms,
            )
            return

        temporary_path = Path(capture_result.path)
        try:
            try:
                with Image.open(temporary_path) as opened:
                    opened.load()
                    image = opened.copy()
            except Exception as exc:
                processing_ms = max(0, int(round((time.perf_counter() - started) * 1000)))
                self._persist_error(
                    captured_at,
                    mode,
                    "OCR_ERROR",
                    f"Could not read screenshot: {exc}",
                    processing_ms,
                )
                return

            warnings: list[str] = []
            if mode == "REGION":
                try:
                    image, applied_region = crop_image_to_region(image, selected_region)
                except ValueError as exc:
                    processing_ms = max(0, int(round((time.perf_counter() - started) * 1000)))
                    self._persist_error(
                        captured_at,
                        mode,
                        "CAPTURE_ERROR",
                        str(exc),
                        processing_ms,
                    )
                    return
                if applied_region != selected_region:
                    warnings.append(
                        "The selected region was clipped to the current desktop size "
                        f"({applied_region.width}×{applied_region.height})."
                    )
                try:
                    image.save(temporary_path, format="PNG")
                except Exception as exc:
                    processing_ms = max(0, int(round((time.perf_counter() - started) * 1000)))
                    self._persist_error(
                        captured_at,
                        mode,
                        "CAPTURE_ERROR",
                        f"Could not write cropped screenshot: {exc}",
                        processing_ms,
                    )
                    return

            image_hash = perceptual_hash(image)
            skip_duplicates = bool(capture_config.get("skip_duplicate_frames", True))
            if skip_duplicates and image_hash == self._last_hash:
                previous_had_text = self._last_hash_had_text
                if previous_had_text:
                    self._mark_text_seen()
                self._skip("Unchanged screen skipped")
                if previous_had_text is False:
                    self._maybe_auto_stop(capture_config)
                return
            self._last_hash = image_hash
            self._last_hash_had_text = None

            try:
                ocr_result = self._ocr_func(
                    image,
                    language=str(ocr_config.get("language", "eng")),
                    min_confidence=float(ocr_config.get("min_confidence", 40)),
                    min_alnum_chars=int(ocr_config.get("min_alnum_chars", 3)),
                    upscale_factor=float(ocr_config.get("upscale_factor", 1.0)),
                    psm_mode=int(ocr_config.get("psm_mode", 3)),
                )
            except Exception as exc:
                log.exception("OCR invocation failed")
                ocr_result = OcrResult(
                    status="OCR_ERROR",
                    has_text=False,
                    text=None,
                    char_count=0,
                    word_count=0,
                    avg_confidence=None,
                    error_message=str(exc),
                )

            if ocr_result.status == "TEXT_FOUND":
                self._last_hash_had_text = True
                self._mark_text_seen()
            elif ocr_result.status == "NO_TEXT":
                self._last_hash_had_text = False

            processing_ms = max(0, int(round((time.perf_counter() - started) * 1000)))

            archive_result = self._archive(
                storage_config,
                temporary_path,
                captured_at,
                ocr_result.status,
            )
            if archive_result.error_message:
                warnings.append(archive_result.error_message)
            warning = " ".join(warnings) if warnings else None
            if warning:
                self._notify(self._on_warning, warning)

            record = CaptureRecord(
                captured_at=captured_at.isoformat(timespec="seconds").replace("+00:00", "Z"),
                capture_mode=mode,
                has_text=ocr_result.has_text,
                ocr_status=ocr_result.status,
                ocr_text=ocr_result.text,
                char_count=ocr_result.char_count,
                word_count=ocr_result.word_count,
                avg_confidence=ocr_result.avg_confidence,
                processing_ms=processing_ms,
                image_saved=archive_result.saved,
                image_path=archive_result.relative_path,
                image_hash=image_hash,
                error_message=ocr_result.error_message,
            )
            try:
                capture_id = self._database.insert_capture(record)
            except Exception as exc:
                log.exception("Could not persist capture")
                if archive_result.saved and archive_result.relative_path:
                    try:
                        archive_root = expand_path(
                            storage_config.get(
                                "archive_directory",
                                str(Path.home() / ".local" / "share" / "BabyMonitor" / "captures"),
                            )
                        )
                        resolve_archive_path(
                            archive_root, archive_result.relative_path
                        ).unlink(missing_ok=True)
                    except OSError:
                        log.warning(
                            "Could not remove orphaned archived screenshot",
                            exc_info=True,
                        )
                self._notify(self._on_error, f"Could not write capture to the database: {exc}")
                return

            row = self._database.get_capture(capture_id)
            if row is None:
                normalized = record.normalized()
                row = asdict(normalized)
                row["id"] = capture_id
                row["has_text"] = int(normalized.has_text)
                row["image_saved"] = int(normalized.image_saved)
            self._notify(self._on_result, CaptureOutcome(row, warning=warning))
            if ocr_result.status == "NO_TEXT":
                self._maybe_auto_stop(capture_config)
        finally:
            try:
                temporary_path.unlink(missing_ok=True)
            except OSError as exc:
                log.warning("Could not delete temporary screenshot %s: %s", temporary_path, exc)

    def _archive(
        self,
        storage_config: dict[str, Any],
        temporary_path: Path,
        captured_at: datetime,
        ocr_status: str,
    ) -> ArchiveResult:
        try:
            manager = RetentionManager(
                expand_path(
                    storage_config.get(
                        "archive_directory",
                        str(Path.home() / ".local" / "share" / "BabyMonitor" / "captures"),
                    )
                ),
                save_screenshots=bool(storage_config.get("save_screenshots", False)),
                save_policy=str(storage_config.get("save_policy", "ONLY_WITH_TEXT")),
                image_format=str(storage_config.get("image_format", "webp")),
                webp_quality=int(storage_config.get("webp_quality", 85)),
            )
            return manager.archive(temporary_path, captured_at, ocr_status)
        except Exception as exc:
            log.exception("Retention manager failed")
            return ArchiveResult(
                False,
                reason="retention_error",
                error_message=f"Screenshot retention failed: {exc}",
            )

    def _persist_error(
        self,
        captured_at: datetime,
        mode: str,
        status: str,
        message: str,
        processing_ms: int,
    ) -> None:
        record = CaptureRecord(
            captured_at=captured_at.isoformat(timespec="seconds").replace("+00:00", "Z"),
            capture_mode=mode,
            has_text=False,
            ocr_status=status,
            ocr_text=None,
            char_count=0,
            word_count=0,
            avg_confidence=None,
            processing_ms=processing_ms,
            image_saved=False,
            image_path=None,
            image_hash=None,
            error_message=message,
        )
        try:
            capture_id = self._database.insert_capture(record)
            row = self._database.get_capture(capture_id) or {
                **asdict(record.normalized()),
                "id": capture_id,
            }
        except Exception as exc:
            log.exception("Could not persist capture error")
            self._notify(self._on_error, f"Could not write error record: {exc}")
            return
        self._notify(self._on_result, CaptureOutcome(row, warning=message if status == "OCR_ERROR" else None))
