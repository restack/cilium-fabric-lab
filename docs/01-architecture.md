# Architecture

[Docs](README.md) · [Failure domains](#planes-and-failure-domains) · [Traffic paths](#traffic-paths) · [IP plan](02-ip-plan.md)

Two workload clusters share a routed fabric and a management cluster.
Argo CD reconciles applications from `c0`. ClusterMesh exchanges service and
identity information between `c1` and `c2`. The switches forward pod traffic
directly between racks.

![Clusters and control planes](images/clusters.svg)

Open [architecture.html](architecture.html) locally to select a traffic
overlay, or use the [static diagrams](README.md#diagrams) on GitHub.

## Layers

[`lab/plan.yaml`](../lab/plan.yaml) defines the inventory. `just lab gen`
renders the topology, switch and node configs, Helmfile environments,
Cilium and BGP values and Argo CD cluster list.

| Phase | Owner | Responsibility |
|---|---|---|
| 0 · [Lab](../lab/) | containerlab | Connect FRR switches and dual-homed K3s nodes |
| 1 · [Bootstrap](../bootstrap/) | Helmfile | Install Cilium and fabric BGP resources everywhere, plus Argo CD on `c0` |
| 2 · [Platform](../platform/) | Argo CD | Adopt Cilium and BGP resources, then deploy Gateways, monitoring and workloads |

## Clusters and roles

| Cluster | Role | Where | Runs | In ClusterMesh |
|---------|------|-------|------|----------------|
| `c0` | management | ops zone in the border rack, VRF private only (no public uplinks) | Argo CD hub, VictoriaMetrics, Grafana, ops Gateway | no |
| `c1` | workload | rack1 + rack2; edge nodes `c1-w1`, `c1-w2` | edge + ops Gateways, applications | yes |
| `c2` | workload | rack3 + rack2; edge nodes `c2-w1`, `c2-w2` | edge + ops Gateways, applications | yes |

Rack 2 contains an edge node from each workload cluster. A rack failure
can therefore affect both clusters. Each cluster's other edge node lives
in a different rack. The [node table](02-ip-plan.md#nodes) shows the placement.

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
| All data ports on `leaf1a` down | Full | Probe the Gateway and API through [staged recovery](05-verification.md#cable-and-tor-port-loss). Both spine sessions and the return routes must recover before server ports reopen. |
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

KVStoreMesh maintains remote connections on behalf of the local agents.
The agents read a local cache. This reduces the number of remote connections
as a cluster gains nodes. The [multi-cluster guidelines](06-multi-cluster-guidelines.md)
cover identity sharing, namespace scope and policy.

## Fabric

![Network topology](images/topology.svg)

Every rack has two ToR leaves (`leaf1a`/`leaf1b`, ..., `border1`/`border2`),
each with its own ASN. Each ToR has two VRFs, each mapped to an L3VNI
(symmetric IRB, EVPN type-5):

| VRF | L3VNI | Rack segment (same prefix on both ToRs) | Carries |
|-----|-------|------------------------------------------|---------|
| `public` | 50001 | `198.18.<rack>.0/24` on `pub0` / `pub1` | Public LB IPs (`198.19.0.0/16`), the "internet" (`203.0.113.0/24`) |
| `private` | 50002 | links `10.81.<rack>.0/24` + node IPs `10.80.<rack>.0/24` on `prv0` / `prv1` | Node IPs, PodCIDRs (`10.100.0.0/14`), internal LB IPs (`10.90.0.0/16`), ops (`10.89.0.0/24`) |

The two switches in a rack use separate L2 segments with the same prefixes.
Each accepts dynamic BGP neighbors from its local segments and filters
incoming prefixes by VRF, range and length. The filters constrain what
servers can advertise. They do not assign each allowed prefix to one server.
The switches advertise no routes back to the nodes.

## Nodes

The [dual-homing diagram](../assets/readme/hero.svg) follows `c1-cp` in rack 1.
Its two private sessions use `10.81.1.11` as their source. The node advertises
`10.80.1.11/32` to both switches. An edge node such as `c1-w1` adds two
public sessions.

| Interface | Attached to | Purpose |
|---|---|---|
| `eth0` | Docker management bridge | Host access, image pulls and default route |
| `node0` | Dummy interface | Stable Kubernetes node IP |
| `prv0` / `prv1` | Private VRF on ToR a / b | Node IP, PodCIDR and internal LB advertisements. Static ECMP for `10.64.0.0/10`. |
| `pub0` / `pub1` | Public VRF on ToR a / b | Edge nodes advertise public LB IPs and use ECMP to reach `203.0.113.0/24`. |

- **Independent uplinks.** Each link has its own BGP session. Traffic uses
  [ECMP in both directions](03-design-decisions.md#27-dual-tor-with-l3-ecmp-instead-of-mlaglacp---done).
  Carrier loss removes a host next hop from use. The fabric may take longer
  to withdraw the route.
- **Stable node IP.** The same `/32` sits on `node0` and both private uplinks.
  Cilium advertises it to both ToRs. A [separate BGP source address](03-design-decisions.md#28-node-ip-on-a-dummy-interface-bgp-from-a-link-address---done-finding)
  keeps the advertised prefix from pointing to itself as the next hop.
  Both ToRs also advertise the rack's whole node IP prefix so nodes are
  reachable before Cilium runs.
- The Kubernetes node IP is the private one, so kubelet, the API server,
  ClusterMesh and pod traffic all use the east-west network.
- Cilium does not learn routes from BGP.
  With `autoDirectNodeRoutes: false`, nodes use the static aggregate to
  reach remote PodCIDRs. The fabric holds the specific routes.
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
| `clustermesh.apiserver.kvstoremesh.enabled` | `true` | Agents read remote state from a local cache |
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

### North-south

An external request to `198.19.1.10` enters through the `c1` edge Gateway.

![North-south path](images/topology-north-south.svg)

1. Border ToR, VRF public: `198.19.1.10/32` has ECMP next hops = VTEPs of
   both ToRs of every rack whose edge nodes run an Envoy pod (ETP=Local).
2. VXLAN (L3VNI 50001) to that ToR, which ECMPs across its local edge nodes.
3. Edge node `pub0` or `pub1` -> Cilium BPF service LB -> local Envoy pod (no
   SNAT, client IP kept).
4. Envoy -> podinfo backend: pod-to-pod over `prv0`/`prv1` (native routing,
   VRF private), possibly in the other cluster through the global service.
5. Reply leaves via `pub0` or `pub1` (ECMP route to `203.0.113.0/24`).

### East-west

A pod on `c1-w2` sends to a pod on `c2-cp`.

![East-west path](images/topology-east-west.svg)

1. netkit -> BPF host routing -> FIB lookup: `10.64.0.0/10`, one of two next
   hops by 5-tuple hash (`10.81.2.1 dev prv0` or `10.81.2.2 dev prv1`).
2. leaf2a or leaf2b, VRF private: `10.102.x.0/24` via VTEPs 10.255.0.31 and
   .32 (both ToRs of rack3 learned it from c2-cp over BGP).
3. VXLAN (L3VNI 50002) -> leaf3a or leaf3b -> c2-cp `prv0` or `prv1` -> pod.
   The destination sees the original source IP. Remote identity labels
   depend on [namespace sharing](06-multi-cluster-guidelines.md#2-what-to-share-across-the-clustermesh).

### Management and isolation

The mesh API, Argo CD's connections to the workload APIs and metrics sent
back to `c0` use the private VRF.

![Control-plane paths](images/topology-control-planes.svg)

The public VRF has no route to pod, node or internal LB IPs. The lab
client deliberately sends probes for private addresses to the border,
where forwarding stops. Operators use the private VRF through `ops`.

![Isolation](images/topology-isolation.svg)

## GitOps

The bootstrap and platform phases follow [ziwon/homelab](https://github.com/ziwon/homelab).
Helmfile starts with `c0`, installs `cilium` and `cilium-fabric` on every
cluster and installs Argo CD on `c0`. The hub then adopts both network
releases through each cluster's [network overlay](../platform/stacks/00-core/overlays/c1/network.yaml).
Both tools read the generated values for each release. Cilium also uses
[shared defaults](../bootstrap/releases/cilium/values/default.yaml).
The hub deploys the Gateways, monitoring stack, demo workloads and routes.

- One ApplicationSet per cluster scans `platform/stacks/*/overlays/<overlay>`
  for the cluster's overlays: `all` everywhere, `mesh` on workload clusters,
  plus the cluster's own name (`c0` holds Argo CD routes, metrics, Grafana).
- App files may carry `@@key@@` tokens; the ApplicationSet substitutes the
  cluster's `globals` from `platform/gitops/clusters.yaml`.
- The hub targets spoke API server node IPs over VRF private. Static host
  routes and rack prefixes provide a path independent of Cilium LB IPs.
  Recovery still requires a working fabric, hub and spoke API.
- Argo CD watches the lab's Soft Serve repository. A push to GitHub alone
  leaves the lab unchanged. See [publishing a snapshot](04-runbook.md#bring-up)
  before running `just platform publish`.
