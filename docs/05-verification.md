# Verification Results

## Running the checks

- `just test` checks the plan, generated topology and verification logic with
  fixtures and a loopback HTTP server. It needs Bash, Python 3.10+ with PyYAML
  and Jinja2, curl and jq. It does not connect to Docker or Kubernetes.
- `just verify --quick` still marks local podinfo pods unready and restores them.
- `just verify` also pauses the hub, scales the remote mesh API to zero and
  disables switch ports. Setup errors stop the run. On exit, including Ctrl+C,
  the script attempts to restore every outstanding change.

The global Service must return 30 valid HTTP 200 responses. Both clusters must
answer during the spread check. Only the remote cluster may answer during
failover. The local training Service must return 20 local hostnames. Gateway
and API measurements check the HTTP status and response body. The GitOps check
compares the complete set of Application names from the root and active
overlays, including after the hub comes back.

## Pull request checks

[GitHub Actions](../.github/workflows/ci.yaml) runs `just ci` on pull requests
and pushes to `main`. To reproduce the job on Linux, use Git, Bash, Python
3.11, Helm 3.19.0, jq and curl. From the repository root, run

```bash
venv=$(mktemp -d)
python3 -m venv "$venv"
source "$venv/bin/activate"
python3 -m pip install -r tests/requirements-ci.txt
just ci
```

