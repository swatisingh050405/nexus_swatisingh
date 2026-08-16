# NEXUS Resilient Platform Engine

A resilient background task platform built using pure Python standard library. It provides durable job persistence, atomic leasing with zombie-worker prevention, crash loop containment, and an interactive 90-second operator triage dashboard.

---

## 1. Complete Project Structure

```text
nexus_platform/
├── database.py       # SQLite WAL persistence, schema initialization, and event store
├── tasks.py          # Stand-in task handlers (5 distinct job execution types)
├── workers.py        # Worker concurrency loops, heartbeats, and lease reaper daemon
├── app.py            # HTTP Gateway, REST endpoints, and static asset routing
├── static/
│   ├── index.html    # Operator triage dashboard UI layout
│   ├── style.css     # Dark-mode operator dashboard styling
│   └── app.js        # Real-time state polling and chaos trigger handlers
├── data/             # Local directory for SQLite DB (nexus.db) and task files
│   ├── nexus.db      # SQLite database file (created automatically on start)
│   └── files/        # Generated task output files (invoices, reports, logs)
├── README.md         # Setup, run, and validation documentation
└── ACCOUNT.md        # Architectural decisions and engineering account