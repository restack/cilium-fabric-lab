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
 Phase 0  lab/        containerlab: FRR EVPN/VXLAN leaf-spine, two ToRs per
                      rack, K3s nodes dual-homed to both
                      (stands in for racks, cabling and the switch team)
```

`lab/plan.yaml` is the single source of truth. `just lab gen` renders the
topology, every FRR config, every K3s config, the Helmfile environments, the
per-cluster Cilium values and the Argo CD cluster list from it.

## Clusters and roles

| Cluster | Role | Where | Runs | In ClusterMesh |
|---------|------|-------|------|----------------|
| `c0` | management | ops zone in the border rack, VRF private only (no public uplinks) | Argo CD hub, VictoriaMetrics, Grafana, ops Gateway | no |
| `c1` | workload | rack1 + rack2; edge nodes `c1-w1`, `c1-w2` | edge + ops Gateways, applications | yes |
| `c2` | workload | rack3 + rack2; edge nodes `c2-w1`, `c2-w2` | edge + ops Gateways, applications | yes |

- **Management is hub-and-spoke**: the Argo CD on `c0` pushes to every cluster.
- **ClusterMesh is a full mesh** between workload clusters: each cluster runs a
  `clustermesh-apiserver`, the others connect to it. There is no hub.
- **Data never goes through either**: pod-to-pod traffic is routed by the fabric.

`c0` has no public uplinks. It stays out of the ClusterMesh, so it does
not import workload identities, endpoints or services through the mesh.

## Planes and failure domains

The three planes use separate control paths but share the fabric and lab host.

| Plane | Shape | Lives in |
|-------|-------|----------|
| Management (Argo CD, metrics, dashboards) | hub-and-spoke | `c0` |
| ClusterMesh control plane (identities, endpoints, services) | full mesh | `clustermesh-apiserver` + KVStoreMesh in every workload cluster |
| Data plane (pod and user traffic) | routed fabric | Cilium on every node + EVPN fabric |

The table maps each failure to its [verifier](../tests/verify.sh).
The [full suite results](05-verification.md#full-suite) cover the default
run. Upstream isolation and a remote cluster outage run separately.

| Scenario | Coverage | What the probe checks or what remains at risk |
|----------|----------|-----------------------------------------------|
| Local `c1` podinfo backends unready | Quick and full | All 30 requests from `c1` must reach healthy `c2` backends. Both clusters remain up. |
| `c0` paused | Full | Both edge Gateways must respond and the global Service must still use both clusters while GitOps and monitoring pause. |
| `c2` mesh API scaled to zero while `c0` is paused | Full | With local backends unready, `c1` must still reach known `c2` pods. Those pods and their routes remain available. |
| One public cable down | Full | New Gateway requests during route withdrawal. On a shared bridge the hold and graceful-restart timers can delay withdrawal. |
| All data ports on `leaf1a` down | Full | New Gateway and API requests, plus private BGP sessions to the twin. Both servers and spines see link loss. |
| All `c2` nodes paused | [`--cluster-outage` only](05-verification.md#remote-cluster-outage) | The caller in `c1` can still select unreachable `c2` backends while the mesh retains their service information. |
| Network partition between workload clusters | Untested | The mesh connection and pod routes can fail independently. A connected mesh cannot prove pod reachability. |
| Both spine links down, server links up | [`--upstream` only](05-verification.md#tor-upstream-isolation) | The API node still selected the isolated ToR. New requests timed out through the end of the 30 s window. |

The workload clusters inherit Cilium's `clustermesh.cacheTTL: 0s` default.
The observing cluster retains cached remote service information after a
disconnect. A nonzero TTL starts when the mesh detects the disconnect.
Expiry can also remove healthy backends during a mesh API outage. A partition
that affects only pod traffic may leave the mesh connected.

Each edge Gateway also has its own IP. The lab has no mechanism to redirect
clients from a failed Gateway IP to the other cluster's IP.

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

## Fabric

![Network topology](images/topology.svg)

Every rack has two ToR leaves (`leaf1a`/`leaf1b`, ..., `border1`/`border2`),
each with its own ASN. Each ToR has two VRFs, each mapped to an L3VNI
(symmetric IRB, EVPN type-5):

| VRF | L3VNI | Rack segment (same prefix on both ToRs) | Carries |
|-----|-------|------------------------------------------|---------|
| `public` | 50001 | `198.18.<rack>.0/24` on `pub0` / `pub1` | Public LB IPs (`198.19.0.0/16`), the "internet" (`203.0.113.0/24`) |
| `private` | 50002 | links `10.81.<rack>.0/24` + node IPs `10.80.<rack>.0/24` on `prv0` / `prv1` | Node IPs, PodCIDRs (`10.100.0.0/14`), internal LB IPs (`10.90.0.0/16`), ops (`10.89.0.0/24`) |

Each ToR's segment is its own L2 domain (nothing is stretched, no MLAG).
Leaves accept server sessions as BGP dynamic neighbors on each segment, so
adding a node needs no switch change. Inbound prefix lists only accept what a
server may own (PodCIDR /24s, LB /32s, its rack's node IP /32s) and nothing is
sent back to servers.

## Nodes

```
   K3s node (container)                                ToR a        ToR b
  ┌───────────────────────────────────────────┐
  │ eth0   192.168.200.x       mgmt            │── docker bridge (OOB, image pulls, kubectl)
  │ node0  10.80.r.x/32        node IP (dummy) │   announced by Cilium to both ToRs
  │ prv0   10.81.r.x + node IP ────────────────┼── leafNa  VRF private  BGP: node IP, PodCIDR, internal LB
  │ prv1   10.81.r.x + node IP ────────────────┼────────────── leafNb   (same, second session)
  │ pub0   198.18.r.x ─────────────────────────┼── leafNa  VRF public   BGP: public LB IPs   (edge only)
  │ pub1   198.18.r.x ─────────────────────────┼────────────── leafNb   (same)               (edge only)
  │ routes: 10.64.0.0/10 src node IP, ECMP via leafNa + leafNb (prv0, prv1)
  │         203.0.113.0/24 ECMP via pub0 + pub1; default via eth0
  └───────────────────────────────────────────┘
