#!/usr/bin/env python3
"""Zero-dependency watchdog for scheduled AI and automation tasks.

Checks real output markers (done_YYYYMMDD.txt with ok=true) instead of process
exit codes, skips recently started runs to prevent late-boot false alarms,
deduplicates daily alerts, and exits non-zero only when a NEW anomaly appears
so an outer scheduler can wake an AI agent on demand.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path
from typing import Any


def parse_kv_file(path: Path) -> dict[str, str]:
    """Parse simple key=value lines from a UTF-8 marker file."""
    data: dict[str, str] = {}
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        data[key.strip().lower()] = value.strip()
    return data


def parse_timestamp(raw: str) -> datetime | None:
    """Parse an ISO-8601 timestamp string into a naive local datetime."""
    if not raw:
        return None
    normalized = raw.strip()
    if normalized.endswith("Z"):
        normalized = normalized[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(normalized)
    except ValueError:
        return None
    if dt.tzinfo is not None:
        dt = dt.astimezone().replace(tzinfo=None)
    return dt


def resolve_path(raw_path: str, base_dir: Path) -> Path:
    path = Path(raw_path)
    return path if path.is_absolute() else (base_dir / path).resolve()


def get_started_at(started_file: Path) -> datetime:
    """Read started_at from marker file, falling back to file mtime."""
    fields = parse_kv_file(started_file)
    parsed = parse_timestamp(fields.get("started_at", ""))
    if parsed is not None:
        return parsed
    return datetime.fromtimestamp(started_file.stat().st_mtime)


def evaluate_task(
    task: dict[str, Any],
    base_dir: Path,
    now: datetime,
    date_str: str,
    default_grace_minutes: int,
) -> dict[str, Any]:
    task_id = str(task["id"])
    task_name = str(task.get("name") or task_id)
    marker_dir = resolve_path(str(task["marker_dir"]), base_dir)
    grace_minutes = int(task.get("grace_minutes", default_grace_minutes))
    due_after = task.get("due_after")

    done_file = marker_dir / f"done_{date_str}.txt"
    started_file = marker_dir / f"started_{date_str}.txt"

    base_result: dict[str, Any] = {
        "task_id": task_id,
        "task_name": task_name,
        "done_file": str(done_file),
    }

    # Rule 1: Verify real completion artifact (done_YYYYMMDD.txt with ok=true).
    if done_file.exists():
        fields = parse_kv_file(done_file)
        ok_value = fields.get("ok", "").lower()
        if ok_value == "true":
            return {
                **base_result,
                "status": "ok",
                "reason": "marker_ok",
                "details": fields,
            }
        return {
            **base_result,
            "status": "alert",
            "reason": "marker_not_ok",
            "signature": f"marker_not_ok:{ok_value or 'missing_ok'}:{fields.get('error', '')}",
            "message": (
                f"Marker exists but ok={ok_value or '<missing>'} "
                f"(possible silent failure or fake success)."
            ),
            "details": fields,
        }

    # Rule 2: Respect startup grace window to avoid late-boot false alarms.
    if started_file.exists():
        started_at = get_started_at(started_file)
        elapsed_minutes = (now - started_at).total_seconds() / 60.0
        if elapsed_minutes < grace_minutes:
            return {
                **base_result,
                "status": "skipped",
                "reason": "in_grace_window",
                "message": (
                    f"Task started {max(elapsed_minutes, 0.0):.1f}m ago "
                    f"(within {grace_minutes}m grace window)."
                ),
                "started_at": started_at.isoformat(timespec="seconds"),
            }

    if due_after and now.strftime("%H:%M") < str(due_after):
        return {
            **base_result,
            "status": "skipped",
            "reason": "before_deadline",
            "message": f"Current time is before due_after ({due_after}).",
        }

    return {
        **base_result,
        "status": "alert",
        "reason": "missing_marker",
        "signature": "missing_marker",
        "message": f"Expected completion marker {done_file.name} was not found.",
    }


def load_daily_state(state_file: Path) -> dict[str, Any]:
    if not state_file.exists():
        return {}
    try:
        data = json.loads(state_file.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except json.JSONDecodeError:
        return {}


def save_daily_state(state_file: Path, state: dict[str, Any]) -> None:
    state_file.parent.mkdir(parents=True, exist_ok=True)
    tmp_file = state_file.with_suffix(".tmp")
    tmp_file.write_text(
        json.dumps(state, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    tmp_file.replace(state_file)


def run_watchdog(
    config: dict[str, Any],
    base_dir: Path,
    now: datetime | None = None,
    date_override: str | None = None,
    dry_run: bool = False,
) -> tuple[int, dict[str, Any]]:
    current_time = now or datetime.now()
    date_str = date_override or current_time.strftime("%Y%m%d")
    default_grace_minutes = int(config.get("default_grace_minutes", 30))

    state_dir = resolve_path(str(config.get("state_dir", "./state")), base_dir)
    state_file = state_dir / f"alerted_{date_str}.json"
    alerted_today = load_daily_state(state_file)

    results: list[dict[str, Any]] = []
    new_alerts: list[dict[str, Any]] = []
    counts = {"total": 0, "ok": 0, "skipped": 0, "deduplicated": 0, "new_alerts": 0}

    for task in config.get("tasks", []):
        counts["total"] += 1
        result = evaluate_task(
            task=task,
            base_dir=base_dir,
            now=current_time,
            date_str=date_str,
            default_grace_minutes=default_grace_minutes,
        )

        if result["status"] == "ok":
            counts["ok"] += 1
            results.append(result)
            continue

        if result["status"] == "skipped":
            counts["skipped"] += 1
            results.append(result)
            continue

        # Rule 3: Daily alert deduplication by (task_id, signature).
        task_id = result["task_id"]
        signature = result["signature"]
        prior = alerted_today.get(task_id)
        if isinstance(prior, dict) and prior.get("signature") == signature:
            dedup_result = {
                **result,
                "status": "deduplicated",
                "first_alerted_at": prior.get("alerted_at"),
            }
            counts["deduplicated"] += 1
            results.append(dedup_result)
            continue

        alert_record = {
            "task_id": task_id,
            "task_name": result["task_name"],
            "reason": result["reason"],
            "signature": signature,
            "message": result["message"],
            "done_file": result["done_file"],
            "details": result.get("details", {}),
            "alerted_at": current_time.isoformat(timespec="seconds"),
        }
        alerted_today[task_id] = {
            "reason": result["reason"],
            "signature": signature,
            "alerted_at": alert_record["alerted_at"],
        }
        counts["new_alerts"] += 1
        new_alerts.append(alert_record)
        results.append({**result, "status": "new_alert"})

    if new_alerts and not dry_run:
        save_daily_state(state_file, alerted_today)

    payload = {
        "date": date_str,
        "checked_at": current_time.isoformat(timespec="seconds"),
        "dry_run": dry_run,
        "summary": counts,
        "new_alerts": new_alerts,
        "results": results,
    }
    exit_code = 1 if new_alerts else 0
    return exit_code, payload


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Zero-token watchdog for scheduled AI and automation tasks."
    )
    parser.add_argument(
        "--config",
        required=True,
        help="Path to the JSON task configuration file.",
    )
    parser.add_argument(
        "--date",
        default=None,
        help="Override target date in YYYYMMDD format (defaults to --now / today).",
    )
    parser.add_argument(
        "--now",
        default=None,
        help="Override current timestamp in ISO-8601 format (useful for testing).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Evaluate tasks without writing to the daily deduplication state file.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    config_path = Path(args.config).resolve()
    if not config_path.exists():
        print(f"Error: config file not found: {config_path}", file=sys.stderr)
        return 2

    try:
        config = json.loads(config_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        print(f"Error: invalid JSON in {config_path}: {exc}", file=sys.stderr)
        return 2

    now = parse_timestamp(args.now) if args.now else datetime.now()
    if args.now and now is None:
        print(f"Error: invalid --now timestamp: {args.now}", file=sys.stderr)
        return 2

    exit_code, payload = run_watchdog(
        config=config,
        base_dir=config_path.parent,
        now=now,
        date_override=args.date,
        dry_run=args.dry_run,
    )
    print(json.dumps(payload, indent=2, ensure_ascii=False))
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
