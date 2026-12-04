"""Application entry point and single-instance lock."""

from __future__ import annotations

import argparse
import locale
import logging
import os
import sys
import tempfile
from logging.handlers import RotatingFileHandler
from pathlib import Path

import wx

from . import __version__
from .capture import sweep_orphaned_temp_files
from .config import APP_NAME, ConfigManager, xdg_state_home
from .database import DatabaseManager
from .ui.main_frame import MainFrame

log = logging.getLogger(__name__)


def _configure_logging(debug: bool = False) -> None:
    level = logging.DEBUG if debug else logging.INFO
    formatter = logging.Formatter(
        "%(asctime)s %(levelname)-8s %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    root = logging.getLogger()
    root.setLevel(level)
    root.handlers.clear()

    stream = logging.StreamHandler()
    stream.setFormatter(formatter)
    root.addHandler(stream)

    try:
        log_directory = xdg_state_home() / APP_NAME
        log_directory.mkdir(parents=True, exist_ok=True)
        file_handler = RotatingFileHandler(
            log_directory / "baby-monitor.log",
            maxBytes=1_000_000,
            backupCount=3,
            encoding="utf-8",
        )
        file_handler.setFormatter(formatter)
        root.addHandler(file_handler)
    except OSError:
        log.exception("Could not create the application log file")


def _runtime_lock_directory() -> Path:
    runtime_root = os.environ.get("XDG_RUNTIME_DIR") or tempfile.gettempdir()
    directory = Path(runtime_root) / APP_NAME
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        os.chmod(directory, 0o700)
    except OSError:
        pass
    return directory


def main(argv: list[str] | None = None) -> int:
    """Launch the wxPython desktop application."""
    parser = argparse.ArgumentParser(
        prog="baby-monitor",
        description="KDE screenshot OCR logger and searchable history browser.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("--debug", action="store_true", help="enable verbose logging")
    args = parser.parse_args(argv)

    _configure_logging(args.debug)
    log.info("Starting %s %s", APP_NAME, __version__)

    try:
        locale.setlocale(locale.LC_ALL, "")
    except locale.Error:
        log.debug("Could not set the process locale")

    try:
        app = wx.App(False)
    except Exception:
        log.exception("Could not initialize wxPython; is a desktop session available?")
        print("BabyMonitor could not start: no graphical desktop is available.", file=sys.stderr)
        return 1
    app.SetAppName(APP_NAME)
    app.SetAppDisplayName(APP_NAME)
    try:
        app.SetTopWindow(None)
    except Exception:
        pass

    lock_directory = _runtime_lock_directory()
    single_instance = wx.SingleInstanceChecker("BabyMonitor", str(lock_directory))
    if single_instance.IsAnotherRunning():
        wx.MessageBox(
            "BabyMonitor is already running.\n\n"
            "Use the system tray icon to restore the existing window.",
            APP_NAME,
            wx.OK | wx.ICON_INFORMATION,
        )
        return 0

    config = ConfigManager()
    try:
        config.ensure_directories()
    except OSError:
        log.exception("Could not create application directories")
        wx.MessageBox(
            "BabyMonitor could not create its data directories. Check the log for details.",
            APP_NAME,
            wx.OK | wx.ICON_ERROR,
        )
        return 1

    database = DatabaseManager(config.database_path())
    try:
        database.initialize()
    except Exception as exc:
        log.exception("Could not initialize the database")
        wx.MessageBox(
            f"BabyMonitor could not open its database:\n\n{database.path}\n\n{exc}",
            APP_NAME,
            wx.OK | wx.ICON_ERROR,
        )
        return 1

    try:
        sweep_orphaned_temp_files()
    except Exception:
        log.exception("Could not sweep orphaned temporary screenshots")

    try:
        frame = MainFrame(config, database)
    except Exception as exc:
        log.exception("Could not create the main window")
        wx.MessageBox(
            f"BabyMonitor could not create its main window:\n\n{exc}",
            APP_NAME,
            wx.OK | wx.ICON_ERROR,
        )
        return 1
    app.SetTopWindow(frame)
    frame.present_on_launch()
    app.MainLoop()

    # Keep the checker alive for the full lifetime of the process.
    del single_instance
    log.info("BabyMonitor exited")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
