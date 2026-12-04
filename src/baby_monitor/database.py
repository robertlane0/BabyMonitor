"""Thread-safe SQLite persistence for captured OCR records.

Each operation uses its own short-lived connection.  WAL mode plus a busy
timeout lets the GUI query history while the capture worker writes new rows.
"""

from __future__ import annotations

import logging
import re
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

OCR_STATUSES = ("TEXT_FOUND", "NO_TEXT", "CAPTURE_ERROR", "OCR_ERROR")
CAPTURE_MODES = ("FULLSCREEN", "CURRENT_SCREEN", "ACTIVE_WINDOW", "REGION")

CAPTURES_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS captures (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    captured_at     TEXT    NOT NULL,
    capture_mode    TEXT    NOT NULL CHECK (capture_mode IN ('FULLSCREEN', 'CURRENT_SCREEN', 'ACTIVE_WINDOW', 'REGION')),
    has_text        INTEGER NOT NULL CHECK (has_text IN (0, 1)),
    ocr_status      TEXT    NOT NULL CHECK (ocr_status IN ('TEXT_FOUND', 'NO_TEXT', 'CAPTURE_ERROR', 'OCR_ERROR')),
    ocr_text        TEXT,
    char_count      INTEGER NOT NULL DEFAULT 0,
    word_count      INTEGER NOT NULL DEFAULT 0,
    avg_confidence  REAL,
    processing_ms   INTEGER NOT NULL,
    image_saved     INTEGER NOT NULL DEFAULT 0 CHECK (image_saved IN (0, 1)),
    image_path      TEXT,
    image_hash      TEXT,
    error_message   TEXT
)
"""

_INDEX_STATEMENTS = (
    "CREATE INDEX IF NOT EXISTS idx_captures_captured_at ON captures(captured_at DESC)",
    "CREATE INDEX IF NOT EXISTS idx_captures_has_text    ON captures(has_text)",
)

_FTS_TABLE_SQL = """
CREATE VIRTUAL TABLE IF NOT EXISTS captures_fts USING fts5(
    ocr_text,
    content='captures',
    content_rowid='id',
    tokenize='porter unicode61'
)
"""

_TRIGGER_STATEMENTS = (
    """
CREATE TRIGGER IF NOT EXISTS captures_ai AFTER INSERT ON captures BEGIN
    INSERT INTO captures_fts(rowid, ocr_text) VALUES (new.id, COALESCE(new.ocr_text, ''));
END
""",
    """
CREATE TRIGGER IF NOT EXISTS captures_ad AFTER DELETE ON captures BEGIN
    INSERT INTO captures_fts(captures_fts, rowid, ocr_text) VALUES ('delete', old.id, COALESCE(old.ocr_text, ''));
END
""",
    """
CREATE TRIGGER IF NOT EXISTS captures_au AFTER UPDATE ON captures BEGIN
    INSERT INTO captures_fts(captures_fts, rowid, ocr_text) VALUES ('delete', old.id, COALESCE(old.ocr_text, ''));
    INSERT INTO captures_fts(rowid, ocr_text) VALUES (new.id, COALESCE(new.ocr_text, ''));
