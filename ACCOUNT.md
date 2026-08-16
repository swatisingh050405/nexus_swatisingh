# NEXUS Written Architecture & Engineering Account

## 1. Scope
* **What was built**: 
  * Durable local queue engine using SQLite in Write-Ahead Logging (WAL) mode with `PRAGMA synchronous = FULL` (R-01).
  * Strict terminal state guarantees ensuring all work reaches `COMPLETED` or `FAILED` (R-02).
  * Ingestion deduplication via idempotency keys and execution deduplication via monotonic fencing tokens (`lease_token`) (R-03).
  * Bounded retry limits (3 attempts max) and worker crash ceiling budgets (3 restarts before transitioning to `DISABLED`) (R-04).
  * Persistent diagnostic event store and timeline (R-05).
  * 1-action atomic release rollback mechanism (R-06).
  * Real-time operator triage dashboard surfacing queue counts, worker health, and system status in under 90 seconds (R-12).
  * Interactive chaos control triggers to simulate real-world failures (R-15).
* **What was deliberately excluded**: External message queues (e.g., RabbitMQ, Kafka) and distributed cluster consensus (e.g., Raft). The architecture was scoped to run self-contained on a single offline host without external runtime dependencies.

---

## 2. Decisions
* **SQLite with WAL & Immediate Locking**: Chosen over external database servers to provide zero-friction setup and strong transactional integrity. `BEGIN IMMEDIATE` transactions guarantee atomic job claims across concurrent worker threads.
* **Fencing Tokens (`lease_token`)**: Implemented monotonic integer tokens per job row. If a worker experiences execution latency and its lease expires, the reaper bumps the token when reassigning the task. When the slow worker finishes late, its commit is rejected (`STALE_ACK_REJECTED`), preventing duplicate writes and split-brain states.
* **Zero External Dependencies**: Built entirely using Python's standard library (`http.server`, `sqlite3`, `threading`, `urllib`). This guarantees complete cross-platform execution without version mismatch or build errors.

---

## 3. Failure Behaviour
* **Sudden Host Termination / Crash**: Accepted jobs are committed to the WAL store prior to returning HTTP 200 `ACCEPTED`. On reboot, unacknowledged or orphaned `PROCESSING` jobs are detected by the reaper daemon and returned to `PENDING`.
* **Zombie / Straggler Workers**: If a worker hangs or misses heartbeats past the lease duration, the reaper reclaims the job. Monotonic token verification prevents the zombie worker from completing late.
* **Poison Pill Tasks**: Tasks generating unhandled errors retry up to 3 times before transitioning to `FAILED` (Dead-Letter state) with the exact error stored in `result_summary`.
* **Crash Loops**: Workers that fail repeatedly are limited to 3 crashes. Once the budget is exhausted, the worker is marked `DISABLED` to prevent resource starvation.

---

## 4. Limits
* **Backlog Capacity**: Engineered and tested for local single-node workloads up to 20,000 active queued items.
* **Concurrency**: Thread-based polling pool designed for single-machine multicore execution; horizontal multi-node scaling requires a shared network volume or external relational database.

---

## 5. Confidence
* **Tested Offline**: Verified durability across abrupt process termination, idempotency suppression on duplicate inputs, DLQ transition on poison payloads, bounded restart termination on crashing workers, and 1-action release rollbacks.
* **Reasoned**: Storage durability relies on POSIX/NTFS file system barrier write guarantees for synchronous WAL flushes.

---

## 6. Next Steps (With Another 6 Hours)
1. **Backpressure Rate Limiting (R-11)**: Add dynamic throughput throttling on queue draining to avoid downstream saturation during recovery.
2. **Cache Staleness & Drift Detection (R-08, R-09)**: Add explicit TTL metadata headers and consistency checks across secondary read views.
3. **Subprocess Isolation**: Migrate embedded worker threads into isolated OS child processes to allow true `SIGKILL` testing via process IDs.