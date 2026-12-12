# Architecture

Interactive version: open [architecture.html](architecture.html) in a browser
(overlay buttons, deep links `#ns`, `#ew`, `#ctl`, `#iso`, `#logic`). The images
below are exported from it with `docs/tools/export-diagrams.py`.

![Clusters and control planes](images/clusters.svg)

## Layers

```
 Phase 2  platform/   Argo CD hub (c0) -> one ApplicationSet per cluster
                      Cilium + fabric BGP (adopted), Envoy Gateway, Gateways,
                      VictoriaMetrics/Grafana, demo apps, Tetragon (opt-in)
 ───────────────────────────────────────────────────────────────────────────
 Phase 1  bootstrap/  Helmfile per cluster: Cilium, cilium-fabric (BGP/LB IPAM),
                      Argo CD on the hub (c0). Everything Argo CD itself depends on.
 ───────────────────────────────────────────────────────────────────────────
 Phase 0  lab/        containerlab: FRR EVPN/VXLAN leaf-spine + K3s nodes
                      (stands in for racks, cabling and the switch team)
```

`lab/plan.yaml` is the single source of truth. `just lab gen` renders the
topology, every FRR config, every K3s config, the Helmfile environments, the
per-cluster Cilium values and the Argo CD cluster list from it.

## Clusters and roles

| Cluster | Role | Where | Runs | In ClusterMesh |
|---------|------|-------|------|----------------|
| `c0` | management | ops zone behind the border leaf, VRF private only (no `pub0`) | Argo CD hub, VictoriaMetrics, Grafana, ops Gateway | no |
| `c1` | workload | rack1 + rack2; edge nodes `c1-w1`, `c1-w2` | edge + ops Gateways, applications | yes |
| `c2` | workload | rack3 + rack2; edge nodes `c2-w1`, `c2-w2` | edge + ops Gateways, applications | yes |

- **Management is hub-and-spoke**: the Argo CD on `c0` pushes to every cluster.
- **ClusterMesh is a full mesh** between workload clusters: each cluster runs a
  `clustermesh-apiserver`, the others connect to it. There is no hub.
- **Data never goes through either**: pod-to-pod traffic is routed by the fabric.

`c0` has no north-south NIC, so it is unreachable from the internet by
construction, and it stays out of the ClusterMesh so workload state (identities,
endpoints, services) and workload failures never reach it.

## Planes and failure domains

Three planes fail independently:

| Plane | Shape | Lives in |
|-------|-------|----------|
| Management (Argo CD, metrics, dashboards) | hub-and-spoke | `c0` |
| ClusterMesh control plane (identities, endpoints, services) | full mesh | `clustermesh-apiserver` + KVStoreMesh in every workload cluster |
| Data plane (pod and user traffic) | routed fabric | Cilium on every node + EVPN fabric |

What keeps working when something fails:

| Failure | Stops | Keeps working |
|---------|-------|---------------|
| `c0` (management cluster) down | Deployments, drift repair, central metrics and dashboards | All user traffic, cross-cluster traffic, ClusterMesh, each cluster's own Cilium and BGP |
| One cluster's `clustermesh-apiserver` down | New updates from that cluster (new pods, new services) | Traffic to remote endpoints already known: every cluster's KVStoreMesh keeps a cached copy (`clustermesh.cacheTTL: 0s`, never revoked). The loss itself is only noticed when the etcd session times out (minutes) |
| A whole workload cluster down | Its own services | The other cluster; global services fail over to the surviving cluster's backends |
| A node's public uplink down | New connections hashed to that node until the leaf withdraws its routes (hold time + graceful restart) | Everything else; other nodes keep advertising the LB IPs |
| Cilium broken on a cluster | That cluster's pod networking | Node and API reachability (static routes, node IPs), so `c0` can still repair it |

Why the mesh scales: without KVStoreMesh every agent on every node opens a
session to every remote cluster (nodes x clusters). With it, one cache per
cluster talks to the remote clusters and local agents only read the local
cache, so remote connections grow with the number of clusters, not nodes.
Limits to plan for: 255 clusters per mesh (511 with
`clustermesh.maxConnectedClusters`, at the cost of identities), non-overlapping
PodCIDRs and a shared CA. With many clusters, export only the namespaces that
need it (`clustermesh.defaultGlobalNamespace: false`) and consider a partial
mesh (region or tenant groups); see
[06-multi-cluster-guidelines.md](06-multi-cluster-guidelines.md).

