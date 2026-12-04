"""Top control bar for capture cadence, target, and image retention."""

from __future__ import annotations

from collections.abc import Callable

import wx

from ..config import (
    CAPTURE_MODE_LABELS,
    MAX_INTERVAL_SECONDS,
    MIN_INTERVAL_SECONDS,
    SAVE_POLICY_LABELS,
    ConfigManager,
)
from ..region import CaptureRegion

_MODE_VALUES = list(CAPTURE_MODE_LABELS)
_POLICY_VALUES = list(SAVE_POLICY_LABELS)


class ControlPanel(wx.Panel):
    """Compact live settings panel anchored above the history workspace."""

    def __init__(
        self,
        parent: wx.Window,
        config: ConfigManager,
        *,
        on_toggle: Callable[[], None],
        on_capture_now: Callable[[], None],
        on_settings_changed: Callable[[], None],
        on_select_region: Callable[[], None],
    ) -> None:
        super().__init__(parent)
        self._config = config
        self._on_toggle = on_toggle
        self._on_capture_now = on_capture_now
        self._on_settings_changed = on_settings_changed
        self._on_select_region = on_select_region
        self._loading = True
        self._capture_enabled = True

        self._build()
        self.update_from_config()
        self._loading = False

    # ------------------------------------------------------------------ layout
    def _build(self) -> None:
        outer = wx.BoxSizer(wx.HORIZONTAL)

        capture_box = wx.StaticBoxSizer(
            wx.StaticBox(self, label="Capture Schedule"), wx.VERTICAL
        )
        capture_grid = wx.FlexGridSizer(cols=2, vgap=6, hgap=8)
        capture_grid.AddGrowableCol(1, 1)
        capture_grid.Add(
            wx.StaticText(self, label="Every"),
            0,
            wx.ALIGN_CENTER_VERTICAL,
        )
        interval_row = wx.BoxSizer(wx.HORIZONTAL)
        self.interval_ctrl = wx.SpinCtrl(
            self,
            min=MIN_INTERVAL_SECONDS,
            max=MAX_INTERVAL_SECONDS,
            initial=30,
            size=(90, -1),
        )
        self.interval_ctrl.SetToolTip("How often to capture (minimum 2 seconds).")
        interval_row.Add(self.interval_ctrl, 0, wx.ALIGN_CENTER_VERTICAL)
        self.unit_choice = wx.Choice(self, choices=["Seconds", "Minutes"], size=(110, -1))
        interval_row.Add(self.unit_choice, 0, wx.ALIGN_CENTER_VERTICAL | wx.LEFT, 6)
        capture_grid.Add(interval_row, 1, wx.EXPAND)
        capture_grid.Add(
            wx.StaticText(self, label="Target"),
            0,
            wx.ALIGN_CENTER_VERTICAL,
        )
        self.mode_choice = wx.Choice(self, choices=list(CAPTURE_MODE_LABELS.values()))
        self.mode_choice.SetToolTip(
            "What to capture. Selected Region uses a full-desktop screenshot "
            "cropped to the bounding box below."
        )
        capture_grid.Add(self.mode_choice, 1, wx.EXPAND)
        capture_grid.Add(
            wx.StaticText(self, label="Region"),
            0,
            wx.ALIGN_CENTER_VERTICAL,
        )
        region_row = wx.BoxSizer(wx.HORIZONTAL)
        self.region_label = wx.StaticText(self, label="Not selected")
        self.region_label.SetToolTip(
            "The pixel rectangle used by Selected Region capture mode."
        )
        self.select_region_button = wx.Button(self, label="Select Region…", size=(130, -1))
        self.select_region_button.SetToolTip(
            "Hide BabyMonitor, capture the desktop, and drag a bounding box."
        )
        region_row.Add(self.region_label, 1, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 8)
        region_row.Add(self.select_region_button, 0)
        capture_grid.Add(region_row, 1, wx.EXPAND)

        button_row = wx.BoxSizer(wx.HORIZONTAL)
        self.toggle_button = wx.ToggleButton(self, label="Start", size=(100, -1))
        self.toggle_button.SetToolTip("Start or pause the capture timer.")
        self.capture_now_button = wx.Button(self, label="Capture Now", size=(130, -1))
        self.capture_now_button.SetToolTip("Capture one frame immediately.")
        button_row.Add(self.toggle_button, 0)
        button_row.Add(self.capture_now_button, 0, wx.LEFT, 8)

        capture_box.Add(capture_grid, 0, wx.EXPAND | wx.ALL, 6)
        capture_box.Add(button_row, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 6)

        retention_box = wx.StaticBoxSizer(
            wx.StaticBox(self, label="Image Retention"), wx.VERTICAL
        )
        self.save_checkbox = wx.CheckBox(self, label="Save screenshots to disk")
        self.save_checkbox.SetToolTip(
            "Unchecked (default): screenshots are deleted immediately after OCR."
        )
        retention_box.Add(self.save_checkbox, 0, wx.ALL, 6)

        grid = wx.FlexGridSizer(cols=2, vgap=6, hgap=8)
        grid.AddGrowableCol(1, 1)
        grid.Add(
            wx.StaticText(self, label="Keep"),
            0,
            wx.ALIGN_CENTER_VERTICAL,
        )
        self.policy_choice = wx.Choice(self, choices=list(SAVE_POLICY_LABELS.values()))
        grid.Add(self.policy_choice, 1, wx.EXPAND)
        grid.Add(
            wx.StaticText(self, label="Folder"),
            0,
            wx.ALIGN_CENTER_VERTICAL,
        )
        self.archive_picker = wx.DirPickerCtrl(
            self,
            style=wx.DIRP_USE_TEXTCTRL,
            message="Select the screenshot archive folder",
        )
        grid.Add(self.archive_picker, 1, wx.EXPAND)

        retention_box.Add(grid, 1, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 6)

        outer.Add(capture_box, 5, wx.EXPAND | wx.RIGHT, 8)
        outer.Add(retention_box, 4, wx.EXPAND)
        self.SetSizer(outer)

        self.unit_choice.SetSelection(0)
        self.interval_ctrl.Bind(wx.EVT_SPINCTRL, self._on_interval_changed)
        self.interval_ctrl.Bind(wx.EVT_KILL_FOCUS, self._on_interval_changed)
        self.unit_choice.Bind(wx.EVT_CHOICE, self._on_unit_changed)
        self.mode_choice.Bind(wx.EVT_CHOICE, self._on_mode_changed)
        self.toggle_button.Bind(wx.EVT_TOGGLEBUTTON, self._on_toggle_clicked)
        self.capture_now_button.Bind(wx.EVT_BUTTON, self._on_capture_now_clicked)
        self.select_region_button.Bind(wx.EVT_BUTTON, self._on_select_region_clicked)
        self.save_checkbox.Bind(wx.EVT_CHECKBOX, self._on_retention_changed)
        self.policy_choice.Bind(wx.EVT_CHOICE, self._on_policy_changed)
        self.archive_picker.Bind(wx.EVT_DIRPICKER_CHANGED, self._on_archive_changed)
        archive_text = self.archive_picker.GetTextCtrl()
        if archive_text is not None:
            archive_text.Bind(wx.EVT_KILL_FOCUS, self._on_archive_changed)

    # ------------------------------------------------------------------- state
    def update_from_config(self) -> None:
        """Reload widget values from the configuration."""
        was_loading = self._loading
        self._loading = True
        try:
            seconds = int(self._config.get("capture.interval_seconds", 30))
            mode = str(self._config.get("capture.mode", "FULLSCREEN"))
            if mode not in CAPTURE_MODE_LABELS:
                mode = "FULLSCREEN"
            self.mode_choice.SetSelection(_MODE_VALUES.index(mode))
            self._set_region_summary(
                CaptureRegion.from_mapping(self._config.get("capture.region", {})),
                active=mode == "REGION",
            )

            if seconds >= 60 and seconds % 60 == 0:
                self.unit_choice.SetSelection(1)
                self.interval_ctrl.SetRange(1, MAX_INTERVAL_SECONDS // 60)
                self.interval_ctrl.SetValue(max(1, seconds // 60))
            else:
                self.unit_choice.SetSelection(0)
                self.interval_ctrl.SetRange(MIN_INTERVAL_SECONDS, MAX_INTERVAL_SECONDS)
                self.interval_ctrl.SetValue(max(MIN_INTERVAL_SECONDS, min(MAX_INTERVAL_SECONDS, seconds)))

            save_screenshots = bool(self._config.get("storage.save_screenshots", False))
            self.save_checkbox.SetValue(save_screenshots)

            policy = str(self._config.get("storage.save_policy", "ONLY_WITH_TEXT"))
            if policy not in SAVE_POLICY_LABELS:
                policy = "ONLY_WITH_TEXT"
            self.policy_choice.SetSelection(_POLICY_VALUES.index(policy))

            archive_directory = str(self._config.get("storage.archive_directory", ""))
            if archive_directory:
                self.archive_picker.SetPath(archive_directory)
            self._sync_retention_widgets()
        finally:
            self._loading = was_loading

    def set_running(self, running: bool) -> None:
        self.toggle_button.SetValue(running)
        self.toggle_button.SetLabel("Pause" if running else "Start")
        self.toggle_button.SetToolTip(
            "Pause the capture timer." if running else "Start the capture timer."
        )

    def set_capture_enabled(self, enabled: bool) -> None:
        self._capture_enabled = enabled
        self.toggle_button.Enable(enabled)
        self.capture_now_button.Enable(enabled)
        self.select_region_button.Enable(enabled)
        if not enabled:
            self.toggle_button.SetToolTip("Resolve missing dependencies before capturing.")

    def _sync_retention_widgets(self) -> None:
        enabled = self.save_checkbox.GetValue()
        self.policy_choice.Enable(enabled)
        self.archive_picker.Enable(enabled)

    # ------------------------------------------------------------------ events
    def _notify_changed(self) -> None:
        if not self._loading:
            self._on_settings_changed()

    def _on_interval_changed(self, _event: wx.SpinEvent) -> None:
        if self._loading:
            return
        units = 60 if self.unit_choice.GetSelection() == 1 else 1
        seconds = int(self.interval_ctrl.GetValue()) * units
        seconds = max(MIN_INTERVAL_SECONDS, min(MAX_INTERVAL_SECONDS, seconds))
        if seconds == int(self._config.get("capture.interval_seconds", 30)):
            return
        self._config.set("capture.interval_seconds", seconds)
        self._notify_changed()

    def _on_unit_changed(self, _event: wx.CommandEvent) -> None:
        if self._loading:
            return
        seconds = int(self._config.get("capture.interval_seconds", 30))
        if self.unit_choice.GetSelection() == 1:
            minutes = max(1, min(MAX_INTERVAL_SECONDS // 60, round(seconds / 60)))
            self.interval_ctrl.SetRange(1, MAX_INTERVAL_SECONDS // 60)
            self.interval_ctrl.SetValue(minutes)
            seconds = minutes * 60
        else:
            display = max(MIN_INTERVAL_SECONDS, min(MAX_INTERVAL_SECONDS, seconds))
            self.interval_ctrl.SetRange(MIN_INTERVAL_SECONDS, MAX_INTERVAL_SECONDS)
            self.interval_ctrl.SetValue(display)
            seconds = display
        self._config.set("capture.interval_seconds", seconds)
        self._notify_changed()

    def _on_mode_changed(self, _event: wx.CommandEvent) -> None:
        if self._loading:
            return
        index = self.mode_choice.GetSelection()
        if index < 0:
            return
        self._config.set("capture.mode", _MODE_VALUES[index])
        self._set_region_summary(
            CaptureRegion.from_mapping(self._config.get("capture.region", {})),
            active=_MODE_VALUES[index] == "REGION",
        )
        self._notify_changed()

    def _on_toggle_clicked(self, _event: wx.CommandEvent) -> None:
        self._on_toggle()

    def _on_capture_now_clicked(self, _event: wx.CommandEvent) -> None:
        self._on_capture_now()

    def _on_select_region_clicked(self, _event: wx.CommandEvent) -> None:
        self._on_select_region()

    def _set_region_summary(self, region: CaptureRegion, *, active: bool) -> None:
        if region.is_usable:
            text = (
                f"{region.width} × {region.height} at "
                f"({region.x}, {region.y})"
            )
        else:
            text = "Not selected"
        if active and not region.meets_minimum:
            text += " — select a region"
        self.region_label.SetLabel(text)
        colour = wx.SystemSettings.GetColour(
            wx.SYS_COLOUR_HIGHLIGHT
            if active and not region.meets_minimum
            else wx.SYS_COLOUR_WINDOWTEXT
        )
        self.region_label.SetForegroundColour(colour)

    def _on_retention_changed(self, _event: wx.CommandEvent) -> None:
        if self._loading:
            return
        self._config.set("storage.save_screenshots", bool(self.save_checkbox.GetValue()))
        self._sync_retention_widgets()
        self._notify_changed()

    def _on_policy_changed(self, _event: wx.CommandEvent) -> None:
        if self._loading:
            return
        index = self.policy_choice.GetSelection()
        if index < 0:
            return
        self._config.set("storage.save_policy", _POLICY_VALUES[index])
        self._notify_changed()

    def _on_archive_changed(self, _event: wx.FileDirPickerEvent) -> None:
        if self._loading:
            return
        path = self.archive_picker.GetPath().strip()
        if not path or path == str(self._config.get("storage.archive_directory", "")):
            return
        self._config.set("storage.archive_directory", path)
        self._notify_changed()
