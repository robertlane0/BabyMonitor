"""Main window, menus, status bar, worker wiring, and maintenance actions."""

from __future__ import annotations

import csv
import json
import logging
import os
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any

import wx

from .. import __version__
from ..capture import (
    CaptureResult,
    capture_screenshot,
    dependency_install_hint,
    dependency_status,
    tesseract_languages,
)
from ..config import APP_NAME, ConfigManager
from ..database import DatabaseManager
from ..region import CaptureRegion, region_from_capture_config
from ..retention import resolve_archive_path
from ..worker import (
    STATE_CAPTURING,
    STATE_PAUSED,
    STATE_RUNNING,
    STATE_STOPPED,
    CaptureController,
    CaptureOutcome,
)
from .control_panel import ControlPanel
from .history_panel import HistoryPanel
from .icons import make_status_icon
from .preferences_dialog import PreferencesDialog
from .region_selector import RegionSelectorDialog
from .tray_icon import TrayIcon

log = logging.getLogger(__name__)

RUNNING_STATES = {STATE_RUNNING, STATE_CAPTURING}
STATE_LABELS = {
    STATE_RUNNING: "Running",
    STATE_CAPTURING: "Capturing…",
    STATE_PAUSED: "Paused",
    STATE_STOPPED: "Stopped",
}


def format_size(size: int) -> str:
    value = float(max(0, size))
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024 or unit == "TB":
            if unit == "B":
                return f"{int(value)} {unit}"
            return f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} TB"


