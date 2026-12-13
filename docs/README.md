# Cilium Fabric Lab documentation

[Project overview](../README.md) · [Interactive tutorial](https://restack.github.io/cilium-fabric-lab/start/) · [Run the lab](04-runbook.md#bring-up) · [Inspect a running lab](04-runbook.md#inspect-a-running-lab) · [Troubleshooting](04-runbook.md#troubleshooting)

The default plan puts seven nodes in four racks. A pair of switches serves
each rack. Two workload clusters share selected services across the fabric,
while a separate management cluster runs Argo CD and central monitoring.

## Start with a question

| Question | Where to look |
|---|---|
| Which switches carry a request to `198.19.1.10`? | [Trace north-south and east-west traffic](01-architecture.md#traffic-paths) |
| Why did one cable cause more timeouts than an entire ToR outage? | [Compare the two runs](05-verification.md#cable-and-tor-port-loss) and [inspect the BGP timers](03-design-decisions.md#6-graceful-restart-vs-failover-time---measured) |
| What if a switch can reach its servers but neither spine? | [Upstream isolation](05-verification.md#tor-upstream-isolation) and [safe restoration order](04-runbook.md#take-a-tor-out-of-service) |
| When does ClusterMesh stop using unreachable backends? | [Cache TTL measurements](05-verification.md#remote-cluster-outage) and [how to repeat the comparison](04-runbook.md#compare-clustermesh-cache-settings) |
| Can another cluster reach a pod in a local namespace? | [Discovery, routing and policy](06-multi-cluster-guidelines.md#2-what-to-share-across-the-clustermesh) |
| What changes on physical servers? | [Bare-metal checklist](00-design-goals.md#moving-to-bare-metal) and [GPU compute fabric](06-multi-cluster-guidelines.md#training-clusters-and-the-compute-fabric) |

## Guides

| Guide | Covers |
|---|---|
| [00 · Design goals](00-design-goals.md) | Target environment, lab boundaries and hardware assumptions |
| [01 · Architecture](01-architecture.md) | Cluster roles, routing, failure domains and GitOps ownership |
| [02 · IP and ASN plan](02-ip-plan.md) | Per-node links, prefixes, pools, filters and plan validation |
| [03 · Design decisions](03-design-decisions.md) | Trade-offs behind the fabric, eBPF datapath, Gateway API and ClusterMesh |
| [04 · Runbook](04-runbook.md) | Build, inspect, change and recover the lab |
| [05 · Verification](05-verification.md) | Fault injection, recorded results, JSON reports, CI and earlier findings |
| [06 · Multi-cluster guidelines](06-multi-cluster-guidelines.md) | Cluster sizing, namespace sharing, policies and operator responsibilities |

## Versions

These versions describe the default lab. Check [the plan](../lab/plan.yaml)
for images, Helm chart pins and any per-cluster overrides.

| Component | Version |
|---|---|
| Cilium | 1.20.5 |
| K3s | v1.36.7+k3s1 |
| FRR | 10.7.1 |
| [Envoy Gateway](../platform/stacks/00-core/overlays/all/envoy-gateway.yaml) | 1.10.1 (Gateway API v1.6) |
| Argo CD | Chart 10.20.9 (v3.6.6) |
| [Tetragon](../platform/stacks/03-security/overlays/disabled/tetragon.yaml) | 1.8.0, opt-in |
| containerlab | 0.78.0 in the recorded lab |

## Diagrams

Open [architecture.html](architecture.html) locally to switch between the
topology and the cluster view. Select an overlay to trace traffic. The
[architecture guide](01-architecture.md) embeds the same views for GitHub.

| Local fragment | Static view |
|---|---|
| No fragment | [Physical topology](images/topology.svg) |
| `#ns` | [External client to Gateway](images/topology-north-south.svg) |
| `#ew` | [Pod to pod across clusters](images/topology-east-west.svg) |
| `#ctl` | [Management, metrics and mesh](images/topology-control-planes.svg) |
| `#iso` | [Public and private routes](images/topology-isolation.svg) |
| `#logic` | [Clusters and control planes](images/clusters.svg) |

## Maintaining the docs

- Change addresses and versions in [`lab/plan.yaml`](../lab/plan.yaml).
  Regenerate configs and update the [address tables](02-ip-plan.md) and diagrams.
- Edit the interactive page first, then regenerate [`images/`](images/)
  from the repository root with the command below.
- Keep dated measurements and run IDs in [Verification](05-verification.md).
  Distinguish the fault window from recovery when quoting a result.
- The [README assets](../assets/readme/) are separate SVGs. In the
  [timeout chart](../assets/readme/timeouts.svg), each mark sits at
  `20 × (started − down)` SVG units from the start of its row. Include
  only requests that timed out and started during the fault. Source run
  IDs and report names are in the SVG comments.

```bash
CHROME=/path/to/chrome-headless-shell python3 docs/tools/export-diagrams.py
```
