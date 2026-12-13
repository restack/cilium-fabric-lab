# IP and ASN Plan

[Docs](README.md) · [Plan source](../lab/plan.yaml) · [Node addresses](#nodes) · [Fixed IPs](#fixed-ips)

To trace a route, look up the destination in the fixed IP or node table,
then match the route's next hops to the [rack VTEPs](#racks-and-tors).
For example, `198.19.1.10` is the `c1` edge Gateway. With both edge
proxies ready, the border sees paths through both ToRs in racks 1 and 2.

## Validating changes

Run `just lab gen` after editing the plan. Both generation and `just lab check`
reject duplicate inventory names, management IPs and ToR ASNs, overlapping rack
and cluster allocations, and fixed LB addresses outside their usable pools.
A bad plan exits with code 2 before writing any files. Stale output alone
makes `just lab check` exit with code 1.

`cilium.clusterPoolIPv4MaskSize` sets the per-node PodCIDR length. Every
cluster needs enough subnets for all its nodes. The receiving ToRs must
accept every possible node subnet at that length and the node and LB routes
at `/32` in the correct VRF. When moving a pool, check both the address
range and the `ge` and `le` bounds in `fabric.serverPrefixFilter`.

## Address families

| Range | VRF / network | Use |
|-------|---------------|-----|
| `192.168.200.0/24` | management (docker bridge) | containerlab OOB, kubectl from the host |
| `10.255.0.0/24` | underlay | Router loopbacks / VTEPs |
| `10.80.<rack>.0/24` | private | Node IPs (Kubernetes InternalIP) on `node0` (+ `/32` on `prv0`/`prv1`), announced per node by Cilium; `.1` / `.2` = ToR a / b, advertised as a whole for bootstrap |
| `10.81.<rack>.0/24` | private | Rack link segment on `prv0` / `prv1`: BGP session source of each node (`.11+`), ToR a = `.1`, ToR b = `.2`; not advertised (`10.81.9.0/24` = border rack) |
| `10.89.0.0/24` | private | Node IPs of the border rack: `ops` host = `.10`, management cluster `c0-cp` = `.11` |
| `10.90.<n>.0/24` | private | Internal LB pools: `.1` c1, `.2` c2, `.3` c0 (ClusterMesh API, ops Gateway, metrics) |
| `10.101.0.0/16`, `10.102.0.0/16`, `10.103.0.0/16` | private | PodCIDRs of c1 / c2 / c0 (`/24` per node) |
| `10.211.0.0/16`, `10.212.0.0/16`, `10.213.0.0/16` | none | Service CIDRs of c1 / c2 / c0 (never routed) |
| `198.18.<rack>.0/24` | public | Rack segment on `pub0` / `pub1` (edge nodes only); not advertised, used for BGP peering |
| `198.19.1.0/24`, `198.19.2.0/24` | public | Public LB pools for `c1` and `c2` |
| `203.0.113.0/24` | public | "Internet" in the border rack (`client` = `.10`) |

Aggregates the design relies on:

- `10.64.0.0/10` (node static route, ECMP over `prv0` and `prv1`) covers node
  IPs, ops, internal LB IPs and every PodCIDR.
- `10.64.0.0/10` is also `ipv4NativeRoutingCIDR`: pod traffic to anything in
  VRF private (other clusters' pods, node IPs, LB IPs, ops) is never
  masqueraded.
- `10.100.0.0/14` covers every cluster's PodCIDR (leaf prefix filter).
- Check the Docker management subnet and generated prefixes against
  existing host networks before deploying.

## ASNs

| Speaker | ASN |
|---|---:|
| `spine1` and `spine2` | 65000 |
| `leaf1a` / `leaf1b` | 65111 / 65112 |
| `leaf2a` / `leaf2b` | 65121 / 65122 |
| `leaf3a` / `leaf3b` | 65131 / 65132 |
| `border1` / `border2` | 65191 / 65192 |
| `c0` management node | 64600 |
| `c1` workload nodes | 64601 |
| `c2` workload nodes | 64602 |

Each ToR has its own ASN. With a shared ASN per rack, a ToR would reject
its twin's routes as an AS-path loop. This matters when a local link to a
server is down and the other ToR can still reach it.

## Fixed IPs

| Cluster | ClusterMesh API | edge Gateway (public) | ops Gateway (internal) | Metrics |
|---------|-----------------|------------------------|-------------------------|---------|
| c0 (management) | — | — | 10.90.3.20 | 10.90.3.30 |
| c1 | 10.90.1.10 | 198.19.1.10 | 10.90.1.20 | - |
| c2 | 10.90.2.10 | 198.19.2.10 | 10.90.2.20 | - |

## Racks and ToRs

| Rack | ToR a (`.1`) | ToR b (`.2`) | VTEPs | mgmt |
|------|--------------|--------------|-------|------|
| rack1 | leaf1a | leaf1b | 10.255.0.11 / .12 | 192.168.200.11 / .12 |
| rack2 | leaf2a | leaf2b | 10.255.0.21 / .22 | 192.168.200.13 / .14 |
| rack3 | leaf3a | leaf3b | 10.255.0.31 / .32 | 192.168.200.15 / .16 |
| border | border1 | border2 | 10.255.0.91 / .92 | 192.168.200.17 / .18 |

The two border hosts use `203.0.113.10` (`client`) and `10.89.0.10` (`ops`).
These are the [return routes to check during recovery](04-runbook.md#take-a-tor-out-of-service).

Both ToRs of a rack carry the same segment prefixes, each on its own bridge
(nothing is stretched). A server reaches ToR a (`.1`) through `prv0`/`pub0`
and ToR b (`.2`) through `prv1`/`pub1`.

## Nodes

| Node | Cluster | Rack | Node IP (`node0`) | Private link (`prv0` + `prv1`) | Public link (`pub0` + `pub1`) | mgmt |
|------|---------|------|-------------------|--------------------------------|-------------------------------|------|
| c0-cp | c0 (server) | border | 10.89.0.11 | 10.81.9.11 | - | 192.168.200.121 |
| c1-cp | c1 (server) | rack1 | 10.80.1.11 | 10.81.1.11 | - | 192.168.200.101 |
| c1-w1 | c1 (edge) | rack1 | 10.80.1.12 | 10.81.1.12 | 198.18.1.12 | 192.168.200.102 |
| c1-w2 | c1 (edge) | rack2 | 10.80.2.11 | 10.81.2.11 | 198.18.2.11 | 192.168.200.103 |
| c2-cp | c2 (server) | rack3 | 10.80.3.11 | 10.81.3.11 | - | 192.168.200.111 |
| c2-w1 | c2 (edge) | rack3 | 10.80.3.12 | 10.81.3.12 | 198.18.3.12 | 192.168.200.112 |
| c2-w2 | c2 (edge) | rack2 | 10.80.2.12 | 10.81.2.12 | 198.18.2.12 | 192.168.200.113 |

The node IP is not the BGP session source: FRR refuses a `/32` whose next hop
is the `/32` itself, so sessions run from the link address (design decisions
#28). The public side announces no node address, so it needs no split.

Only edge nodes have public uplinks (two per workload cluster, in different
racks). The `client` and `ops` hosts are dual-homed the same way (`eth1` to
border1, `eth2` to border2) but run no BGP.

rack2 hosts nodes of both clusters, which exercises multi-tenant leaves
(two client ASNs on the same dynamic-neighbor range).

## MTU

| Link | MTU |
|------|-----|
| spine-leaf | 9216 |
| ToR-server, L3VNI devices | 9000 |

9000 + 50 bytes of VXLAN fits in 9216. Verified with a DF ping of 9000 bytes
from `ops` to a node in another rack.
