# Design Decisions

[Docs](README.md) · [Fabric](#fabric-and-bgp) · [Cilium](#cilium-datapath) · [Gateway API](#gateway-api) · [Multi-cluster](#multi-cluster) · [Operations](#operations) · [Dual ToR](#fabric-redundancy)

Each decision links a [design goal](00-design-goals.md) to a configuration
choice. **Done** means the lab uses it. **Measured** refers to a recorded
experiment. **Option** and **guidance** describe choices beyond the default
deployment. See [Verification](05-verification.md) for the measurement windows.

## Fabric and BGP

### 1. Public/private separation enforced by policy, not NIC names - done
Separate NIC groups (`bond0`/`bond1` on a typical server) are not enough on
their own. The split is enforced in three independent places:

- **Fabric:** each leaf has VRF `public` and VRF `private`, each with its own
  L3VNI. There is no route leaking between them.
- **Cilium:** two `CiliumBGPPeerConfig`s, each bound to its own
  `CiliumBGPAdvertisement` by label. The public peer only gets public LB IPs;
  the private peer gets node IPs, PodCIDRs and internal LB IPs.
- **Leaf filters** constrain prefix lengths, address ranges and route counts.
  The node IP filter is rack-specific. Pod and LB filters cover shared
  ranges, so they cannot establish which server owns a particular prefix.
  The leaf advertises no routes back to servers.

`verify.sh` checks that VRF public carries no `10/8` prefix and VRF private no
public LB prefix, and that the external client cannot reach pod IPs or the ops
Gateway.

### 2. BGP v2 selectors by rack and node role - done

The generator groups nodes by rack and `fabric.lab/edge` in each cluster.
For example, the [c1 resources](../bootstrap/releases/cilium-fabric/values/clusters/c1.yaml)
include `rack1` for the private-only control plane, `rack1-edge` for its
edge worker and `rack2-edge` for the other worker. A private-only node has
two peers. An edge node has four.

FRR accepts dynamic neighbors within the rack's link segments. Adding a
server to an existing group requires no new neighbor stanza. The lab still
needs [new links and a rebuild](04-runbook.md#add-a-node-or-a-rack).

### 3. L3-only racks, nothing stretched - done
Each ToR's rack segment is its own L2 domain; the two ToRs of a rack use the
same prefix, but nothing is bridged between them. EVPN is used only for
VRF/L3VNI (type-5). No L2 VNIs, no MAC mobility, no ARP suppression edge cases.

### 4. How nodes reach remote PodCIDRs - done
Cilium's BGP control plane advertises only; it never imports routes. With
`autoDirectNodeRoutes: false` the node still needs a path to every remote
PodCIDR (pitfall 1 in the design goals). Each node carries a
single static aggregate (`10.64.0.0/10`, ECMP over both ToRs); the fabric
holds the specifics. Rack prefixes give Argo CD a path to the spoke API
node IPs even before Cilium advertises their individual routes.

These routes must be owned by the host network manager (systemd-networkd,
netplan): the kernel drops routes through an interface when it is set
administratively down and does not restore them on link up. In the lab, a
flapped `pub0` silently lost its route and blackholed half of the Gateway
traffic until it was re-applied. A lost carrier (cable, optic, ToR) keeps the
routes and only marks the next hop dead (`ignore_routes_with_linkdown=1`), so
traffic moves to the other ToR and comes back by itself.

### 5. Maglev consistent hashing - done
When ECMP re-hashes a flow to another node, Maglev helps preserve backend
selection if both nodes have the same backend set. The lab probes new
connections. Survival of established connections remains untested.

### 6. Graceful restart vs failover time - measured
Graceful restart lets a leaf retain routes while a Cilium agent restarts.
That can delay withdrawal when a node or cable fails. In the
[fixed-rate tests](05-verification.md#cable-and-tor-port-loss), a cable
failure on a shared segment caused 23 and 28 timeouts in two runs of 200
Gateway requests each. The last timed-out requests started 21.1–21.9 s
after the fault, within the 9 s hold plus 15 s restart window.

The lab keeps `cilium.bgpGracefulRestartSeconds` at 15 s to cover agent
restarts. Earlier [single-homed and GR-off measurements](05-verification.md#failover-cable-and-tor)
used a different probe that slowed during timeouts. Use those figures
only as historical context.

### 7. Weighted ECMP - option
ECMP is per next hop: a leaf with one node gets the same share as a leaf with
two. FRR supports BGP link-bandwidth (`bgp bestpath bandwidth`); Cilium can
set communities but not the link-bandwidth extended community, so weighting
would have to be applied on the leaf per neighbor count.

## Cilium datapath

### 8. netkit + BPF host routing - done
Pods use netkit devices (kernel >= 6.8). Verified: `Device Mode: netkit`,
`Routing: Network Native, Host BPF`.

### 9. XDP - option
`loadBalancer.acceleration: best-effort` attaches XDP only where the driver
supports it (not on containerlab veths). Use `native` on mlx5/ice/i40e NICs.

### 10. BIG TCP / bandwidth manager - option
`enableIPv4BIGTCP` needs mlx4/mlx5/ice NICs. The bandwidth manager (EDT + BBR)
is on in the shared values but off in this lab: `net.core.default_qdisc` is not
per network namespace, so it cannot work inside container nodes.

### 11. DSR - option
`loadBalancer.mode: dsr` (or `hybrid`) avoids SNAT and the return hop for
`externalTrafficPolicy: Cluster` services. With native routing use
`dsrDispatch: opt` or `ipip`; check that the fabric forwards IP options.

### 12. WireGuard - option
ClusterMesh mTLS covers only the control plane; pod data is unencrypted by
default. `cilium.wireguard: true` in the plan enables transparent encryption.
Because the node IP is the private address, WireGuard tunnels stay on the
east-west network. Every cluster in the mesh must enable it, and UDP 51871 must
be allowed between clusters. Off by default so the fabric sees native pod IPs.

### 13. IPv6 dual-stack - option
On the roadmap. The fabric underlay already runs unnumbered over IPv6
link-local; adding IPv6 PodCIDRs and `ipv6/unicast` families is mostly a plan
change.

## Gateway API

### 14. Envoy Gateway instead of Cilium's embedded Gateway - done (finding)
First attempt: Cilium 1.20 `gatewayAPI.enabled`. Gateway IPs were allocated and
advertised correctly, the TCP SYN reached the node and hit Cilium's iptables
`TPROXY` rule (counter increased), the Envoy listener was bound - but no SYN-ACK
was ever sent. That matches the TPROXY transparent-socket delivery regression
seen on kernel 6.17+ in the homelab (the host here runs 7.0). The eBPF
alternative (`bpf.tproxy=true`) is beta and incompatible with netkit.

Envoy Gateway runs its proxies as ordinary pods behind a LoadBalancer Service:

- no TPROXY in the path; works with netkit
- the gateway data plane is not restarted by Cilium upgrades (frequent)
- `externalTrafficPolicy: Local` on the proxy Service: only nodes running a
  proxy advertise the Gateway IP, and the client IP is preserved
- replicas of each Gateway are spread with a hard `topologySpreadConstraint`
  (`matchLabelKeys: gateway.envoyproxy.io/owning-gateway-name`). With only a
  preferred anti-affinity both proxies landed on one node, and losing that
  node's uplink took the Gateway down completely: a dead uplink does not make
  the pod unready, so Kubernetes never reschedules it
- Gateway `spec.infrastructure` labels/annotations select the LB pool and
  request the IP, so the same BGP/LB-IPAM policy covers Gateways and Services

Cilium's L7 proxy (`cilium-envoy`) stays enabled for L7 policy and Hubble L7.

## Multi-cluster

### 15. KVStoreMesh, API server on an internal LB IP - done
`clustermesh-apiserver` is exposed as a LoadBalancer on the **internal** pool,
so the mesh control plane is reachable only over VRF private. KVStoreMesh
caches remote state locally so agents do not each hold remote etcd sessions.

The plan leaves `clustermesh.cacheTTL` at `0s`. Cached services can still
point to unreachable pods after a disconnect. In the [outage experiment](05-verification.md#remote-cluster-outage),
a 30 s TTL started at disconnect detection, 106 s into the freeze. A
shorter retention time can also evict reachable backends during a mesh API
outage. Choose a value only after testing both failure modes.

### 16. Declarative mesh with a shared CA, deterministic certificates - done
`clustermesh.config.clusters` is rendered from the plan (no `cilium clustermesh
connect`). Certificates use `tls.auto.method: cronJob` and reuse a pre-seeded
`kube-system/cilium-ca`, so:

- every cluster trusts the same root (required by ClusterMesh)
- `helm template` output is deterministic, so Argo CD can own Cilium without a
  permanent diff (the `helm` method generates new certificates on each render)
- the CA never appears in Git or Helm values (production: a secret manager)

### 17. MCS-API - option
Cilium 1.20 supports `ServiceExport`/`ServiceImport`
(`clustermesh.mcsapi.enabled`). The lab uses the `service.cilium.io/global`
annotation; MCS-API is the portable alternative.

## Operations

### 18. Cilium as a Kubernetes add-on: Helmfile day 0, Argo CD day 2 - done
Cilium is not installed by node provisioning (Ansible/kubespray in many IDCs).
Node provisioning only disables the built-in CNI and kube-proxy (K3s:
`--flannel-backend=none --disable-kube-proxy`; kubespray:
`kube_network_plugin: cni`, `kube_proxy_remove: true`). Then:

1. Helmfile installs Cilium and the fabric BGP resources (Argo CD needs a CNI).
2. Argo CD adopts the same releases from the same values files.
3. Every later change is a Git commit; per-cluster version pins allow canaries.
4. Roll back via Git while the hub reconciles. Helmfile remains the
   [break-glass path](04-runbook.md#break-glass-argo-cd-unavailable-or-a-bad-cilium-change)
   when reconciliation has stopped.

Measured: adoption kept every resource but rolled the agents once, because
Helmfile rendered with Helm 3.19 and Argo CD 3.6 renders with Helm 4.3.3
(identical inputs give a different `cilium-configmap-checksum`). Bootstrap
with the same Helm major as Argo CD to make the handover a no-op.

### 19. In-fabric Git - done
Argo CD pulls from an in-fabric Git server. A real air-gapped IDC also needs a
registry mirror for images and Helm/OCI charts (Harbor proxy cache).

### 20. Single source of truth for the network - done
[`lab/plan.yaml`](../lab/plan.yaml) feeds the generator for switches, hosts,
Cilium, BGP resources and Argo CD inventory. [Plan validation](02-ip-plan.md#validating-changes)
checks allocations and filter coverage. `just lab check` detects stale
files in the checkout. Live rollout is a separate [publish step](04-runbook.md#day-2-change-cilium).

### 21. Observability across the fabric - done
vmagent in every cluster remote-writes to VictoriaMetrics on the management
cluster (`c0`) over its internal LB IP; Grafana loads the dashboards shipped with the Cilium chart.
Alert on `cilium_drop_count_total`, `cilium_bpf_map_pressure`,
`cilium_bgp_*` session state and Envoy upstream errors.

### 22. Dedicated management cluster - done
Argo CD, VictoriaMetrics and Grafana run on `c0`, a small cluster that hosts no
workloads, sits in the ops zone on VRF private only (no public NIC) and is not
a ClusterMesh member:

- workload clusters stay identical (no "special" cluster to upgrade carefully)
- the cluster that holds admin credentials for every other cluster is not
  reachable from the internet and runs no tenant code
- both Gateways and the global Service [still answered](05-verification.md#clustermesh-and-hub-availability)
  while `c0` was paused
- `c0` is upgraded and recovered on its own schedule

For hundreds of clusters, switch to pull-based agents (argocd-agent, Rancher
Fleet, Open Cluster Management) so the hub needs neither spoke credentials nor
a network path to spoke API servers. See the failure-domain table in
[01-architecture.md](01-architecture.md#planes-and-failure-domains).

### 23. Tetragon - option (opt-in overlay)
`platform/stacks/03-security/overlays/disabled/tetragon.yaml` ships Tetragon
1.8 with two TracingPolicies (writes to credentials/K3s state; TCP connects
leaving the private space). Move it to `overlays/all` to enable.

### 24. Cluster sizing and mesh sharing - guidance
Split clusters by what fails and upgrades together (environment, failure
domain, criticality), keep management apart, run training as one large GPU
cluster and inference across several clusters. In the mesh, share only the
namespaces that talk across clusters (`clustermesh.defaultGlobalNamespace:
false` plus per-namespace annotations) and keep metrics and logs on a
per-cluster push model. Details: [06-multi-cluster-guidelines.md](06-multi-cluster-guidelines.md).
The lab now runs with `defaultGlobalNamespace: false`: only `demo` is shared,
`training` is cluster-local and locked down by policy, because local
namespaces are hidden from other clusters but still routable on this fabric.

### 25. Public NIC only on edge nodes - done
Large operators keep most servers off the public network and terminate
internet traffic on a small set of edge / load-balancer nodes. Here only nodes
marked `edge: true` in the plan get public uplinks (`pub0`/`pub1`, one per
ToR), public BGP sessions and the label `fabric.lab/edge=true`:

- per rack, two mutually exclusive `CiliumBGPClusterConfig`s: `<rack>`
  (private-only nodes) and `<rack>-edge` (both VRFs), selected by the label
- public Gateway proxies and `externalTrafficPolicy: Local` Services run on edge
  nodes only (node selector, one proxy per node, spread over racks)
- `gen.py` refuses a cluster with a public Gateway unless it has >= 2 edge
  nodes in >= 2 racks - the lesson from finding #5 in the verification results
- fewer NICs, cables and switch ports; control-plane nodes are never exposed

Physically separate NIC groups per traffic class (bond0 / bond1 with LACP to a
switch pair) remain common in enterprise IDCs for compliance; where that is
not required, one NIC pair with VRF / VLAN sub-interfaces gives the same
logical separation at half the hardware. Link redundancy is a separate axis,
covered by #27.

## Lab-only findings

### 26. Nested Cilium needs the node cgroup - done
With nodes as containers, cilium-agent auto-mounted cgroup2 inside its own
cgroup namespace and attached socket-LB to its own container cgroup. Pods then
sent ClusterIP traffic untranslated out of the node. Fix (as on kind):
`cgroup.autoMount.enabled: false`, `cgroup.hostRoot: /sys/fs/cgroup`, rendered
only when `cilium.containerNodes: true`. Found by listing cgroup BPF
attachments with `bpftool cgroup tree` from the host.

## Fabric redundancy

### 27. Dual ToR with L3 ECMP instead of MLAG/LACP - done
Every rack has two ToR leaves. A server has one routed uplink per ToR and VRF
(`prv0`/`prv1`, edge nodes also `pub0`/`pub1`) and runs BGP to both; there is
no bond, no MLAG and no peer link between the ToRs.

- **Both directions are ECMP.** Cilium announces PodCIDR, LB IPs and the node
  IP to both ToRs, so the fabric spreads traffic over both. The node's static
  routes have one next hop per ToR, hashed on the 5-tuple.
- **The ToRs know nothing about each other.** Each has its own ASN, its own
  L2 domain and its own BGP sessions. A ToR can be upgraded, rebooted or
  replaced without coordinating with its twin; there is no MLAG split-brain
  and no LACP state to keep in sync.
- **Nodes use local link and neighbor state.** The host skips a next hop
  after carrier loss (`ignore_routes_with_linkdown=1`) and considers the
  existing neighbor entry (`fib_multipath_use_neigh=1`). Both remained healthy
  during [upstream isolation](05-verification.md#tor-upstream-isolation).
  The API node continued selecting the isolated ToR for off-rack destinations.
- **Shared segments can delay withdrawal.** When only one cable on a shared
  bridge fails, the ToR notices when the hold time expires and then
  keeps the routes for the graceful-restart time (#6). Cilium has no BFD.
  Flows that use the broken cable can fail during that window.
- **Restoration order matters.** In the [staged recovery run](05-verification.md#cable-and-tor-port-loss)
  BGP and EVPN had already connected while return routes were still absent.
  The verifier now waits for both VRFs to have an installed return path
  before enabling server ports.
- **Cost:** two ToR ports per server and VRF instead of one bond, and every
  rack needs two ToRs (the border rack included). In return the ToRs can be
  simpler fixed-config L3 switches.

MLAG/EVPN multihoming (ESI-LAG) is the alternative when servers cannot route:
it keeps an L2 bond on the server but moves the complexity into the switches.
Kubernetes nodes running Cilium BGP can route, so plain L3 is the simpler
choice.

### 28. Node IP on a dummy interface, BGP from a link address - done (finding)
The node IP must not depend on either uplink, or a single cable failure would
cut it off. It lives on a dummy interface `node0` (and, as a `/32`, on every
private uplink so Cilium finds its direct-routing device and NodePort SNAT
address). Cilium announces it with an `Interface` advertisement. Three things
did not work on the way there:

- **Session from the node IP.** FRR refuses a route whose next hop is the
  route itself ("prefix loops through itself"), so a `/32` announced over a
  session sourced from that same address is invalid on every ToR. The BGP
  sessions therefore run from a separate link address (`10.81.<rack>.<host>`)
  and the node IP keeps its own prefix (`10.80.<rack>.<host>`).
- **Node IP on `node0` only.** cilium-agent refuses to start ("unable to
  determine direct routing device") when no Cilium device holds the node IP.
  Pinning `directRoutingDevice` to one uplink would leave that device with
  only the link address, which the fabric does not route, for NodePort SNAT, hence the `/32` on every uplink
  (with it, Cilium's `node-addresses` table marks the node IP as primary and
  NodePort address on `prv0` and `prv1`).
- **`devices: [eth0, prv0, pub+]`.** Traffic the fabric hashed onto `prv1`
  reached a device without Cilium's BPF program, so LB IPs were not served
  there; the kernel routed the packets back to the ToR until the TTL ran out
  (ICMP time exceeded from the ToR). Cilium's `devices` now uses `prv+` and
  `pub+`.

Bootstrap does not depend on BGP: both ToRs also own an address in the rack's
node IP prefix and advertise it, so a node answers ARP and is reachable before
Cilium runs. The per-node `/32`s from Cilium are more specific and take over
as soon as they exist. `ipv4NativeRoutingCIDR` covers the whole private world
(`10.64.0.0/10`), so pod traffic to node IPs keeps the pod IP instead of being
masqueraded to a link address that only one ToR can deliver.
