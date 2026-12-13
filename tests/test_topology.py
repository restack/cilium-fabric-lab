"""Cross-check rendered files independently of the generator's model."""

import ipaddress
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
CONFIGS = ROOT / "lab/configs"
RELEASES = ROOT / "bootstrap/releases"


def matches(selector: dict, labels: dict) -> bool:
    for expr in selector.get("matchExpressions", []):
        if expr["operator"] != "DoesNotExist":
            raise AssertionError(f"unsupported node selector: {expr}")
        if expr["key"] in labels:
            return False
    return selector["matchLabels"].items() <= labels.items()


class TopologyTests(unittest.TestCase):
    def test_bgp_peers_match_cables_and_frr(self) -> None:
        plan = yaml.safe_load((ROOT / "lab/plan.yaml").read_text())
        topology = yaml.safe_load((ROOT / "lab/fabric.clab.yml").read_text())["topology"]
        racks = {rack["name"]: rack for rack in plan["fabric"]["racks"]}
        links = {}
        for link in topology["links"]:
            a, b = link["endpoints"]
            self.assertNotIn(a, links)
            self.assertNotIn(b, links)
            links[a], links[b] = b, a

        self.assertTrue(plan["clusters"])
        for cluster in plan["clusters"]:
            name = cluster["name"]
            values = RELEASES / f"cilium/values/clusters/{name}.yaml"
            ipam = yaml.safe_load(values.read_text())["ipam"]["operator"]
            self.assertEqual(
                ipam["clusterPoolIPv4MaskSize"], plan["cilium"]["clusterPoolIPv4MaskSize"]
            )
            self.assertEqual(ipam["clusterPoolIPv4PodCIDRList"], [cluster["podCIDR"]])
            values = RELEASES / f"cilium-fabric/values/clusters/{name}.yaml"
            resources = yaml.safe_load(values.read_text())["resources"]
            specs = [r["spec"] for r in resources if r["kind"] == "CiliumBGPClusterConfig"]
            self.assertTrue(cluster["nodes"])
            for node in cluster["nodes"]:
                with self.subTest(cluster=name, node=node["name"]):
                    server = topology["nodes"][node["name"]]
                    self.assertEqual(server["group"], name)
                    config = yaml.safe_load((CONFIGS / node["name"] / "config.yaml").read_text())
                    labels = dict(label.split("=", 1) for label in config["node-label"])
                    selected = [s for s in specs if matches(s["nodeSelector"], labels)]
                    self.assertEqual(len(selected), 1)
                    instances = selected[0]["bgpInstances"]
                    self.assertEqual(len(instances), 1)
                    self.assertEqual(instances[0]["localASN"], cluster["asn"])
                    self.check_uplinks(
                        node, racks[node["rack"]], links, server["env"], instances[0]["peers"]
                    )

    def check_uplinks(self, node: dict, rack: dict, links: dict, env: dict, peers: list) -> None:
        expected_peers, expected_ports = [], set()
        for vrf, nic in (("private", "prv"), ("public", "pub")):
            key = nic.upper()
            if vrf == "public" and not node.get("edge"):
                self.assertNotIn("PUB_UPLINKS", env)
                continue
            subnet = ipaddress.ip_network(rack["segments"][vrf]["prefix"])
            self.assertEqual(env[f"{key}_ADDR"], str(subnet[node["host"]]))
            uplinks = []
            for index, tor in enumerate(rack["tors"]):
                gateway = str(subnet[index + 1])
                uplinks.append(f"{nic}{index}:{gateway}")
                endpoint = f"{node['name']}:{nic}{index}"
                expected_ports.add(endpoint)
                leaf, port = links[endpoint].split(":")
                self.assertEqual(leaf, tor["name"])
                expected_peers.append((f"{leaf}-{vrf}", gateway, tor["asn"], vrf))

                init = (CONFIGS / leaf / "init.sh").read_text().splitlines()
                self.assertIn(f"ip link set {port} master seg-{vrf}", init)
                self.assertIn(f"ip addr add {gateway}/{subnet.prefixlen} dev seg-{vrf}", init)
                frr = (CONFIGS / leaf / "frr.conf").read_text()
                header = f"router bgp {tor['asn']} vrf {vrf}\n"
                self.assertIn(header, frr)
                section = frr.split(header, 1)[1].split("\nexit\n", 1)[0]
                self.assertIn(
                    f"bgp listen range {subnet} peer-group SERVERS-{vrf.upper()}", section
                )
            self.assertCountEqual(env[f"{key}_UPLINKS"].split(), uplinks)

        actual_ports = {p for p in links if p.startswith(f"{node['name']}:")}
        self.assertEqual(actual_ports, expected_ports)
        self.assertCountEqual(
            [
                (p["name"], p["peerAddress"], p["peerASN"], p["peerConfigRef"]["name"])
                for p in peers
            ],
            expected_peers,
        )
