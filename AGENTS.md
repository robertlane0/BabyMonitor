# Technical Specification: BabyMonitor Desktop Logger

## 1. System Overview

**BabyMonitor** is a Linux desktop utility written in Python using **wxPython** (wxWidgets) for its native graphical interface. The application runs in the background or system tray, periodically invoking KDE's **Spectacle** screenshot utility in headless mode at user-defined intervals. Each captured frame is processed through an **Optical Character Recognition (OCR)** pipeline, logged into a local **SQLite** database with explicit metadata indicating whether discernible text was detected, and immediately purged from disk unless the user enables persistent image retention.

### Core Functional Loop

1. **Schedule:** A background timer triggers at a user-configured interval (e.g., every 30 seconds).
2. **Capture:** Spectacle captures the target region silently (`--background --nonotify`) to a secure temporary file.
3. **Analyze:** An image-processing and OCR worker extracts text and evaluates whether meaningful text is present.
4. **Persist:** A database transaction inserts the timestamp, text-detection status, extracted text, and optional image path into SQLite.
5. **Cleanup:** The temporary screenshot is unlinked from the filesystem by default, or moved to a structured archive directory if image retention is active.

---

## 2. Technology Stack & Dependencies

| Layer | Technology / Library | Role & Justification |
| --- | --- | --- |
| **Runtime** | Python 3.10+ | Core application logic, type annotations, `subprocess`, `sqlite3`, `threading`. |
| **GUI Toolkit** | `wxPython` (4.2+) | Native GTK3-backed desktop windows, system tray icon (`wx.adv.TaskBarIcon`), timers, and thread-safe event posting. |
| **Screen Capture** | `spectacle` (KDE) | Handles both X11 and Wayland compositor permissions natively via CLI flags without requiring root or custom Xlib bindings. |
| **OCR Engine** | `tesseract-ocr` + `pytesseract` | Local, offline text extraction with multi-language support and per-word confidence scoring. |
| **Image Handling** | `Pillow` (`PIL`) | Image loading, grayscale/contrast preprocessing, thumbnail generation, and perceptual/SHA-256 hashing. |
| **Database** | SQLite 3 (with FTS5) | Zero-configuration embedded relational storage with Write-Ahead Logging (WAL) and full-text search indexing. |

### System-Level Linux Prerequisites

* `spectacle` installed and accessible on `$PATH`
* `tesseract-ocr` binary and at least one language data pack (e.g., `tesseract-ocr-eng`)
* GTK3 development/runtime libraries required by wxPython (`libgtk-3-0`, `libwebkit2gtk` if rich previewing is used)

---

## 3. Architecture & Concurrency Model

To prevent UI freezes during screenshot capture and CPU-bound OCR execution, the application enforces strict thread separation across three layers:

1. **Presentation Layer (Main GUI Thread):**
* Runs `wx.App` and `wx.MainLoop()`.
* Owns all `wx.Window`, `wx.Frame`, and `wx.adv.TaskBarIcon` instances.
* Never executes blocking I/O (`subprocess.run`, Tesseract inference, or heavy SQLite queries).


2. **Capture & OCR Worker Layer (Background Daemon Thread):**
* Managed by a `CaptureController` class utilizing `threading.Event` for interruptible sleep intervals, pause/resume signaling, and graceful shutdown.
* Executes Spectacle, runs Pillow/Tesseract, performs file cleanup/archiving, and writes records via the data layer.
* Pushes completion events back to the GUI thread exclusively via `wx.CallAfter()` or custom `wx.PyCommandEvent` posted via `wx.PostEvent()`.


3. **Persistence Layer (Thread-Safe SQLite Repository):**
* Opens SQLite connections with `PRAGMA journal_mode=WAL;` and `PRAGMA busy_timeout=5000;` so concurrent reads from the GUI search view never block writes from the background capture worker.



---

## 4. Capture, OCR & Retention Pipeline

### 4.1 Spectacle CLI Integration

The worker invokes Spectacle synchronously via `subprocess.run()` with a strict timeout (default: `10` seconds) to prevent hangs if a desktop portal stalls.

| Capture Mode | CLI Invocation | Behavior |
| --- | --- | --- |
| **Full Desktop** | `spectacle -b -n -f -o {temp_path}` | Captures all connected monitors silently. |
| **Current Screen** | `spectacle -b -n -m -o {temp_path}` | Captures only the monitor containing the active cursor/focus. |
| **Active Window** | `spectacle -b -n -a -o {temp_path}` | Captures only the currently focused application window. |

