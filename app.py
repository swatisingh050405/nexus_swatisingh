import json
import os
import random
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

                active_rel = conn.execute("SELECT version, created_at FROM releases WHERE status = 'ACTIVE' ORDER BY id DESC LIMIT 1").fetchone()
                active_version = active_rel["version"] if active_rel else "v1.0.0"

                workers = conn.execute("SELECT * FROM workers ORDER BY id ASC").fetchall()
                jobs = conn.execute("SELECT * FROM jobs ORDER BY updated_at DESC LIMIT 12").fetchall()
                events = conn.execute("SELECT * FROM events ORDER BY id DESC LIMIT 20").fetchall()
                cached_facts = conn.execute("SELECT * FROM cached_facts").fetchall()
                consistency = conn.execute("SELECT * FROM consistency_audits").fetchall()
                dependencies = conn.execute("SELECT * FROM dependencies").fetchall()
                config = conn.execute("SELECT * FROM platform_config").fetchall()

            self._send_json({
                "counts": {
                    "total": counts["total"] or 0,
                    "pending": counts["pending"] or 0,
                    "processing": counts["processing"] or 0,
                    "completed": counts["completed"] or 0,
                    "failed": counts["failed"] or 0,
                },
                "active_version": active_version,
                "release_created_at": active_rel["created_at"] if active_rel else utc_now_str(),
                "workers": [dict(w) for w in workers],
                "jobs": [dict(j) for j in jobs],
                "events": [dict(e) for e in events],
                "cached_facts": [dict(c) for c in cached_facts],
                "consistency": [dict(ca) for ca in consistency],
                "dependencies": [dict(d) for d in dependencies],
                "config": {cfg["key"]: cfg["value"] for cfg in config}
            })

        elif path == "/api/introspect":
            with get_db() as conn:
                active_rel = conn.execute("SELECT * FROM releases WHERE status = 'ACTIVE' ORDER BY id DESC LIMIT 1").fetchone()
                workers = conn.execute("SELECT * FROM workers").fetchall()
                cached = conn.execute("SELECT * FROM cached_facts").fetchall()
                deps = conn.execute("SELECT * FROM dependencies").fetchall()
                cfg = conn.execute("SELECT * FROM platform_config").fetchall()

            self._send_json({
                "platform": "NEXUS Core Engine",
                "beliefs": {
                    "active_release": dict(active_rel) if active_rel else None,
                    "worker_fleet_healthy": all(w["status"] != "DISABLED" for w in workers),
                    "cache_integrity": all(c["is_stale"] == 0 for c in cached),
                    "dependencies_online": all(d["status"] == "ONLINE" for d in deps),
                },
                "limits": {
                    "max_worker_crashes": 3,
                    "max_job_attempts": 3,
                    "lease_duration_sec": 5,
                    "heartbeat_timeout_sec": 8,
                    "drain_rate_limit_jobs_per_sec": next((c["value"] for c in cfg if c["key"] == "drain_rate_limit"), "5"),
                },
                "cached_facts_metadata": [dict(c) for c in cached],
                "dependencies_status": [dict(d) for d in deps],
                "timestamp": utc_now_str()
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
                    log_event(
                        "DUPLICATE_REJECTED",
                        f"Job '{job_id}' duplicate rejected. Status: {existing['status']}",
                        rationale="R-03: Doing it twice is harmless. Ingestion deduplication via idempotency key.",
                        subject=job_id
                    )
                    return self._send_json({"status": "DUPLICATE_REJECTED", "job_id": job_id, "current_status": existing["status"]})

                conn.execute("""
                    INSERT INTO jobs (id, type, payload, status, attempts, max_attempts, lease_token, created_at, updated_at)
                    VALUES (?, ?, ?, 'PENDING', 0, 3, 0, ?, ?)
                """, (job_id, job_type, json.dumps(payload), now, now))

            log_event(
                "JOB_ACCEPTED",
                f"Job '{job_id}' ({job_type}) accepted into queue.",
                rationale="R-01: Accepted work is committed to disk before HTTP response.",
                subject=job_id
            )
            self._send_json({"status": "ACCEPTED", "job_id": job_id})

        elif path == "/jobs/flood":
            count = body_json.get("count", 25)
            types = ["PROCESS_INVOICE", "SEND_NOTIFICATION", "GENERATE_REPORT", "PURGE_LOGS"]
            with get_db() as conn:
                for i in range(count):
                    j_id = f"flood-job-{random.randint(10000, 99999)}"
                    j_type = random.choice(types)
                    conn.execute("""
                        INSERT INTO jobs (id, type, payload, status, attempts, max_attempts, lease_token, created_at, updated_at)
                        VALUES (?, ?, '{}', 'PENDING', 0, 3, 0, ?, ?)
                    """, (j_id, j_type, now, now))

            log_event(
                "BACKLOG_FLOODED",
                f"Injected {count} background jobs to demonstrate rate-limited backpressure queue draining.",
                rationale="R-11: Clearing backlog is speed-limited so recovering cannot damage healthy components.",
                subject="queue"
            )
            self._send_json({"status": "FLOODED", "count": count})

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

            if new_status == "DISABLED":
                log_event(
                    "WORKER_DISABLED",
                    f"CRITICAL: Worker '{worker_id}' crashed {crashes}/{max_c} times. DISABLED.",
                    rationale="R-04: Restart budget exhausted. Worker taken out of service to prevent endless crash loops.",
                    subject=worker_id
                )
            else:
                log_event(
                    "WORKER_CRASHED",
                    f"WARNING: Worker '{worker_id}' crashed ({crashes}/{max_c}). Processing work reclaimed.",
                    rationale="R-04: Worker crash detected, work returned to PENDING.",
                    subject=worker_id
                )

            self._send_json({"worker_id": worker_id, "status": new_status, "crash_count": crashes})

        elif path == "/workers/reset":
            worker_id = body_json.get("worker_id", "worker-invoice-1")
            with get_db() as conn:
                conn.execute("UPDATE workers SET crash_count = 0, status = 'RUNNING', last_seen = ? WHERE id = ?", (now, worker_id))

            log_event(
                "WORKER_RESET",
                f"Operator reset worker '{worker_id}' budget -> RUNNING.",
                rationale="R-04 & R-14: Operator restored worker after resolving underlying issue.",
                subject=worker_id
            )
            self._send_json({"status": "RESET", "worker_id": worker_id})

        elif path == "/releases/deploy":
            version = body_json.get("version", "v2.0.0")
            desc = body_json.get("description", "Manual deployment")
            with get_db() as conn:
                conn.execute("UPDATE releases SET status = 'INACTIVE' WHERE status = 'ACTIVE'")
                conn.execute("INSERT INTO releases (version, status, description, created_at) VALUES (?, 'ACTIVE', ?, ?)", (version, desc, now))

            log_event(
                "RELEASE_DEPLOYED",
                f"Pushed release {version}: {desc}",
                rationale="R-06 & R-07: Pushed new release version. Watch period initiated.",
                subject=version
            )
            self._send_json({"status": "DEPLOYED", "version": version})

        elif path == "/releases/rollback":
            with get_db() as conn:
                active = conn.execute("SELECT * FROM releases WHERE status = 'ACTIVE' ORDER BY id DESC LIMIT 1").fetchone()
                previous = conn.execute("SELECT * FROM releases WHERE id < ? ORDER BY id DESC LIMIT 1", (active["id"],)).fetchone() if active else None

                if not previous:
                    return self._send_json({"status": "NOOP", "message": "No earlier release found."})

                conn.execute("UPDATE releases SET status = 'ROLLED_BACK' WHERE id = ?", (active["id"],))
                conn.execute("UPDATE releases SET status = 'ACTIVE' WHERE id = ?", (previous["id"],))

            log_event(
                "RELEASE_ROLLBACK",
                f"1-Action Rollback: Reverted from {active['version']} to {previous['version']}",
                rationale="R-06: Release taken back in one action without human rebuilding old state by hand.",
                subject=previous["version"]
            )
            self._send_json({"status": "ROLLED_BACK", "active_version": previous["version"]})

        elif path == "/cache/drift":
            delta = body_json.get("delta", 200)
            with get_db() as conn:
                conn.execute("UPDATE cached_facts SET value = CAST(CAST(value AS INTEGER) + ? AS TEXT), created_at = ? WHERE key = 'inventory_stock_count'", (delta, now))

            log_event(
                "CHAOS_CACHE_DRIFT",
                f"Chaos Trigger: Injected +{delta} units into inventory cache without updating primary DB.",
                rationale="R-08: Simulates double-apply cache drift from uncoordinated updates.",
                subject="inventory_stock_count"
            )
            self._send_json({"status": "DRIFT_INJECTED", "delta": delta})

        elif path == "/dependencies/toggle":
            dep_name = body_json.get("name", "inventory_db")
            with get_db() as conn:
                current = conn.execute("SELECT status FROM dependencies WHERE name = ?", (dep_name,)).fetchone()
                new_status = "OFFLINE" if (current and current["status"] == "ONLINE") else "ONLINE"
                conn.execute("UPDATE dependencies SET status = ?, last_check = ? WHERE name = ?", (new_status, now, dep_name))

            log_event(
                "DEPENDENCY_TOGGLED",
                f"Dependency '{dep_name}' status toggled to '{new_status}'.",
                rationale="R-10: Degrading is honest. Platform serves cached values marked STALE when dependency is offline.",
                subject=dep_name
            )
            self._send_json({"dependency": dep_name, "status": new_status})

        elif path == "/rate-limit/configure":
            rate = str(body_json.get("rate", 5))
            with get_db() as conn:
                conn.execute("INSERT INTO platform_config (key, value) VALUES ('drain_rate_limit', ?) ON CONFLICT(key) DO UPDATE SET value = ?", (rate, rate))

            log_event(
                "RATE_LIMIT_UPDATED",
                f"Backpressure queue drain rate updated to {rate} jobs/sec.",
                rationale="R-11: Recovery rate control prevents downstream service saturation.",
                subject="rate_limit"
            )
            self._send_json({"status": "UPDATED", "drain_rate_limit": rate})

        else:
            self._send_json({"error": "Endpoint not found"}, 404)


if __name__ == "__main__":
    start_worker_pool()
    print("[*] NEXUS Platform Engine v1.0 initialized.")
    print("[*] Dashboard available locally at: http://127.0.0.1:8000/")
    
    server = HTTPServer(("127.0.0.1", 8000), NexusHandler)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n[*] Stopping NEXUS server gracefully.")
        server.server_close()