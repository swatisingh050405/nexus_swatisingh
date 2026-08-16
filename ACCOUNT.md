# NEXUS Written Architecture & Engineering Account

## 1. Scope
* **What was built**:
  * **Durable Queue Engine (R-01)**: SQLite in Write-Ahead Logging (WAL) mode with `PRAGMA synchronous = FULL` and immediate transaction locks.
  * **Terminal State Guarantees (R-02)**: Strict state machine enforcing every piece of work reaches `COMPLETED` or `FAILED` (Dead-Letter Queue).
  * **Deduplication Engine (R-03)**: Ingestion deduplication via idempotency keys and execution deduplication via monotonic fencing tokens (`lease_token` / `STALE_ACK_REJECTED`).
  * **Bounded Retry & Restart Ceilings (R-04)**: Retries capped at 3 attempts with exponential backoff delay (`min(30, 2^attempt * 2)` seconds); worker crash limit capped at 3 restarts before transitioning to `DISABLED`.
  * **Diagnostic Event Timeline (R-05, R-07)**: Linked timeline recording event rationale, subjects, and release milestone associations.
  * **1-Action Atomic Rollback (R-06)**: One-click release rollback mechanism reverting to the previous active release without manual state rebuilding.
  * **Cache TTL & Secondary Drift Detection (R-08, R-09)**: Background auditor daemon detecting uncoordinated cache updates (`DISAGREEMENT` alerts) and enforcing 10-second TTL limits with age metadata headers.
  * **Honest Dependency Degradation (R-10)**: Clear tagging of stale cached fallback data when external dependencies (e.g. `inventory_db`) are `OFFLINE`.
  * **Backpressure Recovery Speed Limit (R-11)**: Token-bucket drain rate limiter (default 5 jobs/sec, configurable) preventing downstream service saturation during backlog recovery.
  * **90-Second Operator Triage Dashboard (R-12)**: Modern dark-mode dashboard delivering instant, plain-English root cause diagnosis.
  * **Causal Sequence Ordering (R-13)**: Monotonic sequence identifiers (`#seq`) distinct from wall-clock timestamps.
  * **Self-Introspection API (R-14)**: `/api/introspect` endpoint exposing platform beliefs, cache validity, worker status, and system bounds.
  * **Interactive Chaos Control Panel (R-15)**: On-demand triggers to simulate all real-world failure scenarios in under 60 seconds.
* **What was deliberately excluded**: External message broker middleware (RabbitMQ, Kafka, Redis) and distributed consensus protocols (Raft). Scoped to execute self-contained on a single offline machine without network dependencies.

---

## 2. Decisions
* **SQLite with WAL & Immediate Locking**: Chosen over external database servers for zero-friction deployment and strong transactional guarantees. `BEGIN IMMEDIATE` transactions prevent race conditions during concurrent job claims across worker threads.
* **Fencing Tokens (`lease_token`)**: Implemented monotonic integer tokens per job. If a worker hangs past its lease duration (5s), the reaper increments the token upon reassigning the job. If the slow worker commits late, its commit is rejected with `STALE_ACK_REJECTED`, preventing split-brain writes.
* **Exponential Backoff Retry Spacing**: Instead of hammering failing workers, retries are spaced apart using `scheduled_at = now + min(30, 2^attempt * 2)` seconds.
* **Background Consistency Auditor Daemon**: A dedicated thread audits secondary store facts every 3 seconds, detecting cache age expiry and primary-versus-cache discrepancies.
* **Zero External Dependencies**: Standard library Python (`http.server`, `sqlite3`, `threading`, `urllib`). Guarantees cross-platform execution on any clean machine.

---

## 3. Failure Behaviour
* **Sudden Host Termination / Crash**: Accepted jobs are committed to the WAL file prior to returning HTTP 200 `ACCEPTED`. On restart, orphaned `PROCESSING` jobs are detected by the reaper daemon and safely returned to `PENDING`.
* **Zombie / Straggler Workers**: If a worker hangs or misses heartbeats past 8 seconds, the reaper reclaims the job and increments the fencing token.
* **Poison Pill Tasks**: Tasks generating unhandled errors retry up to 3 attempts with exponential backoff before transitioning to `FAILED` (DLQ) with the exact error stored in `result_summary`.
* **Crash Loops**: Workers that fail repeatedly are limited to 3 crashes. Once the budget is exhausted, the worker is marked `DISABLED` to protect system resources.
* **Bad Release Bug**: Operator triggers 1-action rollback (`/releases/rollback`), instantly restoring the prior stable release and logging the event on the same timeline.
* **Secondary Cache Drift**: System detects when cache value disagrees with primary database, raising a `DISAGREEMENT` alert on the triage banner within 3 seconds.
* **Dependency Outage**: When `inventory_db` goes offline, platform serves cached facts marked `STALE (SOURCE UNAVAILABLE)` rather than crashing or claiming false health.

---

## 4. Limits
* **Backlog Capacity**: Engineered and verified for single-node workloads up to 20,000 active queued items.
* **Drain Throughput**: Rate-limited queue draining capped at 5 jobs/sec by default (adjustable up to 50 jobs/sec) to avoid knocking healthy downstream services offline.
* **Concurrency**: Multithreaded polling pool designed for single-machine multicore execution; horizontal multi-node scaling would require network volume sharing or a relational DB.

---

## 5. Confidence
* **Tested Offline**: Verified via automated test suite (`test_nexus.py`) and interactive operator dashboard across abrupt process termination, idempotency rejection, DLQ transition, worker crash limits, backpressure rate limiting, cache drift detection, and 1-action rollbacks.
* **Reasoned**: Storage durability relies on POSIX/NTFS file system barrier write guarantees for synchronous WAL flushes.

---

## 6. Next Steps (With Another 6 Hours)
1. **Subprocess IPC Isolation**: Migrate thread workers into isolated OS child processes to allow true `SIGKILL` testing via process IDs.
2. **Webhook & Alert Dispatcher**: Send automated PagerDuty/Slack webhooks when a worker is marked `DISABLED` or a job enters the DLQ.
3. **Multi-Tenant Workspace Partitioning**: Add logical workspace scoping (`tenant_id`) to isolate queue partitions and rate limits per team.