```

- **Dual-homed, routed, no bond.** Each uplink is a plain L3 link to one ToR
  with its own BGP session. Traffic is ECMP in both directions. Carrier loss
  removes a host next hop from use. The fabric may take longer to withdraw
  the route (design decisions #27).
- **The node IP belongs to no link.** It sits on the dummy `node0` and, as a
  `/32`, on every private uplink; Cilium announces it as a `/32` to both ToRs.
  Sessions run from a separate link address because FRR refuses a `/32` whose
  next hop is itself (design decisions #28). Both ToRs also advertise the
  rack's whole node IP prefix, so nodes are reachable before Cilium runs.
- The Kubernetes node IP is the private one, so kubelet, the API server,
  ClusterMesh and pod traffic all use the east-west network.
- Cilium never installs node routes (`autoDirectNodeRoutes: false`) and its BGP
  control plane does not import routes. Nodes reach every private destination
  through one static aggregate, ECMP over both ToRs; the fabric holds the
  specific routes. This covers pitfall 1 in the design goals (Cilium does not
  import routes) and keeps node-to-node reachability independent of Cilium.
- `pub0`/`pub1` only route the "internet" prefix. In a real IDC that is the
  default route; here the default stays on the management NIC so images can be
  pulled.
- **Only edge nodes have public uplinks** (two per workload cluster, in
  different racks). Control-plane nodes, other workers and `c0` are
  private-only, so the public attack surface is a handful of nodes. Cilium's
  `devices` uses the wildcards `prv+` and `pub+`, so one values file fits both
  kinds of node.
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
| `ipv4NativeRoutingCIDR` | `10.64.0.0/10` | The whole private world (PodCIDRs, node IPs, LB IPs, ops): never masqueraded, so return traffic follows per-node routes on both ToRs |
| `bpf.datapathMode` | `netkit` | Pod egress stays in the pod netns (kernel >= 6.8) |
| `bpf.masquerade` | `true` | BPF host routing |
| `loadBalancer.algorithm` | `maglev` | Consistent backend selection across nodes with the same backend set |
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
| `CiliumBGPAdvertisement private` | Node IP (`Interface` `node0`), PodCIDR, internal LB IPs |
| `CiliumBGPAdvertisement public` | Public LB IPs only |
| `CiliumBGPPeerConfig public` / `private` | 3s/9s timers, graceful restart 15s, each bound to its advertisement |
| `CiliumBGPClusterConfig <rack>` | Private-only nodes of the rack (`fabric.lab/edge` absent) peer with both ToRs on VRF private |
| `CiliumBGPClusterConfig <rack>-edge` | Edge nodes of the rack peer with both ToRs on both VRFs (four sessions) |

## Traffic paths

North-south (`client` -> `198.19.1.10`, edge Gateway on c1):

![North-south path](images/topology-north-south.svg)

1. Border ToR, VRF public: `198.19.1.10/32` has ECMP next hops = VTEPs of
   both ToRs of every rack whose edge nodes run an Envoy pod (ETP=Local).
2. VXLAN (L3VNI 50001) to that ToR, which ECMPs across its local edge nodes.
3. Edge node `pub0` or `pub1` -> Cilium BPF service LB -> local Envoy pod (no
   SNAT, client IP kept).
4. Envoy -> podinfo backend: pod-to-pod over `prv0`/`prv1` (native routing,
   VRF private), possibly in the other cluster through the global service.
5. Reply leaves via `pub0` or `pub1` (ECMP route to `203.0.113.0/24`).

East-west (pod on c1-w2 -> pod on c2-cp):

![East-west path](images/topology-east-west.svg)

1. netkit -> BPF host routing -> FIB lookup: `10.64.0.0/10`, one of two next
   hops by 5-tuple hash (`10.81.2.1 dev prv0` or `10.81.2.2 dev prv1`).
2. leaf2a or leaf2b, VRF private: `10.102.x.0/24` via VTEPs 10.255.0.31 and
   .32 (both ToRs of rack3 learned it from c2-cp over BGP).
3. VXLAN (L3VNI 50002) -> leaf3a or leaf3b -> c2-cp `prv0` or `prv1` -> pod.
   No NAT, identity-aware policy still applies because ClusterMesh shares
   identities.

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
- The hub targets spoke API server node IPs over VRF private. Static host
  routes and rack prefixes provide a path independent of Cilium LB IPs.
  Recovery still requires a working fabric, hub and spoke API.
- Git is served inside the fabric (`git`, soft-serve) because the target IDC is
  air-gapped; `just platform publish` pushes the working tree there.
