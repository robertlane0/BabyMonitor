"""Interactive bounding-box selector for region-based screen capture."""

from __future__ import annotations

import logging
from collections.abc import Callable
from pathlib import Path

import wx

from ..region import (
    MIN_REGION_SIZE,
    CaptureRegion,
    clamp_region_to_image,
)

log = logging.getLogger(__name__)


class RegionCanvas(wx.Panel):
    """Display a screenshot and let the user drag a pixel-precise rectangle."""

    def __init__(
        self,
        parent: wx.Window,
        image: wx.Image,
        *,
        on_selection_changed: Callable[[CaptureRegion | None], None] | None = None,
    ) -> None:
        super().__init__(
            parent,
            style=wx.BORDER_SUNKEN | wx.FULL_REPAINT_ON_RESIZE,
        )
        if not image.IsOk():
            raise ValueError("The desktop screenshot could not be loaded.")
        self._source_image = image
        self._image_size = (image.GetWidth(), image.GetHeight())
        self._on_selection_changed = on_selection_changed
        self._selection: CaptureRegion | None = None
        self._drag_start: tuple[int, int] | None = None
        self._drag_current: tuple[int, int] | None = None
        self._scaled_bitmap: wx.Bitmap | None = None
        self._cache_key: tuple[int, int] | None = None
        self._scale = 1.0
        self._display_rect = wx.Rect()

        self.SetBackgroundStyle(wx.BG_STYLE_PAINT)
        self.SetCursor(wx.Cursor(wx.CURSOR_CROSS))
        self.SetMinSize((320, 220))
        self.Bind(wx.EVT_PAINT, self._on_paint)
        self.Bind(wx.EVT_SIZE, self._on_size)
        self.Bind(wx.EVT_LEFT_DOWN, self._on_left_down)
        self.Bind(wx.EVT_LEFT_UP, self._on_left_up)
        self.Bind(wx.EVT_MOTION, self._on_motion)
        self.Bind(wx.EVT_LEAVE_WINDOW, self._on_leave)
        self.Bind(wx.EVT_MOUSE_CAPTURE_LOST, self._on_capture_lost)

    # --------------------------------------------------------------- public API
    def get_selection(self) -> CaptureRegion | None:
        return self._current_selection()

    def set_selection(self, region: CaptureRegion | None) -> None:
        if region is None:
            self.clear_selection()
            return
        clamped = clamp_region_to_image(region, *self._image_size)
        self._selection = clamped
        self._drag_start = None
        self._drag_current = None
        self._notify_selection_changed()
        self.Refresh()

    def clear_selection(self) -> None:
        self._selection = None
        self._drag_start = None
        self._drag_current = None
        self._notify_selection_changed()
        self.Refresh()

    # ------------------------------------------------------------------ geometry
    def _update_geometry(self) -> None:
        client_width, client_height = self.GetClientSize()
        image_width, image_height = self._image_size
        if client_width <= 0 or client_height <= 0 or image_width <= 0 or image_height <= 0:
            self._scale = 1.0
            self._display_rect = wx.Rect()
            return
        self._scale = min(
            client_width / image_width,
            client_height / image_height,
            1.0,
        )
        display_width = max(1, int(round(image_width * self._scale)))
        display_height = max(1, int(round(image_height * self._scale)))
        offset_x = (client_width - display_width) // 2
        offset_y = (client_height - display_height) // 2
        self._display_rect = wx.Rect(offset_x, offset_y, display_width, display_height)

    def _ensure_scaled_bitmap(self) -> None:
        self._update_geometry()
        key = (self.GetClientSize().width, self.GetClientSize().height)
        if key == self._cache_key and self._scaled_bitmap is not None:
            return
        self._cache_key = key
        if not self._display_rect.IsEmpty():
            scaled = self._source_image.Scale(
                self._display_rect.width,
                self._display_rect.height,
                wx.IMAGE_QUALITY_HIGH,
            )
            self._scaled_bitmap = wx.Bitmap(scaled)
        else:
            self._scaled_bitmap = None

    def _client_to_image(self, point: wx.Point) -> tuple[int, int]:
        image_width, image_height = self._image_size
        if self._scale <= 0:
            return (0, 0)
        x = int(round((point.x - self._display_rect.x) / self._scale))
        y = int(round((point.y - self._display_rect.y) / self._scale))
        return (
            max(0, min(image_width, x)),
            max(0, min(image_height, y)),
        )

    @staticmethod
    def _region_from_points(
        start: tuple[int, int], end: tuple[int, int]
    ) -> CaptureRegion | None:
        start_x, start_y = start
        end_x, end_y = end
        left = min(start_x, end_x)
        top = min(start_y, end_y)
        width = abs(end_x - start_x)
        height = abs(end_y - start_y)
        if width <= 0 or height <= 0:
            return None
        return CaptureRegion(left, top, width, height)

    def _current_selection(self) -> CaptureRegion | None:
        if self._drag_start is not None and self._drag_current is not None:
            return self._region_from_points(self._drag_start, self._drag_current)
        return self._selection

    def _notify_selection_changed(self) -> None:
        if self._on_selection_changed is not None:
            try:
                self._on_selection_changed(self._current_selection())
            except Exception:
                log.exception("Region selection callback failed")

    # -------------------------------------------------------------------- events
    def _on_size(self, event: wx.SizeEvent) -> None:
        self._cache_key = None
        self._scaled_bitmap = None
        self.Refresh()
        event.Skip()

    def _on_left_down(self, event: wx.MouseEvent) -> None:
        self._update_geometry()
        if not self._display_rect.Contains(event.GetPosition()):
            return
        point = self._client_to_image(event.GetPosition())
        self._drag_start = point
        self._drag_current = point
        self._selection = None
        if not self.HasCapture():
            self.CaptureMouse()
        self._notify_selection_changed()
        self.Refresh()

    def _on_motion(self, event: wx.MouseEvent) -> None:
        if self._drag_start is None:
            return
        if not event.LeftIsDown():
            self._finish_drag()
            return
        self._drag_current = self._client_to_image(event.GetPosition())
        self._notify_selection_changed()
        self.Refresh()

    def _on_left_up(self, event: wx.MouseEvent) -> None:
        if self._drag_start is not None:
            self._drag_current = self._client_to_image(event.GetPosition())
        self._finish_drag()

    def _on_leave(self, event: wx.MouseEvent) -> None:
        # Mouse capture keeps drag events flowing even when the pointer leaves.
        event.Skip()

    def _on_capture_lost(self, _event: wx.MouseCaptureLostEvent) -> None:
        self._drag_start = None
        self._drag_current = None
        self._selection = None
        self._notify_selection_changed()
        self.Refresh()

    def _finish_drag(self) -> None:
        selection = self._current_selection()
        self._selection = selection
        self._drag_start = None
        self._drag_current = None
        if self.HasCapture():
            self.ReleaseMouse()
        self._notify_selection_changed()
        self.Refresh()

    # --------------------------------------------------------------------- paint
    def _on_paint(self, _event: wx.PaintEvent) -> None:
        dc = wx.AutoBufferedPaintDC(self)
        dc.SetBackground(wx.Brush(wx.Colour(34, 36, 40)))
        dc.Clear()
        self._ensure_scaled_bitmap()
        if self._scaled_bitmap is not None:
            dc.DrawBitmap(self._scaled_bitmap, self._display_rect.x, self._display_rect.y)

        selection = self._current_selection()
        if selection is not None:
            self._draw_selection(dc, selection)

    def _draw_selection(self, dc: wx.DC, selection: CaptureRegion) -> None:
        rect = self._display_rect
        if rect.IsEmpty() or self._scale <= 0:
            return
        selection_x = rect.x + int(round(selection.x * self._scale))
        selection_y = rect.y + int(round(selection.y * self._scale))
        selection_width = max(1, int(round(selection.width * self._scale)))
        selection_height = max(1, int(round(selection.height * self._scale)))
        selection_right = min(rect.x + rect.width, selection_x + selection_width)
        selection_bottom = min(rect.y + rect.height, selection_y + selection_height)

        context = wx.GraphicsContext.Create(dc)
        if context is not None:
            context.SetPen(wx.TRANSPARENT_PEN)
            context.SetBrush(wx.Brush(wx.Colour(0, 0, 0, 135)))
            overlays = [
                (rect.x, rect.y, rect.width, selection_y - rect.y),
                (
                    rect.x,
                    selection_bottom,
                    rect.width,
                    rect.y + rect.height - selection_bottom,
                ),
                (
                    rect.x,
                    selection_y,
                    selection_x - rect.x,
                    selection_bottom - selection_y,
                ),
                (
                    selection_right,
                    selection_y,
                    rect.x + rect.width - selection_right,
                    selection_bottom - selection_y,
                ),
            ]
            for x, y, width, height in overlays:
                if width > 0 and height > 0:
                    context.DrawRectangle(x, y, width, height)
            context.SetPen(wx.Pen(wx.Colour(74, 185, 255), 2))
            context.SetBrush(wx.TRANSPARENT_BRUSH)
            context.DrawRectangle(
                selection_x,
                selection_y,
                max(1, selection_right - selection_x),
                max(1, selection_bottom - selection_y),
            )
            context.Flush()

        label = f"{selection.width} × {selection.height}"
        font = wx.Font(self.GetFont())
        font.SetWeight(wx.FONTWEIGHT_BOLD)
        dc.SetFont(font)
        text_width, text_height = dc.GetTextExtent(label)
        label_x = min(
            max(selection_x + 6, rect.x + 4),
            rect.x + rect.width - text_width - 10,
        )
        label_y = selection_y + 6
        if label_y + text_height + 6 > rect.y + rect.height:
            label_y = max(rect.y + 4, selection_y - text_height - 6)
        dc.SetPen(wx.TRANSPARENT_PEN)
        dc.SetBrush(wx.Brush(wx.Colour(0, 0, 0, 190)))
        dc.DrawRectangle(label_x - 4, label_y - 2, text_width + 8, text_height + 4)
        dc.SetTextForeground(wx.Colour(255, 255, 255))
        dc.DrawText(label, label_x, label_y)


