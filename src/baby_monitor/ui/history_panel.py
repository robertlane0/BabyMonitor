"""Searchable capture history and the entry detail inspector."""

from __future__ import annotations

import logging
import threading
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from typing import Any

import wx
import wx.adv
import wx.dataview as dv
from PIL import Image

from ..config import CAPTURE_MODE_LABELS, ConfigManager
from ..database import DatabaseManager
from ..retention import resolve_archive_path

log = logging.getLogger(__name__)

SEARCH_DEBOUNCE_MS = 250
THUMBNAIL_SIZE = (460, 220)

STATUS_LABELS = {
    "TEXT_FOUND": "Text Found",
    "NO_TEXT": "No Text",
    "CAPTURE_ERROR": "Error",
    "OCR_ERROR": "Error",
}
DETAIL_STATUS_LABELS = {
    "TEXT_FOUND": "Text Found",
    "NO_TEXT": "No Text",
    "CAPTURE_ERROR": "Capture Error",
    "OCR_ERROR": "OCR Error",
}


def _parse_timestamp(value: str) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _format_timestamp(value: str) -> str:
    parsed = _parse_timestamp(value)
    if parsed is None:
        return str(value)
    return parsed.astimezone().strftime("%Y-%m-%d %H:%M:%S")


def _sanitize_preview(text: str | None, limit: int = 80) -> str:
    if not text:
        return ""
    collapsed = " ".join(str(text).split())
    if len(collapsed) > limit:
        return collapsed[: limit - 1] + "…"
    return collapsed


def _local_midnight_utc_iso(value: date, *, add_days: int = 0) -> str:
    local = datetime.combine(value + timedelta(days=add_days), time.min).astimezone()
    return local.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _picker_date(picker: wx.adv.DatePickerCtrl) -> date:
    """Return a plain date from wx.DateTime or datetime-based wx builds."""
    value = picker.GetValue()
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    try:
        # wx.DateTime uses a zero-based month.
        return date(int(value.GetYear()), int(value.GetMonth()) + 1, int(value.GetDay()))
    except Exception:
        return date.today()