* **Flag definitions:** `-b` (`--background`) suppresses the Spectacle GUI; `-n` (`--nonotify`) suppresses KDE desktop notifications; `-o` writes directly to a `tempfile.NamedTemporaryFile(suffix=".png", delete=False)` path.
* **Self-Exclusion Option:** If the main BabyMonitor window is visible and the user enables *"Ignore own window"*, the worker checks the active window title (or pauses capture while BabyMonitor has focus) to avoid recursively indexing its own history table.

### 4.2 Image Preprocessing & Text Detection Heuristic

1. **Duplicate Frame Check (Optional):** Compute a SHA-256 hash (or downscaled 8x8 perceptual average hash) of the captured frame. If identical to the immediately preceding frame and *"Skip unchanged screens"* is enabled, log a skipped/duplicate metric or bypass OCR.
2. **Preprocessing:** Convert the image to grayscale (`ImageOps.grayscale`) and optionally upscale small UI fonts (2x Lanczos resampling when source resolution is low) to improve Tesseract accuracy.
3. **OCR Execution:** Run `pytesseract.image_to_data(..., output_type=Output.DICT)` to retrieve both recognized strings and token-level confidence scores (`0` to `100`).
4. **Discernible Text Classification (`has_text`):**
* Raw OCR engines frequently emit stray symbols or whitespace (`\n`, `\x0c`, `|`, `.`) on solid wallpapers or photos.
* Filter tokens where `conf >= min_confidence` (default: `40`) and strip whitespace.
* Join valid tokens and normalize whitespace.
* Evaluate `has_text`: set to `True` (`1`) only if the cleaned string contains **at least 3 non-whitespace characters** and **at least 1 alphanumeric character**.
* If `has_text` is `False`, set `ocr_text = None` and record `ocr_status = 'NO_TEXT'`.



### 4.3 Screenshot Lifecycle & Retention Policy

* **Default Behavior (Discard):** Inside a `try ... finally` block, once OCR completes and the SQLite transaction commits, `os.remove(temp_path)` deletes the temporary PNG file immediately. `image_saved` is recorded as `0` and `image_path` as `NULL`.
* **Optional Retention Behavior (Keep):** When *"Save screenshots"* is enabled, the user chooses between two retention modes:
* **Save All:** Every captured screenshot is moved from `temp_path` to `{archive_dir}/YYYY/MM/DD/capture_{timestamp}_{uuid8}.{ext}`.
* **Save Only When Text Found:** Screenshots with `ocr_status == 'TEXT_FOUND'` are archived; screenshots with `NO_TEXT` are still discarded to conserve disk space.
* **Format & Compression:** Saved images can be written as lossless PNG or lossy WebP (configurable quality, default `85`) to minimize storage footprint.



---

## 5. SQLite Database Schema

The SQLite database resides at `~/.local/share/BabyMonitor/captures.db`. Full-Text Search (FTS5) is synchronized automatically via database triggers.

