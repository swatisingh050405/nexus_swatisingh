import json
import threading
import time
from database import get_db, log_event, utc_now_str
from tasks import process_task

LEASE_DURATION_SECONDS = 5
HEARTBEAT_TIMEOUT_SECONDS = 8


def consistency_and_cache_auditor_loop():
    """Periodically audits secondary cache TTL and primary-store consistency (R-08, R-09)."""
    while True:
        try:
            time.sleep(3.0)
            now = utc_now_str()

            with get_db() as conn:
                # 1. Audit Cache Age & Expiry (R-09)
                cached_items = conn.execute("SELECT * FROM cached_facts").fetchall()
                for fact in cached_items:
                    created_at_str = fact["created_at"]
                    max_age = fact["max_age_seconds"]
                    try:
                        from datetime import datetime, timezone
                        created_dt = datetime.fromisoformat(created_at_str.replace("Z", "+00:00"))
                        now_dt = datetime.now(timezone.utc)
                        age = (now_dt - created_dt).total_seconds()
                        if age > max_age and fact["is_stale"] == 0:
                            conn.execute("UPDATE cached_facts SET is_stale = 1 WHERE key = ?", (fact["key"],))
                            log_event(
                                "CACHE_EXPIRED",
                                f"Cache key '{fact['key']}' age ({int(age)}s) exceeded TTL ({max_age}s). Marked STALE.",
                                rationale="R-09: Copied values carry their age. Cache refuses past limit.",
                                subject=fact["key"]
                            )
                    except Exception:
                        pass

                # 2. Audit Secondary Consistency Disagreements (R-08)
                audits = conn.execute("SELECT * FROM consistency_audits").fetchall()
                for audit in audits:
                    f_name = audit["fact_name"]
                    p_val = audit["primary_val"]
                    c_val = audit["cache_val"]

                    live_cache = conn.execute("SELECT value FROM cached_facts WHERE key = ?", (f_name,)).fetchone()
                    if live_cache:
                        c_val = live_cache["value"]

                    if p_val != c_val:
                        if audit["status"] != "DISAGREEMENT":
                            conn.execute("""
                                UPDATE consistency_audits 
                                SET cache_val = ?, status = 'DISAGREEMENT', detected_at = ? 
                                WHERE fact_name = ?
                            """, (c_val, now, f_name))
                            log_event(
                                "DISAGREEMENT_FOUND",
                                f"DATA DRIFT DETECTED: Primary store value '{p_val}' != Cache value '{c_val}' for '{f_name}'.",
                                rationale="R-08: Disagreements are found within stated time and reported to operator.",
                                subject=f_name
                            )
                    else:
                        if audit["status"] == "DISAGREEMENT":
                            conn.execute("""
                                UPDATE consistency_audits 
                                SET status = 'AGREED', detected_at = ? 
                                WHERE fact_name = ?
                            """, (now, f_name))
                            log_event(
                                "DISAGREEMENT_RESOLVED",
                                f"Data agreement restored for '{f_name}' (Value: {p_val}).",
                                rationale="R-08: Fact consistency verified across copies.",
                                subject=f_name
                            )

        except Exception:
            time.sleep(3.0)