def format_countdown(seconds: int) -> str:
    seconds = max(0, int(seconds))
    hours, remainder = divmod(seconds, 3600)
    minutes, secs = divmod(remainder, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"


class MainFrame(wx.Frame):
    """BabyMonitor's main presentation window."""

    def __init__(self, config: ConfigManager, database: DatabaseManager) -> None:
        super().__init__(
            None,
            title=f"{APP_NAME} — Screenshot OCR Logger",
            size=(1024, 720),
        )
        self.SetMinSize((800, 560))
        self.SetIcon(make_status_icon("STOPPED"))

        self._config = config
        self._db = database
        self._shutting_down = False
        self._force_quit = False
        self._session_counts = {"captures": 0, "with_text": 0, "empty": 0}
        self._storage_text = "DB: — | Saved Images: —"
        self._storage_thread: threading.Thread | None = None
        self._last_storage_refresh = 0.0
        self._status_note = ""
        self._status_note_until = 0.0
        self._own_window_active = threading.Event()
        self._missing_dependencies: list[str] = []
        self._dependencies_checked = False
        self._region_selection_active = False
        self._resume_after_region_selection = False

        self._build_menus()
        self._build_status_bar()
        self._build_ui()

        self._controller = CaptureController(
            self._config.snapshot,
            self._db,
            on_result=lambda outcome: self._call_ui(self._handle_capture_result, outcome),
            on_state=lambda state: self._call_ui(self._handle_worker_state, state),
            on_skip=lambda reason: self._call_ui(self._handle_skip, reason),
            on_warning=lambda message: self._call_ui(self._handle_warning, message),
            on_error=lambda message: self._call_ui(self._handle_worker_error, message),
            on_auto_stop=lambda message: self._call_ui(self._handle_auto_stop, message),
            own_window_active=self._own_window_active.is_set,
        )
        self._tray: TrayIcon | None = self._create_tray()

        self.Bind(wx.EVT_CLOSE, self._on_close)
        self.Bind(wx.EVT_ACTIVATE, self._on_activate)
        self._timer = wx.Timer(self)
        self.Bind(wx.EVT_TIMER, self._on_status_timer, self._timer)
        self._timer.Start(1000)

        self._refresh_dependencies(show_dialog=False)
        self._update_state_ui(STATE_STOPPED)
        self._update_status_fields()
        wx.CallAfter(self._initial_setup)

    # ------------------------------------------------------------------ menu UI
    def _add_menu_item(
        self,
        menu: wx.Menu,
        item_id: int,
        label: str,
        handler: Any,
        help_text: str = "",
    ) -> wx.MenuItem:
        item = menu.Append(item_id, label, help_text)
        self.Bind(wx.EVT_MENU, handler, id=item_id)
        return item

    def _build_menus(self) -> None:
        menu_bar = wx.MenuBar()
        self._ids = {
            "export": int(wx.NewIdRef()),
            "select_region": int(wx.NewIdRef()),
            "open_db": int(wx.NewIdRef()),
            "minimize": int(wx.NewIdRef()),
            "start": int(wx.NewIdRef()),
            "pause": int(wx.NewIdRef()),
            "capture_now": int(wx.NewIdRef()),
            "purge": int(wx.NewIdRef()),
            "vacuum": int(wx.NewIdRef()),
            "preferences": int(wx.NewIdRef()),
            "dependencies": int(wx.NewIdRef()),
        }

        file_menu = wx.Menu()
        self._add_menu_item(
            file_menu,
            self._ids["export"],
            "&Export Results…\tCtrl+E",
            self._on_export_results,
            "Export the currently filtered results as CSV or JSON.",
        )
        file_menu.AppendSeparator()
        self._add_menu_item(
            file_menu,
            self._ids["open_db"],
            "Open Database Folder",
            self._on_open_database_folder,
        )
        self._add_menu_item(
            file_menu,
            self._ids["minimize"],
            "Minimize to Tray",
            self._on_minimize_to_tray,
        )
        file_menu.AppendSeparator()
        file_menu.Append(wx.ID_EXIT, "Quit\tCtrl+Q")
        self.Bind(wx.EVT_MENU, lambda _event: self._request_quit(), id=wx.ID_EXIT)
        menu_bar.Append(file_menu, "&File")

        capture_menu = wx.Menu()
        self._start_menu_item = self._add_menu_item(
            capture_menu,
            self._ids["start"],
            "Start / Resume\tCtrl+R",
            lambda _event: self.start_capture(),
        )
        self._pause_menu_item = self._add_menu_item(
            capture_menu,
            self._ids["pause"],
            "Pause\tCtrl+P",
            lambda _event: self.pause_capture(),
        )
        capture_menu.AppendSeparator()
        self._capture_now_menu_item = self._add_menu_item(
            capture_menu,
            self._ids["capture_now"],
            "Capture Now\tCtrl+Space",
            lambda _event: self.capture_now(),
        )
        capture_menu.AppendSeparator()
        self._add_menu_item(
            capture_menu,
            self._ids["select_region"],
            "Select Screen Region…",
            self._on_select_region,
        )
        menu_bar.Append(capture_menu, "&Capture")

        tools_menu = wx.Menu()
        self._add_menu_item(
            tools_menu,
            self._ids["purge"],
            'Purge "No Text" Records…',
            self._on_purge_no_text,
        )
        self._add_menu_item(
            tools_menu,
            self._ids["vacuum"],
            "Vacuum Database",
            self._on_vacuum_database,
        )
        tools_menu.AppendSeparator()
        self._add_menu_item(
            tools_menu,
            self._ids["preferences"],
            "Preferences…\tCtrl+,",
            self._on_preferences,
        )
        menu_bar.Append(tools_menu, "&Tools")

        help_menu = wx.Menu()
        self._add_menu_item(
            help_menu,
            self._ids["dependencies"],
            "Check Dependencies",
            self._on_check_dependencies,
        )
        help_menu.AppendSeparator()
        help_menu.Append(wx.ID_ABOUT, "About BabyMonitor")
        self.Bind(wx.EVT_MENU, self._on_about, id=wx.ID_ABOUT)
        menu_bar.Append(help_menu, "&Help")

        self.SetMenuBar(menu_bar)
        self._accel_table = wx.AcceleratorTable(
            [
                (wx.ACCEL_CTRL, ord("R"), self._ids["start"]),
                (wx.ACCEL_CTRL, ord("P"), self._ids["pause"]),
                (wx.ACCEL_CTRL, wx.WXK_SPACE, self._ids["capture_now"]),
                (wx.ACCEL_CTRL, ord(","), self._ids["preferences"]),
                (wx.ACCEL_CTRL, ord("E"), self._ids["export"]),
                (wx.ACCEL_CTRL, ord("Q"), wx.ID_EXIT),
            ]
        )
        self.SetAcceleratorTable(self._accel_table)

    def _build_status_bar(self) -> None:
        self.CreateStatusBar(4)
        self.SetStatusWidths([-1, 180, 320, 300])
        self.SetStatusText("Stopped", 0)
        self.SetStatusText("Next capture —", 1)
        self.SetStatusText("Captures: 0 | With Text: 0 | Empty: 0", 2)
        self.SetStatusText(self._storage_text, 3)

    def _build_ui(self) -> None:
        panel = wx.Panel(self)
        sizer = wx.BoxSizer(wx.VERTICAL)
        self.control_panel = ControlPanel(
            panel,
            self._config,
            on_toggle=self._on_toggle_capture,
            on_capture_now=self.capture_now,
            on_settings_changed=self._on_control_settings_changed,
            on_select_region=self._on_select_region,
        )
        self.history_panel = HistoryPanel(panel, self._db, self._config)
        sizer.Add(self.control_panel, 0, wx.EXPAND | wx.ALL, 8)
        sizer.Add(self.history_panel, 1, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 8)
        panel.SetSizer(sizer)
        self._main_panel = panel

    def _create_tray(self) -> TrayIcon | None:
        # wx.adv.TaskBarIcon.IsAvailable() returns False on some KDE Wayland
        # setups even when a legacy tray icon still installs successfully, so
        # probe by actually creating the icon and checking IsIconInstalled().
        try:
            tray = TrayIcon(
                on_toggle_visibility=self._toggle_window_visibility,
                on_toggle_capture=self._on_toggle_capture,
                on_capture_now=self.capture_now,
                on_quit=self._request_quit,
                get_state=lambda: self._controller.state,
                is_window_shown=lambda: self.IsShown() and not self.IsIconized(),
            )
        except Exception:
            log.exception("Could not create the system tray icon")
            return None
        if not tray.is_working():
            log.info("No system tray icon could be installed on this desktop")
            tray.remove()
            return None
        return tray

    # ------------------------------------------------------------- lifecycle
    def present_on_launch(self) -> None:
        start_minimized = bool(self._config.get("ui.start_minimized", False))
        if start_minimized and self._tray is not None:
            self._own_window_active.clear()
            self.Hide()
        else:
            self.Show()
            self.Raise()

    def _initial_setup(self) -> None:
        if self._shutting_down:
            return
        self._refresh_storage_stats(force=True)
        if self._missing_dependencies:
            if not self.IsShown():
                self.Show()
                self.Raise()
            self._set_status_note(
                "Missing dependencies: " + ", ".join(self._missing_dependencies), 30
            )
            self._show_dependency_alert()
            return
        if not self._dependencies_checked:
            self._check_language_warning()
            self._dependencies_checked = True
        if bool(self._config.get("capture.autostart_on_launch", False)):
            self.start_capture()

    def _on_activate(self, event: wx.ActivateEvent) -> None:
        if event.GetActive():
            self._own_window_active.set()
        else:
            self._own_window_active.clear()
        event.Skip()

    def _toggle_window_visibility(self) -> None:
        if self.IsShown() and not self.IsIconized():
            self._own_window_active.clear()
            self.Hide()
        else:
            self.Show()
            self.Iconize(False)
            self.Raise()

    def _on_close(self, event: wx.CloseEvent) -> None:
        minimize_to_tray = bool(self._config.get("ui.minimize_to_tray", True))
        if (
            not self._force_quit
            and minimize_to_tray
            and self._tray is not None
        ):
            self._own_window_active.clear()
            self.Hide()
            self._set_status_note("Minimized to system tray", 5)
            event.Veto()
            return
        self._shutdown()
        event.Skip()

    def _shutdown(self) -> None:
        if self._shutting_down:
            return
        self._shutting_down = True
        try:
            self._timer.Stop()
        except Exception:
            pass
        self._controller.stop(timeout=10.0)
        try:
            self._config.save()
        except OSError:
            log.exception("Could not save configuration during shutdown")
        if self._tray is not None:
            self._tray.remove()
            self._tray = None

    def _request_quit(self) -> None:
        self._force_quit = True
        self.Close()

    # ------------------------------------------------------------- capture flow
    def _call_ui(self, callback: Any, *args: Any) -> None:
        if not self._shutting_down:
            wx.CallAfter(callback, *args)

    def _on_toggle_capture(self) -> None:
        state = self._controller.state
        if state in RUNNING_STATES:
            self.pause_capture()
        else:
            self.start_capture()

    def _region_capture_ready(self) -> bool:
        if str(self._config.get("capture.mode", "FULLSCREEN")) != "REGION":
            return True
        region = region_from_capture_config(self._config.get("capture"))
        if region.meets_minimum:
            return True
        self._set_status_note("Select a screen region before capturing", 10)
        if not self.IsShown():
            self.Show()
            self.Raise()
        wx.MessageBox(
            "Selected Region capture mode needs a bounding box.\n\n"
            "Use Capture → Select Screen Region… and drag a rectangle first.",
            "Select Screen Region",
            wx.OK | wx.ICON_INFORMATION,
            self,
        )
        return False

    def start_capture(self) -> None:
        if self._missing_dependencies:
            self._show_dependency_alert()
            return
        if not self._region_capture_ready():
            return
        if self._controller.state == STATE_PAUSED and self._controller.is_alive():
            self._controller.resume()
            self._set_status_note("Capture resumed", 4)
        elif not self._controller.is_alive():
            self._controller.start()
            self._set_status_note("Capture started", 4)
        self._update_state_ui(self._controller.state)

    def pause_capture(self) -> None:
        self._controller.pause()
        self._set_status_note("Capture paused", 4)
        self._update_state_ui(STATE_PAUSED)

    def capture_now(self) -> None:
        if self._missing_dependencies:
            self._show_dependency_alert()
            return
        if not self._region_capture_ready():
            return
        self._controller.trigger_now()
        self._set_status_note("Manual capture requested", 4)

    def _on_select_region(self, _event: wx.CommandEvent | None = None) -> None:
        if self._shutting_down or self._region_selection_active:
            return
        if self._missing_dependencies:
            self._show_dependency_alert()
            return
        self._region_selection_active = True
        self._resume_after_region_selection = (
            self._controller.state in RUNNING_STATES
            or (self._controller.is_alive() and not self._controller.is_paused)
        )
        if self._resume_after_region_selection:
            self._controller.pause()
            self._update_state_ui(STATE_PAUSED)
        self._own_window_active.clear()
        self._set_status_note("Preparing screen region selector…", 30)
        self._update_status_fields()
        self.Hide()
        # Give the compositor time to unmap this window before Spectacle runs.
        wx.CallLater(300, self._begin_region_capture)

    def _begin_region_capture(self) -> None:
        if self._shutting_down:
            self._region_selection_active = False
            return
        controller = self._controller

        def work() -> None:
            deadline = time.monotonic() + 15.0
            while (
                controller.state == STATE_CAPTURING
                and not self._shutting_down
                and time.monotonic() < deadline
            ):
                time.sleep(0.1)
            time.sleep(0.15)
            if self._shutting_down:
                return
            try:
                result = capture_screenshot("FULLSCREEN")
            except Exception as exc:
                log.exception("Region selector desktop capture failed")
                result = CaptureResult(
                    False,
                    None,
                    0,
                    f"Could not capture the desktop: {exc}",
                )
            wx.CallAfter(self._on_region_capture_result, result)

        threading.Thread(
            target=work,
            name="region-selector-capture",
            daemon=True,
        ).start()

    def _on_region_capture_result(self, result: CaptureResult) -> None:
        path = result.path
        try:
            if self._shutting_down:
                return
            if not result.success or path is None:
                self._finish_region_selection()
                self._set_status_note("Region capture failed", 12)
                wx.MessageBox(
                    "Could not capture the desktop for region selection:\n\n"
                    + (result.error_message or "Unknown capture error."),
                    "Select Screen Region",
                    wx.OK | wx.ICON_ERROR,
                    self,
                )
                return

            # The screenshot is already captured; restore the main window so the
            # selector has a visible, focusable parent on every window manager.
            self.Show()
            self.Iconize(False)
            self.Raise()
            dialog = None
            selected: CaptureRegion | None = None
            try:
                dialog = RegionSelectorDialog(
                    self,
                    path,
                    initial_region=region_from_capture_config(
                        self._config.get("capture")
                    ),
                )
                modal_result = dialog.ShowModal()
                if modal_result == wx.ID_OK:
                    selected = dialog.get_region()
            finally:
                if dialog is not None:
                    dialog.Destroy()

            if self._shutting_down:
                return
            if selected is not None:
                self._config.update_section(
                    "capture",
                    {"mode": "REGION", "region": selected.to_dict()},
                )
                self.control_panel.update_from_config()
                self._set_status_note(
                    "Selected region saved: "
                    f"{selected.width} × {selected.height} at "
                    f"({selected.x}, {selected.y})",
                    12,
                )
            else:
                self._set_status_note("Region selection cancelled", 6)
            self._finish_region_selection()
        except Exception as exc:
            log.exception("Region selection failed")
            self._finish_region_selection()
            wx.MessageBox(
                f"Could not select a screen region:\n\n{exc}",
                "Select Screen Region",
                wx.OK | wx.ICON_ERROR,
                self,
            )
        finally:
            if path is not None:
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    log.warning("Could not remove region-selector screenshot", exc_info=True)

    def _finish_region_selection(self) -> None:
        if self._shutting_down:
            return
        self._region_selection_active = False
        self.Show()
        self.Iconize(False)
        self.Raise()
        if self._resume_after_region_selection and self._controller.is_alive():
            self._controller.resume()
        self._resume_after_region_selection = False
        self._update_state_ui(self._controller.state)
        self._update_status_fields()

    def _on_control_settings_changed(self) -> None:
        if self._shutting_down:
            return
        self._controller.apply_settings()
        self._update_status_fields()

    def _handle_worker_state(self, state: str) -> None:
        if self._shutting_down:
            return
        self._update_state_ui(state)

    def _update_state_ui(self, state: str) -> None:
        running = state in RUNNING_STATES
        missing = bool(self._missing_dependencies)
        self.control_panel.set_running(running)
        self._start_menu_item.Enable(not running and not missing)
        self._pause_menu_item.Enable(running)
        self._capture_now_menu_item.Enable(not missing)
        try:
            self.SetIcon(make_status_icon("MISSING" if missing else state))
        except Exception:
            pass
        if self._tray is not None:
            self._tray.set_state("MISSING" if missing else state)
        self._update_status_fields()

    def _handle_capture_result(self, outcome: CaptureOutcome) -> None:
        if self._shutting_down:
            return
        record = outcome.record
        if record:
            self._session_counts["captures"] += 1
            if record.get("ocr_status") == "TEXT_FOUND":
                self._session_counts["with_text"] += 1
                self._set_status_note(
                    f"Captured text ({record.get('word_count', 0)} words)", 8
                )
            else:
                self._session_counts["empty"] += 1
                if record.get("ocr_status") in ("CAPTURE_ERROR", "OCR_ERROR"):
                    self._set_status_note(
                        f"{record.get('ocr_status', 'Error')}: "
                        f"{record.get('error_message', 'unknown error')}",
                        12,
                    )
                else:
                    self._set_status_note("Capture recorded: no text detected", 6)
            if outcome.warning:
                self._set_status_note(outcome.warning, 15)
        self.history_panel.refresh(delay_ms=200)
        self._refresh_storage_stats(force=True)
        self._update_status_fields()

    def _handle_skip(self, reason: str) -> None:
        if self._shutting_down:
            return
        self._set_status_note(f"Skipped: {reason}", 8)
        self._update_status_fields()

    def _handle_warning(self, message: str) -> None:
        if self._shutting_down:
            return
        self._set_status_note(message, 20)
        self._update_status_fields()

    def _handle_auto_stop(self, message: str) -> None:
        if self._shutting_down or not self._controller.is_paused:
            return
        self._set_status_note(message, 900)
        if self._tray is not None:
            self._tray.show_notification(APP_NAME, message)
        self._update_status_fields()

    def _handle_worker_error(self, message: str) -> None:
        if self._shutting_down:
            return
        log.error("Capture worker: %s", message)
        self._set_status_note(message, 20)
        self._update_status_fields()

    # ---------------------------------------------------------------- status bar
    def _set_status_note(self, message: str, seconds: float = 8.0) -> None:
        self._status_note = message.strip()
        self._status_note_until = time.monotonic() + max(1.0, seconds)

    def _on_status_timer(self, _event: wx.TimerEvent) -> None:
        if self._shutting_down:
            return
        self._update_status_fields()
        self._refresh_storage_stats(force=False)

    def _update_status_fields(self) -> None:
        if self._shutting_down:
            return
        snapshot = self._controller.snapshot()
        state = str(snapshot["state"])
        if self._missing_dependencies:
            engine = "Dependencies missing"
        elif snapshot.get("auto_stopped") and state == STATE_PAUSED:
            engine = "Auto-stopped — no OCR text"
        else:
            engine = STATE_LABELS.get(state, state.title())
        if self._status_note and time.monotonic() < self._status_note_until:
            engine = f"{engine} — {self._status_note}"
        elif time.monotonic() >= self._status_note_until:
            self._status_note = ""

        if self._missing_dependencies:
            countdown = "Next capture —"
        elif state == STATE_CAPTURING:
            countdown = "Capturing now…"
        elif state == STATE_RUNNING and snapshot["seconds_until_next"] is not None:
            countdown = f"Next capture in {format_countdown(int(snapshot['seconds_until_next']))}"
        elif state == STATE_PAUSED:
            countdown = "Timer paused"
        elif state == STATE_STOPPED:
            countdown = "Start to begin polling"
        else:
            countdown = "Next capture —"

        counters = (
            f"Captures: {self._session_counts['captures']} | "
            f"With Text: {self._session_counts['with_text']} | "
            f"Empty: {self._session_counts['empty']}"
        )
        self.SetStatusText(engine, 0)
        self.SetStatusText(countdown, 1)
        self.SetStatusText(counters, 2)
        self.SetStatusText(self._storage_text, 3)

    def _refresh_storage_stats(self, *, force: bool) -> None:
        if self._shutting_down:
            return
        now = time.monotonic()
        if not force and now - self._last_storage_refresh < 8.0:
            return
        if self._storage_thread is not None and self._storage_thread.is_alive():
            return
        self._last_storage_refresh = now
        database = self._db

        def load() -> None:
            try:
                size = database.database_size()
                counts = database.counts()
                text = f"DB: {format_size(size)} | Saved Images: {counts['saved_images']}"
            except Exception:
                log.exception("Could not read storage statistics")
                return
            if not self._shutting_down:
                wx.CallAfter(self._apply_storage_stats, text)

        self._storage_thread = threading.Thread(
            target=load, name="storage-stats", daemon=True
        )
        self._storage_thread.start()

    def _apply_storage_stats(self, text: str) -> None:
        if self._shutting_down:
            return
        self._storage_text = text
        self.SetStatusText(text, 3)

    # --------------------------------------------------------------- maintenance
    def _on_export_results(self, _event: wx.CommandEvent) -> None:
        default_name = f"babymonitor-{datetime.now().strftime('%Y%m%d-%H%M%S')}.csv"
        dialog = wx.FileDialog(
            self,
            "Export Results",
            defaultFile=default_name,
            wildcard="CSV files (*.csv)|*.csv|JSON files (*.json)|*.json",
            style=wx.FD_SAVE | wx.FD_OVERWRITE_PROMPT,
        )
        if dialog.ShowModal() != wx.ID_OK:
            dialog.Destroy()
            return
        path = Path(dialog.GetPath())
        selected_format = "json" if dialog.GetFilterIndex() == 1 else "csv"
        dialog.Destroy()
        if path.suffix.lower() not in {".csv", ".json"}:
            path = path.with_suffix(f".{selected_format}")
        export_format = "json" if path.suffix.lower() == ".json" else "csv"
        params = self.history_panel.current_query_params()
        self._set_status_note(f"Exporting {export_format.upper()}…", 30)
        self._update_status_fields()

        def work() -> None:
            try:
                rows = self._db.query_captures(**params, limit=None, offset=0)
                self._write_export(path, export_format, rows)
                wx.CallAfter(self._on_export_done, path, len(rows), None)
            except Exception as exc:
                log.exception("Export failed")
                wx.CallAfter(self._on_export_done, path, 0, str(exc))

        threading.Thread(target=work, name="export", daemon=True).start()

    @staticmethod
    def _write_export(path: Path, export_format: str, rows: list[dict[str, Any]]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(path.name + ".part")
        try:
            if export_format == "json":
                with temporary.open("w", encoding="utf-8") as handle:
                    json.dump(rows, handle, indent=2, ensure_ascii=False, default=str)
                    handle.write("\n")
            else:
                fieldnames = [
                    "id",
                    "captured_at",
                    "capture_mode",
                    "has_text",
                    "ocr_status",
                    "ocr_text",
                    "char_count",
                    "word_count",
                    "avg_confidence",
                    "processing_ms",
                    "image_saved",
                    "image_path",
                    "image_hash",
                    "error_message",
                ]
                with temporary.open("w", encoding="utf-8", newline="") as handle:
                    writer = csv.DictWriter(handle, fieldnames=fieldnames, extrasaction="ignore")
                    writer.writeheader()
                    for row in rows:
                        writer.writerow(row)
            os.replace(temporary, path)
        except Exception:
            temporary.unlink(missing_ok=True)
            raise

    def _on_export_done(self, path: Path, count: int, error: str | None) -> None:
        if self._shutting_down:
            return
        if error:
            self._set_status_note(f"Export failed: {error}", 20)
            wx.MessageBox(
                f"Could not export results:\n{error}",
                "Export Failed",
                wx.OK | wx.ICON_ERROR,
                self,
            )
        else:
            self._set_status_note(f"Exported {count} record(s) to {path.name}", 12)
        self._update_status_fields()

    def _on_open_database_folder(self, _event: wx.CommandEvent) -> None:
        folder = self._db.path.parent
        try:
            folder.mkdir(parents=True, exist_ok=True)
            if not wx.LaunchDefaultApplication(str(folder)):
                raise RuntimeError("No file manager is registered.")
        except Exception as exc:
            wx.MessageBox(
                f"Could not open the database folder:\n{exc}",
                "Open Database Folder",
                wx.OK | wx.ICON_ERROR,
                self,
            )

    def _on_minimize_to_tray(self, _event: wx.CommandEvent) -> None:
        if self._tray is not None:
            self._own_window_active.clear()
            self.Hide()
            self._set_status_note("Minimized to system tray", 5)
        else:
            self.Iconize(True)

    def _on_purge_no_text(self, _event: wx.CommandEvent) -> None:
        dialog = wx.MessageDialog(
            self,
            "Delete every capture without detected text?\n\n"
            "Any screenshots saved for those records will also be removed from disk.",
            'Purge "No Text" Records',
            wx.YES_NO | wx.NO_DEFAULT | wx.ICON_WARNING,
        )
        confirmed = dialog.ShowModal() == wx.ID_YES
        dialog.Destroy()
        if not confirmed:
            return
        self._set_status_note("Purging no-text records…", 30)
        self._update_status_fields()
        database = self._db
        archive_directory = self._config.archive_directory()

        def work() -> None:
            try:
                relative_paths = database.purge_no_text()
                removed_files = 0
                failed_files = 0
                for relative_path in relative_paths:
                    target = resolve_archive_path(archive_directory, relative_path)
                    try:
                        if target.is_file():
                            target.unlink()
                            removed_files += 1
                    except OSError:
                        failed_files += 1
                wx.CallAfter(
                    self._on_purge_done,
                    len(relative_paths),
                    removed_files,
                    failed_files,
                    None,
                )
            except Exception as exc:
                log.exception("Purge failed")
                wx.CallAfter(self._on_purge_done, 0, 0, 0, str(exc))

        threading.Thread(target=work, name="purge", daemon=True).start()

    def _on_purge_done(
        self,
        record_count: int,
        removed_files: int,
        failed_files: int,
        error: str | None,
    ) -> None:
        if self._shutting_down:
            return
        if error:
            self._set_status_note(f"Purge failed: {error}", 20)
            wx.MessageBox(
                f"Could not purge records:\n{error}",
                "Purge Failed",
                wx.OK | wx.ICON_ERROR,
                self,
            )
        else:
            message = f"Purged {record_count} record(s)"
            if removed_files:
                message += f" and {removed_files} screenshot(s)"
            if failed_files:
                message += f"; {failed_files} file(s) could not be removed"
            self._set_status_note(message, 12)
        self.history_panel.refresh()
        self._refresh_storage_stats(force=True)
        self._update_status_fields()

    def _on_vacuum_database(self, _event: wx.CommandEvent) -> None:
        self._set_status_note("Vacuuming database…", 30)
        self._update_status_fields()
        database = self._db

        def work() -> None:
            try:
                database.vacuum()
                wx.CallAfter(self._on_vacuum_done, None)
            except Exception as exc:
                log.exception("Vacuum failed")
                wx.CallAfter(self._on_vacuum_done, str(exc))

        threading.Thread(target=work, name="vacuum", daemon=True).start()

    def _on_vacuum_done(self, error: str | None) -> None:
        if self._shutting_down:
            return
        if error:
            self._set_status_note(f"Vacuum failed: {error}", 20)
        else:
            self._set_status_note("Database vacuum complete", 10)
        self._refresh_storage_stats(force=True)
        self._update_status_fields()

    # ------------------------------------------------------------------ dialogs
    def _on_preferences(self, _event: wx.CommandEvent) -> None:
        dialog = PreferencesDialog(self, self._config)
        try:
            if dialog.ShowModal() != wx.ID_OK:
                return
            result = dialog.get_result()
            if result is None:
                return
            self._config.replace(result)
        except Exception as exc:
            log.exception("Could not apply preferences")
            wx.MessageBox(
                f"Could not apply preferences:\n{exc}",
                "Preferences",
                wx.OK | wx.ICON_ERROR,
                self,
            )
            return
        finally:
            dialog.Destroy()
        self.control_panel.update_from_config()
        self._controller.apply_settings()
        self._update_state_ui(self._controller.state)
        self._set_status_note("Preferences saved", 6)

    def _on_check_dependencies(self, _event: wx.CommandEvent) -> None:
        self._refresh_dependencies(show_dialog=True)

    def _refresh_dependencies(self, *, show_dialog: bool) -> None:
        statuses = dependency_status()
        self._missing_dependencies = [name for name, ok in statuses.items() if not ok]
        available = not self._missing_dependencies
        self.control_panel.set_capture_enabled(available)
        self._capture_now_menu_item.Enable(available)
        if self._tray is not None:
            self._tray.set_state(
                "MISSING" if self._missing_dependencies else self._controller.state
            )
        self._update_state_ui(self._controller.state)
        if not show_dialog:
            return

        lines = [
            f"Spectacle: {'found' if statuses.get('spectacle') else 'MISSING'}",
            f"Tesseract: {'found' if statuses.get('tesseract') else 'MISSING'}",
        ]
        languages = tesseract_languages()
        if languages:
            lines.append("Installed OCR languages: " + ", ".join(languages))
            configured = str(self._config.get("ocr.language", "eng"))
            requested = [part for part in configured.split("+") if part]
            missing_languages = [part for part in requested if part not in languages]
            if missing_languages:
                lines.append(
                    "Configured language(s) missing: " + ", ".join(missing_languages)
                )
        if self._missing_dependencies:
            lines.append("")
            lines.append(dependency_install_hint())
            wx.MessageBox(
                "\n".join(lines),
                "Missing Dependencies",
                wx.OK | wx.ICON_WARNING,
                self,
            )
        else:
            lines.append("")
            lines.append("Capture and OCR are ready.")
            wx.MessageBox(
                "\n".join(lines),
                "Dependencies",
                wx.OK | wx.ICON_INFORMATION,
                self,
            )

    def _show_dependency_alert(self) -> None:
        if not self._missing_dependencies:
            return
        wx.MessageBox(
            "BabyMonitor cannot capture until these tools are available:\n\n"
            + "\n".join(f"  • {name}" for name in self._missing_dependencies)
            + "\n\n"
            + dependency_install_hint(),
            "Missing Dependencies",
            wx.OK | wx.ICON_WARNING,
            self,
        )

    def _check_language_warning(self) -> None:
        languages = tesseract_languages()
        if not languages:
            return
        configured = str(self._config.get("ocr.language", "eng"))
        missing = [part for part in configured.split("+") if part and part not in languages]
        if missing:
            self._set_status_note(
                "OCR language pack not installed: " + ", ".join(missing), 20
            )

    def _on_about(self, _event: wx.CommandEvent) -> None:
        wx.MessageBox(
            f"BabyMonitor {__version__}\n\n"
            "Local screenshot OCR logging for KDE Plasma.\n"
            "Captures with Spectacle, extracts text with Tesseract, and stores "
            "a searchable SQLite history.\n\n"
            f"Database: {self._db.path}\n"
            f"wxPython: {wx.version()}\n"
            f"Python: {sys.version.split()[0]}\n\n"
            "Licensed under the MIT License.",
            f"About {APP_NAME}",
            wx.OK | wx.ICON_INFORMATION,
            self,
        )
