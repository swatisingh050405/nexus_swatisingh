# NEXUS Resilient Platform Engine

A self-contained, offline background task and platform engine built with **pure Python standard library**. Designed for single-machine local execution with zero external dependencies, robust SQLite Write-Ahead Logging (WAL) storage, atomic leasing with fencing tokens, exponential retry backoff, cache TTL & drift detection, honest dependency degradation, backpressure recovery rate-limiting, and an interactive 90-second operator triage dashboard.

---

## 1. Quick Start

### Start
Run the single command below from the repository root:

```bash
python app.py
```

**What success looks like**:
```text
[*] NEXUS Platform Engine v1.0 initialized.
[*] Dashboard available locally at: http://127.0.0.1:8000/
```

* **Zero external dependencies required**: Uses standard library `sqlite3`, `http.server`, `threading`, and `urllib`. No `pip install` or external database services needed.
* **Storage initialization**: Automatically creates local SQLite WAL database at `data/nexus.db` and output directory at `data/files/`.

---

## 2. How to Use (Within 2 Minutes)

1. Open **[http://127.0.0.1:8000/](http://127.0.0.1:8000/)** in your browser.
2. Scroll to the **Chaos Panel** at the bottom of the operator dashboard.
3. Click **"Process Invoice"** or **"Send Notification"**:
   - Watch the **Accepted** count increase instantly on the Queue Strip (**R-01**).
   - Observe the worker fleet pick up the job and transition it to `COMPLETED` (**R-02**).
   - Check generated files in `data/files/invoice_*.json`.

---

## 3. How to Break It on Purpose & What to Watch

Use the interactive controls under **Chaos Panel** in the dashboard:

| Requirement | Failure Trigger Action | What to Watch on Dashboard / Response |
|---|---|---|
| **R-03 Ingestion Dedup** | Click **"Send Duplicate Job"** | Response returns status `DUPLICATE_REJECTED`. Event log records deduplication (**R-03**). |
| **R-04 Poison & Backoff** | Click **"Send Poison Pill"** | Job fails with negative quantity error. Engine retries up to 3 times with **exponential backoff delay** (`scheduled_at`) before moving job to DLQ (`FAILED`). |
| **R-04 Worker Crash Limit** | Click **"Crash Invoice Worker"** 3 times | Restart budget fills (`1/3`, `2/3`, `3/3`). Worker status transitions to `DISABLED`. **90-second banner turns red** explaining worker disabled. |
| **R-06 & R-07 Safe Release & Rollback** | Click **"Deploy Flawed Release (v2.0.0)"** then **"Roll Back Now"** | Release tag updates to `v2.0.0-flawed`. Clicking **Rollback** reverts active version to `v1.0.0` in 1 action without manual state rebuilding. |
| **R-08 Cache Store Drift** | Click **"Inject Cache Drift"** | Injects +200 units into cache without updating primary DB. **90-Second Banner turns CRITICAL**, alerting data drift on `inventory_stock_count`. |
| **R-09 Cache TTL Expiry** | Wait 10 seconds | Background auditor detects cache age > 10s. Status pill updates to `STALE`. |
| **R-10 Honest Degradation** | Click **"Toggle Dependency Outage"** | Toggles `inventory_db` to `OFFLINE`. Banner turns Amber warning: `HONEST DEGRADATION: Serving stale cache (source unavailable)`. |
| **R-11 Backpressure Recovery** | Click **"Flood Queue (+30 Jobs)"** | Injects 30 jobs into queue. Workers drain queue at controlled speed limit (default 5 jobs/s), protecting system from downstream saturation. |

---

## 4. Operator Dashboard & What to Notice First

* **Look at the 90-Second Triage Banner at the top**:
  * **Emerald Green**: "System Nominal" when all components are running cleanly.
  * **Gold Warning**: When backlog builds up, cache is stale, or dependency is offline.
  * **Dark Red Critical**: Instant plain-English explanation of *what is wrong*, *when it started*, *what release preceded it*, and *how to fix it*.
* **Queue Strip**: Real-time breakdown of `Accepted`, `Pending`, `In Progress`, `Completed`, and `Failed (DLQ)` counters.
* **Worker Fleet Grid**: Displays crash budgets (`0/3` to `3/3`), status pills (`RUNNING`, `CRASHED`, `DISABLED`), and last heartbeat timestamps.
* **Data Integrity Grid**: Displays cached fact ages, TTL limits, and secondary store consistency agreement.
* **Causal Sequence Timeline**: Displays monotonic sequence numbers (`#1`, `#2`) alongside wall-clock timestamps to separate causal sequence from wall time (**R-13**).
* **System Introspection**: Surfaces platform beliefs and stated limits (**R-14**).

---

## 5. Requirements Traceability Matrix

| Requirement Ref | Description | Implementation Location |
|---|---|---|
| **R-01** | Accepted work is safe | `database.py` SQLite WAL mode (`PRAGMA synchronous = FULL`), `app.py` `/jobs` |
| **R-02** | Work ends somewhere (COMPLETED/FAILED) | `workers.py` state machine & Dead-Letter Queue (DLQ) |
| **R-03** | Doing it twice is harmless | `app.py` idempotency keys & `workers.py` fencing tokens (`lease_token` / `STALE_ACK_REJECTED`) |
| **R-04** | Trying again has a limit & backoff | `workers.py` exponential backoff (`scheduled_at`) & max 3 worker crash ceiling (`DISABLED`) |
| **R-05** | Ask about the past | `database.py` diagnostic event store & rationale logging |
| **R-06** | Changes can be undone (1 action) | `app.py` `/releases/rollback` endpoint & UI rollback button |
| **R-07** | Changes linked to what followed | `app.py` timeline linking release milestones to worker/job errors |
| **R-08** | Disagreements are found | `workers.py` consistency auditor daemon & `database.py` `consistency_audits` |
| **R-09** | Copied values carry age | `database.py` `cached_facts` TTL metadata & `workers.py` age auditor |
| **R-10** | Degrading is honest | `database.py` `dependencies` health store & UI honest degradation badge |
| **R-11** | Recovery does no harm (Backpressure) | `workers.py` token-bucket rate limiter & `app.py` `/rate-limit/configure` |
| **R-12** | Guess within 90 seconds | `static/app.js` `computeBanner()` instant root-cause triage banner |
| **R-13** | Order only claimed when known | `database.py` monotonic sequence autoincrement ID vs wall-clock timestamp |
| **R-14** | Platform asks about itself | `app.py` `/api/introspect` endpoint & UI introspection panel |
| **R-15** | Failures can be triggered | `static/index.html` Chaos Control Panel & REST trigger endpoints |

---

## 6. Automated Test Suite

Run the automated engine test script to verify all 15 requirements programmatically:

```bash
python "C:\Users\SWATI SINGH\.gemini\antigravity-ide\brain\111fa95f-eae1-4cf9-bfb8-844156cfccd1\scratch\test_nexus.py"
```

All 15 requirement assertion checks execute in under 10 seconds and report `[SUCCESS] ALL NEXUS Platform Tests Passed Cleanly!`.