```sql
PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS captures (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    captured_at     TEXT    NOT NULL, -- ISO-8601 UTC timestamp (e.g., '2026-12-04T18:22:00Z')
    capture_mode    TEXT    NOT NULL CHECK (capture_mode IN ('FULLSCREEN', 'CURRENT_SCREEN', 'ACTIVE_WINDOW')),
    has_text        INTEGER NOT NULL CHECK (has_text IN (0, 1)),
    ocr_status      TEXT    NOT NULL CHECK (ocr_status IN ('TEXT_FOUND', 'NO_TEXT', 'CAPTURE_ERROR', 'OCR_ERROR')),
    ocr_text        TEXT,             -- NULL when has_text = 0
    char_count      INTEGER NOT NULL DEFAULT 0,
    word_count      INTEGER NOT NULL DEFAULT 0,
    avg_confidence  REAL,             -- Mean Tesseract confidence (0.0 - 100.0), NULL if NO_TEXT
    processing_ms   INTEGER NOT NULL, -- Total capture + OCR latency in milliseconds
    image_saved     INTEGER NOT NULL DEFAULT 0 CHECK (image_saved IN (0, 1)),
    image_path      TEXT,             -- Relative path under archive_dir, NULL if discarded
    image_hash      TEXT,             -- SHA-256 or perceptual hash for deduplication
    error_message   TEXT              -- Populated only on CAPTURE_ERROR or OCR_ERROR
);

CREATE INDEX IF NOT EXISTS idx_captures_captured_at ON captures(captured_at DESC);
CREATE INDEX IF NOT EXISTS idx_captures_has_text    ON captures(has_text);

-- Full-Text Search index for rapid keyword queries across historical OCR text
CREATE VIRTUAL TABLE IF NOT EXISTS captures_fts USING fts5(
    ocr_text,
    content='captures',
    content_rowid='id',
    tokenize='porter unicode61'
);

CREATE TRIGGER IF NOT EXISTS captures_ai AFTER INSERT ON captures BEGIN
    INSERT INTO captures_fts(rowid, ocr_text) VALUES (new.id, COALESCE(new.ocr_text, ''));
END;

CREATE TRIGGER IF NOT EXISTS captures_ad AFTER DELETE ON captures BEGIN
    INSERT INTO captures_fts(captures_fts, rowid, ocr_text) VALUES ('delete', old.id, COALESCE(old.ocr_text, ''));
END;

CREATE TRIGGER IF NOT EXISTS captures_au AFTER UPDATE ON captures BEGIN
    INSERT INTO captures_fts(captures_fts, rowid, ocr_text) VALUES ('delete', old.id, COALESCE(old.ocr_text, ''));
    INSERT INTO captures_fts(rowid, ocr_text) VALUES (new.id, COALESCE(new.ocr_text, ''));
END;

```

---

## 6. Graphical User Interface (wxPython)

### 6.1 Main Window (`MainFrame(wx.Frame)`)

* **Default Dimensions:** `1024 x 720` pixels, resizable, minimum size `800 x 560`.
* **Menu Bar (`wx.MenuBar`):**
* **File:** *Export Results (CSV / JSON)*, *Open Database Folder*, *Minimize to Tray*, *Quit*.
* **Capture:** *Start / Resume (`Ctrl+R`)*, *Pause (`Ctrl+P`)*, *Capture Now (`Ctrl+Space`)*.
* **Tools:** *Purge "No Text" Records*, *Vacuum Database*, *Preferences (`Ctrl+,`)*.
* **Help:** *Check Dependencies (Spectacle & Tesseract)*, *About*.


* **Status Bar (`wx.StatusBar` - 4 panes):**
1. Engine state (`Running` / `Paused` / `Capturing...`)
2. Countdown timer (`Next capture in 00:24`)
3. Session counters (`Captures: 142 | With Text: 118 | Empty: 24`)
4. Storage metrics (`DB: 4.2 MB | Saved Images: 0`)



### 6.2 Capture & Retention Control Bar (Top Panel)

A `wx.StaticBoxSizer` anchored at the top of the main frame providing immediate control over live capture settings:

| UI Control | wxPython Widget | Functionality |
| --- | --- | --- |
| **Interval Value** | `wx.SpinCtrl` | Numeric input (`1` to `86400`). |
| **Interval Unit** | `wx.Choice` | `Seconds` or `Minutes` (normalized internally to seconds; minimum enforced floor: `2` seconds). |
| **Capture Target** | `wx.Choice` | `Full Desktop`, `Current Monitor`, `Active Window`. |
| **Primary Toggle** | `wx.ToggleButton` / `wx.Button` | Toggles capture scheduler between `Start` and `Pause`. |
| **Manual Trigger** | `wx.Button` | `Capture Now` — triggers an immediate single capture outside the timer cycle. |
| **Image Retention** | `wx.CheckBox` | `Save screenshots to disk` (unchecked by default). |
| **Retention Filter** | `wx.Choice` | Enabled when retention is checked: `All screenshots` vs. `Only when text is detected`. |
| **Archive Folder** | `wx.DirPickerCtrl` | Destination directory for saved images (default: `~/.local/share/BabyMonitor/captures`). |

### 6.3 History Browser & Inspector (Split Workspace)

A vertical `wx.SplitterWindow` dividing the browse list from the detail inspector:

* **Left Pane — Search & Capture Log:**
* **Search Bar:** `wx.SearchCtrl` executing `MATCH` queries against `captures_fts` with live debounced filtering (250 ms).
* **Filter Toggles:** Checkboxes for *Show "Text Found" only*, *Show "No Text" only*, and *Saved Images only*, plus a date-range picker (`wx.adv.DatePickerCtrl`).
* **Records List:** `wx.dataview.DataViewListCtrl` displaying columns:
* `Timestamp` (local formatted `YYYY-MM-DD HH:MM:SS`)
* `Status` (`Text Found` / `No Text` / `Error`)
* `Words` (integer count)
* `Image` (`Saved` / `Discarded`)
* `Text Preview` (first 80 characters, single-line sanitized)




