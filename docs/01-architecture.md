# Architecture

## Layers

```
 Phase 2  platform/   Argo CD hub (c1) -> one ApplicationSet per cluster
                      Cilium + fabric BGP (adopted), Envoy Gateway, Gateways,
                      VictoriaMetrics/Grafana, demo apps, Tetragon (opt-in)
 ───────────────────────────────────────────────────────────────────────────
 Phase 1  bootstrap/  Helmfile per cluster: Cilium, cilium-fabric (BGP/LB IPAM),
                      Argo CD on the hub. Everything Argo CD itself depends on.
 ───────────────────────────────────────────────────────────────────────────
 Phase 0  lab/        containerlab: FRR EVPN/VXLAN leaf-spine + K3s nodes
                      (stands in for racks, cabling and the switch team)
```

`lab/plan.yaml` is the single source of truth. `just lab gen` renders the
topology, every FRR config, every K3s config, the Helmfile environments, the
per-cluster Cilium values and the Argo CD cluster list from it.

## Fabric

```
                    ┌──────────┐              ┌──────────┐
                    │  spine1  │              │  spine2  │       AS 65000
                    └┬──┬──┬──┬┘              └┬──┬──┬──┬┘       EVPN route relay
       eBGP unnumbered (IPv6 LLA), BFD, ECMP   │  │  │  │
          ┌──────────┘  │  │  └──────┐  ┌─────┘  │  │  └──────────┐
     ┌────┴───┐   ┌─────┴──┴┐   ┌────┴──┴┐   ┌───┴──┴──┐
     │ leaf1  │   │  leaf2   │   │ leaf3  │   │ border  │   VTEPs 10.255.0.11-14
     │ rack1  │   │  rack2   │   │ rack3  │   │  edge   │   AS 65101-65104
     └┬──────┬┘   └┬──────┬──┘   └┬──────┬┘   └┬───────┬┘
   c1-cp  c1-w1  c1-w2  c2-w2   c2-cp  c2-w1  client   ops
                                              (public) (private)
```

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
| TLS | `cronJob` + shared `cilium-ca` | Deterministic manifests for Argo CD, same CA in every cluster |

BGP resources (`cilium-fabric` release):

| Resource | Purpose |
|----------|---------|
| `CiliumLoadBalancerIPPool public` / `internal` | Per-VRF LB IP pools, selected by Service label `bgp.fabric.lab/exposure` |
| `CiliumBGPAdvertisement private` | PodCIDR + internal LB IPs |
| `CiliumBGPAdvertisement public` | Public LB IPs only |
| `CiliumBGPPeerConfig public` / `private` | 3s/9s timers, graceful restart 15s, each bound to its advertisement |
| `CiliumBGPClusterConfig <rack>` | Nodes of a rack peer with that rack's leaf on both VRFs |

## Traffic paths

North-south (`client` -> `198.19.1.10`, edge Gateway on c1):

1. Border leaf, VRF public: `198.19.1.10/32` has ECMP next hops = VTEPs of
   leaves whose nodes run an edge Envoy pod (ETP=Local).
2. VXLAN (L3VNI 50001) to that leaf, which ECMPs across its local nodes.
3. Node `pub0` -> Cilium BPF service LB -> local Envoy pod (no SNAT, client IP kept).
4. Envoy -> podinfo backend: pod-to-pod over `prv0` (native routing, VRF private),
   possibly in the other cluster through the global service.
5. Reply leaves via `pub0` (route to `203.0.113.0/24`).

East-west (pod on c1-w2 -> pod on c2-cp):

1. netkit -> BPF host routing -> FIB lookup: `10.64.0.0/10 via 10.80.2.1 dev prv0`.
2. leaf2 VRF private: `10.102.x.0/24` via VTEP 10.255.0.13 (learned from c2-cp over BGP).
3. VXLAN (L3VNI 50002) -> leaf3 -> c2-cp `prv0` -> pod. No NAT, identity-aware
   policy still applies because ClusterMesh shares identities.

## GitOps

```
 Helmfile (day 0)                      Argo CD hub on c1 (day 2)
 ───────────────                       ─────────────────────────
 cilium         ──┐ same values files ┌── cilium-<cluster>          (adopts the release)
 cilium-fabric  ──┤ (generated from   ├── cilium-fabric-<cluster>
 argocd (hub)   ──┘  lab/plan.yaml)   ├── envoy-gateway, gateways
                                       ├── vmagent, victoria-metrics, grafana
                                       └── demo-echo, demo-podinfo, routes
```

- One ApplicationSet per cluster scans `platform/stacks/*/overlays/{mesh,<cluster>}`.
- App files may carry `@@key@@` tokens; the ApplicationSet substitutes the
  cluster's `globals` from `platform/gitops/clusters.yaml`.
- Spoke clusters are reached on their API server node IP across VRF private,
  which does not depend on Cilium LB IPs or BGP. A broken Cilium on a spoke can
  always be fixed from the hub.
- Git is served inside the fabric (`git`, soft-serve) because the target IDC is
  air-gapped; `just platform publish` pushes the working tree there.
