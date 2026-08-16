import json
import os
from http.server import HTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs

from database import get_db, log_event, utc_now_str
from workers import start_worker_pool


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

        now = utc_now_str()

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
                    INSERT INTO jobs (id, type, payload, status, attempts, max_attempts, lease_token, created_at, updated_at)
                    VALUES (?, ?, ?, 'PENDING', 0, 3, 0, ?, ?)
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

                conn.execute("""
                    UPDATE jobs 
                    SET status = 'PENDING', worker_id = NULL, lease_expires_at = NULL, lease_token = lease_token + 1
                    WHERE worker_id = ? AND status = 'PROCESSING'
                """, (worker_id,))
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


if __name__ == "__main__":
    start_worker_pool()
    print("[*] NEXUS Platform initialized with 5 Workers and Automatic Reaper.")
    print("[*] Dashboard available locally at: http://127.0.0.1:8000/")
    
    server = HTTPServer(("127.0.0.1", 8000), NexusHandler)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n[*] Stopping NEXUS server gracefully.")
        server.server_close()