"""Observe ToR isolation and recovery without changing network state."""

from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "lab"))
from gen import build_model  # noqa: E402


def read(container: str, *cmd: str) -> Any:
    return json.loads(subprocess.check_output(["docker", "exec", container, *cmd], timeout=3))


def check_leaf(
    leaf: dict, nodes: list[dict], state: dict, isolated: bool, *, servers_down: bool = False
) -> None:
    """Require the planned split on the target and a healthy alternate path."""
    name = leaf["name"]
    fabric = set(leaf["fabricPorts"])
    servers = {p for seg in leaf["segments"].values() for p in seg["ports"]}
    if not fabric or not servers or fabric & servers or "eth0" in fabric:
        raise ValueError(f"{name}: invalid upstream port set")
    for port in fabric | servers:
        flags = state["flags"][port]
        expected_up = not servers_down if port in servers else not isolated
        if ("UP" in flags) != expected_up or ("LOWER_UP" in flags) != expected_up:
            raise ValueError(f"{name}:{port} unexpected admin or carrier state")
    if state["router_id"] != leaf["loopback"]:
        raise ValueError(f"{name}: live router ID differs from plan")
    for family in ("ipv4Unicast", "l2VpnEvpn"):
        peers = state["sessions"]["default"][family]
        up = {p for p, s in peers.items() if s == "Established"}
        if up != (set() if isolated else fabric):
            raise ValueError(f"{name}: unexpected {family} peers {peers}")
    for vrf in ("private", "public"):
        expected = set() if servers_down else {n[vrf]["ip"] for n in nodes if n.get(vrf)}
        peers = state["sessions"].get(vrf, {}).get("ipv4Unicast", {})
        if {p for p, s in peers.items() if s == "Established"} != expected:
            raise ValueError(f"{name}: unexpected {vrf} server peers {peers}")
        if bool(state["return_routes"][vrf]) != (not isolated):
            raise ValueError(f"{name}: unexpected {vrf} return route")


def leaf_state(container: str, destinations: dict[str, str]) -> dict:
    bgp = read(container, "vtysh", "-c", "show bgp vrf all summary json")
    routes = {}
    for vrf, ip in destinations.items():
        table = read(container, "vtysh", "-c", f"show ip route vrf {vrf} {ip} json")
        routes[vrf] = sorted(
            {
                nh["ip"]
                for paths in table.values()
                for route in paths
                if route.get("installed")
                for nh in route["nexthops"]
                if nh.get("fib") and "ip" in nh
            }
        )
    return {
        "flags": {
            p["ifname"]: p["flags"]
            for p in read(container, "ip", "-j", "-br", "link")
            if p["ifname"].startswith("eth")
        },
        "router_id": bgp["default"]["ipv4Unicast"]["routerId"],
        "sessions": {
            vrf: {
                family: {p: data["state"] for p, data in summary.get("peers", {}).items()}
                for family, summary in families.items()
            }
            for vrf, families in bgp.items()
        },
        "return_routes": routes,
    }


def node_state(container: str, ops: str, api: str) -> dict:
    # Sample the kernel's reply-path choices independently of the real HTTP requests.
    paths = subprocess.check_output(
        [
            "docker",
            "exec",
            container,
            "sh",
            "-ec",
            """
        for port in $(seq 40000 40031); do
          ip -j route get "$1" from "$2" ipproto tcp sport 6443 dport "$port"
        done""",
            "sh",
            ops,
            api,
        ],
        text=True,
        timeout=3,
    )
    choices = [json.loads(line)[0]["gateway"] for line in paths.splitlines()]
    if len(choices) != 32:
        raise ValueError("incomplete API reply-path lookups")
    return {
        "neighbors": {
            n["dst"]: n["state"]
            for n in read(container, "ip", "-j", "neigh")
            if n["dev"].startswith("prv")
        },
        "multipath": [r for r in read(container, "ip", "-j", "route") if "nexthops" in r],
        "api_reply_gateways": choices,
    }


def wait_for_fabric(
    directory: Path, container: str, leaf: dict, nodes: list[dict], destinations: dict[str, str]
) -> None:
    """Keep servers off this next hop until both VRFs can return probe traffic."""
    deadline = time.monotonic() + 10
    with (directory / "tor-recovery.jsonl").open("w") as stream:
        while True:
            state = leaf_state(container, destinations)
            print(json.dumps({"time": time.monotonic(), **state}), file=stream, flush=True)
            try:
                check_leaf(leaf, nodes, state, isolated=False, servers_down=True)
            except ValueError:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(0.2)
            else:
                print(f"       {leaf['name']}: underlay, EVPN and both return routes ready")
                return


def snapshot(directory: Path, phase: str, target: str, ports: list[str]) -> None:
    model = build_model(yaml.safe_load((ROOT / "lab/plan.yaml").read_text()))
    cluster = next(c for c in model["clusters"] if c["mesh"])
    server = next(n for n in cluster["nodes"] if n["role"] == "server")
    leaves = [leaf for leaf in model["leaves"] if leaf["rack"] == server["rack"]]
    if len(leaves) != 2 or leaves[0]["name"] != target or leaves[0]["fabricPorts"] != ports:
        raise ValueError("expected only the spine ports on the first ToR of the API rack")
    nodes = [n for n in model["k8sNodes"] if n["rack"] == server["rack"]]
    hosts = {h["name"]: h["link"]["hostIP"] for h in model["hosts"]}
    destinations = {"private": hosts["ops"], "public": hosts["client"]}
    prefix = f"clab-{model['lab']['name']}-"
    if phase == "fabric-ready":
        wait_for_fabric(directory, prefix + target, leaves[0], nodes, destinations)
        return
    states = {leaf["name"]: leaf_state(prefix + leaf["name"], destinations) for leaf in leaves}
    node = node_state(prefix + server["name"], hosts["ops"], cluster["apiServerHost"])
    record = {
        "time": time.monotonic(),
        "phase": phase,
        "target": target,
        "ports": ports,
        "destinations": destinations,
        "leaves": states,
        "server": server["name"],
        "node": node,
    }
    (directory / f"{phase}.json").write_text(json.dumps(record, indent=2) + "\n")
    for leaf in leaves:
        cut = phase == "isolated" and leaf["name"] == target
        check_leaf(leaf, nodes, states[leaf["name"]], cut)
    print(
        f"       {phase}: {target} and {leaves[1]['name']} match expected link, BGP and VRF state"
    )


if __name__ == "__main__":
    directory, phase, target, *ports = sys.argv[1:]
    snapshot(Path(directory), phase, target, ports)
