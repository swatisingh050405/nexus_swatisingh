import json
import os
import sqlite3
import threading
import time
from contextlib import contextmanager
from datetime import datetime
from http.server import HTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs

DB_PATH = os.path.join("data", "nexus.db")
os.makedirs("data", exist_ok=True)
os.makedirs(os.path.join("data", "files"), exist_ok=True)


# ---------------------------------------------------------
# 1. DATABASE & PERSISTENCE (WAL Mode) (R-01, R-02, R-04)
# ---------------------------------------------------------
@contextmanager
def get_db():
    conn = sqlite3.connect(DB_PATH, timeout=10.0)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
    finally:
        conn.close()


def init_db():
    with get_db() as conn:
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA busy_timeout=5000;")
        
        # Jobs State Store (R-01: Durability, R-03: Dedup, R-04: Bounded retries)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS jobs (
                id TEXT PRIMARY KEY,
                type TEXT NOT NULL,
                payload TEXT NOT NULL,
                status TEXT NOT NULL,
                attempts INTEGER DEFAULT 0,
                max_attempts INTEGER DEFAULT 3,
                worker_id TEXT,
                result_summary TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
        """)
        
        # Worker Registry & Crash Limiter (R-04: Bounded restarts)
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
        
        # Unified Event Timeline (R-05, R-07)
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
                (datetime.utcnow().isoformat(),)
            )
        conn.commit()


init_db()


def log_event(event_type: str, message: str):
    with get_db() as conn:
        conn.execute(
            "INSERT INTO events (event_type, message, timestamp) VALUES (?, ?, ?)",
            (event_type, message, datetime.utcnow().isoformat())
        )
        conn.commit()


# ---------------------------------------------------------
# 2. TASK EXECUTION ENGINE (5 Stand-in Job Types)
# ---------------------------------------------------------
def process_task_logic(job_type: str, payload: dict) -> str:
    if job_type == "PROCESS_INVOICE":
        order_id = payload.get("order_id", "ORD-DEFAULT")
        amount = payload.get("amount", 2500)
        tax = round(amount * 0.18, 2)
        total = round(amount + tax, 2)
        out_file = os.path.join("data", "files", f"invoice_{order_id}.json")
        with open(out_file, "w", encoding="utf-8") as f:
            json.dump({"order_id": order_id, "amount": amount, "tax": tax, "total": total, "status": "PAID"}, f)
        return f"Invoice generated at {out_file} (Total: ${total})"

    elif job_type == "SEND_NOTIFICATION":
        user_id = payload.get("user_id", "U-101")
        channel = payload.get("channel", "EMAIL")
        out_file = os.path.join("data", "files", f"notify_{user_id}.txt")
        with open(out_file, "a", encoding="utf-8") as f:
            f.write(f"[{datetime.utcnow().isoformat()}] Dispatched {channel} to {user_id}\n")
        return f"Dispatched {channel} notification to {user_id}"

    elif job_type == "GENERATE_REPORT":
        rep_id = payload.get("report_id", "REP-1")
        delay = payload.get("delay", 2)
        time.sleep(delay)
        out_file = os.path.join("data", "files", f"report_{rep_id}.txt")
        with open(out_file, "w", encoding="utf-8") as f:
            f.write(f"=== AUDIT REPORT {rep_id} ===\nProcessed at: {datetime.utcnow().isoformat()}\n")
        return f"Audit report {rep_id} completed ({delay}s latency)"

    elif job_type == "SYNC_INVENTORY":
        sku = payload.get("sku", "ITEM-01")
        qty = payload.get("qty", 10)
        if qty < 0:
            raise ValueError(f"Poison pill: Negative inventory {qty} for SKU {sku}")
        return f"Inventory synchronized: {sku} (+{qty} units)"

    elif job_type == "PURGE_LOGS":
        days = payload.get("retention_days", 7)
        return f"Purged temporary audit logs older than {days} days"

    else:
        raise ValueError(f"Unknown task type: {job_type}")


# ---------------------------------------------------------
# 3. BACKGROUND EMBEDDED WORKER THREADS (1-Command Startup)
# ---------------------------------------------------------
def background_worker_loop(worker_id: str, worker_type: str):
    while True:
        try:
            now = datetime.utcnow().isoformat()
            with get_db() as conn:
                w = conn.execute("SELECT status FROM workers WHERE id = ?", (worker_id,)).fetchone()
                if w and w["status"] == "DISABLED":
                    time.sleep(2)
                    continue

                conn.execute("""
                    INSERT INTO workers (id, type, status, crash_count, max_crashes, last_seen)
                    VALUES (?, ?, 'RUNNING', 0, 3, ?)
                    ON CONFLICT(id) DO UPDATE SET 
                        last_seen = ?, 
                        status = CASE WHEN status != 'DISABLED' THEN 'RUNNING' ELSE status END
                """, (worker_id, worker_type, now, now))

                job = conn.execute("""
                    SELECT * FROM jobs 
                    WHERE status = 'PENDING' AND (type = ? OR ? = 'ALL')
                    ORDER BY created_at ASC LIMIT 1
                """, (worker_type, worker_type)).fetchone()

                if not job:
                    conn.commit()
                    time.sleep(1.0)
                    continue

                new_attempts = job["attempts"] + 1
                conn.execute("""
                    UPDATE jobs 
                    SET status = 'PROCESSING', worker_id = ?, attempts = ?, updated_at = ? 
                    WHERE id = ?
                """, (worker_id, new_attempts, now, job["id"]))
                conn.commit()

            log_event("JOB_LEASED", f"Job '{job['id']}' leased to {worker_id} (Attempt #{new_attempts})")

            # Execute Work
            try:
                summary = process_task_logic(job["type"], json.loads(job["payload"]))
                with get_db() as conn:
                    conn.execute("UPDATE jobs SET status = 'COMPLETED', result_summary = ?, updated_at = ? WHERE id = ?", (summary, datetime.utcnow().isoformat(), job["id"]))
                    conn.commit()
                log_event("JOB_COMPLETED", f"Job '{job['id']}' finished: {summary}")
            except Exception as err:
                with get_db() as conn:
                    if new_attempts >= job["max_attempts"]:
                        conn.execute("UPDATE jobs SET status = 'FAILED', result_summary = ?, updated_at = ? WHERE id = ?", (f"DLQ: {str(err)}", datetime.utcnow().isoformat(), job["id"]))
                        log_event("JOB_DEAD_LETTER", f"Job '{job['id']}' hit max attempts ({new_attempts}/3). Moved to FAILED: {str(err)}")
                    else:
                        conn.execute("UPDATE jobs SET status = 'PENDING', result_summary = ?, updated_at = ? WHERE id = ?", (f"Retry #{new_attempts}: {str(err)}", datetime.utcnow().isoformat(), job["id"]))
                        log_event("RETRY_SCHEDULED", f"Job '{job['id']}' error on {worker_id}. Rescheduled to PENDING.")
                    conn.commit()

        except Exception:
            time.sleep(2)


def start_all_embedded_workers():
    workers = [
        ("worker-invoice-1", "PROCESS_INVOICE"),
        ("worker-notify-1", "SEND_NOTIFICATION"),
        ("worker-report-1", "GENERATE_REPORT"),
        ("worker-inventory-1", "SYNC_INVENTORY"),
        ("worker-general-1", "ALL"),
    ]
    for w_id, w_type in workers:
        t = threading.Thread(target=background_worker_loop, args=(w_id, w_type), daemon=True)
        t.start()


# ---------------------------------------------------------
# 4. HTTP REQUEST HANDLER (Static Files, APIs, Chaos Controls)
# ---------------------------------------------------------
class NexusHandler(BaseHTTPRequestHandler):
    def _send_json(self, data, status=200):
        body = json.dumps(data).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(body)

    def _send_html(self, html_str, status=200):
        body = html_str.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path

        if path in ("/", "/index.html"):
            index_file = os.path.join("static", "index.html")
            if os.path.exists(index_file):
                with open(index_file, "r", encoding="utf-8") as f:
                    self._send_html(f.read())
            else:
                self._send_json({"error": "static/index.html not found"}, 404)

        # Cross-platform static asset routing (.css, .js)
        elif path.startswith("/static/"):
            clean_path = path.lstrip("/").replace("/", os.sep)
            if os.path.exists(clean_path):
                content_type = "text/css" if clean_path.endswith(".css") else "application/javascript"
                with open(clean_path, "rb") as f:
                    content = f.read()
                self.send_response(200)
                self.send_header("Content-Type", f"{content_type}; charset=utf-8")
                self.send_header("Content-Length", str(len(content)))
                self.end_headers()
                self.wfile.write(content)
            else:
                self._send_json({"error": f"File not found: {clean_path}"}, 404)

        elif path == "/health":
            self._send_json({"status": "HEALTHY", "platform": "NEXUS"})

        elif path == "/api/dashboard":
            with get_db() as conn:
                counts = conn.execute("""
                    SELECT 
                        COUNT(*) AS total,
                        SUM(CASE WHEN status = 'PENDING' THEN 1 ELSE 0 END) AS pending,
                        SUM(CASE WHEN status = 'PROCESSING' THEN 1 ELSE 0 END) AS processing,
                        SUM(CASE WHEN status = 'COMPLETED' THEN 1 ELSE 0 END) AS completed,
                        SUM(CASE WHEN status = 'FAILED' THEN 1 ELSE 0 END) AS failed
                    FROM jobs
                """).fetchone()

                active_rel = conn.execute("SELECT version FROM releases WHERE status = 'ACTIVE' ORDER BY id DESC LIMIT 1").fetchone()
                active_version = active_rel["version"] if active_rel else "v1.0.0"

                workers = conn.execute("SELECT * FROM workers ORDER BY id ASC").fetchall()
                jobs = conn.execute("SELECT * FROM jobs ORDER BY updated_at DESC LIMIT 10").fetchall()
                events = conn.execute("SELECT * FROM events ORDER BY id DESC LIMIT 15").fetchall()

            self._send_json({
                "counts": {
                    "total": counts["total"] or 0,
                    "pending": counts["pending"] or 0,
                    "processing": counts["processing"] or 0,
                    "completed": counts["completed"] or 0,
                    "failed": counts["failed"] or 0,
                },
                "active_version": active_version,
                "workers": [dict(w) for w in workers],
                "jobs": [dict(j) for j in jobs],
                "events": [dict(e) for e in events]
            })
        else:
            self._send_json({"error": "Not Found"}, 404)

    def do_POST(self):
        parsed = urlparse(self.path)
        path = parsed.path
        params = parse_qs(parsed.query)

        length = int(self.headers.get("Content-Length", 0))
        body_bytes = self.rfile.read(length) if length > 0 else b"{}"
        body_json = {}
        try:
            body_json = json.loads(body_bytes.decode("utf-8")) if body_bytes else {}
        except Exception:
            pass

        now = datetime.utcnow().isoformat()

        if path == "/jobs":
            job_id = body_json.get("id")
            job_type = body_json.get("type")
            payload = body_json.get("payload", {})

            with get_db() as conn:
                existing = conn.execute("SELECT status FROM jobs WHERE id = ?", (job_id,)).fetchone()
                if existing:
                    log_event("DUPLICATE_REJECTED", f"Job '{job_id}' duplicate rejected. Status: {existing['status']}")
                    return self._send_json({"status": "DUPLICATE_REJECTED", "job_id": job_id, "current_status": existing["status"]})

                conn.execute("""
                    INSERT INTO jobs (id, type, payload, status, attempts, max_attempts, created_at, updated_at)
                    VALUES (?, ?, ?, 'PENDING', 0, 3, ?, ?)
                """, (job_id, job_type, json.dumps(payload), now, now))
                conn.commit()

            log_event("JOB_ACCEPTED", f"Job '{job_id}' ({job_type}) accepted into queue.")
            self._send_json({"status": "ACCEPTED", "job_id": job_id})

        elif path == "/workers/report-crash":
            worker_id = params.get("worker_id", ["worker-invoice-1"])[0]
            with get_db() as conn:
                w = conn.execute("SELECT crash_count, max_crashes FROM workers WHERE id = ?", (worker_id,)).fetchone()
                crashes = (w["crash_count"] + 1) if w else 1
                max_c = w["max_crashes"] if w else 3
                new_status = "DISABLED" if crashes >= max_c else "CRASHED"

                conn.execute("""
                    INSERT INTO workers (id, type, status, crash_count, max_crashes, last_seen)
                    VALUES (?, 'UNKNOWN', ?, ?, ?, ?)
                    ON CONFLICT(id) DO UPDATE SET crash_count = ?, status = ?, last_seen = ?
                """, (worker_id, new_status, crashes, max_c, now, crashes, new_status, now))

                conn.execute("UPDATE jobs SET status = 'PENDING' WHERE worker_id = ? AND status = 'PROCESSING'", (worker_id,))
                conn.commit()

            if new_status == "DISABLED":
                log_event("WORKER_DISABLED", f"CRITICAL: Worker {worker_id} crashed {crashes}/{max_c} times. DISABLED.")
            else:
                log_event("WORKER_CRASHED", f"WARNING: Worker {worker_id} crashed ({crashes}/{max_c}). Work reclaimed.")

            self._send_json({"worker_id": worker_id, "status": new_status})

        elif path == "/releases/deploy":
            version = body_json.get("version", "v2.0.0")
            desc = body_json.get("description", "Manual deployment")
            with get_db() as conn:
                conn.execute("UPDATE releases SET status = 'INACTIVE' WHERE status = 'ACTIVE'")
                conn.execute("INSERT INTO releases (version, status, description, created_at) VALUES (?, 'ACTIVE', ?, ?)", (version, desc, now))
                conn.commit()

            log_event("RELEASE_DEPLOYED", f"Pushed release {version}: {desc}")
            self._send_json({"status": "DEPLOYED", "version": version})

        elif path == "/releases/rollback":
            with get_db() as conn:
                active = conn.execute("SELECT * FROM releases WHERE status = 'ACTIVE' ORDER BY id DESC LIMIT 1").fetchone()
                previous = conn.execute("SELECT * FROM releases WHERE id < ? ORDER BY id DESC LIMIT 1", (active["id"],)).fetchone() if active else None

                if not previous:
                    return self._send_json({"status": "NOOP", "message": "No earlier release found."})

                conn.execute("UPDATE releases SET status = 'ROLLED_BACK' WHERE id = ?", (active["id"],))
                conn.execute("UPDATE releases SET status = 'ACTIVE' WHERE id = ?", (previous["id"],))
                conn.commit()

            log_event("RELEASE_ROLLBACK", f"1-Action Rollback: Reverted from {active['version']} to {previous['version']}")
            self._send_json({"status": "ROLLED_BACK", "active_version": previous["version"]})

        else:
            self._send_json({"error": "Endpoint not found"}, 404)


# ---------------------------------------------------------
# 5. SERVER RUNNER
# ---------------------------------------------------------
if __name__ == "__main__":
    start_all_embedded_workers()
    print("[*] All 5 Background Workers started successfully.")
    print("[*] NEXUS Platform running at: http://127.0.0.1:8000/")
    
    server = HTTPServer(("127.0.0.1", 8000), NexusHandler)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n[*] Stopping NEXUS server gracefully.")
        server.server_close()