def orphan_and_heartbeat_reaper_loop():
    """Periodically discovers dead workers and expired job leases (R-01, R-02, R-04)."""
    while True:
        try:
            time.sleep(1.5)
            now = utc_now_str()

            with get_db() as conn:
                # 1. Reclaim expired job leases
                expired_jobs = conn.execute("""
                    SELECT * FROM jobs 
                    WHERE status = 'PROCESSING' AND lease_expires_at IS NOT NULL AND lease_expires_at < ?
                """, (now,)).fetchall()

                for job in expired_jobs:
                    w_id = job["worker_id"]
                    attempts = job["attempts"]
                    max_a = job["max_attempts"]
                    token = job["lease_token"]

                    if attempts >= max_a:
                        conn.execute("""
                            UPDATE jobs 
                            SET status = 'FAILED', result_summary = ?, lease_expires_at = NULL, updated_at = ? 
                            WHERE id = ? AND lease_token = ?
                        """, (f"DLQ: Lease expired on worker '{w_id}'", now, job["id"], token))
                        log_event(
                            "JOB_DEAD_LETTER",
                            f"Reaper: Job '{job['id']}' hit attempt ceiling ({attempts}/{max_a}). Moved to DLQ.",
                            rationale="R-04: Trying again has a limit. Unrecoverable jobs move to terminal FAILED state.",
                            subject=job["id"]
                        )
                    else:
                        backoff_sec = min(30, (2 ** attempts) * 2)
                        next_sched = utc_now_str(offset_seconds=backoff_sec)
                        conn.execute("""
                            UPDATE jobs 
                            SET status = 'PENDING', worker_id = NULL, lease_expires_at = NULL, 
                                scheduled_at = ?, lease_token = lease_token + 1, result_summary = ?, updated_at = ? 
                            WHERE id = ? AND lease_token = ?
                        """, (next_sched, f"Reclaimed from dead worker '{w_id}' (Backoff {backoff_sec}s)", now, job["id"], token))
                        log_event(
                            "JOB_RECLAIMED",
                            f"Reaper: Worker '{w_id}' lease expired on Job '{job['id']}'. Token bumped -> PENDING (Scheduled in {backoff_sec}s).",
                            rationale="R-03 & R-04: Fencing token bumped to prevent zombie commits.",
                            subject=job["id"]
                        )

                # 2. Track dead worker heartbeats
                dead_workers = conn.execute("""
                    SELECT * FROM workers 
                    WHERE status = 'RUNNING' AND datetime(last_seen) < datetime(?, ?)
                """, (now, f"-{HEARTBEAT_TIMEOUT_SECONDS} seconds")).fetchall()

                for w in dead_workers:
                    crashes = w["crash_count"] + 1
                    max_c = w["max_crashes"]
                    new_status = "DISABLED" if crashes >= max_c else "CRASHED"

                    conn.execute("""
                        UPDATE workers 
                        SET status = ?, crash_count = ?, last_seen = ? 
                        WHERE id = ?
                    """, (new_status, crashes, now, w["id"]))

                    if new_status == "DISABLED":
                        log_event(
                            "WORKER_DISABLED",
                            f"Reaper: Worker '{w['id']}' missed heartbeat ({crashes}/{max_c}) -> DISABLED.",
                            rationale="R-04: Restart budget exhausted (3 crashes max). Taken out of service to protect system.",
                            subject=w["id"]
                        )
                    else:
                        log_event(
                            "WORKER_CRASHED",
                            f"Reaper: Worker '{w['id']}' missed heartbeat ({crashes}/{max_c}) -> CRASHED.",
                            rationale="R-04: Worker crash detected.",
                            subject=w["id"]
                        )

        except Exception:
            time.sleep(2.0)


