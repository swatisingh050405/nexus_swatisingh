import json
import threading
import time
from database import get_db, log_event, utc_now_str
from tasks import process_task

LEASE_DURATION_SECONDS = 5
HEARTBEAT_TIMEOUT_SECONDS = 8


def orphan_and_heartbeat_reaper_loop():
    """Periodically discovers dead workers and expired job leases."""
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
                        log_event("JOB_DEAD_LETTER", f"Reaper: Job '{job['id']}' hit attempt ceiling ({attempts}/{max_a}). Moved to DLQ.")
                    else:
                        # Invalidate previous token to prevent late-writes
                        conn.execute("""
                            UPDATE jobs 
                            SET status = 'PENDING', worker_id = NULL, lease_expires_at = NULL, 
                                lease_token = lease_token + 1, result_summary = ?, updated_at = ? 
                            WHERE id = ? AND lease_token = ?
                        """, (f"Reclaimed from dead worker '{w_id}'", now, job["id"], token))
                        log_event("JOB_RECLAIMED", f"Reaper: Worker '{w_id}' lease expired on Job '{job['id']}'. Token bumped -> PENDING.")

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
                        log_event("WORKER_DISABLED", f"Reaper: Worker '{w['id']}' missed heartbeat ({crashes}/{max_c}) -> DISABLED.")
                    else:
                        log_event("WORKER_CRASHED", f"Reaper: Worker '{w['id']}' missed heartbeat ({crashes}/{max_c}) -> CRASHED.")

                conn.commit()

        except Exception:
            time.sleep(2.0)


def background_worker_loop(worker_id: str, worker_type: str):
    """Background polling worker with atomic claiming and fencing tokens."""
    while True:
        try:
            now = utc_now_str()
            claimed_job = None
            lease_token = 0

            with get_db() as conn:
                w = conn.execute("SELECT status FROM workers WHERE id = ?", (worker_id,)).fetchone()
                if w and w["status"] == "DISABLED":
                    time.sleep(2.0)
                    continue

                # Refresh heartbeat
                conn.execute("""
                    INSERT INTO workers (id, type, status, crash_count, max_crashes, last_seen)
                    VALUES (?, ?, 'RUNNING', 0, 3, ?)
                    ON CONFLICT(id) DO UPDATE SET 
                        last_seen = ?, 
                        status = CASE WHEN status != 'DISABLED' THEN 'RUNNING' ELSE status END
                """, (worker_id, worker_type, now, now))

                # Atomic job claim
                cursor = conn.cursor()
                cursor.execute("BEGIN IMMEDIATE;")
                
                job_row = cursor.execute("""
                    SELECT id, type, payload, attempts, max_attempts, lease_token 
                    FROM jobs 
                    WHERE status = 'PENDING' AND (type = ? OR ? = 'ALL')
                    ORDER BY created_at ASC LIMIT 1
                """, (worker_type, worker_type)).fetchone()

                if job_row:
                    new_attempts = job_row["attempts"] + 1
                    lease_token = job_row["lease_token"] + 1
                    lease_expiry = utc_now_str(offset_seconds=LEASE_DURATION_SECONDS)

                    cursor.execute("""
                        UPDATE jobs 
                        SET status = 'PROCESSING', worker_id = ?, attempts = ?, 
                            lease_token = ?, lease_expires_at = ?, updated_at = ? 
                        WHERE id = ? AND status = 'PENDING'
                    """, (worker_id, new_attempts, lease_token, lease_expiry, now, job_row["id"]))

                    if cursor.rowcount > 0:
                        claimed_job = dict(job_row)
                        claimed_job["attempts"] = new_attempts
                        claimed_job["lease_token"] = lease_token

                conn.commit()

            if not claimed_job:
                time.sleep(1.0)
                continue

            log_event("JOB_LEASED", f"Job '{claimed_job['id']}' leased to {worker_id} (Attempt #{claimed_job['attempts']}, Token #{lease_token})")

            # Execute Work
            try:
                summary = process_task(claimed_job["type"], json.loads(claimed_job["payload"]))
                
                # Fencing token check on commit
                with get_db() as conn:
                    cursor = conn.cursor()
                    cursor.execute("""
                        UPDATE jobs 
                        SET status = 'COMPLETED', result_summary = ?, lease_expires_at = NULL, updated_at = ? 
                        WHERE id = ? AND lease_token = ? AND status = 'PROCESSING'
                    """, (summary, utc_now_str(), claimed_job["id"], lease_token))
                    
                    if cursor.rowcount > 0:
                        conn.commit()
                        log_event("JOB_COMPLETED", f"Job '{claimed_job['id']}' finished by {worker_id}: {summary}")
                    else:
                        conn.rollback()
                        log_event("STALE_ACK_REJECTED", f"Late completion rejected for Job '{claimed_job['id']}' from {worker_id} (Token #{lease_token} invalidated).")

            except Exception as err:
                with get_db() as conn:
                    if claimed_job["attempts"] >= claimed_job["max_attempts"]:
                        conn.execute("""
                            UPDATE jobs 
                            SET status = 'FAILED', result_summary = ?, lease_expires_at = NULL, updated_at = ? 
                            WHERE id = ? AND lease_token = ?
                        """, (f"DLQ: {str(err)}", utc_now_str(), claimed_job["id"], lease_token))
                        log_event("JOB_DEAD_LETTER", f"Job '{claimed_job['id']}' reached attempt ceiling. Moved to FAILED: {str(err)}")
                    else:
                        conn.execute("""
                            UPDATE jobs 
                            SET status = 'PENDING', worker_id = NULL, result_summary = ?, lease_expires_at = NULL, updated_at = ? 
                            WHERE id = ? AND lease_token = ?
                        """, (f"Retry #{claimed_job['attempts']}: {str(err)}", utc_now_str(), claimed_job["id"], lease_token))
                        log_event("RETRY_SCHEDULED", f"Job '{claimed_job['id']}' failed on {worker_id}. Rescheduled to PENDING.")
                    conn.commit()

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