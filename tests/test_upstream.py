"""The upstream test must fail closed on the wrong fault or a broken twin."""

import copy
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

import upstream


class IsolationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.leaf = {
            "name": "tor",
            "loopback": "10.255.0.11",
            "fabricPorts": ["eth1", "eth2"],
            "segments": {"private": {"ports": ["eth21"]}, "public": {"ports": ["eth11"]}},
        }
        self.nodes = [{"private": {"ip": "10.81.1.11"}, "public": {"ip": "198.18.1.11"}}]
        self.state = {
            "flags": {
                "eth1": [],
                "eth2": [],
                "eth11": ["UP", "LOWER_UP"],
                "eth21": ["UP", "LOWER_UP"],
            },
            "router_id": self.leaf["loopback"],
            "sessions": {
                "default": {
                    f: {"eth1": "Idle", "eth2": "Idle"} for f in ("ipv4Unicast", "l2VpnEvpn")
                },
                "private": {"ipv4Unicast": {"10.81.1.11": "Established"}},
                "public": {"ipv4Unicast": {"198.18.1.11": "Established"}},
            },
            "return_routes": {"private": [], "public": []},
        }

    def test_isolation_requires_live_server_links_and_bgp(self) -> None:
        upstream.check_leaf(self.leaf, self.nodes, self.state, isolated=True)
        for port, flags in [("eth1", ["UP"]), ("eth21", ["UP"]), ("eth11", [])]:
            with patch.dict(self.state["flags"], {port: flags}), self.assertRaises(ValueError):
                upstream.check_leaf(self.leaf, self.nodes, self.state, isolated=True)
        self.state["sessions"]["private"]["ipv4Unicast"].clear()
        with self.assertRaisesRegex(ValueError, "private server peers"):
            upstream.check_leaf(self.leaf, self.nodes, self.state, isolated=True)

    def test_twin_and_recovery_need_both_spines_and_return_routes(self) -> None:
        for port in self.leaf["fabricPorts"]:
            self.state["flags"][port] = ["UP", "LOWER_UP"]
        with self.assertRaisesRegex(ValueError, "ipv4Unicast"):
            upstream.check_leaf(self.leaf, self.nodes, self.state, isolated=False)
        for peers in self.state["sessions"]["default"].values():
            peers.update(eth1="Established", eth2="Established")
        with self.assertRaisesRegex(ValueError, "return route"):
            upstream.check_leaf(self.leaf, self.nodes, self.state, isolated=False)
        self.state["return_routes"] = {"private": ["10.255.0.91"], "public": ["10.255.0.92"]}
        upstream.check_leaf(self.leaf, self.nodes, self.state, isolated=False)

    def test_refuse_server_or_management_ports_before_docker(self) -> None:
        with patch("upstream.read") as read:
            for port in ("eth0", "eth11"):
                with self.assertRaisesRegex(ValueError, "spine ports"):
                    upstream.snapshot(Path("."), "before", "leaf1a", ["eth1", port])
            read.assert_not_called()

    def test_fabric_recovery_waits_for_both_routes_with_servers_down(self) -> None:
        state = self.state
        for port in state["flags"]:
            state["flags"][port] = ["UP", "LOWER_UP"] if port in self.leaf["fabricPorts"] else []
        for peers in state["sessions"]["default"].values():
            peers.update(eth1="Established", eth2="Established")
        for vrf in ("private", "public"):
            state["sessions"][vrf] = {}
            state["return_routes"][vrf] = ["10.255.0.91"]
        waiting = copy.deepcopy(state)
        waiting["return_routes"]["private"] = []
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch("upstream.leaf_state", side_effect=[waiting, state]),
            patch("time.sleep") as sleep,
            redirect_stdout(io.StringIO()),
        ):
            upstream.wait_for_fabric(Path(tmp), "tor", self.leaf, self.nodes, {})
            sleep.assert_called_once()
            records = Path(tmp, "tor-recovery.jsonl").read_text().splitlines()
            self.assertEqual(len(records), 2)
            self.assertEqual(json.loads(records[-1])["return_routes"], state["return_routes"])
        state["flags"]["eth21"] = ["UP", "LOWER_UP"]
        with self.assertRaisesRegex(ValueError, "eth21"):
            upstream.check_leaf(self.leaf, self.nodes, state, isolated=False, servers_down=True)

    def test_fabric_timeout_aborts_recovery(self) -> None:
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch("upstream.leaf_state", return_value=self.state),
            patch("time.monotonic", side_effect=[0, 10, 10]),
            self.assertRaises(ValueError),
        ):
            upstream.wait_for_fabric(Path(tmp), "tor", self.leaf, self.nodes, {})
