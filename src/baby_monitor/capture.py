"""Spectacle capture wrapper, temporary-file hygiene, and screen-lock checks."""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
import tempfile
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger(__name__)

CAPTURE_TIMEOUT_SECONDS = 10
TEMP_DIR_NAME = "BabyMonitor"
SPECTACLE_FLAGS = {
    "FULLSCREEN": "-f",
    "CURRENT_SCREEN": "-m",
    "ACTIVE_WINDOW": "-a",
}

_SCREENSAVER_SERVICES = (
    ("org.freedesktop.ScreenSaver", "/ScreenSaver"),
    ("org.freedesktop.ScreenSaver", "/org/freedesktop/ScreenSaver"),
    ("org.kde.screensaver", "/ScreenSaver"),
)


@dataclass(frozen=True)
class CaptureResult:
    success: bool
    path: Path | None
    duration_ms: int
    error_message: str | None = None
    command: tuple[str, ...] = ()


def capture_temp_directory() -> Path:
    directory = Path(tempfile.gettempdir()) / TEMP_DIR_NAME
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        os.chmod(directory, 0o700)
    except OSError:
        pass
    return directory


def sweep_orphaned_temp_files() -> int:
    """Delete screenshots left behind by an interrupted previous run."""
    directory = capture_temp_directory()
    removed = 0
    for candidate in directory.glob("capture_*"):
        try:
            if candidate.is_file() or candidate.is_symlink():
                candidate.unlink()
                removed += 1
        except OSError as exc:
            log.warning("Could not remove orphaned temporary file %s: %s", candidate, exc)
    if removed:
        log.info("Swept %d orphaned screenshot(s) from %s", removed, directory)
    return removed


def build_spectacle_command(mode: str, output_path: Path) -> list[str]:
    flag = SPECTACLE_FLAGS.get(mode)
    if flag is None:
        raise ValueError(f"Unknown capture mode: {mode!r}")
    return ["spectacle", "-b", "-n", flag, "-o", str(output_path)]


def _error_from_process(result: subprocess.CompletedProcess[str]) -> str:
    details = (result.stderr or result.stdout or "").strip()
    if details:
        details = " ".join(details.split())
        if len(details) > 500:
            details = details[:497] + "..."
        return f"Spectacle exited with status {result.returncode}: {details}"
    return f"Spectacle exited with status {result.returncode}"


def capture_screenshot(
    mode: str,
    *,
    timeout: float = CAPTURE_TIMEOUT_SECONDS,
    output_path: Path | None = None,
) -> CaptureResult:
    """Run Spectacle synchronously and return the captured PNG path."""
    started = time.perf_counter()

    def elapsed_ms() -> int:
        return max(0, int(round((time.perf_counter() - started) * 1000)))

    if shutil.which("spectacle") is None:
        return CaptureResult(
            False,
            None,
            elapsed_ms(),
            "spectacle was not found on PATH. Install the KDE Spectacle package.",
        )

    if output_path is None:
        output_path = capture_temp_directory() / f"capture_{uuid.uuid4().hex}.png"
    output_path = Path(output_path)
    try:
        command = build_spectacle_command(mode, output_path)
    except ValueError as exc:
        return CaptureResult(False, None, elapsed_ms(), str(exc))
    try:
        output_path.unlink(missing_ok=True)
    except OSError as exc:
        return CaptureResult(
            False,
            None,
            elapsed_ms(),
            f"Could not prepare the screenshot destination: {exc}",
            tuple(command),
        )

    try:
        result = subprocess.run(
            command,
            check=False,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except FileNotFoundError:
        output_path.unlink(missing_ok=True)
        return CaptureResult(
            False,
            None,
            elapsed_ms(),
            "spectacle was not found on PATH. Install the KDE Spectacle package.",
            tuple(command),
        )
    except subprocess.TimeoutExpired:
        output_path.unlink(missing_ok=True)
        return CaptureResult(
            False,
            None,
            elapsed_ms(),
            f"Spectacle timed out after {timeout:g} seconds.",
            tuple(command),
        )
    except OSError as exc:
        output_path.unlink(missing_ok=True)
        return CaptureResult(
            False, None, elapsed_ms(), f"Could not run Spectacle: {exc}", tuple(command)
        )

    if result.returncode != 0:
        output_path.unlink(missing_ok=True)
        return CaptureResult(
            False, None, elapsed_ms(), _error_from_process(result), tuple(command)
        )

    try:
        file_size = output_path.stat().st_size
    except OSError:
        file_size = 0
    if not output_path.is_file() or file_size == 0:
        output_path.unlink(missing_ok=True)
        return CaptureResult(
            False,
            None,
            elapsed_ms(),
            "Spectacle reported success but produced no image. "
            "Check screen-capture permissions on Wayland.",
            tuple(command),
        )

    return CaptureResult(True, output_path, elapsed_ms(), None, tuple(command))


def is_screen_locked() -> bool:
    """Best-effort screen-lock check via the session and system D-Bus."""
    try:
        import dbus
    except Exception:  # pragma: no cover - dbus is a Linux runtime dependency
        return False

    try:
        session_bus = dbus.SessionBus()
        for service, path in _SCREENSAVER_SERVICES:
            try:
                proxy = session_bus.get_object(service, path)
                interface = dbus.Interface(proxy, "org.freedesktop.ScreenSaver")
                if bool(interface.GetActive()):
                    return True
            except dbus.DBusException:
                continue
    except Exception as exc:
        log.debug("Session D-Bus screen-lock check unavailable: %s", exc)

    try:
        system_bus = dbus.SystemBus()
        proxy = system_bus.get_object(
            "org.freedesktop.login1", "/org/freedesktop/login1/session/auto"
        )
        properties = dbus.Interface(proxy, "org.freedesktop.DBus.Properties")
        return bool(properties.Get("org.freedesktop.login1.Session", "LockedHint"))
    except Exception as exc:
        log.debug("logind lock check unavailable: %s", exc)
    return False


def dependency_status() -> dict[str, bool]:
    return {
        "spectacle": shutil.which("spectacle") is not None,
        "tesseract": shutil.which("tesseract") is not None,
    }


def missing_dependencies() -> list[str]:
    return [name for name, available in dependency_status().items() if not available]


def dependency_install_hint() -> str:
    return (
        "Install the required packages, for example on Arch Linux:\n\n"
        "    sudo pacman -S spectacle tesseract tesseract-data-eng\n\n"
        "Then restart BabyMonitor."
    )


def tesseract_languages() -> list[str]:
    """Return installed Tesseract language codes, or an empty list on error."""
    executable = shutil.which("tesseract")
    if executable is None:
        return []
    try:
        result = subprocess.run(
            [executable, "--list-langs"],
            check=False,
            capture_output=True,
            text=True,
            timeout=5,
        )
    except (OSError, subprocess.TimeoutExpired):
        return []
    languages: list[str] = []
    for line in (result.stdout or "").splitlines():
        line = line.strip()
        if line and line != "List of available languages in" and not line.endswith(":"):
            if " " not in line:
                languages.append(line)
    return languages
