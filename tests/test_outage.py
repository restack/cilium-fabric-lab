"""Behavior of the remote-cluster outage observer without a running lab."""

import unittest
from unittest.mock import call, patch

import outage


def event(t: int, ready: int = 1, revoked: int = 0, services: int = 1) -> dict:
    return {
        "time": t,
        "readiness_status": ready,
        "cache_revocations": revoked,
        "services": services,
        "endpoints": 4 if services else 0,
    }


def samples() -> list[dict]:
    return [{"started": i, "backend": "c1" if i % 2 else "c2", "error": None} for i in range(40)]


class OutageTests(unittest.TestCase):
    def test_partial_pause_and_interrupt_both_restore_attempted_nodes(self) -> None:
        nodes = ["cp", "worker1", "worker2"]
        with patch("outage.check_paused"), patch("outage.run") as run:
            run.side_effect = [None, RuntimeError("pause failed"), None]
            with self.assertRaisesRegex(RuntimeError, "pause failed"):
                with outage.freeze("fabric", nodes):
                    self.fail("cannot sample a partial pause")
            self.assertEqual(run.call_args, call("docker", "unpause", *nodes[:2]))
            run.side_effect = None
            with self.assertRaises(KeyboardInterrupt):
                with outage.freeze("fabric", nodes):
                    raise KeyboardInterrupt
            self.assertEqual(run.call_args, call("docker", "unpause", *nodes))

    def test_delayed_disconnect_is_distinct_from_cache_expiry(self) -> None:
        rows = samples()
        rows[7].update(error="timeout", backend=None)
        events = [
            event(0),
            event(6),
            event(8, 0),
            event(10, 0, 1),
            event(12, 0, 1, 0),
            event(25, 1, 1),
        ]
        result = outage.analyze(rows, events, 5, 15, "c1", "c2")
        self.assertEqual(result["disconnect_s"], 3)
        self.assertEqual(result["revocation_s"], 5)
        self.assertEqual(result["services_removed_s"], 7)
        self.assertEqual(result["during_outcomes"]["timeout"], 1)
        self.assertTrue(result["recovered"])

    def test_recovery_requires_both_clusters_and_healthy_mesh(self) -> None:
        rows = samples()
        events = [event(0), event(8, 0), event(25, 0)]
        result = outage.analyze(rows, events, 5, 15, "c1", "c2")
        self.assertFalse(result["recovered"])
        self.assertIsNone(result["revocation_s"])
        self.assertIsNone(result["services_removed_s"])
        events[-1] = event(25)
        rows[-1]["error"] = "timeout"
        self.assertFalse(outage.analyze(rows, events, 5, 15, "c1", "c2")["recovered"])
        for row in rows[15:]:
            row.update(backend="c1", error=None)
        self.assertFalse(outage.analyze(rows, events, 5, 15, "c1", "c2")["recovered"])

    def test_no_disconnect_in_window_is_inconclusive(self) -> None:
        events = [event(0), event(8), event(16, 0, 1, 0), event(24)]
        result = outage.analyze(samples(), events, 5, 15, "c1", "c2")
        self.assertIsNone(result["disconnect_s"])
        self.assertIsNone(result["revocation_s"])

    def test_missing_remote_metric_is_not_zero(self) -> None:
        line = 'cilium_clustermesh_remote_cluster_services{target_cluster="c2"} 1'
        self.assertEqual(outage.gauges(line, "clustermesh", "c2", ["services"]), {"services": 1})
        with self.assertRaises(ValueError):
            outage.gauges(line, "clustermesh", "c3", ["services"])

    def test_refuse_prepaused_or_unrelated_container(self) -> None:
        for state in [
            "fabric /node true true",
            "other /node true false",
            "fabric /node false false",
        ]:
            with patch("outage.run", return_value=state), self.assertRaises(ValueError):
                outage.check_paused("fabric", ["node"], False)
