# Verification Results

[Docs](README.md) · [Full suite](#full-suite) · [Upstream isolation](#tor-upstream-isolation) · [Cluster outage](#remote-cluster-outage) · [Earlier runs](#historical-results) · [Findings](#findings-made-while-building-the-lab)

## Running the checks

Start with [offline checks](../README.md#quick-start) or [inspect the running lab](04-runbook.md#inspect-a-running-lab).
The last two commands below are separate experiments. The default suite
does not run them.

| Command | Scope | Effect on the lab |
|---|---|---|
| `just test` | Plan, topology and probe logic with fixtures and a loopback HTTP server | None |
| `just ci` | [PR checks](#pull-request-checks), including chart rendering and schema validation | None. Helm downloads charts. |
| `just verify --quick` | Routing, GitOps, isolation and mesh checks | Temporarily marks local podinfo backends unready |
| `just verify` | Quick checks plus hub, mesh API, cable and ToR faults | Pauses `c0`, scales the `c2` mesh API to zero and disables switch ports |
| `just verify --upstream` | [ToR upstream isolation](#tor-upstream-isolation) | Disconnects `leaf1a` from both spines for 30 s while server ports stay up |
| `just verify --cluster-outage` | [Remote cluster outage](#remote-cluster-outage) | Pauses all three `c2` nodes for 180 s |

The verifier attempts to undo each fault on exit, including Ctrl+C.
After an interruption, use the [recovery checklist](04-runbook.md#after-an-interrupted-verification)
before starting another run.

### What counts as a successful check

The global Service must return 30 valid HTTP 200 responses. Both clusters must
answer during the spread check. Only the remote cluster may answer during
failover. The local training Service must return 20 local hostnames. Gateway
and API measurements check the HTTP status and response body. The GitOps check
compares the complete set of Application names from the root and active
overlays, including after the hub comes back.

The [failure domains](01-architecture.md#planes-and-failure-domains) determine
which paths each test exercises. The [full suite thresholds](#reading-failover-measurements)
allow some loss during a link fault and require zero failures from the first
restore command. The separate isolation and outage experiments report loss
during the fault and check recovery independently.

## Full suite

On 2026-12-13, `just verify` ran twice against the existing lab. The
first run passed 106 of 108 checks. The second passed **108 of 108** after
[changing the ToR recovery sequence](#cable-and-tor-port-loss).
The topology, fabric configs, GitOps manifests and merged Cilium values
matched the lab's Git snapshot. Both runs reused the clusters and did not
exercise a fresh `just up`. The lab used K3s `v1.36.7+k3s1`, Cilium `1.20.5`,
Docker `29.9.2` and Linux `7.0.0-44-generic`.

All seven nodes were Ready. Each had two private BGP sessions and each of
the four edge nodes had two public sessions. A ToR in another rack saw two
next hops for every node IP and PodCIDR. The external client reached both
edge Gateways but could not connect to the sampled pod IP, the management
API or any ops Gateway. All 33 expected Argo CD applications were Synced
and Healthy before the hub pause and again after recovery.

### ClusterMesh and hub availability

Each run sent 30 requests per scenario from `c1` to the global `podinfo`
Service. All 240 requests returned HTTP 200 and an expected cluster in the
body. The table shows how many requests each cluster served.

| Conditions | First run · `c1` | First run · `c2` | Second run · `c1` | Second run · `c2` |
|------------|-----------------:|-----------------:|------------------:|------------------:|
| Both clusters healthy | 18 | 12 | 13 | 17 |
| Local backends unready | 0 | 30 | 0 | 30 |
| Hub paused | 20 | 10 | 16 | 14 |
| Hub paused, `c2` mesh API stopped, local backends unready | 0 | 30 | 0 | 30 |

Both edge Gateways also answered while the hub was paused. Ten seconds
after the `c2` mesh API pod disappeared, `c1` still reported all three
agents and KVStoreMesh connected. Remote workloads stayed reachable.
The [remote cluster outage](#remote-cluster-outage) tests what happens
when those workloads stop responding.

Only `demo` appeared in the remote namespace identities on the sampled
`c1` agent. All 20 requests to the local `trainer` Service returned `c1`
hostnames. A direct connection from `c1` to a `c2` training pod timed out
while a second `c2` training pod could reach it.

### Cable and ToR port loss

The [Gateway timeline](../assets/readme/timeouts.svg) compares the second
run below with the [upstream isolation experiment](#tor-upstream-isolation).
It plots the start of each timed-out request during the fault. Recovery
samples appear separately in the table.

In the first run at `7664360`, both failed checks involved requests
starting **after** the command to restore `leaf1a`.
The verifier enabled its two spine and three server ports in a single
batch, without waiting for routes. The last Gateway timeout started
1.905 s after that command and the last API timeout started 2.714 s
after it. Both paths had stayed healthy throughout the 30 s fault.

The second run followed the [runbook](04-runbook.md#take-a-tor-out-of-service).
The verifier restored the spine links first. At +2.295 s both underlay
and EVPN sessions were Established on both links, but neither VRF had its
return route. The first sample showing both routes came at +2.980 s.
The server ports were back up at +3.026 s. All 85 requests per path
since the start of restoration succeeded, including 70 per path after
the server ports came up. This was one run per recovery procedure.

The table counts failed requests out of all attempts in each phase. The Gateway
path runs from `client` to `198.19.1.10`. The API path runs from `ops`
to `10.80.1.11:6443/version`. The cable test disabled `leaf2a:eth11`
(`c1-w2:pub0`) on a shared segment for 40 s with a 9 s BGP hold timer
and 15 s graceful restart.

| Run | Fault and path | Before | During | From first restore command | Last failed start during fault |
|-----|----------------|-------:|-------:|---------------------------:|-------------------------------:|
| First | Cable, Gateway | 0/25 | 23/200 (11.5%) | 0/35 | 21.112 s |
| First | ToR, Gateway | 0/15 | 0/150 | 4/35 | — |
| First | ToR, API | 0/15 | 0/150 | 6/35 | — |
| Second | Cable, Gateway | 0/25 | 28/200 (14.0%) | 0/35 | 21.909 s |
| Second | ToR, Gateway | 0/15 | 1/150 (0.7%) | 0/85 | 0.114 s |
| Second | ToR, API | 0/15 | 0/150 | 0/85 | — |

All failures were timeouts. Both cable tests used the same procedure.
The shared bridge stays up when one server loses its link, so route
withdrawal can depend on BGP timers. The last failed starts fell within
the combined 24 s window. Both rack nodes kept private BGP sessions to
`leaf1b` during the ToR fault. All 25 additional Gateway requests after
each BGP recovery succeeded.

Run IDs were `20261213T141517Z-OAGmBT` (first) and
`20261213T142055Z-iz1ruK` (second).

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

K3s returned 401 for anonymous `/version` requests in this lab. Both ToR tests
now request a 10-minute token for the workload cluster's `default/default`
ServiceAccount and pass it to `ops` over stdin. Curl verifies the server with
the cluster CA. A valid sample requires HTTP 200 and a nonempty `gitVersion`.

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

A fault starts only after every path passes its baseline. For the all-port
test, `up` marks the first command to restore the spine links. The verifier
polls FRR for up to 10 s with the server ports still down. It requires both
underlay and EVPN sessions on each spine link and installed return routes
to `client` and `ops`. It records these observations in `tor-recovery.jsonl`
and sets `servers_up` after enabling the server ports.

Every request starting from `up`, including during the wait, must succeed.
At least 25 requests per path must start after the final ports come back.
Once BGP sessions return, the client also makes 25 new Gateway requests
(`*-restored.jsonl`).

`last_failure_s` is the start of the last failed request during the fault.
`success_streak_start_s` is the start of the consecutive successes that
followed it through the end of the fault. Both are offsets from `down`. With
no failures, both are null. If the last request during the fault failed,
the second field is null and the path fails. These samples cannot establish
the exact instant that routing converged.

## ToR upstream isolation

Run `just verify --upstream` on an existing lab. If this checkout lacks
`.kube/config`, run `just lab kubeconfig` to collect the running lab's contexts.
This experiment asks whether
servers stop using a ToR when **only its paths to the spines disappear**.
It runs separately from the full suite because it can disrupt both user
traffic and the workload API for the entire fault.

1. Select the first ToR in the first workload API server's rack from the plan.
   Check both ToRs' carrier, underlay, EVPN, server peers and return routes.
   Require 25 successful requests per path before disabling any port.
2. Disable only the target's spine ports for 30 s. Sample both ToRs and the
   API node after 12 s. Require the target to lose its fabric sessions and
   routes back to `client` and `ops`, with its server ports and peers still
   up and the twin healthy.
3. Restore the ports, finish both 50 s streams and recheck both ToRs.
   A successful exit requires complete samples, a healthy baseline and
   at least 25 consecutive successes at the end of each recovery window.
   The reports give the loss during isolation separately, with no pass
   threshold for that interval.

### Observation on 2026-12-13

One run on the existing lab, ID `20261213T134507Z-Z28qed`. The test disabled
`leaf1a:eth1` and `eth2`. The three server ports (`eth11`, `eth21`, `eth22`)
remained up. Attempts ran at 5 Hz per path with a 500 ms timeout. All failures
were timeouts. Counts below are failed requests divided by attempts.

| Path | Before | Isolated | After restore command | Last failed start after restore | Final consecutive successes |
|------|-------:|---------:|----------------------:|--------------------------------:|----------------------------:|
| `client` → `198.19.1.10` edge Gateway | 0/25 | 54/150 (36.0%) | 9/75 | 2.891 s | 60 |
| `ops` → `10.80.1.11:6443/version` | 0/25 | 71/150 (47.3%) | 8/75 | 2.305 s | 63 |

Failures continued into the last second of isolation on both paths.
At the mid-fault snapshot, `leaf1a` had lost both return routes while its
two private and one public server sessions stayed Established. `leaf1b`
retained both routes. On `c1-cp`, both private neighbors were REACHABLE,
and the static route still had two equal-weight next hops.

For a separate check, the script asked the API node's kernel to route TCP
replies to `ops` using destination ports 40000–40031. It selected `leaf1a`
for 21 of 32 lookups during isolation. These lookups show that the isolated
ToR was still eligible. They do not identify which real requests took that
path. The two HTTP paths also have different destinations and backend
placement, so their loss rates need not match.

The run directory under `tests/results/` contains `before.json`,
`isolated.json` and `restored.json`, plus the two reports and raw streams.

```bash
run=tests/results/REPLACE_WITH_RUN_ID
jq '{path, phases, last_failure_after_up_s, clean_tail, recovered}' "$run"/upstream-*.json
jq '{target, ports, leaves, node}' "$run"/isolated.json
```

## Remote cluster outage

`just verify --cluster-outage` measures what a pod on `c1-cp` sees when all
of `c2` stops responding. The temporary caller in `demo` sends a fresh HTTP
request to `podinfo.demo.svc:9898` every 200 ms with a 500 ms timeout. It
checks HTTP 200 and the backend cluster in the body. Both clusters must
answer during a healthy baseline of at least 25 requests.

The verifier checks the live node inventory and containerlab labels, then
pauses `c2-cp`, `c2-w1` and `c2-w2` with Docker. This freezes the processes
on all three nodes together, including the mesh API and workloads. The
interfaces and kernel stay up. A host power cut or a network partition
could have different detection times. No traffic goes through an edge Gateway
in this test.

The verifier samples the `c1` KVStoreMesh remote readiness and cache
revocation counter, plus the caller's Cilium agent remote service and
endpoint counts, about every two seconds. Reported event times are first
observations relative to the first pause command. Metric collection and
HTTP requests run independently. A missing event is recorded as null.
Remote service and endpoint gauges cover the entire remote cluster.

On restore, both clusters must answer in the final 25 consecutive successful
requests. The mesh must reconnect and the initial remote service count must
return. A complete run records any losses during the outage separately.
See the [runbook](04-runbook.md#compare-clustermesh-cache-settings) for the
two settings and cleanup.

```bash
run=tests/results/REPLACE_WITH_RUN_ID
jq '{ttl, phases, during_outcomes, disconnect_s, revocation_s,
     services_removed_s, last_failure_s, recovered}' "$run/outage.json"
```

The raw HTTP and metric streams are `podinfo.jsonl` and `mesh.jsonl`.

### Cache TTL comparison on 2026-12-13

**A 30 s TTL took about 137 s from the start of the outage to remove the
remote service.** KVStoreMesh first had to detect that `c2` was unavailable.
Each setting was measured once on the running lab. All 26 baseline requests
succeeded in each run. Every failed request was a timeout.

| Observation from `c1` | Default `0s` | `30s` |
|-----------------------|-------------:|------:|
| First mesh disconnect observed | 84.97 s | 106.45 s |
| Cache revoked and remote service count dropped to zero | Never observed | 136.84 s |
| Failed requests during the 180 s pause | 471/900 (52.3%) | 315/900 (35.0%) |
| Last failed request started after pause | 179.99 s | 134.36 s |
| Failed requests after resume | 22/224 | 0/224 |
| First request served by `c2` after resume, by start time | 6.97 s | 43.34 s |
| Run ID | `20261213T135626Z-u1fgjx3d` | `20261213T140057Z-dhud76to` |

With `0s`, 252 of 476 requests timed out between the first observed
disconnect and resume. With `30s`, the revocation counter incremented
30.39 s after the observed disconnect. **All 216 requests after observed
removal and before resume reached `c1`.** The remote endpoint gauge stayed
at four in both runs. Use the remote service count and probe responses to
assess backend selection.

Detection times differed between runs, so the overall percentages alone
cannot quantify the effect of the TTL. A short TTL can also remove reachable
backends during a mesh API outage. The lab returned to `0s` after the test.

## Historical results

<details>
<summary>2026-12-12 runs with the original verifier, including single-homed links and GR changes</summary>

The following measurements predate the [full suite](#full-suite) above.
The earlier verifier could accept a partial set of responses, count HTTP
errors as successes and miss a failed fault injection. Its request rate
also slowed during timeouts. Keep these results separate from the
fixed-rate measurements.

Run on 2026-12-12 against a lab built from scratch with `just up` (management
cluster `c0` + workload clusters `c1`, `c2`).
Host: Intel Core Ultra 9 285K, 128 GB, Ubuntu 24.04, kernel 7.0.0-44, Docker 29.9,
containerlab 0.78.

### Original full runs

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
| Failover | One cable pulled, then all data ports on one ToR disabled | see below |

### ClusterMesh namespace sharing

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

### Resilience: management cluster and ClusterMesh API down

`docker pause` on `c0-cp` (Argo CD, VictoriaMetrics, Grafana frozen), then
`clustermesh-apiserver` in c2 scaled to zero (pod and endpoints gone):

| While | Check | Result |
|-------|-------|--------|
| `c0` down | External client -> edge Gateways of c1 and c2 | both 200 |
| `c0` down | c1 -> global service | spread over c1 and c2 |
| `c0` down + c2 mesh API down | c1 -> global service with c1 backends unready | 30/30 served by c2 |
| `c0` down + c2 mesh API down for 3+ min | c1 -> global service | 15 c1 / 15 c2 |
| after restore | Argo CD applications, ClusterMesh | all Synced/Healthy again; c1 <-> c2 reconnected |

`c1` still reported `c2` as connected for over two minutes after the mesh API
pod disappeared. The current script waits for pod deletion, sleeps 10 seconds
and logs the mesh status before probing. It does not wait for a confirmed
disconnect or measure cache expiry. The remote pods stayed reachable
throughout. A full `c2` outage or partition could leave unreachable backends
in the cache indefinitely with the default `clustermesh.cacheTTL: 0s`.

### Failover: cable and ToR

The original client probe waited 200 ms after each HTTP request to the c1 edge Gateway
(`198.19.1.10`, two edge proxies, ETP=Local). Failures are pulled at the ToR
side (`ip link set <port> down` on the leaf), which is what a dead cable,
optic or switch looks like to the node: carrier is lost, routes stay.

| Event | Failed new connections | Last failure after the event |
|-------|------------------------|------------------------------|
| All spine and server ports down on `leaf1a` (rack1, c1 API server and edge node c1-w1) | north-south 0-1 of ~145, east-west (ops -> c1 API node IP) 0 of 144 | <= 0.1 s |
| One cable, edge node `c1-w2:pub0`, ToR segment shared with another node, GR 15 s | 12-13% | 21.3-23.2 s |
| One cable, edge node `c1-w1:pub0`, the only cable on that ToR segment, GR 15 s | 0 of 196 | - |
| Before dual ToR: single-homed node loses `pub0`, GR 15 s | 18-31% | 21.2-23.8 s |
| Before dual ToR: same, GR off | 5-8% | 7.8-8.6 s |

- **All ports down.** Both spines and servers see carrier loss. The nodes
  skip that next hop (`ignore_routes_with_linkdown=1`). The test leaves the
  router container running and does not cover upstream isolation with live
  server ports or the survival of existing TCP connections.
- **A single cable is bounded by BGP timers.** The ToR's segment (a bridge)
  stays up while other servers are on it, so the ToR only notices when the
  hold time (9 s) expires and then keeps the routes for the graceful-restart
  time (15 s). Only flows the fabric hashes to that ToR for that node fail -
  12-13% here, against 18-31% when the node had no second path.
- **When the cable is the only one on the segment**, the bridge goes down with
  it, the next hop becomes unreachable and the ToR withdraws the routes
  immediately in this lab.

### Changing a BGP peer config through Git

Toggling `gracefulRestart` in the `CiliumBGPPeerConfig` (Argo CD sync) resets
the sessions using that config. The original probe reported these results.

| Sessions being reset had GR | Failed new connections |
|-----------------------------|------------------------|
| yes | 1 of 364 |
| no | 4 of 286 (about 1.6 s full outage) |

Takeaways: keep GR on (Cilium upgrades restart agents often), and roll peer
config changes per rack instead of one cluster-wide object when GR is off.

</details>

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
