#!/usr/bin/env python3
"""Render the lab and bootstrap artifacts from lab/plan.yaml.

plan.yaml is the single source of truth for addressing, ASNs and cabling.
Everything this script writes is committed so it can be read and reviewed,
but it must never be edited by hand: change the plan and re-run `just lab gen`.
"""

from __future__ import annotations

import argparse
import copy
import ipaddress
import sys
from pathlib import Path
from typing import Any

import yaml
from jinja2 import Environment, FileSystemLoader, StrictUndefined

LAB_DIR = Path(__file__).resolve().parent
ROOT = LAB_DIR.parent
TEMPLATES = LAB_DIR / "templates"

# Server-facing port numbering on a leaf: eth1N for the first VRF, eth2N for
# the second, ... Spine uplinks use eth1..ethS, so N starts at 1 and the two
# ranges never collide for up to 9 attachments per VRF and leaf.
PORT_BLOCK = {0: "1", 1: "2", 2: "3"}


class PlanError(ValueError):
    pass


def _host_address(network: str, host: int) -> str:
    net = ipaddress.ip_network(network)
    addr = net.network_address + host
    if addr not in net or addr in (net.network_address, net.broadcast_address):
        raise PlanError(f"host .{host} is outside {network}")
    return f"{addr}/{net.prefixlen}"


