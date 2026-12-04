"""Status icons for the main window and system tray."""

from __future__ import annotations

import wx

STATE_COLOURS = {
    "RUNNING": wx.Colour(34, 160, 76),
    "CAPTURING": wx.Colour(22, 130, 93),
    "PAUSED": wx.Colour(232, 154, 20),
    "STOPPED": wx.Colour(120, 125, 135),
    "MISSING": wx.Colour(200, 55, 55),
}


def state_colour(state: str) -> wx.Colour:
    return STATE_COLOURS.get(state, STATE_COLOURS["STOPPED"])


def make_status_icon(state: str = "STOPPED", size: int = 64) -> wx.Icon:
    """Draw a simple monitor/camera glyph tinted by capture state."""
    colour = state_colour(state)
    bitmap = wx.Bitmap(size, size, 32)
    bitmap.UseAlpha()
    dc = wx.MemoryDC(bitmap)
    try:
        dc.SetBackground(wx.Brush(wx.TransparentColour))
        dc.Clear()
        gc = wx.GraphicsContext.Create(dc)
        if gc is not None:
            gc.SetPen(wx.Pen(colour.ChangeLightness(80), 1))
            gc.SetBrush(wx.Brush(colour))
            gc.DrawEllipse(2, 2, size - 4, size - 4)

            # Camera body.
            body_x, body_y = size * 0.20, size * 0.30
            body_w, body_h = size * 0.52, size * 0.34
            gc.SetPen(wx.Pen(wx.WHITE, 1))
            gc.SetBrush(wx.Brush(wx.WHITE))
            gc.DrawRoundedRectangle(body_x, body_y, body_w, body_h, size * 0.08)

            # Lens.
            lens_size = size * 0.16
            lens_x = body_x + (body_w - lens_size) / 2
            lens_y = body_y + (body_h - lens_size) / 2
            gc.SetBrush(wx.Brush(colour))
            gc.SetPen(wx.Pen(wx.WHITE, 1))
            gc.DrawEllipse(lens_x, lens_y, lens_size, lens_size)

            # Antenna / stand.
            gc.SetPen(wx.Pen(wx.WHITE, max(2, int(size * 0.045)), wx.PENSTYLE_SOLID))
            gc.StrokeLine(
                int(size * 0.46),
                int(size * 0.30),
                int(size * 0.54),
                int(size * 0.30),
            )
            gc.Flush()
        else:  # pragma: no cover - only on exotic wx backends
            dc.SetBrush(wx.Brush(colour))
            dc.SetPen(wx.Pen(colour))
            dc.DrawCircle(size // 2, size // 2, size // 2 - 2)
    finally:
        dc.SelectObject(wx.NullBitmap)
    return wx.Icon(bitmap)
