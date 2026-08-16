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
    conn = sqlite3.connect(DB_PATH, timeout=15.0, isolation_level=None)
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

        # Jobs Table (R-01, R-02, R-03, R-04, R-11, R-13)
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
                scheduled_at TEXT,
                result_summary TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
        """)

        # Column Migration Guard for jobs table
        existing_jobs_cols = [row["name"] for row in conn.execute("PRAGMA table_info(jobs)").fetchall()]
        if "lease_token" not in existing_jobs_cols:
            conn.execute("ALTER TABLE jobs ADD COLUMN lease_token INTEGER DEFAULT 0;")
        if "scheduled_at" not in existing_jobs_cols:
            conn.execute("ALTER TABLE jobs ADD COLUMN scheduled_at TEXT;")
        if "max_attempts" not in existing_jobs_cols:
            conn.execute("ALTER TABLE jobs ADD COLUMN max_attempts INTEGER DEFAULT 3;")
        if "lease_expires_at" not in existing_jobs_cols:
            conn.execute("ALTER TABLE jobs ADD COLUMN lease_expires_at TEXT;")
        if "worker_id" not in existing_jobs_cols:
            conn.execute("ALTER TABLE jobs ADD COLUMN worker_id TEXT;")
        if "result_summary" not in existing_jobs_cols:
            conn.execute("ALTER TABLE jobs ADD COLUMN result_summary TEXT;")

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

        # Diagnostic Timeline (R-05, R-07, R-13)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                event_type TEXT NOT NULL,
                message TEXT NOT NULL,
                rationale TEXT DEFAULT '',
                subject TEXT DEFAULT '',
                timestamp TEXT NOT NULL
            );
        """)

        existing_events_cols = [row["name"] for row in conn.execute("PRAGMA table_info(events)").fetchall()]
        if "rationale" not in existing_events_cols:
            conn.execute("ALTER TABLE events ADD COLUMN rationale TEXT DEFAULT '';")
        if "subject" not in existing_events_cols:
            conn.execute("ALTER TABLE events ADD COLUMN subject TEXT DEFAULT '';")

        # Releases & Rollback Registry (R-06, R-07)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS releases (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                version TEXT NOT NULL,
                status TEXT NOT NULL,
                description TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
        """)

        # Cached Facts Store (R-08, R-09)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS cached_facts (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL,
                owner_service TEXT NOT NULL,
                created_at TEXT NOT NULL,
                max_age_seconds INTEGER NOT NULL,
                is_stale INTEGER DEFAULT 0
            );
        """)

        # Secondary Consistency Audits (R-08)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS consistency_audits (
                fact_name TEXT PRIMARY KEY,
                primary_val TEXT NOT NULL,
                cache_val TEXT NOT NULL,
                status TEXT NOT NULL,
                detected_at TEXT NOT NULL
            );
        """)

        # Dependency Health Store (R-10)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS dependencies (
                name TEXT PRIMARY KEY,
                status TEXT NOT NULL,
                last_check TEXT NOT NULL
            );
        """)

        # Platform Dynamic Settings (R-11)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS platform_config (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
        """)

        # Populate Initial Data if Missing
        existing_rel = conn.execute("SELECT id FROM releases WHERE status = 'ACTIVE'").fetchone()
        if not existing_rel:
            conn.execute(
                "INSERT INTO releases (version, status, description, created_at) VALUES ('v1.0.0', 'ACTIVE', 'Base Stable Release', ?)",
                (utc_now_str(),)
            )

        existing_dep = conn.execute("SELECT name FROM dependencies WHERE name = 'inventory_db'").fetchone()
        if not existing_dep:
            conn.execute(
                "INSERT INTO dependencies (name, status, last_check) VALUES ('inventory_db', 'ONLINE', ?)",
                (utc_now_str(),)
            )

        existing_cache = conn.execute("SELECT key FROM cached_facts WHERE key = 'inventory_stock_count'").fetchone()
        if not existing_cache:
            conn.execute(
                "INSERT INTO cached_facts (key, value, owner_service, created_at, max_age_seconds, is_stale) VALUES ('inventory_stock_count', '1500', 'inventory_service', ?, 10, 0)",
                (utc_now_str(),)
            )
            conn.execute(
                "INSERT INTO consistency_audits (fact_name, primary_val, cache_val, status, detected_at) VALUES ('inventory_stock_count', '1500', '1500', 'AGREED', ?)",
                (utc_now_str(),)
            )

        existing_cfg = conn.execute("SELECT key FROM platform_config WHERE key = 'drain_rate_limit'").fetchone()
        if not existing_cfg:
            conn.execute(
                "INSERT INTO platform_config (key, value) VALUES ('drain_rate_limit', '5')",
                ()
            )


def log_event(event_type: str, message: str, rationale: str = "", subject: str = ""):
    with get_db() as conn:
        conn.execute(
            "INSERT INTO events (event_type, message, rationale, subject, timestamp) VALUES (?, ?, ?, ?, ?)",
            (event_type, message, rationale, subject, utc_now_str())
        )


init_db()