def build_model(plan: dict[str, Any]) -> dict[str, Any]:
    plan = copy.deepcopy(plan)
    fabric = plan["fabric"]
    vrfs = fabric["vrfs"]
    vrf_index = {v["name"]: i for i, v in enumerate(vrfs)}
    spines = fabric["spines"]
    leaves = fabric["leaves"]
    leaf_by_name = {leaf["name"]: leaf for leaf in leaves}
    links: list[dict[str, Any]] = []

    for spine in spines:
        spine["role"] = "spine"
        spine["fabricPorts"] = []
        spine["serverFacing"] = False

    for i, leaf in enumerate(leaves, start=1):
        leaf["role"] = "leaf"
        leaf["fabricPorts"] = []
        leaf["serverFacing"] = False
        for j, spine in enumerate(spines, start=1):
            leaf_port, spine_port = f"eth{j}", f"eth{i}"
            leaf["fabricPorts"].append(leaf_port)
            spine["fabricPorts"].append(spine_port)
            links.append(
                {
                    "a": f"{leaf['name']}:{leaf_port}",
                    "b": f"{spine['name']}:{spine_port}",
                    "mtu": fabric["fabricMtu"],
                }
            )
        for vrf in vrfs:
            seg = leaf["segments"][vrf["name"]]
            gw = ipaddress.ip_interface(seg["gateway"])
            seg["network"] = str(gw.network)
            seg["address"] = str(gw.ip)
            seg["ports"] = []
            seg["bgp"] = False  # True once a Kubernetes node peers on this segment

    def attach(leaf_name: str, vrf: str, owner: str, owner_port: str, host: int) -> dict[str, str]:
        if leaf_name not in leaf_by_name:
            raise PlanError(f"{owner}: unknown leaf {leaf_name}")
        leaf = leaf_by_name[leaf_name]
        seg = leaf["segments"][vrf]
        port = f"eth{PORT_BLOCK[vrf_index[vrf]]}{len(seg['ports']) + 1}"
        seg["ports"].append(port)
        links.append(
            {
                "a": f"{owner}:{owner_port}",
                "b": f"{leaf_name}:{port}",
                "mtu": fabric["hostMtu"],
            }
        )
        address = _host_address(seg["network"], host)
        if address.split("/")[0] == seg["address"]:
            raise PlanError(f"{owner}: address collides with {leaf_name} gateway")
        return {"address": address, "gateway": seg["address"], "leafPort": port}

    native = ipaddress.ip_network(plan["mesh"]["nativeRoutingCIDR"])
    k8s_nodes: list[dict[str, Any]] = []
    seen_ids: set[int] = set()
    for cluster in plan["clusters"]:
        if not 1 <= cluster["id"] <= 255 or cluster["id"] in seen_ids:
            raise PlanError(f"{cluster['name']}: cluster id must be unique and within 1..255")
        seen_ids.add(cluster["id"])
        if not ipaddress.ip_network(cluster["podCIDR"]).subnet_of(native):
            raise PlanError(f"{cluster['name']}: podCIDR outside mesh.nativeRoutingCIDR")

        # workload clusters join the ClusterMesh; a management cluster does not
        cluster.setdefault("role", "workload")
        cluster.setdefault("mesh", cluster["role"] == "workload")
        if cluster["mesh"] and "clustermeshIP" not in cluster:
            raise PlanError(f"{cluster['name']}: mesh clusters need clustermeshIP")

        racks: dict[str, dict[str, Any]] = {}
        servers = [n for n in cluster["nodes"] if n["role"] == "server"]
        if len(servers) != 1:
            raise PlanError(f"{cluster['name']}: exactly one server node is supported")
        for node in cluster["nodes"]:
            node["cluster"] = cluster["name"]
            leaf = leaf_by_name[node["leaf"]]
            leaf["serverFacing"] = True
            node["rack"] = leaf["rack"]
            # Only edge nodes get a north-south NIC (pub0); everything else is
            # private-only, which keeps the public attack surface to a few nodes.
            node["edge"] = bool(node.get("edge", False))
            if node["edge"]:
                node["public"] = attach(node["leaf"], "public", node["name"], "pub0", node["host"])
                leaf["segments"]["public"]["bgp"] = True
            else:
                node["public"] = None
            node["private"] = attach(node["leaf"], "private", node["name"], "prv0", node["host"])
            leaf["segments"]["private"]["bgp"] = True
            rack = racks.setdefault(
                leaf["rack"],
                {
                    "name": leaf["rack"],
                    "leaf": leaf["name"],
                    "leafASN": leaf["asn"],
                    "publicPeer": leaf["segments"]["public"]["address"],
                    "privatePeer": leaf["segments"]["private"]["address"],
                    "hasEdge": False,
                    "hasCore": False,
                },
            )
            rack["hasEdge" if node["edge"] else "hasCore"] = True
            k8s_nodes.append(node)
        edge_nodes = [n for n in cluster["nodes"] if n["edge"]]
        cluster["hasPublic"] = bool(edge_nodes)
        if cluster["hasPublic"] and "public" not in cluster["lbPools"]:
            raise PlanError(f"{cluster['name']}: edge nodes need lbPools.public")
        if "edge" in cluster.get("gatewayIPs", {}):
            # One edge node, or edge nodes in one rack, turn a node or rack
            # failure into a full north-south outage.
            if len(edge_nodes) < 2 or len({n["rack"] for n in edge_nodes}) < 2:
                raise PlanError(f"{cluster['name']}: a public Gateway needs >= 2 edge nodes in >= 2 racks")
        server = servers[0]
        cluster["apiServerHost"] = server["private"]["address"].split("/")[0]
        cluster["apiServerMgmt"] = server["mgmt"]
        cluster["clusterDNS"] = str(ipaddress.ip_network(cluster["serviceCIDR"]).network_address + 10)
        cluster["server"] = server["name"]
        cluster["racks"] = list(racks.values())
        cluster["versions"] = {**plan["versions"], **cluster.get("versions", {})}
        cluster["kubeContext"] = f"{plan['lab']['name']}-{cluster['name']}"

    hub = plan["gitops"]["hub"]
    if hub not in {c["name"] for c in plan["clusters"]}:
        raise PlanError(f"gitops.hub {hub} is not a cluster")
    if plan["clusters"][0]["name"] != hub:
        raise PlanError("list the gitops hub first in clusters (it is bootstrapped first)")
    for cluster in plan["clusters"]:
        cluster["isHub"] = cluster["name"] == hub
        cluster["argoServer"] = (
            "https://kubernetes.default.svc" if cluster["isHub"] else f"https://{cluster['apiServerHost']}:6443"
        )
        cluster["meshPeers"] = [
            {"name": other["name"], "ip": other["clustermeshIP"]}
            for other in plan["clusters"]
            if cluster["mesh"] and other["mesh"] and other["name"] != cluster["name"]
        ]
        # Platform overlays: "all" everywhere, "mesh" on workload clusters
        cluster["overlays"] = ["all", "mesh"] if cluster["mesh"] else ["all"]
        for node in cluster["nodes"]:
            node["serverURL"] = f"https://{cluster['apiServerHost']}:6443"

    hosts: list[dict[str, Any]] = []
    for host in plan.get("hosts", []):
        host["link"] = attach(host["leaf"], host["vrf"], host["name"], "eth1", host["host"])
        hosts.append(host)

    for leaf in leaves:
        leaf["serverFacing"] = any(leaf["segments"][v["name"]]["bgp"] for v in vrfs)
        leaf["allPorts"] = leaf["fabricPorts"] + [
            p for vrf in vrfs for p in leaf["segments"][vrf["name"]]["ports"]
        ]
    for spine in spines:
        spine["allPorts"] = spine["fabricPorts"]

    return {
        "plan": plan,
        "lab": plan["lab"],
        "images": plan["images"],
        "fabric": fabric,
        "vrfs": vrfs,
        "spines": spines,
        "leaves": leaves,
        "routers": spines + leaves,
        "clusters": plan["clusters"],
        "k8sNodes": k8s_nodes,
        "hosts": hosts,
        "links": links,
        "serverRoutes": plan["serverRoutes"],
        "mesh": plan["mesh"],
        "gitops": plan["gitops"],
        "cilium": plan["cilium"],
    }


