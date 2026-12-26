#!/usr/bin/env python3
"""Minimal self-tests for watchdog.py covering the 4 core scenarios."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from watchdog import run_watchdog  # noqa: E402


class WatchdogTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.state_dir = self.root / "state"
        self.now = datetime(2026, 1, 15, 10, 0, 0)
        self.date_str = "20260115"

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _make_task_dir(self, task_id: str) -> Path:
        path = self.root / "markers" / task_id
        path.mkdir(parents=True, exist_ok=True)
        return path

    def test_1_normal_ok_marker_returns_zero(self) -> None:
        marker_dir = self._make_task_dir("daily_report")
        (marker_dir / f"done_{self.date_str}.txt").write_text(
            "ok=true\nsummary=Completed cleanly\n",
            encoding="utf-8",
        )
        config = {
            "state_dir": str(self.state_dir),
            "tasks": [{"id": "daily_report", "marker_dir": str(marker_dir)}],
        }
        code, payload = run_watchdog(config, self.root, now=self.now)
        self.assertEqual(code, 0)
        self.assertEqual(payload["summary"]["ok"], 1)
        self.assertEqual(payload["summary"]["new_alerts"], 0)

    def test_2_fake_success_ok_false_triggers_alert(self) -> None:
        marker_dir = self._make_task_dir("sync_job")
        (marker_dir / f"done_{self.date_str}.txt").write_text(
            "ok=false\nerror=Upstream timeout\n",
            encoding="utf-8",
        )
        config = {
            "state_dir": str(self.state_dir),
            "tasks": [{"id": "sync_job", "marker_dir": str(marker_dir)}],
        }
        code, payload = run_watchdog(config, self.root, now=self.now)
        self.assertEqual(code, 1)
        self.assertEqual(payload["summary"]["new_alerts"], 1)
        alert = payload["new_alerts"][0]
        self.assertEqual(alert["task_id"], "sync_job")
        self.assertEqual(alert["reason"], "marker_not_ok")
        self.assertEqual(alert["details"]["error"], "Upstream timeout")

    def test_3_recently_started_task_is_skipped_in_grace_window(self) -> None:
        marker_dir = self._make_task_dir("late_boot_job")
        # Started 10 minutes before `self.now`, grace window is 30 minutes.
        (marker_dir / f"started_{self.date_str}.txt").write_text(
            "started_at=2026-01-15T09:50:00\n",
            encoding="utf-8",
        )
        config = {
            "state_dir": str(self.state_dir),
            "default_grace_minutes": 30,
            "tasks": [{"id": "late_boot_job", "marker_dir": str(marker_dir)}],
        }
        code, payload = run_watchdog(config, self.root, now=self.now)
        self.assertEqual(code, 0)
        self.assertEqual(payload["summary"]["skipped"], 1)
        self.assertEqual(payload["summary"]["new_alerts"], 0)
        self.assertEqual(payload["results"][0]["reason"], "in_grace_window")

    def test_4_duplicate_alert_deduplicated_within_same_day(self) -> None:
        marker_dir = self._make_task_dir("missing_job")
        config = {
            "state_dir": str(self.state_dir),
            "tasks": [
                {
                    "id": "missing_job",
                    "marker_dir": str(marker_dir),
                    "due_after": "08:30",
                }
            ],
        }

        # First check: triggers new alert (exit code 1) and writes daily state.
        code_1, payload_1 = run_watchdog(config, self.root, now=self.now)
        self.assertEqual(code_1, 1)
        self.assertEqual(payload_1["summary"]["new_alerts"], 1)

        # Second check on the same day: deduplicated (exit code 0, no spam).
        code_2, payload_2 = run_watchdog(config, self.root, now=self.now)
        self.assertEqual(code_2, 0)
        self.assertEqual(payload_2["summary"]["new_alerts"], 0)
        self.assertEqual(payload_2["summary"]["deduplicated"], 1)

    def test_5_cli_entrypoint_smoke_test(self) -> None:
        config_path = self.root / "tasks.json"
        marker_dir = self._make_task_dir("cli_task")
        (marker_dir / f"done_{self.date_str}.txt").write_text(
            "ok=false\nerror=Bad checksum\n",
            encoding="utf-8",
        )
        config_path.write_text(
            json.dumps(
                {
                    "state_dir": "state",
                    "tasks": [{"id": "cli_task", "marker_dir": "markers/cli_task"}],
                }
            ),
            encoding="utf-8",
        )

        proc = subprocess.run(
            [
                sys.executable,
                str(REPO_ROOT / "watchdog.py"),
                "--config",
                str(config_path),
                "--now",
                "2026-01-15T10:00:00",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 1)
        output = json.loads(proc.stdout)
        self.assertEqual(output["summary"]["new_alerts"], 1)


if __name__ == "__main__":
    unittest.main()
