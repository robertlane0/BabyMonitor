"""Advanced preferences dialog for capture privacy, OCR, storage, and UI."""

from __future__ import annotations

import copy
from typing import Any

import wx

from ..config import MAX_NO_TEXT_MINUTES, ConfigManager, default_config

PSM_LABELS = [
    "0 — Orientation and script detection only",
    "1 — Automatic page segmentation with OSD",
    "2 — Automatic page segmentation, no OSD",
    "3 — Fully automatic page segmentation (default)",
    "4 — Single column of text of variable sizes",
    "5 — Single uniform block of vertically aligned text",
    "6 — Single uniform block of text",
    "7 — Single text line",
    "8 — Single word",
    "9 — Single word in a circle",
    "10 — Single character",
    "11 — Sparse text, find as much text as possible",
    "12 — Sparse text with OSD",
    "13 — Raw line, single text line",
]


class PreferencesDialog(wx.Dialog):
    """Modal editor for the less frequently used configuration fields."""

    def __init__(self, parent: wx.Window, config: ConfigManager) -> None:
        super().__init__(
            parent,
            title="BabyMonitor Preferences",
            style=wx.DEFAULT_DIALOG_STYLE | wx.RESIZE_BORDER,
        )
        self._config = config
        self._data = copy.deepcopy(config.snapshot())
        self._result: dict[str, Any] | None = None
        self.SetMinSize((580, 520))
        self.SetSize((640, 600))
        self._build()
        self._load_values()
        self.CentreOnParent()

    # ------------------------------------------------------------------ layout
    def _build(self) -> None:
        outer = wx.BoxSizer(wx.VERTICAL)
        notebook = wx.Notebook(self)
        notebook.AddPage(self._build_capture_page(notebook), "Capture")
        notebook.AddPage(self._build_ocr_page(notebook), "OCR")
        notebook.AddPage(self._build_storage_page(notebook), "Storage")
        notebook.AddPage(self._build_ui_page(notebook), "Interface")
        outer.Add(notebook, 1, wx.EXPAND | wx.ALL, 10)

        note = wx.StaticText(
            self, label="Changes take effect immediately after pressing OK."
        )
        outer.Add(note, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 12)

        buttons = self.CreateStdDialogButtonSizer(wx.OK | wx.CANCEL)
        self.Bind(wx.EVT_BUTTON, self._on_ok, id=wx.ID_OK)
        outer.Add(buttons, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 10)
        self.SetSizer(outer)

    def _build_capture_page(self, parent: wx.Window) -> wx.Panel:
        panel = wx.Panel(parent)
        sizer = wx.BoxSizer(wx.VERTICAL)
        box = wx.StaticBoxSizer(wx.StaticBox(panel, label="Automation and privacy"), wx.VERTICAL)
        self.autostart_check = wx.CheckBox(
            panel, label="Start capture automatically when BabyMonitor launches"
        )
        self.lock_check = wx.CheckBox(
            panel, label="Pause while the desktop session is locked"
        )
        self.duplicate_check = wx.CheckBox(
            panel, label="Skip consecutive frames with an unchanged screen hash"
        )
        self.own_window_check = wx.CheckBox(
            panel, label="Pause while the BabyMonitor window has focus"
        )
        for control in (
            self.autostart_check,
            self.lock_check,
            self.duplicate_check,
            self.own_window_check,
        ):
            box.Add(control, 0, wx.ALL, 8)

        timeout_row = wx.BoxSizer(wx.HORIZONTAL)
        timeout_row.Add(
            wx.StaticText(panel, label="Stop capture after no OCR text for"),
            0,
            wx.ALIGN_CENTER_VERTICAL | wx.RIGHT,
            6,
        )
        self.no_text_timeout_spin = wx.SpinCtrl(
            panel,
            min=0,
            max=MAX_NO_TEXT_MINUTES,
            initial=0,
            size=(100, -1),
        )
        self.no_text_timeout_spin.SetToolTip(
            "0 keeps capturing until manually stopped. Any detected text, or "
            "starting/resuming capture, resets the idle timer."
        )
        timeout_row.Add(self.no_text_timeout_spin, 0, wx.ALIGN_CENTER_VERTICAL)
        timeout_row.Add(
            wx.StaticText(panel, label="minutes (0 = never)"),
            0,
            wx.ALIGN_CENTER_VERTICAL | wx.LEFT,
            6,
        )
        box.Add(timeout_row, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 8)
        sizer.Add(box, 0, wx.EXPAND | wx.ALL, 8)
        help_text = wx.StaticText(
            panel,
            label=(
                "Skipping unchanged screens avoids duplicate OCR work. "
                "Pausing while BabyMonitor has focus prevents the history from "
                "capturing itself. The no-text auto-stop timer resets whenever "
                "text is detected, or when capture starts or resumes."
            ),
        )
        help_text.Wrap(520)
        sizer.Add(help_text, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 14)
        sizer.AddStretchSpacer()
        panel.SetSizer(sizer)
        return panel

    def _build_ocr_page(self, parent: wx.Window) -> wx.Panel:
        panel = wx.Panel(parent)
        sizer = wx.BoxSizer(wx.VERTICAL)
        grid = wx.FlexGridSizer(cols=2, vgap=10, hgap=12)
        grid.AddGrowableCol(1, 1)

        grid.Add(wx.StaticText(panel, label="Language"), 0, wx.ALIGN_CENTER_VERTICAL)
        self.language_ctrl = wx.TextCtrl(panel)
        self.language_ctrl.SetToolTip("Tesseract language code(s), e.g. eng or eng+deu.")
        grid.Add(self.language_ctrl, 1, wx.EXPAND)

        grid.Add(wx.StaticText(panel, label="Minimum confidence"), 0, wx.ALIGN_CENTER_VERTICAL)
        self.confidence_spin = wx.SpinCtrl(panel, min=0, max=100, initial=40)
        self.confidence_spin.SetToolTip(
            "Tokens below this Tesseract confidence score (0–100) are ignored."
        )
        grid.Add(self.confidence_spin, 0)

        grid.Add(wx.StaticText(panel, label="Minimum text length"), 0, wx.ALIGN_CENTER_VERTICAL)
        self.min_chars_spin = wx.SpinCtrl(panel, min=1, max=100, initial=3)
        self.min_chars_spin.SetToolTip(
            "Minimum non-whitespace characters required to report Text Found."
        )
        grid.Add(self.min_chars_spin, 0)

        grid.Add(wx.StaticText(panel, label="Upscale factor"), 0, wx.ALIGN_CENTER_VERTICAL)
        self.upscale_spin = wx.SpinCtrlDouble(
            panel, min=1.0, max=8.0, initial=1.0, inc=0.25
        )
        self.upscale_spin.SetDigits(2)
        self.upscale_spin.SetToolTip(
            "Upscale the grayscale image before OCR to improve small UI text."
        )
        grid.Add(self.upscale_spin, 0)

        grid.Add(wx.StaticText(panel, label="Page segmentation"), 0, wx.ALIGN_CENTER_VERTICAL)
        self.psm_choice = wx.Choice(panel, choices=PSM_LABELS)
        self.psm_choice.SetToolTip("Tesseract --psm mode.")
        grid.Add(self.psm_choice, 1, wx.EXPAND)

        sizer.Add(grid, 0, wx.EXPAND | wx.ALL, 16)
        hint = wx.StaticText(
            panel,
            label=(
                "OCR always runs locally through the tesseract binary. "
                "Language packs are installed separately, for example "
                "tesseract-data-deu."
            ),
        )
        hint.Wrap(520)
        sizer.Add(hint, 0, wx.LEFT | wx.RIGHT, 16)
        sizer.AddStretchSpacer()
        panel.SetSizer(sizer)
        return panel

    def _build_storage_page(self, parent: wx.Window) -> wx.Panel:
        panel = wx.Panel(parent)
        sizer = wx.BoxSizer(wx.VERTICAL)
        grid = wx.FlexGridSizer(cols=2, vgap=10, hgap=12)
        grid.AddGrowableCol(1, 1)

        grid.Add(wx.StaticText(panel, label="Saved image format"), 0, wx.ALIGN_CENTER_VERTICAL)
        self.format_choice = wx.Choice(panel, choices=["PNG (lossless)", "WebP (compressed)"])
        grid.Add(self.format_choice, 1, wx.EXPAND)

        grid.Add(wx.StaticText(panel, label="WebP quality"), 0, wx.ALIGN_CENTER_VERTICAL)
        self.webp_quality_spin = wx.SpinCtrl(panel, min=1, max=100, initial=85)
        self.webp_quality_spin.SetToolTip("Higher values preserve more detail and use more disk.")
        grid.Add(self.webp_quality_spin, 0)

        grid.Add(wx.StaticText(panel, label="Database"), 0, wx.ALIGN_TOP)
        self.database_label = wx.StaticText(panel, label="")
        grid.Add(self.database_label, 1, wx.EXPAND)

        sizer.Add(grid, 0, wx.EXPAND | wx.ALL, 16)
        hint = wx.StaticText(
            panel,
            label=(
                "Retention, archive folder, and the save policy are available in the "
                "Image Retention panel on the main window. Screenshots are discarded "
                "automatically below 500 MB of free space."
            ),
        )
        hint.Wrap(520)
        sizer.Add(hint, 0, wx.LEFT | wx.RIGHT, 16)
        sizer.AddStretchSpacer()
        panel.SetSizer(sizer)

        self.format_choice.Bind(wx.EVT_CHOICE, self._on_format_changed)
        return panel

    def _build_ui_page(self, parent: wx.Window) -> wx.Panel:
        panel = wx.Panel(parent)
        sizer = wx.BoxSizer(wx.VERTICAL)
        box = wx.StaticBoxSizer(wx.StaticBox(panel, label="Window behaviour"), wx.VERTICAL)
        self.minimize_to_tray_check = wx.CheckBox(
            panel, label="Close the window to the system tray instead of quitting"
        )
        self.start_minimized_check = wx.CheckBox(
            panel, label="Start minimized to the system tray"
        )
        box.Add(self.minimize_to_tray_check, 0, wx.ALL, 8)
        box.Add(self.start_minimized_check, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 8)
        sizer.Add(box, 0, wx.EXPAND | wx.ALL, 8)
        help_text = wx.StaticText(
            panel,
            label=(
                "Use File → Quit or the tray menu's Exit action to stop the capture "
                "worker completely."
            ),
        )
        help_text.Wrap(520)
        sizer.Add(help_text, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 14)
        sizer.AddStretchSpacer()
        panel.SetSizer(sizer)
        return panel

    # ------------------------------------------------------------------ values
    def _load_values(self) -> None:
        defaults = default_config()
        capture = self._data.get("capture", defaults["capture"])
        ocr = self._data.get("ocr", defaults["ocr"])
        storage = self._data.get("storage", defaults["storage"])
        ui = self._data.get("ui", defaults["ui"])

        self.autostart_check.SetValue(bool(capture.get("autostart_on_launch", False)))
        self.lock_check.SetValue(bool(capture.get("pause_when_screen_locked", True)))
        self.duplicate_check.SetValue(bool(capture.get("skip_duplicate_frames", True)))
        self.own_window_check.SetValue(bool(capture.get("ignore_own_window", True)))
        self.no_text_timeout_spin.SetValue(
            int(capture.get("halt_after_no_text_minutes", 0))
        )

        self.language_ctrl.SetValue(str(ocr.get("language", "eng")))
        self.confidence_spin.SetValue(int(ocr.get("min_confidence", 40)))
        self.min_chars_spin.SetValue(int(ocr.get("min_alnum_chars", 3)))
        self.upscale_spin.SetValue(float(ocr.get("upscale_factor", 1.0)))
        psm = int(ocr.get("psm_mode", 3))
        self.psm_choice.SetSelection(psm if 0 <= psm <= 13 else 3)

        image_format = str(storage.get("image_format", "webp")).lower()
        self.format_choice.SetSelection(0 if image_format == "png" else 1)
        self.webp_quality_spin.SetValue(int(storage.get("webp_quality", 85)))
        self.database_label.SetLabel(str(storage.get("database_path", "")))
        self._on_format_changed(None)

        self.minimize_to_tray_check.SetValue(bool(ui.get("minimize_to_tray", True)))
        self.start_minimized_check.SetValue(bool(ui.get("start_minimized", False)))

    def _on_format_changed(self, _event: wx.CommandEvent | None) -> None:
        self.webp_quality_spin.Enable(self.format_choice.GetSelection() == 1)

    def _on_ok(self, event: wx.CommandEvent) -> None:
        language = self.language_ctrl.GetValue().strip() or "eng"
        psm = self.psm_choice.GetSelection()
        if psm < 0:
            psm = 3
        result = copy.deepcopy(self._data)
        result.setdefault("capture", {}).update(
            {
                "autostart_on_launch": bool(self.autostart_check.GetValue()),
                "pause_when_screen_locked": bool(self.lock_check.GetValue()),
                "skip_duplicate_frames": bool(self.duplicate_check.GetValue()),
                "ignore_own_window": bool(self.own_window_check.GetValue()),
                "halt_after_no_text_minutes": int(self.no_text_timeout_spin.GetValue()),
            }
        )
        result.setdefault("ocr", {}).update(
            {
                "language": language,
                "min_confidence": int(self.confidence_spin.GetValue()),
                "min_alnum_chars": int(self.min_chars_spin.GetValue()),
                "upscale_factor": round(float(self.upscale_spin.GetValue()), 2),
                "psm_mode": int(psm),
            }
        )
        result.setdefault("storage", {}).update(
            {
                "image_format": "png" if self.format_choice.GetSelection() == 0 else "webp",
                "webp_quality": int(self.webp_quality_spin.GetValue()),
            }
        )
        result.setdefault("ui", {}).update(
            {
                "minimize_to_tray": bool(self.minimize_to_tray_check.GetValue()),
                "start_minimized": bool(self.start_minimized_check.GetValue()),
            }
        )
        self._result = result
        self.EndModal(wx.ID_OK)

    def get_result(self) -> dict[str, Any] | None:
        return copy.deepcopy(self._result)
