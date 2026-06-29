"""SQLite data-access layer for Provenance Guard.

All database access goes through this module. Callers open a transaction with
`get_connection()` and pass the connection into the read/write helpers, so a
single request can group several writes (e.g. a submissions row + an audit_log
event) into one atomic transaction that commits or rolls back together.
"""

import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone

from config import DB_PATH

# Schema mirrors the "Data model (SQLite)" section of planning.md.
# audit_log nullability: confidence / llm_score / stylometric_score / llm_reason
# are null for appeal events; appeal_reasoning is null for submission events.
SCHEMA = """
CREATE TABLE IF NOT EXISTS submissions (
    content_id        TEXT PRIMARY KEY,
    creator_id        TEXT NOT NULL,
    text              TEXT NOT NULL,
    attribution       TEXT NOT NULL,
    confidence        REAL NOT NULL,
    llm_score         REAL NOT NULL,
    stylometric_score REAL NOT NULL,
    status            TEXT NOT NULL DEFAULT 'classified',
    created_at        TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS audit_log (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    content_id        TEXT NOT NULL,
    event_type        TEXT NOT NULL,
    timestamp         TEXT NOT NULL,
    attribution       TEXT NOT NULL,
    confidence        REAL,
    llm_score         REAL,
    stylometric_score REAL,
    llm_reason        TEXT,
    status            TEXT NOT NULL,
    appeal_reasoning  TEXT,
    FOREIGN KEY (content_id) REFERENCES submissions (content_id)
);
"""


def _utc_now() -> str:
    """Current UTC time as an ISO 8601 string (e.g. 2026-06-29T14:32:10.123+00:00)."""
    return datetime.now(timezone.utc).isoformat()


@contextmanager
def get_connection():
    """Yield a SQLite connection wrapped in a transaction.

    Commits on clean exit, rolls back on any exception, and always closes the
    connection. Rows come back as sqlite3.Row so they behave like mappings.
    """
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db() -> None:
    """Create the tables if they do not yet exist. Safe to call repeatedly."""
    with get_connection() as conn:
        conn.executescript(SCHEMA)


# --- Writes -----------------------------------------------------------------


def insert_submission(
    conn: sqlite3.Connection,
    *,
    content_id: str,
    creator_id: str,
    text: str,
    attribution: str,
    confidence: float,
    llm_score: float,
    stylometric_score: float,
    status: str = "classified",
    created_at: str | None = None,
) -> None:
    """Insert one row into `submissions` (the current state of a piece of content)."""
    conn.execute(
        """
        INSERT INTO submissions (
            content_id, creator_id, text, attribution, confidence,
            llm_score, stylometric_score, status, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            content_id,
            creator_id,
            text,
            attribution,
            confidence,
            llm_score,
            stylometric_score,
            status,
            created_at or _utc_now(),
        ),
    )


def insert_audit_event(
    conn: sqlite3.Connection,
    *,
    content_id: str,
    event_type: str,
    attribution: str,
    status: str,
    confidence: float | None = None,
    llm_score: float | None = None,
    stylometric_score: float | None = None,
    llm_reason: str | None = None,
    appeal_reasoning: str | None = None,
    timestamp: str | None = None,
) -> int:
    """Append one event to `audit_log`. Returns the new row id."""
    cursor = conn.execute(
        """
        INSERT INTO audit_log (
            content_id, event_type, timestamp, attribution, confidence,
            llm_score, stylometric_score, llm_reason, status, appeal_reasoning
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            content_id,
            event_type,
            timestamp or _utc_now(),
            attribution,
            confidence,
            llm_score,
            stylometric_score,
            llm_reason,
            status,
            appeal_reasoning,
        ),
    )
    return cursor.lastrowid


def update_submission_status(
    conn: sqlite3.Connection, content_id: str, status: str
) -> bool:
    """Update a submission's status. Returns True if a row was updated."""
    cursor = conn.execute(
        "UPDATE submissions SET status = ? WHERE content_id = ?",
        (status, content_id),
    )
    return cursor.rowcount > 0


# --- Reads ------------------------------------------------------------------


def get_submission(conn: sqlite3.Connection, content_id: str) -> dict | None:
    """Return a submission as a dict, or None if no row matches."""
    row = conn.execute(
        "SELECT * FROM submissions WHERE content_id = ?", (content_id,)
    ).fetchone()
    return dict(row) if row else None


def get_recent_audit_events(
    conn: sqlite3.Connection, limit: int = 50
) -> list[dict]:
    """Return the most recent audit_log events (newest first) as dicts."""
    rows = conn.execute(
        "SELECT * FROM audit_log ORDER BY id DESC LIMIT ?", (limit,)
    ).fetchall()
    return [dict(row) for row in rows]


if __name__ == "__main__":
    # Allow `python db.py` to create the database file and tables.
    init_db()
    print(f"Initialized database at {DB_PATH}")