* **Right Pane — Entry Detail Inspector:**
* **Metadata Header:** Exact timestamp, capture mode, processing duration (`ms`), confidence score, and file path link (if saved).
* **OCR Text View:** Read-only multi-line `wx.TextCtrl` (`wx.TE_MULTILINE | wx.TE_READONLY`) displaying the complete extracted text, paired with a `Copy Text` button.
* **Image Preview:** `wx.StaticBitmap` rendering a scaled preview when `image_saved == 1` (with an *Open Full Image* button), or displaying a placeholder banner (`"Screenshot discarded per retention policy"`) when `image_saved == 0`.



### 6.4 System Tray Integration (`wx.adv.TaskBarIcon`)

* Displays a status-aware tray icon (e.g., green badge when actively polling, amber badge when paused).
* Left-clicking toggles main window visibility; closing the main window minimizes to tray when *"Close to system tray"* is enabled.
* Context menu provides: *Show/Hide Window*, *Pause/Resume Capture*, *Capture Now*, and *Exit*.

---

## 7. Configuration & XDG Directory Layout

All user settings are stored in `~/.config/BabyMonitor/config.json` adhering to the XDG Base Directory Specification:

```json
{
  "capture": {
    "interval_seconds": 30,
    "mode": "FULLSCREEN",
    "autostart_on_launch": false,
    "pause_when_screen_locked": true,
    "skip_duplicate_frames": true,
    "ignore_own_window": true
  },
  "ocr": {
    "language": "eng",
    "min_confidence": 40,
    "min_alnum_chars": 3,
    "upscale_factor": 1.0,
    "psm_mode": 3
  },
  "storage": {
    "database_path": "~/.local/share/BabyMonitor/captures.db",
    "save_screenshots": false,
    "save_policy": "ONLY_WITH_TEXT",
    "archive_directory": "~/.local/share/BabyMonitor/captures",
    "image_format": "webp",
    "webp_quality": 85
  },
  "ui": {
    "minimize_to_tray": true,
    "start_minimized": false
  }
}

```

---

## 8. Edge Cases, Error Handling & Safeguards

* **Screen Lock & Idle Detection:** Before running Spectacle, the worker queries D-Bus (`org.freedesktop.ScreenSaver.GetActive` or `org.kde.screensaver`) when `pause_when_screen_locked` is enabled. If the session is locked, the tick is skipped cleanly without logging false `NO_TEXT` entries.
* **Missing Binaries Startup Check:** On launch, `shutil.which("spectacle")` and `shutil.which("tesseract")` are verified. If either is missing, a `wx.MessageDialog` alerts the user with exact package installation guidance and disables the `Start` button until resolved.
* **Guaranteed Temporary Cleanup:** Temporary screenshot files are created inside a dedicated subdirectory under `tempfile.gettempdir()` and removed inside a `finally` block. On startup, any orphaned temporary files from an unclean crash are swept and deleted.
* **Disk Space Guardrail:** If `save_screenshots` is enabled and free disk space on the target partition drops below `500 MB`, the worker automatically falls back to discard mode, logs a warning, and displays a non-blocking notification in the status bar.

---

## 9. Project Structure

BabyMonitor/
  pyproject.toml
  README.md
  src/
    baby_monitor/
      __init__.py
      main.py                 # Entry point, single-instance lock (wx.SingleInstanceChecker)
      config.py               # XDG config loader/validator with defaults
      database.py             # SQLite connection manager, schema/FTS5 migration, queries
      capture.py              # Spectacle subprocess wrapper & D-Bus lock check
      ocr.py                  # Pillow preprocessing, Tesseract wrapper, has_text classifier
      worker.py               # Background CaptureController thread & retention manager
      ui/
        __init__.py
        main_frame.py         # MainFrame, menu bar, status bar, splitter layout
        control_panel.py      # Interval, mode, retention controls
        history_panel.py      # SearchCtrl, DataViewListCtrl, detail inspector
        preferences_dialog.py # Advanced OCR PSM, confidence, and privacy settings
        tray_icon.py          # wx.adv.TaskBarIcon implementation
  tests/
    test_database.py
    test_ocr_classifier.py
    test_retention.py
