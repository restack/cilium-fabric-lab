# Design Goals and Constraints

What this platform has to do, under which constraints, and the pitfalls the
design must guard against. [03-design-decisions.md](03-design-decisions.md)
explains how each one is met; [05-verification.md](05-verification.md) shows
the evidence.

## Target environment

- Bare-metal IDC, potentially air-gapped; no managed cloud primitives
  (no VPC CNI, no cloud load balancer)
- Several multi-tenant Kubernetes clusters, sized for hundreds of nodes each
- EVPN/VXLAN leaf-spine fabric with BGP ECMP
- Two data-plane NIC groups per server:
  - public: north-south (users, LB IPs)
  - private: east-west (node and pod traffic)
- No single point of failure between a server and the fabric: a ToR, an
  optic or a cable may fail without taking a server off the network
- Scope: the frontend network. GPU clusters add a separate compute (RDMA)
  fabric, which is out of scope here and covered by
  [rdma-fabric-lab](https://github.com/ziwon/rdma-fabric-lab)

## Requirements

| # | Requirement | Approach |
|---|-------------|----------|
| 1 | Performance at tens to hundreds of Gbps | eBPF datapath, kube-proxy replacement, native routing, netkit, XDP where NICs allow |
| 2 | Automatic bypass of failed nodes, links and ToRs | Nodes advertise their own routes over BGP to two ToRs; a dead node's, cable's or ToR's routes are withdrawn and ECMP uses the rest |
| 3 | Isolation of external traffic from pod traffic | Separate VRFs per traffic class, per-VRF advertisements, leaf prefix filters |
| 4 | Same operating model as clusters and racks are added | Plan-driven config, one BGP object per rack, ClusterMesh with unique cluster IDs |
| 5 | Frequent, low-effort Cilium changes and upgrades | Cilium as a Kubernetes add-on: Helmfile day 0, Argo CD day 2 |
| 6 | North-south L7 routing | Gateway API |

## Baseline choices

| Area | Choice |
|------|--------|
| Service LB | `kubeProxyReplacement: true`; no MetalLB, no L2 announcements |
| LB IP reachability | Nodes advertise LB IPs to both ToRs of their rack over BGP; the fabric ECMPs |
| External traffic | `externalTrafficPolicy: Local` where possible: no extra hop, no SNAT, client IP kept |
| Pod routing | Native routing, no Cilium tunnel, `autoDirectNodeRoutes: false`, PodCIDRs over BGP |
| Pod devices | netkit |
| Multi-cluster | ClusterMesh (full mesh) between workload clusters, mTLS on the control plane |
| Management | Dedicated management cluster for Argo CD and metrics, outside the mesh and the public network |
| Observability | Hubble, metrics + dashboards for Cilium, BGP and Envoy |
| Later | IPv6 dual-stack, runtime security (Tetragon, opt-in) |

## Pitfalls the design must handle

1. Cilium's BGP control plane advertises only. Nodes still need a route to
   remote PodCIDRs from somewhere else.
2. Failover has to be measured end to end: hold timers, graceful restart and
   route withdrawal all add to the user-visible outage.
3. Traffic separation is not proven by interface naming. Check routing tables,
   `ip route get`, source IPs and per-interface counters.
4. XDP depends on NIC drivers; not every packet takes the XDP path.
5. netkit and BPF host routing bypass `cilium_host`, which changes where to
   capture packets while debugging.
6. MTU must fit the VXLAN overhead of the fabric even when Cilium runs native.
7. Full eBPF maps (`bpf_map_pressure`) cause drops.
8. LB IP advertisement follows endpoint readiness; verify it per version.
9. ClusterMesh mTLS covers the control plane only; pod data needs WireGuard or IPsec.
10. The fabric still runs VXLAN even when Cilium does not.

## Open questions this repository answers

- Configuration for every layer: switch config, node config, Helm values, BGP
  resources, IP plan - all rendered from one file
- How nodes reach remote PodCIDRs without Cilium importing routes
- How the public/private split is enforced beyond routing conventions
- How leaves protect themselves from a misbehaving node's advertisements
- How Cilium is installed, changed and upgraded without node provisioning tools
- How ClusterMesh certificates are managed declaratively
- What a node, cable or ToR failure actually costs
- How a server is dual-homed to two ToRs without MLAG or LACP

## How the lab models a bare-metal IDC

| Real IDC | This lab |
|----------|----------|
| EVPN/VXLAN leaf-spine switches | FRR 10.7 in containerlab: eBGP unnumbered underlay, EVPN type-5 (`lab/`) |
| Public / private NIC groups | `pub0`+`pub1` / `prv0`+`prv1` (one per ToR), each pair in its own VRF (`public` / `private`) with its own L3VNI |
| Racks | 3 racks + a border rack, two ToR leaves each; one rack hosts nodes of both clusters |
| Hundreds of nodes | 2 clusters x 3 K3s nodes (containers) |
| Internet / operators | `client` host behind the border (VRF public), `ops` host (VRF private) |
| Air-gapped Git | soft-serve on the management network |