class RegionSelectorDialog(wx.Dialog):
    """Modal dialog used to choose a capture rectangle from a screenshot."""

    def __init__(
        self,
        parent: wx.Window,
        image_path: str | Path,
        *,
        initial_region: CaptureRegion | None = None,
    ) -> None:
        image = wx.Image(str(image_path), wx.BITMAP_TYPE_ANY)
        if not image.IsOk():
            raise ValueError("The desktop screenshot could not be loaded.")
        self._result: CaptureRegion | None = None

        display_area = self._choose_display_area(parent)
        max_canvas_width = max(360, int(display_area.width * 0.90))
        max_canvas_height = max(240, int(display_area.height * 0.72))
        scale = min(
            max_canvas_width / max(1, image.GetWidth()),
            max_canvas_height / max(1, image.GetHeight()),
            1.0,
        )
        canvas_width = max(420, min(max_canvas_width, int(image.GetWidth() * scale)))
        canvas_height = max(260, min(max_canvas_height, int(image.GetHeight() * scale)))
        dialog_width = min(display_area.width - 40, canvas_width + 40)
        dialog_height = min(display_area.height - 80, canvas_height + 180)

        super().__init__(
            parent,
            title=(
                f"Select Screen Region — {image.GetWidth()}×{image.GetHeight()} desktop"
            ),
            size=(max(520, dialog_width), max(400, dialog_height)),
            style=wx.DEFAULT_DIALOG_STYLE | wx.RESIZE_BORDER,
        )
        self.SetMinSize((520, 400))
        self.SetEscapeId(wx.ID_CANCEL)

        outer = wx.BoxSizer(wx.VERTICAL)
        title = wx.StaticText(self, label="Select the exact area to capture")
        title_font = wx.Font(self.GetFont())
        title_font.SetPointSize(title_font.GetPointSize() + 2)
        title_font.SetWeight(wx.FONTWEIGHT_BOLD)
        title.SetFont(title_font)
        outer.Add(title, 0, wx.LEFT | wx.RIGHT | wx.TOP, 12)

        help_text = wx.StaticText(
            self,
            label=(
                "Drag a rectangle over the desktop screenshot below. The saved "
                "history will contain OCR from only that pixel area, and saved "
                "screenshots will be cropped to the same rectangle."
            ),
        )
        help_text.Wrap(min(canvas_width, 900))
        outer.Add(help_text, 0, wx.LEFT | wx.RIGHT | wx.TOP, 12)

        self.canvas = RegionCanvas(
            self,
            image,
            on_selection_changed=self._on_selection_changed,
        )
        outer.Add(self.canvas, 1, wx.EXPAND | wx.ALL, 12)

        self.selection_label = wx.StaticText(
            self,
            label="Drag over the screenshot to select an area.",
        )
        self.selection_label.SetFont(self.GetFont().Bold())
        outer.Add(self.selection_label, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 12)

        buttons = wx.BoxSizer(wx.HORIZONTAL)
        self.clear_button = wx.Button(self, label="Clear Selection")
        self.cancel_button = wx.Button(self, wx.ID_CANCEL)
        self.ok_button = wx.Button(self, wx.ID_OK, label="Use This Area")
        self.ok_button.SetDefault()
        buttons.Add(self.clear_button, 0)
        buttons.AddStretchSpacer()
        buttons.Add(self.cancel_button, 0, wx.RIGHT, 8)
        buttons.Add(self.ok_button, 0)
        outer.Add(buttons, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 12)

        self.SetSizer(outer)
        self.Bind(wx.EVT_BUTTON, self._on_clear, self.clear_button)
        self.Bind(wx.EVT_BUTTON, self._on_ok, self.ok_button)
        self.Bind(wx.EVT_BUTTON, self._on_cancel, self.cancel_button)

        if initial_region is not None:
            self.canvas.set_selection(initial_region)
        else:
            self._on_selection_changed(None)
        self.CentreOnScreen()

    @staticmethod
    def _choose_display_area(parent: wx.Window) -> wx.Rect:
        display_index = wx.NOT_FOUND
        if parent is not None:
            display_index = wx.Display.GetFromWindow(parent)
        if display_index == wx.NOT_FOUND:
            display_index = wx.Display.GetFromPoint(wx.GetMousePosition())
        if display_index == wx.NOT_FOUND:
            display_index = 0
        return wx.Display(display_index).GetClientArea()

    def _on_selection_changed(self, region: CaptureRegion | None) -> None:
        if region is None:
            self.selection_label.SetLabel("Drag over the screenshot to select an area.")
            self.ok_button.Enable(False)
            return
        text = (
            f"X: {region.x}, Y: {region.y}    "
            f"Size: {region.width} × {region.height} pixels"
        )
        if not region.meets_minimum:
            text += f"    (minimum {MIN_REGION_SIZE} × {MIN_REGION_SIZE})"
        self.selection_label.SetLabel(text)
        self.selection_label.SetForegroundColour(
            wx.SystemSettings.GetColour(
                wx.SYS_COLOUR_WINDOWTEXT
                if region.meets_minimum
                else wx.SYS_COLOUR_HIGHLIGHT
            )
        )
        self.ok_button.Enable(region.meets_minimum)

    def _on_clear(self, _event: wx.CommandEvent) -> None:
        self.canvas.clear_selection()

    def _on_ok(self, _event: wx.CommandEvent) -> None:
        region = self.canvas.get_selection()
        if region is None or not region.meets_minimum:
            wx.MessageBox(
                f"Select an area of at least {MIN_REGION_SIZE} × {MIN_REGION_SIZE} pixels.",
                "Select Screen Region",
                wx.OK | wx.ICON_INFORMATION,
                self,
            )
            return
        self._result = region
        self.EndModal(wx.ID_OK)

    def _on_cancel(self, _event: wx.CommandEvent) -> None:
        self._result = None
        self.EndModal(wx.ID_CANCEL)

    def get_region(self) -> CaptureRegion | None:
        return self._result
