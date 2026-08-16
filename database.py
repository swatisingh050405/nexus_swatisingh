import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone, timedelta

DB_PATH = os.path.join("data", "nexus.db")
os.makedirs("data", exist_ok=True)
os.makedirs(os.path.join("data", "files"), exist_ok=True)


def utc_now_str(offset_seconds=0) -> str:
    dt = datetime.now(timezone.utc) + timedelta(seconds=offset_seconds)
    return dt.isoformat()


@contextmanager
def get_db():
    conn = sqlite3.connect(DB_PATH, timeout=15.0)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
    finally:
        conn.close()


def init_db():
    with get_db() as conn:
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=FULL;")
        conn.execute("PRAGMA busy_timeout=5000;")

        # Jobs Table (R-01, R-02, R-03, R-04)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS jobs (
                id TEXT PRIMARY KEY,
                type TEXT NOT NULL,
                payload TEXT NOT NULL,
                status TEXT NOT NULL,
                attempts INTEGER DEFAULT 0,
                max_attempts INTEGER DEFAULT 3,
                lease_token INTEGER DEFAULT 0,
                worker_id TEXT,
                lease_expires_at TEXT,
                result_summary TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
        """)

        # Worker Registry (R-04)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS workers (
                id TEXT PRIMARY KEY,
                type TEXT NOT NULL,
                status TEXT NOT NULL,
                crash_count INTEGER DEFAULT 0,
                max_crashes INTEGER DEFAULT 3,
                last_seen TEXT NOT NULL
            );
        """)

        # Diagnostic Timeline (R-05, R-07)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                event_type TEXT NOT NULL,
                message TEXT NOT NULL,
                timestamp TEXT NOT NULL
            );
        """)

        # Releases & Rollback Registry (R-06)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS releases (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                version TEXT NOT NULL,
                status TEXT NOT NULL,
                description TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
        """)

        existing = conn.execute("SELECT id FROM releases WHERE status = 'ACTIVE'").fetchone()
        if not existing:
            conn.execute(
                "INSERT INTO releases (version, status, description, created_at) VALUES ('v1.0.0', 'ACTIVE', 'Base Stable Release', ?)",
                (utc_now_str(),)
            )
        conn.commit()


def log_event(event_type: str, message: str):
    with get_db() as conn:
        conn.execute(
            "INSERT INTO events (event_type, message, timestamp) VALUES (?, ?, ?)",
            (event_type, message, utc_now_str())
        )
        conn.commit()


init_db()