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

# Server uplink names per VRF: one per ToR of the rack, numbered from 0.
NIC_PREFIX = {"public": "pub", "private": "prv"}


class PlanError(ValueError):
    pass


def network(value: str, field: str) -> ipaddress.IPv4Network:
    try:
        return ipaddress.IPv4Network(value)
    except ValueError as exc:
        raise PlanError(f"{field}: {exc}") from exc


def usable_ip(value: str, pool: ipaddress.IPv4Network, field: str) -> ipaddress.IPv4Address:
    try:
        ip = ipaddress.IPv4Address(value)
    except ValueError as exc:
        raise PlanError(f"{field}: {exc}") from exc
    if ip not in pool or ip in (pool.network_address, pool.broadcast_address):
        raise PlanError(f"{field}: {ip} is not a usable address in {pool}")
    return ip


def validate_inventory(plan: dict[str, Any]) -> None:
    """Names become file paths and container keys. All devices share one management bridge."""
    fabric = plan["fabric"]
    mgmt = network(plan["lab"]["mgmt"]["ipv4Subnet"], "lab.mgmt.ipv4Subnet")
    devices = [*fabric["spines"], *plan.get("hosts", []), plan["gitops"]["server"]]

    def router_asn(router: dict[str, Any]) -> int:
        asn = router.get("asn")
        if type(asn) is not int or not 1 <= asn < 2**32:
            raise PlanError(f"{router['name']}: expected an integer ASN within 1..4294967295")
        return asn

    # Spines may share an ASN. Each ToR needs its own.
    asns = {router_asn(s): s["name"] for s in fabric["spines"]}
    for kind, entries in (("cluster", plan["clusters"]), ("rack", fabric["racks"])):
        names: set[str] = set()
        for entry in entries:
            name = entry["name"]
            if name in names:
                raise PlanError(f"duplicate {kind} name: {name}")
            names.add(name)
    for rack in fabric["racks"]:
        for tor in rack["tors"]:
            asn = router_asn(tor)
            if asn in asns:
                raise PlanError(f"{tor['name']}: ToR ASN {asn} already used by {asns[asn]}")
            asns[asn] = tor["name"]
            devices.append(tor)
    for cluster in plan["clusters"]:
        router_asn(cluster)
        devices.extend(cluster["nodes"])

    names = set()
    addresses: dict[ipaddress.IPv4Address, str] = {}
    for device in devices:
        name = device["name"]
        if name in names:
            raise PlanError(f"duplicate device name: {name}")
        names.add(name)
        ip = usable_ip(device["mgmt"], mgmt, f"{name}.mgmt")
        if ip in addresses:
            raise PlanError(f"{name}: management IP {ip} already used by {addresses[ip]}")
        addresses[ip] = name


def validate_allocations(plan: dict[str, Any]) -> None:
    native = network(plan["mesh"]["nativeRoutingCIDR"], "mesh.nativeRoutingCIDR")
    mask = plan["cilium"].get("clusterPoolIPv4MaskSize")
    if type(mask) is not int or not 1 <= mask <= 32:
        raise PlanError("cilium.clusterPoolIPv4MaskSize must be an integer within 1..32")

    # Every advertised allocation must be disjoint, including nested prefixes.
    allocated: dict[ipaddress.IPv4Network, str] = {}

    def reserve(value: str, field: str) -> ipaddress.IPv4Network:
        net = network(value, field)
        for other, owner in allocated.items():
            if net.overlaps(other):
                raise PlanError(f"{field} {net} overlaps {owner} {other}")
        allocated[net] = field
        return net

    for rack in plan["fabric"]["racks"]:
        for vrf, seg in rack["segments"].items():
            for key in ("prefix", "nodeIPs"):
                if key in seg:
                    reserve(seg[key], f"{rack['name']}.{vrf}.{key}")

    for c in plan["clusters"]:
        name = c["name"]
        pod = reserve(c["podCIDR"], f"{name}.podCIDR")
        if not pod.subnet_of(native):
            raise PlanError(f"{name}: podCIDR outside mesh.nativeRoutingCIDR")
        if mask < pod.prefixlen or 2 ** (mask - pod.prefixlen) < len(c["nodes"]):
            raise PlanError(f"{name}: podCIDR {pod} cannot supply a /{mask} per node")

        pools = {
            key: reserve(value, f"{name}.lbPools.{key}") for key, value in c["lbPools"].items()
        }
        if "internal" not in pools:
            raise PlanError(f"{name}: missing lbPools.internal")
        if not pools["internal"].subnet_of(native):
            raise PlanError(f"{name}: lbPools.internal outside mesh.nativeRoutingCIDR")

        # LB IPAM excludes the first and last IP in each pool.
        fixed = [
            (f"gatewayIPs.{key}", "public" if key == "edge" else "internal", ip)
            for key, ip in c.get("gatewayIPs", {}).items()
        ]
        if "clustermeshIP" in c:
            fixed.append(("clustermeshIP", "internal", c["clustermeshIP"]))
        if name == plan["gitops"]["hub"]:
            fixed.append(("gitops.metricsIP", "internal", plan["gitops"]["metricsIP"]))
        used: dict[ipaddress.IPv4Address, str] = {}
        for key, pool, value in fixed:
            if pool not in pools:
                raise PlanError(f"{name}.{key}: missing lbPools.{pool}")
            ip = usable_ip(value, pools[pool], f"{name}.{key}")
            if ip in used:
                raise PlanError(f"{name}.{key}: {ip} already used by {used[ip]}")
            used[ip] = key


