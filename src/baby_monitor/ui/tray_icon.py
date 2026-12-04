"""System tray icon with state-aware iconography and capture controls."""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

import wx
import wx.adv

from .icons import make_status_icon

log = logging.getLogger(__name__)

RUNNING_STATES = {"RUNNING", "CAPTURING"}


class TrayIcon(wx.adv.TaskBarIcon):
    """Task bar icon delegating actions to the main frame."""

    def __init__(
        self,
        *,
        on_toggle_visibility: Callable[[], None],
        on_toggle_capture: Callable[[], None],
        on_capture_now: Callable[[], None],
        on_quit: Callable[[], None],
        get_state: Callable[[], str],
        is_window_shown: Callable[[], bool],
    ) -> None:
        super().__init__()
        self._on_toggle_visibility = on_toggle_visibility
        self._on_toggle_capture = on_toggle_capture
        self._on_capture_now = on_capture_now
        self._on_quit = on_quit
        self._get_state = get_state
        self._is_window_shown = is_window_shown
        self._state = "STOPPED"
        self._destroyed = False

        self._id_visibility = wx.NewIdRef()
        self._id_toggle_capture = wx.NewIdRef()
        self._id_capture_now = wx.NewIdRef()
        self._id_quit = wx.NewIdRef()
        self.Bind(wx.EVT_MENU, self._handle_visibility, id=self._id_visibility)
        self.Bind(wx.EVT_MENU, self._handle_toggle_capture, id=self._id_toggle_capture)
        self.Bind(wx.EVT_MENU, self._handle_capture_now, id=self._id_capture_now)
        self.Bind(wx.EVT_MENU, self._handle_quit, id=self._id_quit)
        self.Bind(wx.adv.EVT_TASKBAR_LEFT_DOWN, self._handle_visibility)

        self.set_state("STOPPED")

    @staticmethod
    def is_supported() -> bool:
        """Legacy availability check; some working trays report False here."""
        try:
            return bool(wx.adv.TaskBarIcon.IsAvailable())
        except Exception:
            return False

    def is_working(self) -> bool:
        try:
            return bool(self.IsIconInstalled())
        except Exception:
            return False

    def CreatePopupMenu(self) -> wx.Menu:  # noqa: N802 - wx API
        menu = wx.Menu()
        show_label = "Hide Window" if self._is_window_shown() else "Show Window"
        menu.Append(self._id_visibility, show_label)
        menu.AppendSeparator()
        state = self._get_state()
        if state in RUNNING_STATES:
            capture_label = "Pause Capture"
        elif state == "PAUSED":
            capture_label = "Resume Capture"
        else:
            capture_label = "Start Capture"
        toggle_item = menu.Append(self._id_toggle_capture, capture_label)
        capture_now_item = menu.Append(self._id_capture_now, "Capture Now")
        if state == "MISSING":
            toggle_item.Enable(False)
            capture_now_item.Enable(False)
        menu.AppendSeparator()
        menu.Append(self._id_quit, "Exit BabyMonitor")
        return menu

    def set_state(self, state: str) -> None:
        if self._destroyed:
            return
        self._state = state
        if state in RUNNING_STATES:
            description = "Capturing" if state == "CAPTURING" else "Running"
        elif state == "PAUSED":
            description = "Paused"
        elif state == "MISSING":
            description = "Dependencies missing"
        else:
            description = "Stopped"
        try:
            self.SetIcon(make_status_icon(state), f"BabyMonitor — {description}")
        except Exception:
            log.exception("Could not update system tray icon")

    def show_notification(self, title: str, message: str) -> None:
        if self._destroyed:
            return
        try:
            self.ShowBalloon(title, message, 8000, wx.ICON_INFORMATION)
        except Exception:
            log.debug("Could not show tray notification", exc_info=True)

    def remove(self) -> None:
        if self._destroyed:
            return
        self._destroyed = True
        try:
            self.RemoveIcon()
        except Exception:
            log.debug("Could not remove tray icon", exc_info=True)
        try:
            self.Destroy()
        except Exception:
            log.debug("Could not destroy tray icon", exc_info=True)

    # ----------------------------------------------------------------- actions
    def _invoke(self, callback: Callable[[], None], label: str) -> None:
        try:
            callback()
        except Exception:
            log.exception("Tray action failed: %s", label)

    def _handle_visibility(self, _event: Any) -> None:
        self._invoke(self._on_toggle_visibility, "toggle visibility")

    def _handle_toggle_capture(self, _event: Any) -> None:
        self._invoke(self._on_toggle_capture, "toggle capture")

    def _handle_capture_now(self, _event: Any) -> None:
        self._invoke(self._on_capture_now, "capture now")

    def _handle_quit(self, _event: Any) -> None:
        self._invoke(self._on_quit, "quit")
