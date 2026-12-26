# ai-task-watchdog-template

> A zero-dependency, zero-token Python watchdog template for scheduled AI and automation tasks — check real outcomes with a cheap script, and wake up an AI agent **only when something breaks**.

## The Problem

When you run recurring automations or AI agent jobs on a schedule, three operational failure modes show up almost immediately:

1. **Silent failures ("fake success")** — A job exits with code `0`, or the scheduler marks it "ran", even though an upstream API timed out, an email was never sent, or an output file was empty.
2. **Burning tokens having AI watch AI** — Running an LLM on a schedule just to ask *"did everything run okay today?"* wastes tokens and quota on days when nothing went wrong.
3. **Late-boot false alarms & alert spam** — When a workstation wakes up late, a scheduled job starts behind schedule. Naive monitors immediately fire false alarms, trigger duplicate reruns, or spam the same alert every 15 minutes.

## Two-Layer Architecture

Separate **deterministic checking (0 tokens)** from **AI root-cause triage (on demand)**:

```mermaid
flowchart LR
    T["Scheduled Tasks / AI Jobs"] -->|"writes started_YYYYMMDD.txt & done_YYYYMMDD.txt"| M[("Marker Files")]
    S["Cron / Task Scheduler"] -->|"every N minutes (0 tokens)"| W["Layer 1: watchdog.py\n(Python stdlib only)"]
    M --> W
    D[("Daily Dedup State\nalerted_YYYYMMDD.json")] <--> W
    W -->|"Exit 0: all ok / in grace window / already alerted"| N["Do Nothing (0 LLM tokens)"]
    W -->|"Exit 1: NEW anomaly + JSON payload"| A["Layer 2: Wake AI Agent\n(read logs, diagnose, notify)"]
```

- **Layer 1 — Free Watchdog (`watchdog.py`)**: Pure Python standard library. Checks completion markers, startup grace windows, and daily deduplication state in milliseconds at zero token cost.
- **Layer 2 — On-Demand AI Investigator**: Invoked **only** when `watchdog.py` exits with code `1`. Receives a structured JSON alert payload (`task_id`, `reason`, `done_file`, `details`) so it can immediately inspect logs and report root cause.

## 3 Core Rules

1. **Verify real outcomes, not process exit codes**
   Every task must write a completion marker `done_YYYYMMDD.txt` containing `ok=true` only after its actual deliverable is verified. If the file is missing or says `ok=false`, the watchdog flags it.
2. **Skip recently started tasks (grace window)**
   When a task starts, it writes `started_YYYYMMDD.txt` (with `started_at=<ISO timestamp>`, or even an empty file using mtime). If the task started within `grace_minutes`, the watchdog skips it instead of raising a late-boot false alarm or triggering duplicate runs.
3. **Deduplicate alerts per day**
   New anomalies are recorded in `state/alerted_YYYYMMDD.json` by `(task_id, signature)`. Repeated checks on the same day return exit code `0` (`deduplicated`) instead of spamming alerts — while a *different* failure signature on the same task can still alert.

## Repository Layout

```text
.
├── watchdog.py                         # Zero-dependency watchdog script (Python 3.10+ stdlib)
├── examples/
│   ├── tasks.example.json              # Sample task configuration
│   └── markers/
│       ├── daily_summary_report/
│       │   └── done_20260115.txt       # Example healthy run (ok=true)
│       ├── data_sync_job/
│       │   └── done_20260115.txt       # Example fake success / failure (ok=false)
│       └── backup_health_check/
│           └── started_20260115.txt    # Example recently started run (grace window)
├── tests/
│   └── test_watchdog.py                # Minimal unittest suite covering all core scenarios
├── .gitignore
└── LICENSE                             # MIT
```

## Quick Start

Requires Python 3.10+ (no `pip install` needed).

### 1. Run against the bundled examples (dry run)

```bash
python watchdog.py --config examples/tasks.example.json --now 2026-01-15T10:00:00 --dry-run
```

Expected behavior on the bundled fixtures:
- `daily_summary_report` → `ok` (`done_20260115.txt` has `ok=true`)
- `data_sync_job` → `new_alert` (`done_20260115.txt` has `ok=false`) → exits with code `1`
- `backup_health_check` → `skipped` (`in_grace_window`, started 10m ago vs 30m grace window)

### 2. Run the built-in self-tests

```bash
python -m unittest discover -s tests -v
```

### 3. Wire Layer 1 → Layer 2 in your scheduler

Run `watchdog.py` from cron, Windows Task Scheduler, or a lightweight wrapper script, and only call your AI CLI / webhook when the exit code is `1`:

```bash
alert_json=$(python watchdog.py --config tasks.json)
status=$?

if [ "$status" -eq 1 ]; then
  # Pass $alert_json to your AI agent CLI, bot webhook, or notification channel
  echo "New anomaly detected — waking AI agent..."
  echo "$alert_json"
fi
```

## Copy-Paste Prompt for Your AI Agent

Give this prompt to your coding agent to add the watchdog pattern to your own scheduled tasks:

```text
Add a two-layer watchdog around my scheduled tasks using the pattern in watchdog.py:
1) At the start of each scheduled job, write started_YYYYMMDD.txt with started_at=<ISO-8601 timestamp>.
2) At the end of each job, write done_YYYYMMDD.txt with ok=true ONLY after verifying the real output succeeded; if any check or step fails, write ok=false, error=<short reason>, and log_path=<path>.
3) Configure watchdog.py with a tasks.json covering each job's marker_dir, due_after, and grace_minutes (e.g., 20-30 minutes to prevent late-boot false alarms).
4) Schedule watchdog.py to run via OS scheduler / cron with zero LLM calls, and only invoke an AI agent to inspect logs and summarize root cause when watchdog.py exits with code 1.
```

## License

[MIT](LICENSE)