def validate_advertisements(model: dict[str, Any]) -> None:
    """Check coverage at the advertised length, after expanding rack-local filters."""
    mask = model["cilium"]["clusterPoolIPv4MaskSize"]
    for leaf in model["leaves"]:
        for vrf, segment in leaf["segments"].items():
            if not segment["bgp"]:
                continue
            field = f"{leaf['name']}: serverPrefixFilter.{vrf}"
            rules = []
            for rule in leaf["serverPrefixFilter"].get(vrf, []):
                prefix = network(rule["prefix"], field)
                ge, le = rule.get("ge"), rule.get("le")
                if not (type(ge) is int and type(le) is int and prefix.prefixlen < ge <= le <= 32):
                    raise PlanError(f"{field}: invalid ge/le for {prefix}: {ge}/{le}")
                rules.append((prefix, ge, le))

            # Two complementary rules may cover the same pool. Avoid enumerating /32s.
            coverage = {
                length: list(
                    ipaddress.collapse_addresses(net for net, ge, le in rules if ge <= length <= le)
                )
                for length in {mask, 32}
            }
            for c in model["clusters"]:
                nodes = [n for n in c["nodes"] if n["rack"] == leaf["rack"] and n[vrf]]
                if not nodes:
                    continue
                if vrf == "private":
                    routes = [(c["podCIDR"], mask), (c["lbPools"]["internal"], 32)]
                    routes.extend((n["private"]["nodeIP"], 32) for n in nodes)
                else:
                    routes = [(c["lbPools"]["public"], 32)]
                for value, length in routes:
                    net = network(value, c["name"])
                    if not any(net.subnet_of(allowed) for allowed in coverage[length]):
                        raise PlanError(
                            f"{field} does not cover {c['name']} {net} advertised as /{length}"
                        )


