import json
import os
import sys
import time
from urllib.request import Request, urlopen
from urllib.parse import urlencode
from urllib.error import URLError

SERVER_URL = "http://127.0.0.1:8000"


def http_get(url, params=None):
    if params:
        url = f"{url}?{urlencode(params)}"
    req = Request(url, method="GET")
    with urlopen(req, timeout=5.0) as res:
        return json.loads(res.read().decode("utf-8"))


def http_post(url, params=None, body_data=None):
    if params:
        url = f"{url}?{urlencode(params)}"
    data_bytes = json.dumps(body_data).encode("utf-8") if body_data else None
    headers = {"Content-Type": "application/json"} if body_data else {}
    req = Request(url, data=data_bytes, headers=headers, method="POST")
    with urlopen(req, timeout=5.0) as res:
        return json.loads(res.read().decode("utf-8"))


def execute_process_invoice(payload: dict) -> str:
    order_id = payload.get("order_id", "ORD-UNKNOWN")
    amount = payload.get("amount", 0)
    tax = round(amount * 0.18, 2)
    total = round(amount + tax, 2)
    out_file = f"data/files/invoice_{order_id}.json"
    with open(out_file, "w", encoding="utf-8") as f:
        json.dump({"order_id": order_id, "subtotal": amount, "tax": tax, "total": total, "status": "PAID"}, f)
    return f"Invoice saved to {out_file} (Total: ${total})"


def execute_send_notification(payload: dict) -> str:
    user_id = payload.get("user_id", "USER-UNKNOWN")
    channel = payload.get("channel", "EMAIL")
    out_file = f"data/files/notify_{user_id}.txt"
    with open(out_file, "a", encoding="utf-8") as f:
        f.write(f"[{time.ctime()}] Channel: {channel} | Message: Order confirmed\n")
    return f"Dispatched {channel} notification for {user_id}"


def execute_generate_report(payload: dict) -> str:
    report_id = payload.get("report_id", "REP-UNKNOWN")
    delay = payload.get("delay", 2)
    time.sleep(delay)
    out_file = f"data/files/report_{report_id}.txt"
    with open(out_file, "w", encoding="utf-8") as f:
        f.write(f"=== AUDIT REPORT {report_id} ===\nGenerated at: {time.ctime()}\nTotal processed: 100%\n")
    return f"Audit report {report_id} compiled ({delay}s run)"


def execute_sync_inventory(payload: dict) -> str:
    sku = payload.get("sku", "SKU-UNKNOWN")
    qty = payload.get("qty", 0)
    if qty < 0:
        raise ValueError(f"Poison pill: Negative quantity {qty} disallowed for SKU {sku}")
    return f"Inventory updated for SKU {sku} (+{qty} units)"


def execute_purge_logs(payload: dict) -> str:
    days = payload.get("retention_days", 7)
    return f"Purged temporary log files older than {days} days"


def process_task(job_type: str, payload: dict) -> str:
    if job_type == "PROCESS_INVOICE":
        return execute_process_invoice(payload)
    elif job_type == "SEND_NOTIFICATION":
        return execute_send_notification(payload)
    elif job_type == "GENERATE_REPORT":
        return execute_generate_report(payload)
    elif job_type == "SYNC_INVENTORY":
        return execute_sync_inventory(payload)
    elif job_type == "PURGE_LOGS":
        return execute_purge_logs(payload)
    else:
        raise ValueError(f"Unknown job type: {job_type}")


def run_worker(worker_id: str, worker_type: str):
    print(f"[*] Worker '{worker_id}' online. Listening for [{worker_type}]")

    while True:
        try:
            data = http_get(f"{SERVER_URL}/workers/claim-job", {"worker_id": worker_id, "worker_type": worker_type})

            if data.get("instruction") == "WORKER_DISABLED":
                print(f"[!] Worker '{worker_id}' is DISABLED by failure limits. Terminating.")
                break

            job = data.get("job")
            if not job:
                time.sleep(1.5)
                continue

            print(f"[*] Claimed job {job['id']} [{job['type']}] (Attempt {job['attempts']}/{job['max_attempts']})")
            time.sleep(1.0)

            summary = process_task(job["type"], job["payload"])

            http_post(f"{SERVER_URL}/workers/report-success", {"job_id": job["id"], "worker_id": worker_id, "summary": summary})
            print(f"[✓] Completed job {job['id']}: {summary}")

        except URLError:
            print("[!] NEXUS engine offline. Retrying in 2s...")
            time.sleep(2.0)
        except Exception as err:
            print(f"[X] Task execution failed: {err}")
            http_post(f"{SERVER_URL}/workers/report-failure", {"job_id": job["id"], "worker_id": worker_id, "reason": str(err)})
            time.sleep(1.5)


if __name__ == "__main__":
    if len(sys.argv) < 3:
        print("Usage: python workers.py <WORKER_ID> <JOB_TYPE|ALL>")
        sys.exit(1)
    run_worker(sys.argv[1], sys.argv[2])