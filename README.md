# BabyMonitor

BabyMonitor is a Linux desktop screenshot logger for KDE. It captures the
screen at a configurable interval with **Spectacle**, extracts text locally
using **Tesseract**, and stores the result in a searchable SQLite database.
Screenshots are discarded immediately by default; optional retention can save
every frame or only frames containing detected text.

Everything runs locally. No network requests are made by the application.

## Features

- Silent, timer-driven capture using KDE Spectacle on X11 and Wayland.
- Full desktop, current monitor, active-window, or arbitrary bounding-box capture.
- Local OCR with configurable language, confidence threshold, upscaling, and
  Tesseract page-segmentation mode.
- Heuristic text detection that filters out OCR noise from wallpapers,
  photos, and solid backgrounds.
- SQLite history with FTS5 full-text search, filters, and a detail inspector.
- Optional screenshot retention as PNG or WebP, with automatic discard when
  free disk space falls below 500 MB.
- System tray control, pause/resume, manual capture, and a session countdown.
- Optional auto-stop after a configurable period without detected OCR text.
- Screen-lock detection and optional self-window exclusion.
- Export filtered results as CSV or JSON.

## Requirements

- Linux with KDE Plasma (for Spectacle)
- Python 3.10+
- [uv](https://docs.astral.sh/uv/)
- `spectacle`
- `tesseract` and at least one language data pack (for example
  `tesseract-data-eng`)
- GTK3 runtime libraries for wxPython

On Arch Linux:

```bash
sudo pacman -S spectacle tesseract tesseract-data-eng \
    python-wxpython python-pillow python-pytesseract python-dbus
```

The Python dependencies are also declared in `pyproject.toml`; `uv sync` can
install them from PyPI when distro packages are not available. wxPython is
excluded from the Linux PyPI dependency set because upstream publishes no
Linux wheels; use the distro package and the system-site-packages environment
shown below.

## Setup

```bash
git clone <repository-url> BabyMonitor
cd BabyMonitor
uv venv --python /usr/bin/python3 --system-site-packages
uv sync --inexact
uv run baby-monitor
```

The environment must be created from the distribution Python, not a
uv-managed interpreter. wxPython is a compiled package built for the distro
Python's ABI, so a uv-managed Python cannot import it even with
`--system-site-packages` enabled. Verify the environment with:

```bash
.venv/bin/python -c "import wx; print(wx.version())"
```

If an existing environment was created with the wrong interpreter, recreate
it with `uv venv --python /usr/bin/python3 --system-site-packages --clear`
followed by `uv sync --inexact`.

The `--system-site-packages` environment makes the distro `python-wxpython`
package visible while uv manages the remaining Python dependencies. If you
prefer to build wxPython yourself, install it into the environment with
`uv pip install wxPython` and the same commands still apply.

## Usage

1. Choose an interval and capture target in the **Capture Schedule** box.
2. Press **Start**. The first capture runs immediately, then the timer repeats.
3. Browse, search, and inspect results in the history pane.
4. Optionally enable **Save screenshots to disk** and select a retention policy.

### Capturing a bounding box

Choose **Selected Region** as the target and click **Select Region…**. BabyMonitor
briefly hides, captures the full desktop, and opens a selector. Drag a rectangle
over the screenshot and press **Use This Area**. The timer then captures the full
desktop and crops to that pixel rectangle before OCR and retention, so only the
selected part is stored.

Region coordinates refer to the full-desktop screenshot. If the monitor layout
or resolution changes, the rectangle is clipped to the available image and a
warning is shown. The selection is saved in `capture.region` in the config file.
Existing databases are upgraded automatically to support the new capture mode.

Menu shortcuts:

| Shortcut | Action |
| --- | --- |
| `Ctrl+R` | Start / resume capture |
| `Ctrl+P` | Pause capture |
| `Ctrl+Space` | Capture now |
| `Ctrl+,` | Preferences |

When **Close to system tray** is enabled, closing the window hides it instead of
quitting; use **File → Quit** or the tray menu to exit.

### Automatic no-text halt

In **Preferences → Capture**, set **Stop capture after no OCR text for** to a
number of minutes. If no text has been detected for that long, the scheduler
pauses itself and a status/tray notification explains why. Press **Start** to
resume with a fresh timer. The timer also resets whenever text is detected,
when capture starts, and when capture resumes.

The default value is `0`, which keeps capturing until manually stopped. The
setting is stored as `capture.halt_after_no_text_minutes`.

## Data locations

Following the XDG Base Directory specification:

| Data | Path |
| --- | --- |
| Configuration | `~/.config/BabyMonitor/config.json` |
| SQLite database | `~/.local/share/BabyMonitor/captures.db` |
| Archived screenshots | `~/.local/share/BabyMonitor/captures/YYYY/MM/DD/` |
| Temporary captures | `$TMPDIR/BabyMonitor/` (always cleaned up) |

The database uses WAL mode so that history searches do not block the capture
worker. The `captures_fts` FTS5 index is maintained by SQLite triggers and is
rebuilt automatically at startup if it becomes inconsistent.

## Privacy and retention

- Screenshots are deleted as soon as OCR and the database write complete,
  unless retention is explicitly enabled.
- **Only when text is detected** is the default retention policy.
- **Ignore own window** prevents BabyMonitor from recursively capturing its
  own history.
- If the session is locked and **Pause when screen is locked** is enabled, the
  capture tick is skipped without writing a false `NO_TEXT` record.
- Low disk space in the archive partition causes an automatic return to
  discard mode for the affected capture, with a status-bar warning.
- The optional no-text auto-stop is disabled by default; when enabled it pauses
  the scheduler after the configured number of minutes without detected text.

On Wayland, Spectacle uses the desktop portal. If your compositor prompts for
screen-capture permission the first time, approve it for unattended capture to
work.

## Development

```bash
uv run pytest
uv run ruff check src tests
```

Project layout:

```text
src/baby_monitor/
  main.py        Entry point and single-instance lock
  config.py      XDG configuration loader/validator
  database.py    SQLite schema, FTS5, query helpers
  capture.py     Spectacle wrapper, temp cleanup, lock detection
  region.py      Bounding-box geometry and image cropping
  ocr.py         Pillow preprocessing and Tesseract wrapper
  retention.py   Archive policy and disk-space guardrail
  worker.py      Background capture controller
  ui/            wxPython presentation layer, including the region selector
tests/
```

## License

MIT. See [LICENSE](LICENSE).