- `just lab check` validates the [IP plan](02-ip-plan.md#validating-changes)
  and compares generated files with the checkout.
- `just test` also matches K3s labels to Cilium BGP selectors and checks every
  peer against the containerlab link, ToR interface, ASN and FRR VRF.
- Ruff, ShellCheck and yamllint check Python, shell and static YAML files.
- `just platform validate --schema` downloads each chart version once per
  run and renders the GitOps chart and each cluster's apps, including disabled
  overlays. Every resource needs `apiVersion`, `kind` and `metadata.name`.
  Built-in resources must pass strict Kubernetes 1.36 schema validation.
  Argo CD, Cilium, Envoy Gateway and Gateway API custom resources receive
  only the basic field checks. Omit `--schema` to run with just Helm and PyYAML.

The job requires network access to chart repositories. It runs without cluster
credentials and leaves fault injection to `just verify` on a lab host.

## Reading failover measurements

Each full run prints its own directory under `tests/results/`. The directory
name starts with a UTC timestamp. Git ignores these files. The three JSON
reports cover the cable (`cable.json`), the public Gateway during ToR loss
(`tor-north.json`) and the API server during the same outage (`tor-east.json`).
Each report contains the request records, the affected ports, the configured
public BGP restart timer, the thresholds and the verdict for that path.

```bash
# Run from the repository root, using the directory printed by just verify.
run=tests/results/REPLACE_WITH_RUN_ID
jq '{path, phases, last_failure_s, success_streak_start_s, passed}' "$run"/*.json
jq '.samples[] | select(.error != null)' "$run"/cable.json
```

The client schedules a fresh curl process every 200 ms against a monotonic
clock. Requests can overlap during the 500 ms timeout. Each record has a slot
number, scheduled and actual start times, a Unix timestamp (`started_unix`),
duration, curl exit code, HTTP status, backend and an error category. A null
`error` indicates success. Missing or duplicate slots, a start delayed by a
full interval, and incomplete windows invalidate the measurement. The raw
`.jsonl` streams are flushed as requests finish and survive interrupted runs.

The host and the containers share a monotonic clock. `down` and `up` mark
the starts of the commands to disable and restore the ports. They include
Docker dispatch latency. Assign each request by when it started, even if it
finishes in another phase. Only requests starting in `[down, up)` enter the
fault percentage. The initial baseline and the post-restore phase must
each have zero failures.

| Fault | Required baseline per path | Target hold | Failure share | Last failed start after down |
|-------|----------------------------|-------------|---------------|------------------------------|
| Cable | 25 requests | 40 s | < 50% | < 30 s |
| ToR | 15 requests | 30 s | < 10% | < 5 s |

A fault starts only after every path passes its baseline. At least 25 requests
must start after the restore command. Once BGP sessions return, the client
also makes 25 new Gateway requests (`*-restored.jsonl`).

`last_failure_s` is the start of the last failed request during the fault.
`success_streak_start_s` is the start of the consecutive successes that
followed it through the end of the fault. Both are offsets from `down`. With
no failures, both are null. If the last request during the fault failed,
the second field is null and the path fails. These samples cannot establish
the exact instant that routing converged.

## Historical results

The following measurements predate these checks. The earlier verifier could
accept a partial set of responses, count HTTP errors as successes and miss a
failed fault injection. The numbers below have yet to be remeasured.

Run on 2026-12-12 against a lab built from scratch with `just up` (management
cluster `c0` + workload clusters `c1`, `c2`).
Host: Intel Core Ultra 9 285K, 128 GB, Ubuntu 24.04, kernel 7.0.0-44, Docker 29.9,
containerlab 0.78.

## `just verify` - 108 passed, 0 failed

Two full runs after the dual-ToR change: one on a lab where the `devices`
fix (finding #12) was rolled out through Argo CD, one on a lab built from
scratch with it. Both 108/108; ranges below cover both.

| Area | Check | Result |
|------|-------|--------|
| Fabric | Underlay + EVPN sessions on 10 routers (2 spines, 4 ToR pairs) | all Established (spines 8/8, ToRs 2/2) |
| Fabric | Server sessions per VRF (dynamic neighbors) | private: every node of the rack on both ToRs; public: edge nodes only (leaf2a/2b 2, leaf1a/1b and leaf3a/3b 1) |
| Edge nodes | `pub0` + `pub1` present exactly on edge nodes; public BGP sessions only from them | c1: c1-w1, c1-w2; c2: c2-w1, c2-w2 (2 racks each); control planes and `c0` private-only |
| Dual ToR | Sessions per node | every node 2/2 private, edge nodes also 2/2 public |
| Dual ToR | Node IP `/32` and PodCIDR seen from a ToR of another rack | ECMP over the VTEPs of both ToRs of the node's rack, all 7 nodes |
| Edge nodes | Edge Gateway proxies and ETP=Local echo pods | only on edge nodes |
| Clusters | Nodes Ready, `cilium status` | c0 1/1, c1 3/3, c2 3/3 |
| Clusters | ClusterMesh | c1 <-> c2 connected; c0 has no `clustermesh-apiserver` |
| Datapath | `cilium-dbg status` | `Device Mode: netkit`, `Routing: Network Native, Host BPF` (all clusters) |
| Separation | VRF public contains `10/8` prefixes | 0 |
| Separation | VRF private contains public LB prefixes | 0 |
| Separation | Every node PodCIDR present in VRF private | yes (c0, c1, c2) |
| ETP=Local | border1 next hops for `demo/echo` LB IP | exactly both ToRs of each rack whose nodes run echo pods (4 VTEPs per cluster) |
| North-south | `GET /clientip` from `client` | `203.0.113.10:<port>` (no SNAT) |
| North-south | Edge Gateway -> HTTPRoute -> podinfo | 200 on c1 and c2 |
| Isolation | client -> pod IP, -> `c0` API (10.89.0.11:6443), -> every ops Gateway | blocked |
| Isolation | ops host -> Hubble UI (c0, c1, c2), Argo CD and Grafana on c0 | 200 |
| GitOps | Applications on `c0` | 33/33 Synced/Healthy, incl. `cilium-c0/c1/c2` |
| GitOps | Workload namespaces on `c0` | none |
| ClusterMesh | 30 requests from c1 to global `podinfo` | 17-19 c1 / 11-13 c2 |
| ClusterMesh | Same, with c1 backends unready | 30/30 served by c2 |
| Hubble | `hubble observe` | flows returned |
| Mesh sharing | Only global namespaces exported; local `training` stays local and isolated | see below |
| Resilience | `c0` paused, then c2's `clustermesh-apiserver` stopped | see below |
| Failover | One cable pulled; one ToR powered off | see below |

## ClusterMesh namespace sharing

`clustermesh.defaultGlobalNamespace: false`, only `demo` annotated global,
`training` local with a cluster-local `CiliumNetworkPolicy`:

| Check | Result |
|-------|--------|
| c2 identities known on a c1 node | `demo` only (5, was 13 across 4 namespaces) |
| c2 endpoints in c1's KVStoreMesh | 4 (was 16) |
| ipcache entries for c2 pod IPs on a c1 node | 13 (was 25) |
| `trainer` Service (annotated global, namespace local) called from c1 | c1 backends only |
| `podinfo` global Service from c1, incl. failover | unchanged |
| c1 pod in a **global** namespace -> c2 training pod IP | reaches it; c2 sees `demo/<pod>` |
| c1 pod in a **local** namespace -> c2 training pod IP, no policy | reaches it; c2 sees `10.101.x.x (world)` |
| Same, with the cluster-local policy | `Policy denied DROPPED` |
| Metrics on `c0` after the switch | series from c0, c1, c2 |

Local namespaces are hidden, not unreachable: on a natively routed fabric
isolation needs a policy.

## Resilience: management cluster and ClusterMesh API down

`docker pause` on `c0-cp` (Argo CD, VictoriaMetrics, Grafana frozen), then
`clustermesh-apiserver` in c2 scaled to zero (pod and endpoints gone):

| While | Check | Result |
|-------|-------|--------|
| `c0` down | External client -> edge Gateways of c1 and c2 | both 200 |
| `c0` down | c1 -> global service | spread over c1 and c2 |
| `c0` down + c2 mesh API down | c1 -> global service with c1 backends unready | 30/30 served by c2 |
| `c0` down + c2 mesh API down for 3+ min | c1 -> global service | 15 c1 / 15 c2 |
| after restore | Argo CD applications, ClusterMesh | all Synced/Healthy again; c1 <-> c2 reconnected |

Notes:

- The management plane is not on any traffic path, so losing it only pauses
  deployments, drift repair and central metrics.
- c1's KVStoreMesh kept reporting c2 as connected for over two minutes after
  c2's API pod disappeared: a deleted pod sends no FIN, so the loss is only
  detected when the etcd session times out. During that time (and after it,
  since `clustermesh.cacheTTL` is `0s`, i.e. never revoked) c1 keeps using the
  last known c2 endpoints. What stops is propagation of *changes* in c2 (new
  pods, scaled services) until the API is back.

## Failover: cable and ToR

The original client probe waited 200 ms after each HTTP request to the c1 edge Gateway
(`198.19.1.10`, two edge proxies, ETP=Local). Failures are pulled at the ToR
side (`ip link set <port> down` on the leaf), which is what a dead cable,
optic or switch looks like to the node: carrier is lost, routes stay.

| Event | Failed new connections | Last failure after the event |
|-------|------------------------|------------------------------|
| ToR `leaf1a` powered off (all ports down): rack1 = c1 API server + edge node c1-w1 | north-south 0-1 of ~145; east-west (ops -> c1 API node IP) 0 of 144 | <= 0.1 s |
| One cable, edge node `c1-w2:pub0`, ToR segment shared with another node, GR 15 s | 12-13% | 21.3-23.2 s |
| One cable, edge node `c1-w1:pub0`, the only cable on that ToR segment, GR 15 s | 0 of 196 | - |
| Before dual ToR: single-homed node loses `pub0`, GR 15 s | 18-31% | 21.2-23.8 s |
| Before dual ToR: same, GR off | 5-8% | 7.8-8.6 s |

- **A whole ToR is the easy case.** The spines see the links go down and drop
  that ToR from every ECMP group at once; the nodes see carrier loss and stop
  using that next hop (`ignore_routes_with_linkdown=1`). The rack keeps
  working through its other ToR, BGP sessions to it stay up, and the API
  server's node IP stays reachable through the per-node `/32`.
- **A single cable is bounded by BGP timers.** The ToR's segment (a bridge)
  stays up while other servers are on it, so the ToR only notices when the
  hold time (9 s) expires and then keeps the routes for the graceful-restart
  time (15 s). Only flows the fabric hashes to that ToR for that node fail -
  12-13% here, against 18-31% when the node had no second path.
- **When the cable is the only one on the segment**, the bridge goes down with
  it, the next hop becomes unreachable and the ToR withdraws the routes
  immediately. Routed (non-bridged) server ports on real switches behave the
  same way, which removes the timer-bound window without BFD.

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
| 6 | After the uplink came back, ~50% of flows still failed | Kernel deletes routes via an interface set administratively down; static routes are not restored on link up | Let networkd/netplan own them on bare metal; the test now pulls the cable at the ToR, which keeps the routes |
| 7 | Changing datapath mode on a live cluster crash-looped agents | Cilium refuses to start with endpoints of another datapath mode | Drain or rebuild nodes when switching veth <-> netkit |
| 8 | Bandwidth manager disabled at runtime | `net.core.default_qdisc` is not per network namespace | Off in the lab (`containerNodes`), on for bare metal |
| 9 | Grafana OutOfSync after every Git change | Chart renders a random admin password and a matching `checksum/secret` pod annotation on each render | `ignoreDifferences` on the Secret data and the Deployment annotation; pod survives new revisions |
| 10 | Node IP `/32` announced by Cilium was "inaccessible" on every ToR | BGP session sourced from the node IP; FRR refuses a route whose next hop is the route itself ("prefix loops through itself"). The same next hop was valid for the PodCIDR | Sessions from a separate link address (`10.81.<rack>.<host>`), node IP on `node0` |
| 11 | cilium-agent crash-looped on the management node | Node IP only on `node0`: "unable to determine direct routing device" | Node IP also as `/32` on each private uplink |
| 12 | ops -> c1 ops Gateway failed every time (ICMP time exceeded from leaf2b); c1 ClusterMesh not connected | `devices: [eth0, prv0, pub+]` left `prv1` without Cilium's BPF program; LB traffic hashed onto it was routed back to the ToR in a loop | `devices: [eth0, prv+, pub+]`, rolled out through Argo CD |
| 13 | `just up` refused to deploy after renaming the routers | `containerlab destroy -t` only removes nodes still in the topology file | `just lab down` also destroys by lab name |