def background_worker_loop(worker_id: str, worker_type: str):
    """Background polling worker with atomic claiming, fencing tokens, backpressure rate limiting, and exponential retry backoff."""
    while True:
        try:
            now = utc_now_str()
            claimed_job = None
            lease_token = 0

            drain_rate_limit = 5.0
            with get_db() as conn:
                w = conn.execute("SELECT status FROM workers WHERE id = ?", (worker_id,)).fetchone()
                if w and w["status"] == "DISABLED":
                    time.sleep(2.0)
                    continue

                cfg = conn.execute("SELECT value FROM platform_config WHERE key = 'drain_rate_limit'").fetchone()
                if cfg:
                    try:
                        drain_rate_limit = float(cfg["value"])
                    except Exception:
                        pass

                # Refresh heartbeat
                conn.execute("""
                    INSERT INTO workers (id, type, status, crash_count, max_crashes, last_seen)
                    VALUES (?, ?, 'RUNNING', 0, 3, ?)
                    ON CONFLICT(id) DO UPDATE SET 
                        last_seen = ?, 
                        status = CASE WHEN status != 'DISABLED' THEN 'RUNNING' ELSE status END
                """, (worker_id, worker_type, now, now))

                # Atomic job claim (R-01, R-04 scheduled_at exponential backoff)
                conn.execute("BEGIN IMMEDIATE;")
                cursor = conn.cursor()
                job_row = cursor.execute("""
                    SELECT id, type, payload, attempts, max_attempts, lease_token 
                    FROM jobs 
                    WHERE status = 'PENDING' 
                      AND (scheduled_at IS NULL OR scheduled_at <= ?)
                      AND (type = ? OR ? = 'ALL')
                    ORDER BY created_at ASC LIMIT 1
                """, (now, worker_type, worker_type)).fetchone()

                if job_row:
                    new_attempts = job_row["attempts"] + 1
                    lease_token = job_row["lease_token"] + 1
                    lease_expiry = utc_now_str(offset_seconds=LEASE_DURATION_SECONDS)

                    cursor.execute("""
                        UPDATE jobs 
                        SET status = 'PROCESSING', worker_id = ?, attempts = ?, 
                            lease_token = ?, lease_expires_at = ?, scheduled_at = NULL, updated_at = ? 
                        WHERE id = ? AND status = 'PENDING'
                    """, (worker_id, new_attempts, lease_token, lease_expiry, now, job_row["id"]))

                    if cursor.rowcount > 0:
                        claimed_job = dict(job_row)
                        claimed_job["attempts"] = new_attempts
                        claimed_job["lease_token"] = lease_token

                conn.execute("COMMIT;")

            if not claimed_job:
                time.sleep(1.0)
                continue

            # Enforce backpressure speed limit on queue drain (R-11)
            if drain_rate_limit > 0:
                time.sleep(1.0 / drain_rate_limit)

            log_event(
                "JOB_LEASED",
                f"Job '{claimed_job['id']}' leased to {worker_id} (Attempt #{claimed_job['attempts']}, Token #{lease_token})",
                rationale="R-01: Job claim committed atomically via SQLite WAL BEGIN IMMEDIATE.",
                subject=claimed_job["id"]
            )

            # Execute Work
            try:
                summary = process_task(claimed_job["type"], json.loads(claimed_job["payload"]))
                
                # Fencing token check on commit (R-03)
                with get_db() as conn:
                    conn.execute("BEGIN IMMEDIATE;")
                    cursor = conn.cursor()
                    cursor.execute("""
                        UPDATE jobs 
                        SET status = 'COMPLETED', result_summary = ?, lease_expires_at = NULL, updated_at = ? 
                        WHERE id = ? AND lease_token = ? AND status = 'PROCESSING'
                    """, (summary, utc_now_str(), claimed_job["id"], lease_token))
                    
                    if cursor.rowcount > 0:
                        conn.execute("COMMIT;")
                        log_event(
                            "JOB_COMPLETED",
                            f"Job '{claimed_job['id']}' finished by {worker_id}: {summary}",
                            rationale="R-02: Job reached terminal state COMPLETED.",
                            subject=claimed_job["id"]
                        )
                    else:
                        conn.execute("ROLLBACK;")
                        log_event(
                            "STALE_ACK_REJECTED",
                            f"Late completion rejected for Job '{claimed_job['id']}' from {worker_id} (Token #{lease_token} invalidated).",
                            rationale="R-03: Execution deduplication via monotonic fencing tokens.",
                            subject=claimed_job["id"]
                        )

            except Exception as err:
                with get_db() as conn:
                    if claimed_job["attempts"] >= claimed_job["max_attempts"]:
                        conn.execute("""
                            UPDATE jobs 
                            SET status = 'FAILED', result_summary = ?, lease_expires_at = NULL, updated_at = ? 
                            WHERE id = ? AND lease_token = ?
                        """, (f"DLQ: {str(err)}", utc_now_str(), claimed_job["id"], lease_token))
                        log_event(
                            "JOB_DEAD_LETTER",
                            f"Job '{claimed_job['id']}' reached attempt ceiling ({claimed_job['attempts']}/{claimed_job['max_attempts']}). Moved to FAILED: {str(err)}",
                            rationale="R-04: Retries capped at max limit. Moved to DLQ.",
                            subject=claimed_job["id"]
                        )
                    else:
                        backoff_sec = min(30, (2 ** claimed_job["attempts"]) * 2)
                        next_sched = utc_now_str(offset_seconds=backoff_sec)
                        conn.execute("""
                            UPDATE jobs 
                            SET status = 'PENDING', worker_id = NULL, scheduled_at = ?, result_summary = ?, lease_expires_at = NULL, updated_at = ? 
                            WHERE id = ? AND lease_token = ?
                        """, (next_sched, f"Retry #{claimed_job['attempts']} (scheduled after {backoff_sec}s delay): {str(err)}", utc_now_str(), claimed_job["id"], lease_token))
                        log_event(
                            "RETRY_SCHEDULED",
                            f"Job '{claimed_job['id']}' failed on {worker_id}. Rescheduled to PENDING with {backoff_sec}s exponential backoff.",
                            rationale="R-04: Retry spaced further apart so permanent faults cost less over time.",
                            subject=claimed_job["id"]
                        )

        except Exception:
            time.sleep(2.0)


def start_worker_pool():
    workers = [
        ("worker-invoice-1", "PROCESS_INVOICE"),
        ("worker-notify-1", "SEND_NOTIFICATION"),
        ("worker-report-1", "GENERATE_REPORT"),
        ("worker-inventory-1", "SYNC_INVENTORY"),
        ("worker-general-1", "ALL"),
    ]
    for w_id, w_type in workers:
        threading.Thread(target=background_worker_loop, args=(w_id, w_type), daemon=True).start()

    threading.Thread(target=orphan_and_heartbeat_reaper_loop, daemon=True).start()
    threading.Thread(target=consistency_and_cache_auditor_loop, daemon=True).start()