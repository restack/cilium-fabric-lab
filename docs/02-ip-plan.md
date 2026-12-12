# IP and ASN Plan

Authoritative source: [`lab/plan.yaml`](../lab/plan.yaml). This page explains it.

## Address families

| Range | VRF / network | Use |
|-------|---------------|-----|
| `192.168.200.0/24` | management (docker bridge) | containerlab OOB, kubectl from the host |
| `10.255.0.0/24` | underlay | Router loopbacks / VTEPs |
| `10.80.<rack>.0/24` | private | Rack segment on `prv0`; `.1` = leaf, `.11+` = nodes (Kubernetes node IPs) |
| `10.89.0.0/24` | private | Ops zone on the border leaf (`ops` host = `.10`, management cluster `c0-cp` = `.11`) |
| `10.90.<n>.0/24` | private | Internal LB pools: `.1` c1, `.2` c2, `.3` c0 (ClusterMesh API, ops Gateway, metrics) |
| `10.101.0.0/16`, `10.102.0.0/16`, `10.103.0.0/16` | private | PodCIDRs of c1 / c2 / c0 (`/24` per node) |
| `10.211.0.0/16`, `10.212.0.0/16`, `10.213.0.0/16` | none | Service CIDRs of c1 / c2 / c0 (never routed) |
| `198.18.<rack>.0/24` | public | Rack segment on `pub0` |
| `198.19.<cluster>.0/24` | public | Public LB pool |
| `203.0.113.0/24` | public | "Internet" behind the border (`client` = `.10`) |

Aggregates the design relies on:

- `10.64.0.0/10` (node static route via `prv0`) covers node IPs, ops,
  internal LB IPs and every PodCIDR.
- `10.100.0.0/14` (`ipv4NativeRoutingCIDR`) covers every cluster's PodCIDR, so
  cross-cluster pod traffic is never masqueraded.
- The host already uses `10.42.0.0/16`, `10.142.0.0/16`, `172.16-24.x` and
  `100.64.0.0/10` (Tailscale); the plan avoids all of them.

## ASNs

| Who | ASN |
|-----|-----|
| spine1, spine2 | 65000 (shared, so a spine never re-advertises a leaf route to the other spine) |
| leaf1 / leaf2 / leaf3 / border | 65101 / 65102 / 65103 / 65104 |
| cluster c0 node (management) | 64600 |
| cluster c1 nodes | 64601 |
| cluster c2 nodes | 64602 |

## Fixed IPs

| Cluster | ClusterMesh API | edge Gateway (public) | ops Gateway (internal) | Metrics |
|---------|-----------------|------------------------|-------------------------|---------|
| c0 (management) | - (not in mesh) | - (no public NIC) | 10.90.3.20 | 10.90.3.30 |
| c1 | 10.90.1.10 | 198.19.1.10 | 10.90.1.20 | - |
| c2 | 10.90.2.10 | 198.19.2.10 | 10.90.2.20 | - |

## Nodes

| Node | Cluster | Rack / leaf | `prv0` (node IP) | `pub0` | mgmt |
|------|---------|-------------|------------------|--------|------|
| c0-cp | c0 (server) | border / border | 10.89.0.11 | - | 192.168.200.121 |
| c1-cp | c1 (server) | rack1 / leaf1 | 10.80.1.11 | - | 192.168.200.101 |
| c1-w1 | c1 (edge) | rack1 / leaf1 | 10.80.1.12 | 198.18.1.12 | 192.168.200.102 |
| c1-w2 | c1 (edge) | rack2 / leaf2 | 10.80.2.11 | 198.18.2.11 | 192.168.200.103 |
| c2-cp | c2 (server) | rack3 / leaf3 | 10.80.3.11 | - | 192.168.200.111 |
| c2-w1 | c2 (edge) | rack3 / leaf3 | 10.80.3.12 | 198.18.3.12 | 192.168.200.112 |
| c2-w2 | c2 (edge) | rack2 / leaf2 | 10.80.2.12 | 198.18.2.12 | 192.168.200.113 |

Only edge nodes have `pub0` (two per workload cluster, in different racks).

rack2 hosts nodes of both clusters, which exercises multi-tenant leaves
(two client ASNs on the same dynamic-neighbor range).

## MTU

| Link | MTU |
|------|-----|
| spine-leaf | 9216 |
| leaf-server, L3VNI devices | 9000 |

9000 + 50 bytes of VXLAN fits in 9216. Verified with a DF ping of 9000 bytes
from `ops` to a node in another rack.