Measured in [05-verification.md](05-verification.md): with `c0` paused and
`c2`'s `clustermesh-apiserver` stopped, users were still served by both edge
Gateways and `c1` still reached `c2` backends from its cache.

## Fabric

![Network topology](images/topology.svg)

Each leaf has two VRFs, each mapped to an L3VNI (symmetric IRB, EVPN type-5):

| VRF | L3VNI | Rack segment | Carries |
|-----|-------|--------------|---------|
| `public` | 50001 | `198.18.<rack>.0/24` on `pub0` | Public LB IPs (`198.19.0.0/16`), the "internet" (`203.0.113.0/24`) |
| `private` | 50002 | `10.80.<rack>.0/24` on `prv0` | Node IPs, PodCIDRs (`10.100.0.0/14`), internal LB IPs (`10.90.0.0/16`), ops (`10.89.0.0/24`) |

Segments are rack-local (nothing is stretched). Leaves accept server sessions
as BGP dynamic neighbors on each segment, so adding a node needs no switch
change. Inbound prefix lists only accept what a server may own (PodCIDR /24s,
LB /32s) and nothing is sent back to servers.

## Nodes

```
   K3s node (container)                        leaf
  ┌──────────────────────────────┐
  │ eth0  192.168.200.x  mgmt     │──── docker bridge (OOB, image pulls, kubectl)
  │ pub0  198.18.r.x/24  ─────────┼──── seg-public  (VRF public)  BGP: LB IPs
  │ prv0  10.80.r.x/24   ─────────┼──── seg-private (VRF private) BGP: PodCIDR, internal LB
  │       node IP = prv0          │
  │ routes: 10.64.0.0/10 via prv0 gw, 203.0.113.0/24 via pub0 gw, default via eth0
  └──────────────────────────────┘
```

- The Kubernetes node IP is the private address, so kubelet, the API server,
  ClusterMesh and pod traffic all use the east-west network.
- Cilium never installs node routes (`autoDirectNodeRoutes: false`) and its BGP
  control plane does not import routes. Nodes reach every private destination
  through one static aggregate towards their rack gateway; the fabric holds the
  specific routes. This covers pitfall 1 in the design goals (Cilium does not
  import routes) and keeps node-to-node reachability independent of Cilium.
- `pub0` only routes the "internet" prefix. In a real IDC that is the default
  route; here the default stays on the management NIC so images can be pulled.
- **Only edge nodes have `pub0`** (two per workload cluster, in different
  racks). Control-plane nodes, other workers and `c0` are private-only, so the
  public attack surface is a handful of nodes. Cilium's `devices` uses the
  wildcard `pub+`, so one values file fits both kinds of node.
- Edge nodes carry the label `fabric.lab/edge=true`; public Gateway proxies
  and `externalTrafficPolicy: Local` Services are pinned to them. A public
  Service with `externalTrafficPolicy: Cluster` may have backends anywhere:
  traffic enters on an edge node and crosses VRF private to the backend.

## Cilium

| Setting | Value | Why |
|---------|-------|-----|
| `kubeProxyReplacement` | `true` | eBPF service LB, required for netkit and BPF host routing |
| `routingMode` | `native` | Fabric already provides the overlay |
| `autoDirectNodeRoutes` | `false` | Routes come from the fabric |
| `ipv4NativeRoutingCIDR` | `10.100.0.0/14` | Covers both clusters, so cross-cluster pod traffic is not masqueraded |
| `bpf.datapathMode` | `netkit` | Pod egress stays in the pod netns (kernel >= 6.8) |
| `bpf.masquerade` | `true` | BPF host routing |
| `loadBalancer.algorithm` | `maglev` | Same backend choice on every node, so ECMP re-hashing does not break flows |
| `loadBalancer.acceleration` | `best-effort` | XDP where the driver supports it |
| `bgpControlPlane.enabled` | `true` | BGP v2 API |
| `gatewayAPI.enabled` | `false` | North-south L7 is Envoy Gateway (see design decisions) |
| `clustermesh.apiserver.kvstoremesh` | `true` | Agents read remote state from a local cache |
| `clustermesh.defaultGlobalNamespace` | `false` | Only namespaces annotated `clustermesh.cilium.io/global=true` are shared (`demo`) |
| TLS | `cronJob` + shared `cilium-ca` | Deterministic manifests for Argo CD, same CA in every cluster |