class HistoryPanel(wx.Panel):
    """Split workspace: searchable capture list on the left, inspector on the right."""

    def __init__(
        self,
        parent: wx.Window,
        database: DatabaseManager,
        config: ConfigManager,
    ) -> None:
        super().__init__(parent)
        self._db = database
        self._config = config
        self._search_generation = 0
        self._detail_generation = 0
        self._row_ids: list[int] = []
        self._current_id: int | None = None
        self._current_image_path: Path | None = None
        self._destroyed = False
        self._filter_guard = False

        self._build()
        self.Bind(wx.EVT_WINDOW_DESTROY, self._on_destroy)
        self._search_timer = wx.Timer(self)
        self.Bind(wx.EVT_TIMER, self._on_search_timer, self._search_timer)
        self._set_empty_detail()
        self.refresh(delay_ms=100)

    # ------------------------------------------------------------------ layout
    def _build(self) -> None:
        outer = wx.BoxSizer(wx.VERTICAL)
        self.splitter = wx.SplitterWindow(
            self, style=wx.SP_LIVE_UPDATE | wx.SP_3DSASH | wx.BORDER_NONE
        )
        self.splitter.SetMinimumPaneSize(280)

        left = wx.Panel(self.splitter)
        left_sizer = wx.BoxSizer(wx.VERTICAL)

        self.search_ctrl = wx.SearchCtrl(left, style=wx.TE_PROCESS_ENTER)
        self.search_ctrl.SetDescriptiveText("Search captured text…")
        self.search_ctrl.ShowCancelButton(True)
        self.search_ctrl.SetToolTip("Full-text search over all captured OCR text.")
        left_sizer.Add(self.search_ctrl, 0, wx.EXPAND | wx.ALL, 6)

        filters = wx.BoxSizer(wx.HORIZONTAL)
        self.text_only_check = wx.CheckBox(left, label="Text found only")
        self.no_text_only_check = wx.CheckBox(left, label="No text only")
        self.saved_only_check = wx.CheckBox(left, label="Saved images only")
        filters.Add(self.text_only_check, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 10)
        filters.Add(self.no_text_only_check, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 10)
        filters.Add(self.saved_only_check, 0, wx.ALIGN_CENTER_VERTICAL)
        left_sizer.Add(filters, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 6)

        date_row = wx.BoxSizer(wx.HORIZONTAL)
        today = date.today()
        self.date_filter_check = wx.CheckBox(left, label="Date")
        self.date_from_picker = wx.adv.DatePickerCtrl(
            left, style=wx.adv.DP_DEFAULT | wx.adv.DP_SHOWCENTURY, size=(130, -1)
        )
        self.date_from_picker.SetValue(today - timedelta(days=7))
        self.date_to_picker = wx.adv.DatePickerCtrl(
            left, style=wx.adv.DP_DEFAULT | wx.adv.DP_SHOWCENTURY, size=(130, -1)
        )
        self.date_to_picker.SetValue(today)
        self.date_from_picker.Enable(False)
        self.date_to_picker.Enable(False)
        self.reset_button = wx.Button(left, label="Reset", size=(70, -1))
        date_row.Add(self.date_filter_check, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 8)
        date_row.Add(
            wx.StaticText(left, label="From"), 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 4
        )
        date_row.Add(self.date_from_picker, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 8)
        date_row.Add(
            wx.StaticText(left, label="To"), 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 4
        )
        date_row.Add(self.date_to_picker, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 8)
        date_row.AddStretchSpacer()
        date_row.Add(self.reset_button, 0, wx.ALIGN_CENTER_VERTICAL)
        left_sizer.Add(date_row, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 6)

        self.list_ctrl = dv.DataViewListCtrl(
            left,
            style=dv.DV_ROW_LINES | dv.DV_SINGLE | dv.DV_VERT_RULES,
        )
        self.list_ctrl.AppendTextColumn("Timestamp", width=138)
        self.list_ctrl.AppendTextColumn("Status", width=86)
        self.list_ctrl.AppendTextColumn("Words", width=54, align=wx.ALIGN_RIGHT)
        self.list_ctrl.AppendTextColumn("Image", width=74)
        self._preview_column = self.list_ctrl.AppendTextColumn("Text Preview", width=230)
        self._fixed_columns_width = 138 + 86 + 54 + 74
        self.list_ctrl.Bind(wx.EVT_SIZE, self._on_list_resized)
        left_sizer.Add(self.list_ctrl, 1, wx.EXPAND | wx.LEFT | wx.RIGHT, 6)

        self.result_label = wx.StaticText(left, label="Loading history…")
        left_sizer.Add(self.result_label, 0, wx.ALL, 6)
        left.SetSizer(left_sizer)

        right = wx.ScrolledWindow(self.splitter, style=wx.VSCROLL | wx.BORDER_NONE)
        right.SetScrollRate(0, 12)
        self._right_panel = right
        right_sizer = wx.BoxSizer(wx.VERTICAL)

        self.detail_title = wx.StaticText(right, label="Capture Detail")
        title_font = wx.Font(self.GetFont())
        title_font.SetPointSize(title_font.GetPointSize() + 2)
        title_font.SetWeight(wx.FONTWEIGHT_BOLD)
        self.detail_title.SetFont(title_font)
        right_sizer.Add(self.detail_title, 0, wx.LEFT | wx.RIGHT | wx.TOP, 10)

        self.metadata_label = wx.StaticText(right, label="")
        right_sizer.Add(self.metadata_label, 0, wx.EXPAND | wx.ALL, 10)

        ocr_header = wx.BoxSizer(wx.HORIZONTAL)
        ocr_label = wx.StaticText(right, label="OCR Text")
        ocr_label.SetFont(ocr_label.GetFont().Bold())
        self.copy_button = wx.Button(right, label="Copy Text", size=(100, -1))
        ocr_header.Add(ocr_label, 1, wx.ALIGN_CENTER_VERTICAL)
        ocr_header.Add(self.copy_button, 0, wx.ALIGN_CENTER_VERTICAL)
        right_sizer.Add(ocr_header, 0, wx.EXPAND | wx.LEFT | wx.RIGHT, 10)

        self.ocr_text_ctrl = wx.TextCtrl(
            right,
            style=wx.TE_MULTILINE | wx.TE_READONLY | wx.TE_DONTWRAP,
            size=(-1, 135),
        )
        mono = wx.Font(10, wx.FONTFAMILY_TELETYPE, wx.FONTSTYLE_NORMAL, wx.FONTWEIGHT_NORMAL)
        self.ocr_text_ctrl.SetFont(mono)
        right_sizer.Add(self.ocr_text_ctrl, 0, wx.EXPAND | wx.ALL, 10)

        image_header = wx.BoxSizer(wx.HORIZONTAL)
        image_label = wx.StaticText(right, label="Screenshot Preview")
        image_label.SetFont(image_label.GetFont().Bold())
        self.open_image_button = wx.Button(right, label="Open Full Image", size=(140, -1))
        image_header.Add(image_label, 1, wx.ALIGN_CENTER_VERTICAL)
        image_header.Add(self.open_image_button, 0, wx.ALIGN_CENTER_VERTICAL)
        right_sizer.Add(image_header, 0, wx.EXPAND | wx.LEFT | wx.RIGHT, 10)

        self.preview_panel = wx.Panel(right, size=(-1, 160))
        self.preview_panel.SetMinSize((240, 150))
        self.preview_panel.SetBackgroundColour(
            wx.SystemSettings.GetColour(wx.SYS_COLOUR_BTNFACE)
        )
        preview_sizer = wx.BoxSizer(wx.VERTICAL)
        self.preview_bitmap = wx.StaticBitmap(self.preview_panel)
        self.preview_placeholder = wx.StaticText(
            self.preview_panel, label="", style=wx.ALIGN_CENTRE_HORIZONTAL
        )
        self.preview_placeholder.SetForegroundColour(
            wx.SystemSettings.GetColour(wx.SYS_COLOUR_GRAYTEXT)
        )
        preview_sizer.Add(self.preview_bitmap, 0, wx.ALIGN_CENTER | wx.ALL, 6)
        preview_sizer.Add(
            self.preview_placeholder, 0, wx.ALIGN_CENTER | wx.LEFT | wx.RIGHT | wx.TOP, 12
        )
        preview_sizer.AddStretchSpacer()
        self.preview_panel.SetSizer(preview_sizer)
        right_sizer.Add(self.preview_panel, 0, wx.EXPAND | wx.ALL, 10)
        right.SetSizer(right_sizer)
        right.FitInside()

        self.splitter.SplitVertically(left, right, 590)
        outer.Add(self.splitter, 1, wx.EXPAND)
        self.SetSizer(outer)

        self.search_ctrl.Bind(wx.EVT_TEXT, self._on_search_text)
        self.search_ctrl.Bind(wx.EVT_SEARCHCTRL_SEARCH_BTN, self._on_search_button)
        self.search_ctrl.Bind(wx.EVT_SEARCHCTRL_CANCEL_BTN, self._on_search_cancel)
        self.text_only_check.Bind(wx.EVT_CHECKBOX, self._on_text_only)
        self.no_text_only_check.Bind(wx.EVT_CHECKBOX, self._on_no_text_only)
        self.saved_only_check.Bind(wx.EVT_CHECKBOX, self._on_saved_only)
        self.date_filter_check.Bind(wx.EVT_CHECKBOX, self._on_date_filter_toggle)
        self.date_from_picker.Bind(wx.adv.EVT_DATE_CHANGED, self._on_date_changed)
        self.date_to_picker.Bind(wx.adv.EVT_DATE_CHANGED, self._on_date_changed)
        self.reset_button.Bind(wx.EVT_BUTTON, self._on_reset)
        self.list_ctrl.Bind(
            dv.EVT_DATAVIEW_SELECTION_CHANGED, self._on_selection_changed, self.list_ctrl
        )
        self.copy_button.Bind(wx.EVT_BUTTON, self._on_copy_text)
        self.open_image_button.Bind(wx.EVT_BUTTON, self._on_open_image)

    # ----------------------------------------------------------------- helpers
    def _on_destroy(self, event: wx.WindowDestroyEvent) -> None:
        if event.GetEventObject() is self:
            self._destroyed = True
            try:
                self._search_timer.Stop()
            except Exception:
                pass
        event.Skip()

    def _on_list_resized(self, event: wx.SizeEvent) -> None:
        event.Skip()
        width = self.list_ctrl.GetClientSize().width
        if width > 0 and self._preview_column is not None:
            preview_width = max(100, width - self._fixed_columns_width - 4)
            if preview_width != self._preview_column.GetWidth():
                self._preview_column.SetWidth(preview_width)

    def _schedule_search(self, delay_ms: int = SEARCH_DEBOUNCE_MS) -> None:
        if self._destroyed:
            return
        self._search_timer.StartOnce(max(1, int(delay_ms)))

    def refresh(self, delay_ms: int = 0) -> None:
        """Refresh the list, optionally debounced."""
        if self._destroyed:
            return
        if delay_ms > 0:
            self._schedule_search(delay_ms)
        else:
            self._start_search()

    def current_query_params(self) -> dict[str, Any]:
        """Return filters for the current view (also used by CSV/JSON export)."""
        if self.text_only_check.GetValue():
            text_filter = "text"
        elif self.no_text_only_check.GetValue():
            text_filter = "no_text"
        else:
            text_filter = "all"

        date_from = date_to = None
        if self.date_filter_check.GetValue():
            start = _picker_date(self.date_from_picker)
            end = _picker_date(self.date_to_picker)
            if start > end:
                start, end = end, start
            date_from = _local_midnight_utc_iso(start)
            date_to = _local_midnight_utc_iso(end, add_days=1)

        return {
            "search": self.search_ctrl.GetValue(),
            "text_filter": text_filter,
            "saved_only": bool(self.saved_only_check.GetValue()),
            "date_from": date_from,
            "date_to": date_to,
        }

    def _on_search_timer(self, _event: wx.TimerEvent) -> None:
        self._start_search()

    def _start_search(self) -> None:
        if self._destroyed:
            return
        self._search_generation += 1
        generation = self._search_generation
        params = self.current_query_params()
        self.result_label.SetLabel("Searching…")

        def query() -> None:
            try:
                rows = self._db.query_captures(**params, limit=500, offset=0)
                error = None
            except Exception as exc:
                log.exception("History search failed")
                rows = []
                error = str(exc)
            wx.CallAfter(self._apply_search, generation, rows, error)

        threading.Thread(target=query, name="history-search", daemon=True).start()

    def _apply_search(
        self, generation: int, rows: list[dict[str, Any]], error: str | None
    ) -> None:
        if self._destroyed or generation != self._search_generation:
            return
        previous_id = self._selected_id()
        self._row_ids = [int(row["id"]) for row in rows]
        self.list_ctrl.Freeze()
        try:
            self.list_ctrl.DeleteAllItems()
            for row in rows:
                self.list_ctrl.AppendItem(self._row_values(row))
        finally:
            self.list_ctrl.Thaw()

        if error:
            self.result_label.SetLabel(f"Search failed: {error}")
        elif rows:
            suffix = " (newest 500)" if len(rows) >= 500 else ""
            self.result_label.SetLabel(f"{len(rows)} result{'s' if len(rows) != 1 else ''}{suffix}")
        else:
            self.result_label.SetLabel("No captures match these filters")

        if not rows:
            self._set_empty_detail()
            return

        target_id = previous_id if previous_id in self._row_ids else self._row_ids[0]
        target_row = self._row_ids.index(target_id)
        self.list_ctrl.SelectRow(target_row)
        if target_id != self._current_id:
            self._begin_detail_load(target_id)

    @staticmethod
    def _row_values(row: dict[str, Any]) -> list[str]:
        status = STATUS_LABELS.get(str(row.get("ocr_status")), "Error")
        preview_source = row.get("ocr_text") or row.get("error_message")
        return [
            _format_timestamp(str(row.get("captured_at", ""))),
            status,
            str(row.get("word_count", 0)) if row.get("has_text") else "—",
            "Saved" if row.get("image_saved") else "Discarded",
            _sanitize_preview(preview_source),
        ]

    def _selected_id(self) -> int | None:
        if self._destroyed:
            return None
        selected = self.list_ctrl.GetSelectedRow()
        if 0 <= selected < len(self._row_ids):
            return self._row_ids[selected]
        return None

    # ----------------------------------------------------------------- filters
    def _on_search_text(self, _event: wx.CommandEvent) -> None:
        self._schedule_search()

    def _on_search_button(self, _event: wx.CommandEvent) -> None:
        self._start_search()

    def _on_search_cancel(self, _event: wx.CommandEvent) -> None:
        self.search_ctrl.SetValue("")
        self._schedule_search(0)

    def _sync_text_filters(self, source: str) -> None:
        if self._filter_guard:
            return
        self._filter_guard = True
        try:
            if source == "text" and self.text_only_check.GetValue():
                self.no_text_only_check.SetValue(False)
            elif source == "no_text" and self.no_text_only_check.GetValue():
                self.text_only_check.SetValue(False)
        finally:
            self._filter_guard = False
        self._schedule_search()

    def _on_text_only(self, event: wx.CommandEvent) -> None:
        if self._filter_guard:
            return
        if event.IsChecked():
            self._sync_text_filters("text")
        else:
            self._schedule_search()

    def _on_no_text_only(self, event: wx.CommandEvent) -> None:
        if self._filter_guard:
            return
        if event.IsChecked():
            self._sync_text_filters("no_text")
        else:
            self._schedule_search()

    def _on_saved_only(self, _event: wx.CommandEvent) -> None:
        self._schedule_search()

    def _on_date_filter_toggle(self, _event: wx.CommandEvent) -> None:
        enabled = self.date_filter_check.GetValue()
        self.date_from_picker.Enable(enabled)
        self.date_to_picker.Enable(enabled)
        self._schedule_search()

    def _on_date_changed(self, _event: wx.adv.DateEvent) -> None:
        if self.date_filter_check.GetValue():
            self._schedule_search()

    def _on_reset(self, _event: wx.CommandEvent) -> None:
        self._filter_guard = True
        try:
            self.search_ctrl.SetValue("")
            self.text_only_check.SetValue(False)
            self.no_text_only_check.SetValue(False)
            self.saved_only_check.SetValue(False)
            self.date_filter_check.SetValue(False)
            self.date_from_picker.Enable(False)
            self.date_to_picker.Enable(False)
        finally:
            self._filter_guard = False
        self._start_search()

    # ------------------------------------------------------------------- detail
    def _on_selection_changed(self, _event: dv.DataViewEvent) -> None:
        capture_id = self._selected_id()
        if capture_id is None:
            return
        if capture_id == self._current_id:
            return
        self._begin_detail_load(capture_id)

    def _begin_detail_load(self, capture_id: int) -> None:
        self._current_id = capture_id
        self._detail_generation += 1
        generation = self._detail_generation
        self.detail_title.SetLabel(f"Capture #{capture_id}")
        self.metadata_label.SetLabel("Loading capture…")
        self.ocr_text_ctrl.SetValue("")
        self.copy_button.Enable(False)
        self.open_image_button.Enable(False)
        self._set_preview_placeholder("Loading screenshot…")

        def load() -> None:
            try:
                row = self._db.get_capture(capture_id)
                thumbnail: tuple[int, int, bytes] | None = None
                image_error: str | None = None
                if row and row.get("image_saved") and row.get("image_path"):
                    image_path = resolve_archive_path(
                        self._config.archive_directory(), str(row["image_path"])
                    )
                    try:
                        with Image.open(image_path) as opened:
                            opened.load()
                            thumb = opened.convert("RGB")
                            thumb.thumbnail(THUMBNAIL_SIZE, Image.Resampling.LANCZOS)
                            thumbnail = (thumb.width, thumb.height, thumb.tobytes())
                    except Exception as exc:
                        image_error = f"Image unavailable: {exc}"
                wx.CallAfter(self._show_detail, generation, capture_id, row, thumbnail, image_error)
            except Exception as exc:
                log.exception("Could not load capture detail")
                wx.CallAfter(
                    self._show_detail,
                    generation,
                    capture_id,
                    None,
                    None,
                    f"Could not load capture: {exc}",
                )

        threading.Thread(target=load, name="history-detail", daemon=True).start()

    def _show_detail(
        self,
        generation: int,
        capture_id: int,
        row: dict[str, Any] | None,
        thumbnail: tuple[int, int, bytes] | None,
        image_error: str | None,
    ) -> None:
        if self._destroyed or generation != self._detail_generation or capture_id != self._current_id:
            return
        if row is None:
            self.metadata_label.SetLabel(image_error or "This capture no longer exists.")
            self._set_preview_placeholder("Capture not found")
            return

        captured = _format_timestamp(str(row.get("captured_at", "")))
        status = DETAIL_STATUS_LABELS.get(str(row.get("ocr_status")), "Error")
        mode = CAPTURE_MODE_LABELS.get(str(row.get("capture_mode")), str(row.get("capture_mode")))
        confidence = row.get("avg_confidence")
        confidence_text = f"{float(confidence):.1f}%" if confidence is not None else "—"
        full_image_path: Path | None = None
        image_display: str | None = None
        if row.get("image_saved") and row.get("image_path"):
            full_image_path = resolve_archive_path(
                self._config.archive_directory(), str(row["image_path"])
            )
            archive_root = self._config.archive_directory()
            try:
                image_display = str(full_image_path.relative_to(archive_root))
            except ValueError:
                image_display = str(full_image_path)
        metadata_lines = [
            f"Captured: {captured}  ({row.get('captured_at', '')})",
            f"Mode: {mode}    Status: {status}",
            f"Processing: {row.get('processing_ms', 0)} ms    Confidence: {confidence_text}",
            f"Words: {row.get('word_count', 0)}    Characters: {row.get('char_count', 0)}",
        ]
        if image_display is not None:
            metadata_lines.append(f"Image: {image_display}")
        else:
            metadata_lines.append("Image: Discarded after OCR")
        if row.get("error_message"):
            metadata_lines.append(f"Error: {row['error_message']}")
        self.metadata_label.SetLabel("\n".join(metadata_lines))
        self.metadata_label.Wrap(440)
        self.metadata_label.SetToolTip(str(full_image_path) if full_image_path else "")
        self.detail_title.SetLabel(f"Capture #{capture_id} · {captured}")

        text = row.get("ocr_text") or ""
        self.ocr_text_ctrl.SetValue(text)
        self.copy_button.Enable(bool(text))

        self._current_image_path = None
        if thumbnail is not None:
            width, height, data = thumbnail
            image = wx.Image(width, height, data)
            if image.IsOk():
                available = max(180, self.preview_panel.GetClientSize().width - 20)
                if image.GetWidth() > available:
                    scaled_height = max(1, int(image.GetHeight() * available / image.GetWidth()))
                    image = image.Scale(available, scaled_height, wx.IMAGE_QUALITY_HIGH)
                self.preview_bitmap.SetBitmap(wx.Bitmap(image))
                self.preview_bitmap.Show(True)
                self.preview_placeholder.Hide()
                self.open_image_button.Enable(True)
                self._current_image_path = full_image_path
            else:
                self._set_preview_placeholder("Could not render the screenshot preview.")
        elif row.get("image_saved"):
            self.open_image_button.Enable(False)
            self._set_preview_placeholder(
                "Saved screenshot file is missing.\n" + (image_error or "")
            )
        else:
            self.open_image_button.Enable(False)
            self._set_preview_placeholder("Screenshot discarded per retention policy")

        self.preview_panel.Layout()
        self._right_panel.FitInside()
        self.Layout()

    def _set_preview_placeholder(self, text: str) -> None:
        self.preview_bitmap.Hide()
        self.preview_placeholder.SetLabel(text)
        available = max(180, self._right_panel.GetClientSize().width - 36)
        self.preview_placeholder.Wrap(available)
        self.preview_placeholder.Show(True)
        self.preview_panel.Layout()

    def _set_empty_detail(self) -> None:
        self._current_id = None
        self._current_image_path = None
        self._detail_generation += 1
        self.detail_title.SetLabel("Capture Detail")
        self.metadata_label.SetLabel(
            "Select a capture on the left to inspect its OCR text and screenshot."
        )
        self.metadata_label.SetToolTip("")
        self.ocr_text_ctrl.SetValue("")
        self.copy_button.Enable(False)
        self.open_image_button.Enable(False)
        self._set_preview_placeholder("No capture selected")

    # ------------------------------------------------------------------ actions
    def _on_copy_text(self, _event: wx.CommandEvent) -> None:
        text = self.ocr_text_ctrl.GetValue()
        if not text:
            return
        if wx.TheClipboard.Open():
            try:
                wx.TheClipboard.SetData(wx.TextDataObject(text))
                wx.TheClipboard.Flush()
            finally:
                wx.TheClipboard.Close()

    def _on_open_image(self, _event: wx.CommandEvent) -> None:
        path = self._current_image_path
        if path is None or not path.is_file():
            wx.MessageBox(
                "The screenshot file is no longer available.",
                "Open Screenshot",
                wx.OK | wx.ICON_WARNING,
                self,
            )
            return
        try:
            if not wx.LaunchDefaultApplication(str(path)):
                raise RuntimeError("No default image application is registered.")
        except Exception as exc:
            wx.MessageBox(
                f"Could not open the screenshot:\n{exc}",
                "Open Screenshot",
                wx.OK | wx.ICON_ERROR,
                self,
            )