def render(model: dict[str, Any], check: bool) -> int:
    env = Environment(
        loader=FileSystemLoader(TEMPLATES),
        undefined=StrictUndefined,
        trim_blocks=True,
        lstrip_blocks=True,
        keep_trailing_newline=True,
    )
    outputs: dict[Path, str] = {
        LAB_DIR / "fabric.clab.yml": env.get_template("fabric.clab.yml.j2").render(**model),
    }
    for router in model["routers"]:
        tmpl = "frr-spine.conf.j2" if router["role"] == "spine" else "frr-leaf.conf.j2"
        outputs[LAB_DIR / "configs" / router["name"] / "frr.conf"] = env.get_template(tmpl).render(
            r=router, **model
        )
        outputs[LAB_DIR / "configs" / router["name"] / "init.sh"] = env.get_template(
            "router-init.sh.j2"
        ).render(r=router, **model)
    for node in model["k8sNodes"]:
        outputs[LAB_DIR / "configs" / node["name"] / "config.yaml"] = env.get_template(
            "k3s-config.yaml.j2"
        ).render(n=node, **model)
    per_cluster = {
        "cluster-env.yaml.j2": "bootstrap/bases/envs/{c}.yaml",
        "cilium-values.yaml.j2": "bootstrap/releases/cilium/values/clusters/{c}.yaml",
        "cilium-fabric-values.yaml.j2": "bootstrap/releases/cilium-fabric/values/clusters/{c}.yaml",
        "argo-network-apps.yaml.j2": "platform/stacks/00-core/overlays/{c}/network.yaml",
    }
    for cluster in model["clusters"]:
        for tmpl, dest in per_cluster.items():
            outputs[ROOT / dest.format(c=cluster["name"])] = env.get_template(tmpl).render(
                c=cluster, **model
            )

    outputs[ROOT / "platform" / "gitops" / "clusters.yaml"] = env.get_template(
        "gitops-clusters.yaml.j2"
    ).render(**model)
    outputs[ROOT / "platform" / "apps-lab.yaml"] = env.get_template("apps-root.yaml.j2").render(**model)
    outputs[ROOT / "bootstrap" / "bases" / "envs.yaml.gotmpl"] = env.get_template(
        "helmfile-envs.yaml.gotmpl.j2"
    ).render(**model)

    stale = []
    for path, content in outputs.items():
        current = path.read_text() if path.exists() else None
        if current == content:
            continue
        stale.append(path)
        if not check:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content)
            if path.suffix == ".sh":
                path.chmod(0o755)
    for path in stale:
        print(f"{'stale' if check else 'wrote'}: {path.relative_to(ROOT)}")
    if check and stale:
        print("generated files are out of date; run `just lab gen`", file=sys.stderr)
        return 1
    if not stale:
        print("generated files are up to date")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="fail if generated files are stale")
    args = parser.parse_args()
    plan = yaml.safe_load((LAB_DIR / "plan.yaml").read_text())
    try:
        model = build_model(plan)
    except PlanError as err:
        print(f"plan error: {err}", file=sys.stderr)
        return 2
    return render(model, args.check)


if __name__ == "__main__":
    sys.exit(main())
