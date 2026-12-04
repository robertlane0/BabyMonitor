from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from baby_monitor.database import CaptureRecord, DatabaseManager


@pytest.fixture()
def db(tmp_path):
    manager = DatabaseManager(tmp_path / "captures.db")
    manager.initialize()
    return manager


def make_record(
    *,
    captured_at: str,
    text: str | None = "The quick brown fox jumps",
    status: str = "TEXT_FOUND",
    mode: str = "FULLSCREEN",
    image_saved: bool = False,
    image_path: str | None = None,
    image_hash: str | None = None,
) -> CaptureRecord:
    has_text = status == "TEXT_FOUND"
    words = text.split() if has_text and text else []
    return CaptureRecord(
        captured_at=captured_at,
        capture_mode=mode,
        has_text=has_text,
        ocr_status=status,
        ocr_text=text if has_text else None,
        char_count=sum(len(word) for word in words),
        word_count=len(words),
        avg_confidence=91.5 if has_text else None,
        processing_ms=123,
        image_saved=image_saved,
        image_path=image_path,
        image_hash=image_hash,
        error_message="capture exploded" if status == "CAPTURE_ERROR" else None,
    )


def test_schema_and_insert(db):
    record = make_record(captured_at="2026-01-01T10:00:00Z")
    capture_id = db.insert_capture(record)
    assert capture_id == 1
    row = db.get_capture(capture_id)
    assert row is not None
    assert row["ocr_status"] == "TEXT_FOUND"
    assert row["has_text"] == 1
    assert row["word_count"] == 5
    assert row["processing_ms"] == 123
    assert row["image_saved"] == 0
    assert row["image_path"] is None


def test_schema_constraints_reject_invalid_status(db):
    with pytest.raises(sqlite3.IntegrityError):
        with sqlite3.connect(db.path) as connection:
            connection.execute(
                "INSERT INTO captures "
                "(captured_at, capture_mode, has_text, ocr_status, processing_ms) "
                "VALUES ('2026-01-01T00:00:00Z', 'FULLSCREEN', 0, 'BOGUS', 1)"
            )


def test_invariants_clear_text_for_no_text_records(db):
    capture_id = db.insert_capture(
        make_record(captured_at="2026-01-01T10:00:00Z", status="NO_TEXT", text="stale")
    )
    row = db.get_capture(capture_id)
    assert row["has_text"] == 0
    assert row["ocr_text"] is None
    assert row["char_count"] == 0
    assert row["word_count"] == 0
    assert row["avg_confidence"] is None


def test_fts_search_prefix_and_multiple_terms(db):
    db.insert_capture(make_record(captured_at="2026-01-01T10:00:00Z"))
    db.insert_capture(
        make_record(
            captured_at="2026-01-01T11:00:00Z",
            text="Completely unrelated content about gardening",
        )
    )
    found = db.query_captures(search="quic")
    assert len(found) == 1
    assert "quick" in found[0]["ocr_text"]

    found = db.query_captures(search="brown fox")
    assert len(found) == 1

    found = db.query_captures(search="brown gardening")
    assert found == []


def test_fts_is_case_insensitive_and_safe_with_operators(db):
    db.insert_capture(make_record(captured_at="2026-01-01T10:00:00Z"))
    assert len(db.query_captures(search="QUICK")) == 1
    # Quotes and FTS operators must be treated as plain text, not syntax.
    assert db.query_captures(search='"quick" OR') == []
    assert len(db.query_captures(search="brown*")) == 1
    assert db.query_captures(search="!!!") != []


def test_filters_and_ordering(db):
    db.insert_capture(
        make_record(captured_at="2026-01-01T10:00:00Z", text="alpha text")
    )
    db.insert_capture(
        make_record(captured_at="2026-01-02T10:00:00Z", text="beta text")
    )
    db.insert_capture(
        make_record(
            captured_at="2026-01-03T10:00:00Z",
            status="NO_TEXT",
            text=None,
            image_saved=True,
            image_path="2026/01/03/picture.webp",
        )
    )
    db.insert_capture(
        make_record(captured_at="2026-01-04T10:00:00Z", status="CAPTURE_ERROR", text=None)
    )

    rows = db.query_captures()
    assert [row["captured_at"][:10] for row in rows] == [
        "2026-01-04",
        "2026-01-03",
        "2026-01-02",
        "2026-01-01",
    ]

    assert len(db.query_captures(text_filter="text")) == 2
    assert len(db.query_captures(text_filter="no_text")) == 2
    assert len(db.query_captures(saved_only=True)) == 1
    assert len(
        db.query_captures(
            date_from="2026-01-02T00:00:00Z", date_to="2026-01-04T00:00:00Z"
        )
    ) == 2
    assert len(db.query_captures(limit=1)) == 1
    assert db.query_captures(offset=10) == []


def test_update_trigger_keeps_fts_in_sync(db):
    capture_id = db.insert_capture(make_record(captured_at="2026-01-01T10:00:00Z"))
    with sqlite3.connect(db.path) as connection:
        connection.execute(
            "UPDATE captures SET ocr_text = 'replacement needle' WHERE id = ?",
            (capture_id,),
        )
    assert db.query_captures(search="needle")[0]["id"] == capture_id
    assert db.query_captures(search="quick") == []


def test_purge_no_text_returns_saved_image_paths(db):
    db.insert_capture(make_record(captured_at="2026-01-01T10:00:00Z", text="keep me"))
    db.insert_capture(
        make_record(
            captured_at="2026-01-02T10:00:00Z",
            status="NO_TEXT",
            text=None,
            image_saved=True,
            image_path="2026/01/02/empty.webp",
        )
    )
    db.insert_capture(
        make_record(captured_at="2026-01-03T10:00:00Z", status="CAPTURE_ERROR", text=None)
    )

    removed = db.purge_no_text()
    assert removed == ["2026/01/02/empty.webp"]
    rows = db.query_captures()
    assert len(rows) == 1
    assert rows[0]["ocr_text"] == "keep me"
    assert db.query_captures(search="needle") == []


def test_counts_and_latest_hash(db):
    db.insert_capture(
        make_record(captured_at="2026-01-01T10:00:00Z", image_hash="aaaa")
    )
    db.insert_capture(
        make_record(
            captured_at="2026-01-02T10:00:00Z",
            status="NO_TEXT",
            text=None,
            image_saved=True,
            image_path="2026/01/02/a.webp",
            image_hash="bbbb",
        )
    )
    db.insert_capture(
        make_record(captured_at="2026-01-03T10:00:00Z", status="CAPTURE_ERROR", text=None)
    )
    counts = db.counts()
    assert counts == {
        "total": 3,
        "with_text": 1,
        "no_text": 2,
        "errors": 1,
        "saved_images": 1,
    }
    assert db.latest_image_hash() == "bbbb"


def test_initialize_is_idempotent_and_rebuilds_missing_fts(db):
    db.insert_capture(make_record(captured_at="2026-01-01T10:00:00Z"))
    assert len(db.query_captures(search="quick")) == 1

    with sqlite3.connect(db.path) as connection:
        connection.execute("DROP TABLE captures_fts")
    assert db.query_captures(search="quick") == []

    db.initialize()
    assert len(db.query_captures(search="quick")) == 1


def test_vacuum_and_clear_all(db):
    db.insert_capture(make_record(captured_at="2026-01-01T10:00:00Z"))
    db.vacuum()
    assert db.database_size() > 0
    assert db.clear_all() == 1
    assert db.query_captures() == []