END
""",
)

SCHEMA = ";\n".join(
    (CAPTURES_TABLE_SQL, *_INDEX_STATEMENTS, _FTS_TABLE_SQL, *_TRIGGER_STATEMENTS)
) + ";"

_DATA_COLUMNS = (
    "id, captured_at, capture_mode, has_text, ocr_status, ocr_text, "
    "char_count, word_count, avg_confidence, processing_ms, image_saved, "
    "image_path, image_hash, error_message"
)

_INSERT_SQL = """
INSERT INTO captures (
    captured_at, capture_mode, has_text, ocr_status, ocr_text,
    char_count, word_count, avg_confidence, processing_ms,
    image_saved, image_path, image_hash, error_message
) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
"""

_COLUMNS = _DATA_COLUMNS


@dataclass(frozen=True)
class CaptureRecord:
    captured_at: str
    capture_mode: str
    has_text: bool
    ocr_status: str
    ocr_text: str | None
    char_count: int
    word_count: int
    avg_confidence: float | None
    processing_ms: int
    image_saved: bool = False
    image_path: str | None = None
    image_hash: str | None = None
    error_message: str | None = None

    def normalized(self) -> CaptureRecord:
        """Return a record satisfying the schema invariants."""
        status = self.ocr_status if self.ocr_status in OCR_STATUSES else "OCR_ERROR"
        mode = self.capture_mode if self.capture_mode in CAPTURE_MODES else "FULLSCREEN"
        has_text = bool(self.has_text) and status == "TEXT_FOUND"
        text = self.ocr_text if has_text else None
        image_saved = bool(self.image_saved) and bool(self.image_path)
        image_path = self.image_path if image_saved else None
        return CaptureRecord(
            captured_at=self.captured_at,
            capture_mode=mode,
            has_text=has_text,
            ocr_status=status,
            ocr_text=text,
            char_count=max(0, int(self.char_count)) if has_text else 0,
            word_count=max(0, int(self.word_count)) if has_text else 0,
            avg_confidence=self.avg_confidence if has_text else None,
            processing_ms=max(0, int(self.processing_ms)),
            image_saved=image_saved,
            image_path=image_path,
            image_hash=self.image_hash or None,
            error_message=self.error_message if status in ("CAPTURE_ERROR", "OCR_ERROR") else None,
        )


def _fts_match_expression(search: str) -> str:
    """Turn free-form user input into a safe FTS5 prefix-match expression."""
    tokens = re.findall(r"\w+", search, flags=re.UNICODE)
    # Quoting every token prevents users from accidentally (or intentionally)
    # injecting FTS operators. The trailing star makes each token a prefix.
    return " ".join(f'"{token}"*' for token in tokens)


class DatabaseManager:
    """Repository for capture history and FTS5 search."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(self.path, timeout=5.0)
        connection.row_factory = sqlite3.Row
        try:
            connection.execute("PRAGMA journal_mode=WAL")
            connection.execute("PRAGMA busy_timeout=5000")
            connection.execute("PRAGMA foreign_keys=ON")
            yield connection
        finally:
            connection.close()

    def initialize(self) -> None:
        """Create the schema, migrate old constraints, and repair the FTS index."""
        with self._connect() as connection:
            self._migrate_capture_modes(connection)
            had_fts = (
                connection.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='captures_fts'"
                ).fetchone()
                is not None
            )
            connection.executescript(SCHEMA)
            rebuild = not had_fts
            if not rebuild:
                try:
                    capture_count = connection.execute("SELECT COUNT(*) FROM captures").fetchone()[0]
                    fts_count = connection.execute("SELECT COUNT(*) FROM captures_fts").fetchone()[0]
                    rebuild = capture_count != fts_count
                except sqlite3.DatabaseError:
                    rebuild = True
            if rebuild:
                with connection:
                    self._rebuild_fts(connection)

    @staticmethod
    def _migrate_capture_modes(connection: sqlite3.Connection) -> None:
        """Add REGION to the capture_mode CHECK constraint of older databases.

        SQLite cannot alter a CHECK constraint, so the table is rebuilt while
        preserving IDs, rows, the FTS index, and AUTOINCREMENT state.
        """
        row = connection.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name='captures'"
        ).fetchone()
        if row is None or "'REGION'" in (row[0] or ""):
            return

        log.info("Migrating capture history to support REGION capture mode")
        connection.execute("BEGIN IMMEDIATE")
        try:
            for trigger in ("captures_ai", "captures_ad", "captures_au"):
                connection.execute(f"DROP TRIGGER IF EXISTS {trigger}")
            connection.execute("DROP TABLE IF EXISTS captures_fts")
            connection.execute("ALTER TABLE captures RENAME TO captures_region_legacy")
            connection.execute(CAPTURES_TABLE_SQL)
            connection.execute(
                f"INSERT INTO captures ({_DATA_COLUMNS}) "
                f"SELECT {_DATA_COLUMNS} FROM captures_region_legacy"
            )
            connection.execute("DROP TABLE captures_region_legacy")
            for statement in _INDEX_STATEMENTS:
                connection.execute(statement)
            connection.execute(_FTS_TABLE_SQL)
            for statement in _TRIGGER_STATEMENTS:
                connection.execute(statement)
            DatabaseManager._rebuild_fts(connection)
            connection.commit()
        except Exception:
            connection.rollback()
            raise

    @staticmethod
    def _rebuild_fts(connection: sqlite3.Connection) -> None:
        connection.execute("INSERT INTO captures_fts(captures_fts) VALUES ('rebuild')")

    def rebuild_fts(self) -> None:
        with self._connect() as connection:
            with connection:
                self._rebuild_fts(connection)

    def insert_capture(self, record: CaptureRecord) -> int:
        """Insert a capture and return its assigned ID."""
        record = record.normalized()
        params = (
            record.captured_at,
            record.capture_mode,
            int(record.has_text),
            record.ocr_status,
            record.ocr_text,
            record.char_count,
            record.word_count,
            record.avg_confidence,
            record.processing_ms,
            int(record.image_saved),
            record.image_path,
            record.image_hash,
            record.error_message,
        )
        with self._connect() as connection:
            with connection:
                cursor = connection.execute(_INSERT_SQL, params)
                return int(cursor.lastrowid)

    def get_capture(self, capture_id: int) -> dict[str, Any] | None:
        with self._connect() as connection:
            row = connection.execute(
                f"SELECT {_COLUMNS} FROM captures WHERE id = ?", (int(capture_id),)
            ).fetchone()
        return dict(row) if row is not None else None

    def query_captures(
        self,
        *,
        search: str = "",
        text_filter: str = "all",
        saved_only: bool = False,
        date_from: str | None = None,
        date_to: str | None = None,
        limit: int | None = 500,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        """Return capture rows, newest first, optionally filtered by FTS."""
        expressions = _fts_match_expression(search) if search.strip() else ""
        params: list[Any] = []
        if expressions:
            from_clause = (
                "FROM captures_fts JOIN captures c ON c.id = captures_fts.rowid"
            )
            where = ["captures_fts MATCH ?"]
            params.append(expressions)
        else:
            from_clause = "FROM captures c"
            where = []

        if text_filter == "text":
            where.append("c.has_text = 1")
        elif text_filter == "no_text":
            where.append("c.has_text = 0")
        if saved_only:
            where.append("c.image_saved = 1")
        if date_from:
            where.append("c.captured_at >= ?")
            params.append(date_from)
        if date_to:
            where.append("c.captured_at < ?")
            params.append(date_to)

        sql = f"SELECT c.* {from_clause}"
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY c.captured_at DESC, c.id DESC"
        if limit is not None:
            sql += " LIMIT ? OFFSET ?"
            params.extend([max(0, int(limit)), max(0, int(offset))])

        try:
            with self._connect() as connection:
                rows = connection.execute(sql, params).fetchall()
        except sqlite3.OperationalError as exc:
            # A malformed FTS expression should show no rows rather than crash
            # the GUI. The input builder above should prevent this in practice.
            log.warning("History query failed: %s", exc)
            return []
        return [dict(row) for row in rows]

    def latest_image_state(self) -> tuple[str | None, bool | None]:
        """Return the most recent frame hash and whether it contained text.

        The boolean is ``None`` for OCR/capture errors because such a frame
        cannot safely be classified as text or no-text.
        """
        with self._connect() as connection:
            row = connection.execute(
                "SELECT image_hash, has_text, ocr_status FROM captures "
                "WHERE image_hash IS NOT NULL ORDER BY id DESC LIMIT 1"
            ).fetchone()
        if row is None:
            return (None, None)
        had_text = (
            bool(row["has_text"])
            if row["ocr_status"] in ("TEXT_FOUND", "NO_TEXT")
            else None
        )
        return (str(row["image_hash"]), had_text)

    def latest_image_hash(self) -> str | None:
        return self.latest_image_state()[0]

    def counts(self) -> dict[str, int]:
        """Return aggregate counters used by the status bar."""
        with self._connect() as connection:
            total = connection.execute("SELECT COUNT(*) FROM captures").fetchone()[0]
            with_text = connection.execute(
                "SELECT COUNT(*) FROM captures WHERE has_text = 1"
            ).fetchone()[0]
            errors = connection.execute(
                "SELECT COUNT(*) FROM captures "
                "WHERE ocr_status IN ('CAPTURE_ERROR', 'OCR_ERROR')"
            ).fetchone()[0]
            saved = connection.execute(
                "SELECT COUNT(*) FROM captures WHERE image_saved = 1"
            ).fetchone()[0]
        return {
            "total": int(total),
            "with_text": int(with_text),
            "no_text": int(total) - int(with_text),
            "errors": int(errors),
            "saved_images": int(saved),
        }

    def database_size(self) -> int:
        """Total size of the SQLite database including WAL/shm files."""
        size = 0
        for suffix in ("", "-wal", "-shm"):
            candidate = Path(str(self.path) + suffix)
            try:
                size += candidate.stat().st_size
            except OSError:
                pass
        return size

    def purge_no_text(self) -> list[str]:
        """Delete every record without detected text and return saved image paths."""
        with self._connect() as connection:
            image_rows = connection.execute(
                "SELECT image_path FROM captures "
                "WHERE has_text = 0 AND image_saved = 1 AND image_path IS NOT NULL"
            ).fetchall()
            with connection:
                connection.execute("DELETE FROM captures WHERE has_text = 0")
        return [str(row[0]) for row in image_rows if row[0]]

    def vacuum(self) -> None:
        """Reclaim unused pages and truncate the WAL."""
        with self._connect() as connection:
            connection.execute("VACUUM")
            connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")

    def clear_all(self) -> int:
        """Remove all records (used by maintenance tooling/tests)."""
        with self._connect() as connection:
            with connection:
                count = connection.execute("SELECT COUNT(*) FROM captures").fetchone()[0]
                connection.execute("DELETE FROM captures")
        return int(count)
