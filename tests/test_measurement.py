"""Offline checks for fault boundaries, verdicts and durable reports."""

import argparse
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

import measurement


def samples(count: int, *failed: int) -> list[measurement.Sample]:
    return [
        {
            "slot": i,
            "scheduled": 100 + i * 0.2,
            "started": 100 + i * 0.2,
            "error": "timeout" if i in failed else None,
        }
        for i in range(count)
    ]


class MeasurementTests(unittest.TestCase):
    def test_isolation_loss_and_post_restore_health_are_separate(self) -> None:
        # 5 baseline, 10 fault, 30 post-restore. A clean final 25 is required.
        result = measurement.observe(samples(45, *range(5, 20)), 101, 103)
        self.assertEqual(result["phases"]["during"]["failure_percent"], 100)
        self.assertEqual(result["phases"]["after"]["failed"], 5)
        self.assertAlmostEqual(result["last_failure_after_up_s"], 0.8)
        self.assertEqual(result["clean_tail"], 25)
        self.assertTrue(result["recovered"])
        self.assertNotIn("passed", result)
        self.assertFalse(measurement.observe(samples(45, 20), 101, 103)["recovered"])
        clean = measurement.observe(samples(45), 101, 103)
        self.assertIsNone(clean["last_failure_after_up_s"])

    def test_fault_window_excludes_before_and_after(self) -> None:
        result = measurement.summarize(samples(20, 4, 5, 10, 15), 101, 103, 50, 30)
        self.assertEqual(result["phases"]["before"]["failed"], 1)
        self.assertEqual(result["phases"]["during"]["total"], 10)
        self.assertEqual(result["phases"]["during"]["failure_percent"], 20)
        self.assertEqual(result["phases"]["after"]["failed"], 1)
        self.assertFalse(result["passed"])
        self.assertEqual(result["last_failure_s"], 1)
        self.assertAlmostEqual(result["success_streak_start_s"], 1.2)

    def test_limits_are_strict_and_use_unrounded_values(self) -> None:
        rows = samples(60, 30)
        self.assertTrue(measurement.summarize(rows, 101, 111, 2.01, 5.01)["passed"])
        self.assertFalse(measurement.summarize(rows, 101, 111, 2, 30)["passed"])
        self.assertFalse(measurement.summarize(rows, 101, 111, 10, 5)["passed"])

    def test_no_invented_recovery_time(self) -> None:
        result = measurement.summarize(samples(20), 101, 103, 50, 30)
        self.assertTrue(result["passed"])
        self.assertIsNone(result["last_failure_s"])
        self.assertIsNone(result["success_streak_start_s"])
        result = measurement.summarize(samples(20, 14), 101, 103, 50, 30)
        self.assertFalse(result["passed"])
        self.assertIsNone(result["success_streak_start_s"])
        with self.assertRaises(ValueError):
            measurement.summarize(samples(20), 101, 106, 50, 30)

    def test_baseline_requires_complete_healthy_streams(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            a, b = Path(tmp, "a.jsonl"), Path(tmp, "b.jsonl")
            a.write_text("".join(json.dumps(s) + "\n" for s in samples(5)) + '{"slot":')
            b.write_text("".join(json.dumps(s) + "\n" for s in samples(5, 1)))
            measurement.wait_for_baseline([a], 1)
            with self.assertRaisesRegex(ValueError, "unhealthy"):
                measurement.wait_for_baseline([a, b], 1)
            b.write_text("")
            with patch("time.monotonic", side_effect=[0, 1, 6]), patch("time.sleep"):
                with self.assertRaisesRegex(ValueError, "incomplete"):
                    measurement.wait_for_baseline([a, b], 1)

    def test_failed_verdict_preserves_raw_samples_in_start_order(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            stream = Path(tmp, "tor-east.jsonl")
            rows = samples(50, 7, 12)
            stream.write_text("".join(json.dumps(s) + "\n" for s in reversed(rows)))
            args = [
                "measurement.py",
                "report",
                str(stream),
                "--seconds",
                "10",
                "--down",
                "101",
                "--up",
                "105",
                "--max-percent",
                "10",
                "--max-last",
                "5",
                "--url",
                "https://api/version",
                "--router",
                "leaf1a",
                "--ports",
                "eth1",
                "eth2",
                "--gr",
                "15",
            ]
            with patch("sys.argv", args), redirect_stdout(io.StringIO()):
                self.assertEqual(measurement.main(), 1)
            data = json.loads(stream.with_suffix(".json").read_text())
            self.assertFalse(data["passed"])
            self.assertEqual(data["samples"], rows)
            self.assertEqual(data["phases"]["during"]["failure_percent"], 10)
            self.assertEqual(data["ports"], ["eth1", "eth2"])

    def test_late_start_and_short_recovery_are_invalid(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            stream = Path(tmp, "cable.jsonl")
            args = argparse.Namespace(
                stream=stream, seconds=10, down=101, up=106, max_percent=50, max_last=30,
                observe=False, servers_up=None,
            )
            rows = samples(50)
            stream.write_text("".join(json.dumps(s) + "\n" for s in rows))
            with self.assertRaisesRegex(ValueError, "insufficient samples"):
                measurement.report(args)
            rows[12]["started"] += 0.21
            stream.write_text("".join(json.dumps(s) + "\n" for s in rows))
            with self.assertRaisesRegex(ValueError, "invalid timing"):
                measurement.report(args)

    def test_staged_restore_counts_loss_while_waiting_and_checks_final_window(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            stream = Path(tmp, "tor-north.jsonl")
            rows = samples(60, 26)  # Timeout after the spine command, before server links.
            stream.write_text("".join(json.dumps(s) + "\n" for s in rows))
            args = argparse.Namespace(
                stream=stream, seconds=12, down=101, up=105, servers_up=107,
                max_percent=10, max_last=5, observe=False, gr=15, router="leaf1a",
                ports=["eth1", "eth11"], url="http://gateway/",
            )
            with redirect_stdout(io.StringIO()):
                self.assertFalse(measurement.report(args))
            report = json.loads(stream.with_suffix(".json").read_text())
            self.assertEqual(report["phases"]["after"]["failed"], 1)
            self.assertEqual(report["servers_up"], 107)
            args.servers_up = 107.1
            with self.assertRaisesRegex(ValueError, "insufficient samples"):
                measurement.report(args)
            args.servers_up = 104
            with self.assertRaisesRegex(ValueError, "preceded"):
                measurement.report(args)

    def test_missing_or_duplicate_samples_are_invalid(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            stream = Path(tmp, "cable.jsonl")
            args = argparse.Namespace(stream=stream, seconds=1)
            for rows in (samples(4), samples(4) + samples(1)):
                stream.write_text("".join(json.dumps(s) + "\n" for s in rows))
                with self.assertRaisesRegex(ValueError, "missing or duplicate"):
                    measurement.report(args)
                self.assertFalse(stream.with_suffix(".json").exists())