BGP resources (`cilium-fabric` release):

| Resource | Purpose |
|----------|---------|
| `CiliumLoadBalancerIPPool public` / `internal` | Per-VRF LB IP pools, selected by Service label `bgp.fabric.lab/exposure` |
| `CiliumBGPAdvertisement private` | PodCIDR + internal LB IPs |
| `CiliumBGPAdvertisement public` | Public LB IPs only |
| `CiliumBGPPeerConfig public` / `private` | 3s/9s timers, graceful restart 15s, each bound to its advertisement |
| `CiliumBGPClusterConfig <rack>` | Private-only nodes of the rack (`fabric.lab/edge` absent) peer on VRF private |
| `CiliumBGPClusterConfig <rack>-edge` | Edge nodes of the rack peer on both VRFs |

## Traffic paths

North-south (`client` -> `198.19.1.10`, edge Gateway on c1):

![North-south path](images/topology-north-south.svg)

1. Border leaf, VRF public: `198.19.1.10/32` has ECMP next hops = VTEPs of
   leaves whose nodes run an edge Envoy pod (ETP=Local).
2. VXLAN (L3VNI 50001) to that leaf, which ECMPs across its local edge nodes.
3. Edge node `pub0` -> Cilium BPF service LB -> local Envoy pod (no SNAT, client IP kept).
4. Envoy -> podinfo backend: pod-to-pod over `prv0` (native routing, VRF private),
   possibly in the other cluster through the global service.
5. Reply leaves via `pub0` (route to `203.0.113.0/24`).

East-west (pod on c1-w2 -> pod on c2-cp):

![East-west path](images/topology-east-west.svg)

1. netkit -> BPF host routing -> FIB lookup: `10.64.0.0/10 via 10.80.2.1 dev prv0`.
2. leaf2 VRF private: `10.102.x.0/24` via VTEP 10.255.0.13 (learned from c2-cp over BGP).
3. VXLAN (L3VNI 50002) -> leaf3 -> c2-cp `prv0` -> pod. No NAT, identity-aware
   policy still applies because ClusterMesh shares identities.

Control planes (ClusterMesh, Argo CD on c0 -> spoke APIs, metrics to c0)
never leave VRF private:

![Control-plane paths](images/topology-control-planes.svg)

Isolation: the external client has no route to pod, node or internal LB IPs;
operators enter VRF private through the ops network:

![Isolation](images/topology-isolation.svg)

## GitOps

Helmfile installs `cilium` and `cilium-fabric` on every cluster and `argocd`
on `c0` on day 0 (hub first). The Argo CD on `c0` then adopts `cilium-<cluster>` and `cilium-fabric-<cluster>` from
the same values files (generated from `lab/plan.yaml`) and deploys the rest:
`envoy-gateway`, `gateways`, `vmagent`, `victoria-metrics`, `grafana`, demos
and routes (see the clusters diagram at the top).

- One ApplicationSet per cluster scans `platform/stacks/*/overlays/<overlay>`
  for the cluster's overlays: `all` everywhere, `mesh` on workload clusters,
  plus the cluster's own name (`c0` holds Argo CD routes, metrics, Grafana).
- App files may carry `@@key@@` tokens; the ApplicationSet substitutes the
  cluster's `globals` from `platform/gitops/clusters.yaml`.
- Spoke clusters are reached on their API server node IP across VRF private,
  which does not depend on Cilium LB IPs or BGP. A broken Cilium on a spoke can
  always be fixed from the hub.
- Git is served inside the fabric (`git`, soft-serve) because the target IDC is
  air-gapped; `just platform publish` pushes the working tree there.
