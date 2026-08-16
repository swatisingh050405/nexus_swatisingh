import json
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime
from typing import Any, Dict, List, Optional
from models import JobStatus, WorkerStatus

DB_PATH = "data/nexus.db"


def init_db():
    """Initializes SQLite database with Write-Ahead Logging (WAL) for crash resilience."""
    os.makedirs("data", exist_ok=True)
    os.makedirs("data/files", exist_ok=True)

    with sqlite3.connect(DB_PATH) as conn:
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA busy_timeout=5000;")
        
        # 1. Jobs Table (R-01: Durability, R-03: Deduplication, R-04: Bounded retries)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS jobs (
                id TEXT PRIMARY KEY,
                type TEXT NOT NULL,
                payload TEXT NOT NULL,
                status TEXT NOT NULL,
                attempts INTEGER DEFAULT 0,
                max_attempts INTEGER DEFAULT 3,
                worker_id TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
        """)
        
        # 2. Worker Registry (R-04: Bounded crash loops)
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
        
        # 3. Diagnostic Event Timeline (R-05: Past history, R-07: Incident root cause)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                event_type TEXT NOT NULL,
                message TEXT NOT NULL,
                timestamp TEXT NOT NULL
            );
        """)
        conn.commit()


@contextmanager
def get_db():
    """Context manager providing thread-safe database connections."""
    conn = sqlite3.connect(DB_PATH, timeout=10.0)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
    finally:
        conn.close()


def log_event(event_type: str, message: str):
    """Appends an event to the unified diagnostic audit timeline."""
    with get_db() as conn:
        conn.execute(
            "INSERT INTO events (event_type, message, timestamp) VALUES (?, ?, ?)",
            (event_type, message, datetime.utcnow().isoformat())
        )
        conn.commit()