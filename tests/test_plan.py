"""Reject inconsistent plans before the generator can write any artifacts."""

import copy
import io
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest.mock import patch

import yaml

from lab import gen

PLAN = yaml.safe_load((gen.LAB_DIR / "plan.yaml").read_text())


class PlanTests(unittest.TestCase):
    def setUp(self) -> None:
        self.plan = copy.deepcopy(PLAN)
        clusters = {c["name"]: c for c in self.plan["clusters"]}
        self.hub, self.c1, self.c2 = clusters["c0"], clusters["c1"], clusters["c2"]
        self.fabric = self.plan["fabric"]
        self.filters = self.fabric["serverPrefixFilter"]

    def reject(self, message: str) -> None:
        with self.assertRaisesRegex(gen.PlanError, message):
            gen.build_model(self.plan)

    def test_valid_plan_is_not_mutated(self) -> None:
        gen.build_model(self.plan)
        self.assertEqual(self.plan, PLAN)

    def test_cache_ttl_is_scoped_to_the_observer(self) -> None:
        self.c1["clustermeshCacheTTLSeconds"] = 30
        self.c2.pop("clustermeshCacheTTLSeconds", None)
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(gen, "ROOT", Path(tmp)),
            patch.object(gen, "LAB_DIR", Path(tmp) / "lab"),
            patch("builtins.print"),
        ):
            gen.render(gen.build_model(self.plan), check=False)
            values = Path(tmp) / "bootstrap/releases/cilium/values/clusters"
            for name, expected in (("c0", None), ("c1", "30s"), ("c2", None)):
                mesh = yaml.safe_load((values / f"{name}.yaml").read_text())["clustermesh"]
                self.assertEqual(mesh.get("cacheTTL"), expected)

    def test_cache_ttl_requires_mesh_and_nonnegative_integer(self) -> None:
        for bad in (-1, 0.5, True, "30s"):
            self.c1["clustermeshCacheTTLSeconds"] = bad
            self.reject("c1: clustermeshCacheTTLSeconds")
        self.c1["clustermeshCacheTTLSeconds"] = 0
        gen.build_model(self.plan)
        self.hub["clustermeshCacheTTLSeconds"] = 30
        self.reject("c0: clustermeshCacheTTLSeconds")

    def test_duplicate_cluster_name(self) -> None:
        self.c2["name"] = self.c1["name"]
        self.reject("duplicate cluster name")

    def test_duplicate_cluster_id(self) -> None:
        self.c2["id"] = self.c1["id"]
        self.reject("cluster id must be unique")

    def test_duplicate_device_across_roles(self) -> None:
        self.c2["nodes"][0]["name"] = self.plan["gitops"]["server"]["name"]
        self.reject("duplicate device name")

    def test_duplicate_host_on_same_segment(self) -> None:
        self.c1["nodes"][1]["host"] = self.c1["nodes"][0]["host"]
        self.reject("already used in rack1/private")

    def test_public_gateway_requires_redundancy(self) -> None:
        self.c2["nodes"][-1]["edge"] = False
        self.reject("a public Gateway needs")

    def test_management_bridge_is_shared(self) -> None:
        node = self.c1["nodes"][0]
        for owner in [
            self.fabric["spines"][0],
            self.fabric["racks"][1]["tors"][1],
            self.plan["hosts"][0],
            self.plan["gitops"]["server"],
            self.hub["nodes"][0],
        ]:
            with self.subTest(owner=owner["name"]):
                node["mgmt"] = owner["mgmt"]
                self.reject(f"management IP .* already used by {owner['name']}")

    def test_management_subnet(self) -> None:
        self.plan["gitops"]["server"]["mgmt"] = "192.168.201.30"
        self.reject("git.mgmt: .*not a usable address")

    def test_duplicate_tor_asn(self) -> None:
        a, b = self.fabric["racks"][0]["tors"]
        b["asn"] = a["asn"]
        self.reject("ToR ASN .* already used")
        b["asn"] = str(a["asn"])
        self.reject("integer ASN")

    def test_external_bgp_requires_distinct_asns(self) -> None:
        self.c1["asn"] = self.fabric["racks"][0]["tors"][0]["asn"]
        self.reject("local ASN matches ToR")

    def test_overlapping_pod_cidrs(self) -> None:
        for network in (self.c1["podCIDR"], "10.101.128.0/17"):
            with self.subTest(network=network):
                self.c2["podCIDR"] = network
                self.reject("c2.podCIDR .* overlaps c1.podCIDR")

    def test_overlapping_lb_pools(self) -> None:
        for pool in ("public", "internal"):
            with (
                self.subTest(pool=pool),
                patch.dict(self.c2["lbPools"], {pool: self.c1["lbPools"][pool]}),
            ):
                self.reject(f"c2.lbPools.{pool} .* overlaps c1.lbPools.{pool}")

    def test_fixed_addresses_must_be_usable_in_the_right_pool(self) -> None:
        for mapping, key, value in [
            (self.c1["gatewayIPs"], "edge", "198.19.2.10"),
            (self.c1["gatewayIPs"], "edge", "198.19.1.0"),
            (self.c1["gatewayIPs"], "ops", "10.90.1.255"),
            (self.c1, "clustermeshIP", "198.19.1.20"),
            (self.plan["gitops"], "metricsIP", "10.90.2.30"),
        ]:
            with self.subTest(key=key, value=value), patch.dict(mapping, {key: value}):
                self.reject(f"{key}: .*not a usable address")

    def test_duplicate_fixed_address(self) -> None:
        self.c1["gatewayIPs"]["ops"] = self.c1["clustermeshIP"]
        self.reject("clustermeshIP: .*already used")

    def test_pod_cidr_capacity(self) -> None:
        self.c2["podCIDR"] = "10.102.0.0/23"
        self.reject("cannot supply a /24 per node")

    def test_pod_cidr_outside_native_routing(self) -> None:
        self.c2["podCIDR"] = "10.180.0.0/16"
        self.reject("podCIDR outside mesh.nativeRoutingCIDR")

    def test_filter_must_cover_the_entire_pod_pool(self) -> None:
        self.c2["podCIDR"] = "10.110.0.0/16"
        self.reject("serverPrefixFilter.private does not cover c2 10.110.0.0/16")
        rules = self.filters["private"]
        rules.append({"prefix": "10.110.0.0/17", "ge": 24, "le": 24})
        self.reject("does not cover c2")
        rules.append({"prefix": "10.110.128.0/17", "ge": 24, "le": 24})
        gen.build_model(self.plan)

    def test_filter_must_allow_node_mask_and_host_routes(self) -> None:
        self.plan["cilium"]["clusterPoolIPv4MaskSize"] = 25
        self.reject("advertised as /25")
        self.filters["private"][1]["le"] = 25
        gen.build_model(self.plan)
        self.filters["public"][0].update(ge=31, le=31)
        self.reject("serverPrefixFilter.public .*advertised as /32")

    def test_missing_rack_filter(self) -> None:
        self.filters["private"].pop(0)
        self.reject("serverPrefixFilter.private .*advertised as /32")

    def test_invalid_filter_bounds(self) -> None:
        self.filters["private"][1]["le"] = 23
        self.reject("invalid ge/le")

    def test_both_cli_modes_reject_invalid_plan_before_rendering(self) -> None:
        self.c2["podCIDR"] = "10.110.0.0/16"
        with (
            patch.object(gen.yaml, "safe_load", return_value=self.plan),
            patch.object(gen, "render") as render,
        ):
            for args in ([], ["--check"]):
                with (
                    self.subTest(args=args),
                    patch("sys.argv", ["gen.py", *args]),
                    redirect_stderr(io.StringIO()) as errors,
                ):
                    self.assertEqual(gen.main(), 2)
                    self.assertIn("plan error:", errors.getvalue())
            render.assert_not_called()
