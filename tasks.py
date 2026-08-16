import json
import os
import time
from database import utc_now_str


def execute_process_invoice(payload: dict) -> str:
    order_id = payload.get("order_id", "ORD-DEFAULT")
    amount = payload.get("amount", 2500)
    tax = round(amount * 0.18, 2)
    total = round(amount + tax, 2)
    out_file = os.path.join("data", "files", f"invoice_{order_id}.json")
    with open(out_file, "w", encoding="utf-8") as f:
        json.dump({"order_id": order_id, "amount": amount, "tax": tax, "total": total, "status": "PAID"}, f)
    return f"Invoice generated at {out_file} (Total: ${total})"


def execute_send_notification(payload: dict) -> str:
    user_id = payload.get("user_id", "U-101")
    channel = payload.get("channel", "EMAIL")
    out_file = os.path.join("data", "files", f"notify_{user_id}.txt")
    with open(out_file, "a", encoding="utf-8") as f:
        f.write(f"[{utc_now_str()}] Dispatched {channel} to {user_id}\n")
    return f"Dispatched {channel} notification to {user_id}"


def execute_generate_report(payload: dict) -> str:
    rep_id = payload.get("report_id", "REP-1")
    delay = payload.get("delay", 2)
    time.sleep(delay)
    out_file = os.path.join("data", "files", f"report_{rep_id}.txt")
    with open(out_file, "w", encoding="utf-8") as f:
        f.write(f"=== AUDIT REPORT {rep_id} ===\nProcessed at: {utc_now_str()}\n")
    return f"Audit report {rep_id} completed ({delay}s latency)"


def execute_sync_inventory(payload: dict) -> str:
    sku = payload.get("sku", "ITEM-01")
    qty = payload.get("qty", 10)
    if qty < 0:
        raise ValueError(f"Poison pill: Negative inventory {qty} for SKU {sku}")
    return f"Inventory synchronized: {sku} (+{qty} units)"


def execute_purge_logs(payload: dict) -> str:
    days = payload.get("retention_days", 7)
    return f"Purged temporary audit logs older than {days} days"


def process_task(job_type: str, payload: dict) -> str:
    handlers = {
        "PROCESS_INVOICE": execute_process_invoice,
        "SEND_NOTIFICATION": execute_send_notification,
        "GENERATE_REPORT": execute_generate_report,
        "SYNC_INVENTORY": execute_sync_inventory,
        "PURGE_LOGS": execute_purge_logs,
    }
    handler = handlers.get(job_type)
    if not handler:
        raise ValueError(f"Unknown task type: {job_type}")
    return handler(payload)