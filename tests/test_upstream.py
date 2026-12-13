"""The upstream test must fail closed on the wrong fault or a broken twin."""

import unittest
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
