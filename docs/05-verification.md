# Verification Results

Run on 2026-12-12 against a lab built from scratch with `just up`.
Host: Intel Core Ultra 9 285K, 128 GB, Ubuntu 24.04, kernel 7.0.0-44, Docker 29.9,
containerlab 0.78. Reproduce with `just verify` (`--quick` skips the failover test).

## `just verify` - 41 passed, 0 failed

| Area | Check | Result |
|------|-------|--------|
| Fabric | Underlay + EVPN sessions on 6 routers | all Established (spines 4/4, leaves 2/2) |
| Fabric | Server sessions per VRF (dynamic neighbors) | 12/12 (2 nodes x 2 VRFs x 3 racks) |
| Clusters | Nodes Ready, `cilium status`, ClusterMesh | c1 3/3, c2 3/3; mesh connected both ways |
| Datapath | `cilium-dbg status` | `Device Mode: netkit`, `Routing: Network Native, Host BPF` |
| Separation | VRF public contains `10/8` prefixes | 0 |
| Separation | VRF private contains public LB prefixes | 0 |
| Separation | Every node PodCIDR present in VRF private | yes (both clusters) |
| ETP=Local | Border next hops for `demo/echo` LB IP | exactly the leaves whose nodes run echo pods |
| North-south | `GET /clientip` from `client` | `203.0.113.10:<port>` (no SNAT) |
| North-south | Edge Gateway -> HTTPRoute -> podinfo | 200 on both clusters |
| Isolation | client -> pod IP, client -> ops Gateway | blocked |
| Isolation | ops host -> Hubble UI (both), Argo CD UI | 200 |
| GitOps | Applications on the hub | 21/21 Synced/Healthy, incl. `cilium-c1`, `cilium-c2` |
| ClusterMesh | 30 requests from c1 to global `podinfo` | 15 c1 / 15 c2 |
| ClusterMesh | Same, with c1 backends unready | 30/30 served by c2 |
| Hubble | `hubble observe` | flows returned |
| Failover | Public uplink of an edge-proxy node down | see below |

## Failover: one node loses its public uplink

`ip link set pub0 down` on a node running one of the two edge Envoy proxies
(ETP=Local) while the external client opens a new connection every 200 ms.

| BGP graceful restart | Failed new connections | Last failure after link down |
|----------------------|------------------------|------------------------------|
| 15 s (default) | 18-20% | 21.2-22.9 s |
| off | 5-8% | 7.8-8.6 s |

- With GR off the outage is the hold time (9 s): the leaf only notices when
  keepalives stop, because the rack segment (bridge) stays up.
- With GR on the leaf keeps the stale route for another `restartTimeSeconds`.
- Only the share of flows hashed to the failed node is affected (two proxies,
  so about half of the new connections during the window).

## Changing a BGP peer config through Git

Toggling `gracefulRestart` in the `CiliumBGPPeerConfig` (Argo CD sync) resets
every session of every node at once. Client probe every 200 ms during the sync:

| Sessions being reset had GR | Failed new connections |
|-----------------------------|------------------------|
| yes | 1 of 364 |
| no | 4 of 286 (about 1.6 s full outage) |

Takeaways: keep GR on (Cilium upgrades restart agents often), and roll peer
config changes per rack instead of one cluster-wide object when GR is off.

## Findings made while building the lab

| # | Finding | Root cause | Resolution |
|---|---------|-----------|------------|
| 1 | Cilium Gateway API: TCP SYN hits the TPROXY rule, Envoy listener is bound, no SYN-ACK | Kernel >= 6.17 TPROXY transparent-socket delivery regression (same signature as the homelab incident) | Envoy Gateway; Cilium `gatewayAPI.enabled: false` |
| 2 | Pods time out on ClusterIPs right after bootstrap | Nested Cilium auto-mounted cgroup2 inside its own cgroupns and attached socket-LB to the agent's container cgroup (`bpftool cgroup tree`) | `cgroup.autoMount.enabled: false`, `cgroup.hostRoot: /sys/fs/cgroup` when `containerNodes: true` |
| 3 | Argo CD would show Cilium OutOfSync forever | `tls.auto.method: helm` renders new certificates each time | `cronJob` + pre-seeded shared `cilium-ca`; two renders now identical |
| 4 | Adopting Cilium rolled the agents once | Helmfile used Helm 3.19; Argo CD 3.6 renders with Helm 4.3.3. Same inputs, different `cilium-configmap-checksum` (values, kube version and API list ruled out) | Accepted (one rolling restart). To avoid it, bootstrap with the same Helm major as Argo CD |
| 5 | Both edge proxies on one node; an uplink failure took the Gateway down completely (131/146 failed) | Preferred anti-affinity is only a hint; ETP=Local plus a dead uplink keeps the pod Ready | Hard `topologySpreadConstraints` per Gateway (`matchLabelKeys`), zone spread preferred |
| 6 | After the uplink came back, ~50% of flows still failed | Kernel deletes routes via an interface when it goes down; static routes are not restored on link up | Test re-applies routes; on bare metal let networkd/netplan own them |
| 7 | Changing datapath mode on a live cluster crash-looped agents | Cilium refuses to start with endpoints of another datapath mode | Drain or rebuild nodes when switching veth <-> netkit |
| 8 | Bandwidth manager disabled at runtime | `net.core.default_qdisc` is not per network namespace | Off in the lab (`containerNodes`), on for bare metal |
| 9 | Grafana OutOfSync after every Git change | Chart renders a random admin password and a matching `checksum/secret` pod annotation on each render | `ignoreDifferences` on the Secret data and the Deployment annotation; pod survives new revisions |