def build_model(plan: dict[str, Any]) -> dict[str, Any]:
    validate_inventory(plan)
    validate_allocations(plan)
    plan = copy.deepcopy(plan)
    fabric = plan["fabric"]
    vrfs = fabric["vrfs"]
    vrf_index = {v["name"]: i for i, v in enumerate(vrfs)}
    spines = fabric["spines"]
    racks = fabric["racks"]
    rack_by_name = {rack["name"]: rack for rack in racks}
    links: list[dict[str, Any]] = []

    for spine in spines:
        spine["role"] = "spine"
        spine["fabricPorts"] = []
        spine["serverFacing"] = False

    # Leaves are the ToRs of every rack, in plan order. ToR n of a rack owns
    # address .n in each rack segment.
    leaves: list[dict[str, Any]] = []
    for rack in racks:
        if not rack["tors"]:
            raise PlanError(f"{rack['name']}: a rack needs at least one ToR")
        rack["usedHosts"] = set()
        for index, leaf in enumerate(rack["tors"], start=1):
            leaf["rack"] = rack["name"]
            leaf["segments"] = {}
            for vrf in vrfs:
                if vrf["name"] not in rack["segments"]:
                    raise PlanError(f"{rack['name']}: missing segment for VRF {vrf['name']}")
                rseg = rack["segments"][vrf["name"]]
                net = ipaddress.ip_network(rseg["prefix"])
                address = net.network_address + index
                seg = {
                    "network": str(net),
                    "address": str(address),
                    "gateway": f"{address}/{net.prefixlen}",
                    "advertise": rseg["advertise"],
                    "nodeIPs": None,
                    "ports": [],
                    "bgp": False,  # True once a Kubernetes node peers on this segment
                }
                if "nodeIPs" in rseg:
                    nodes = ipaddress.ip_network(rseg["nodeIPs"])
                    seg["nodeIPs"] = {
                        "network": str(nodes),
                        "address": str(nodes.network_address + index),
                        "gateway": f"{nodes.network_address + index}/{nodes.prefixlen}",
                    }
                leaf["segments"][vrf["name"]] = seg
            leaves.append(leaf)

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
        # `rack` in the server prefix filter is this leaf's own rack node IPs
        leaf["serverPrefixFilter"] = {}
        for vrf, filters in fabric["serverPrefixFilter"].items():
            rules = []
            for f in filters:
                if f["prefix"] == "rack":
                    if not leaf["segments"][vrf]["nodeIPs"]:
                        raise PlanError(f"{leaf['name']}: `rack` in serverPrefixFilter.{vrf} needs nodeIPs")
                    f = {**f, "prefix": leaf["segments"][vrf]["nodeIPs"]["network"]}
                rules.append(f)
            leaf["serverPrefixFilter"][vrf] = rules

    def attach(rack_name: str, vrf: str, owner: str, nics: list[str], host: int) -> dict[str, Any]:
        """Cable `owner` to every ToR of its rack: nics[n] goes to ToR n.

        Returns the link address (`ip`, on every uplink), the node IP from the
        rack's nodeIPs (`nodeIP`, None without) and one uplink per ToR.
        """
        if rack_name not in rack_by_name:
            raise PlanError(f"{owner}: unknown rack {rack_name}")
        rack = rack_by_name[rack_name]
        tors = rack["tors"]
        if host <= len(tors):
            raise PlanError(f"{owner}: host .{host} collides with a ToR address in {rack_name}")
        if (vrf, host) in rack["usedHosts"]:
            raise PlanError(f"{owner}: host .{host} is already used in {rack_name}/{vrf}")
        rack["usedHosts"].add((vrf, host))
        net = ipaddress.ip_network(tors[0]["segments"][vrf]["network"])
        address = net.network_address + host
        if address not in net or address in (net.network_address, net.broadcast_address):
            raise PlanError(f"{owner}: host .{host} is outside {net}")
        node_ip = None
        if tors[0]["segments"][vrf]["nodeIPs"]:
            nodes = ipaddress.ip_network(tors[0]["segments"][vrf]["nodeIPs"]["network"])
            node_ip = nodes.network_address + host
            if node_ip in (nodes.network_address, nodes.broadcast_address) or node_ip not in nodes:
                raise PlanError(f"{owner}: host .{host} is outside {nodes}")
        uplinks = []
        for leaf, nic in zip(tors, nics, strict=True):
            seg = leaf["segments"][vrf]
            port = f"eth{PORT_BLOCK[vrf_index[vrf]]}{len(seg['ports']) + 1}"
            seg["ports"].append(port)
            links.append({"a": f"{owner}:{nic}", "b": f"{leaf['name']}:{port}", "mtu": fabric["hostMtu"]})
            uplinks.append(
                {
                    "nic": nic,
                    "leaf": leaf["name"],
                    "leafPort": port,
                    "gateway": seg["address"],
                    # hosts without BGP sit in nodeIPs and use the ToR address there
                    "hostGateway": seg["nodeIPs"]["address"] if seg["nodeIPs"] else seg["address"],
                }
            )
        return {
            "ip": str(address),
            "nodeIP": str(node_ip) if node_ip else None,
            "hostIP": str(node_ip or address),
            "uplinks": uplinks,
        }

    k8s_nodes: list[dict[str, Any]] = []
    seen_ids: set[int] = set()
    for cluster in plan["clusters"]:
        if not 1 <= cluster["id"] <= 255 or cluster["id"] in seen_ids:
            raise PlanError(f"{cluster['name']}: cluster id must be unique and within 1..255")
        seen_ids.add(cluster["id"])

        # workload clusters join the ClusterMesh; a management cluster does not
        cluster.setdefault("role", "workload")
        cluster.setdefault("mesh", cluster["role"] == "workload")
        if cluster["mesh"] and "clustermeshIP" not in cluster:
            raise PlanError(f"{cluster['name']}: mesh clusters need clustermeshIP")
        if "clustermeshCacheTTLSeconds" in cluster:
            ttl = cluster["clustermeshCacheTTLSeconds"]
            if not cluster["mesh"] or type(ttl) is not int or ttl < 0:
                raise PlanError(
                    f"{cluster['name']}: clustermeshCacheTTLSeconds requires a mesh member "
                    "and a non-negative integer"
                )

        racks_of_cluster: dict[str, dict[str, Any]] = {}
        servers = [n for n in cluster["nodes"] if n["role"] == "server"]
        if len(servers) != 1:
            raise PlanError(f"{cluster['name']}: exactly one server node is supported")
        for node in cluster["nodes"]:
            node["cluster"] = cluster["name"]
            rack_name = node["rack"]
            if rack_name not in rack_by_name:
                raise PlanError(f"{node['name']}: unknown rack {rack_name}")
            tors = rack_by_name[rack_name]["tors"]
            for tor in tors:
                if cluster["asn"] == tor["asn"]:
                    raise PlanError(f"{cluster['name']}: local ASN matches ToR {tor['name']}")
            nics = {vrf: [f"{prefix}{i}" for i in range(len(tors))] for vrf, prefix in NIC_PREFIX.items()}
            # Only edge nodes get north-south uplinks; everything else is
            # private-only, which keeps the public attack surface to a few nodes.
            node["edge"] = bool(node.get("edge", False))
            if node["edge"]:
                node["public"] = attach(rack_name, "public", node["name"], nics["public"], node["host"])
                for leaf in tors:
                    leaf["segments"]["public"]["bgp"] = True
            else:
                node["public"] = None
            node["private"] = attach(rack_name, "private", node["name"], nics["private"], node["host"])
            if not node["private"]["nodeIP"]:
                raise PlanError(f"{node['name']}: rack {rack_name} has no private nodeIPs")
            for leaf in tors:
                leaf["segments"]["private"]["bgp"] = True
            rack = racks_of_cluster.setdefault(
                rack_name,
                {
                    "name": rack_name,
                    "tors": [
                        {
                            "name": leaf["name"],
                            "asn": leaf["asn"],
                            "public": leaf["segments"]["public"]["address"],
                            "private": leaf["segments"]["private"]["address"],
                        }
                        for leaf in tors
                    ],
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
        cluster["apiServerHost"] = server["private"]["nodeIP"]
        cluster["apiServerMgmt"] = server["mgmt"]
        cluster["clusterDNS"] = str(ipaddress.ip_network(cluster["serviceCIDR"]).network_address + 10)
        cluster["server"] = server["name"]
        cluster["racks"] = list(racks_of_cluster.values())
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
        tors = rack_by_name[host["rack"]]["tors"] if host["rack"] in rack_by_name else []
        nics = [f"eth{i + 1}" for i in range(len(tors))]
        host["link"] = attach(host["rack"], host["vrf"], host["name"], nics, host["host"])
        hosts.append(host)

    for leaf in leaves:
        leaf["serverFacing"] = any(leaf["segments"][v["name"]]["bgp"] for v in vrfs)
        leaf["allPorts"] = leaf["fabricPorts"] + [
            p for vrf in vrfs for p in leaf["segments"][vrf["name"]]["ports"]
        ]
    for spine in spines:
        spine["allPorts"] = spine["fabricPorts"]

    model = {
        "plan": plan,
        "lab": plan["lab"],
        "images": plan["images"],
        "fabric": fabric,
        "vrfs": vrfs,
        "spines": spines,
        "racks": racks,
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
    validate_advertisements(model)
    return model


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
