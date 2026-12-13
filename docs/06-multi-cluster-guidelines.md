# Multi-Cluster Guidelines

[Docs](README.md) · [Cluster placement](#1-one-large-cluster-or-several-smaller-ones) · [Namespace sharing](#2-what-to-share-across-the-clustermesh) · [Failure modes](#when-a-remote-backend-disappears)

The [default lab](01-architecture.md#clusters-and-roles) runs management on
`c0` and shares selected workload state between `c1` and `c2`. The placement
examples below extend that model to larger deployments. The lab has seven
nodes and does not measure capacity at those scales.

## 1. One large cluster or several smaller ones

Rule of thumb: **put things that fail together and are upgraded together in the
same cluster**. Avoid both extremes - one cluster for everything, and one
cluster per application.

| | One cluster, hundreds of nodes | Several clusters, tens of nodes each |
|---|---|---|
| Operations | One control plane, one set of add-ons, one deploy target | One per cluster; needs fleet automation (GitOps hub, generated config) |
| Utilization | The scheduler sees everything; large GPU jobs fit in one place | Capacity is fragmented; a job can never exceed one cluster |
| Blast radius | API server / etcd trouble, a bad CNI upgrade or a bad admission webhook hits everything | Contained to one cluster |
| Upgrades | Long, all-or-nothing, hard to canary | Cluster by cluster; canary with per-cluster version pins (`clusters[].versions` in the plan) |
| Tenant isolation | Namespaces, RBAC, quotas (soft); CRD and operator versions shared by all | Independent API servers and operator versions. Network isolation still needs policy. |
| Scale pressure | etcd size, API watch load (a kubelet and a cilium-agent per node), identities and ipcache entries grow with every pod | Small per cluster; remote state only for shared namespaces |
| Networking | Native service discovery | ClusterMesh, global services, CIDR and cluster-ID planning |
| Observability | One place | Central collection required (here: `c0`) |

### Typical split

- **By environment**: prod / stage / dev.
- **By failure domain**: region, zone, or a group of racks. Align cluster
  boundaries with what fails together (power, spine pair, rack row).
- **By criticality or tenant**: core services, regulated workloads, teams that
  need special hardware or different CRD/operator versions.
- **Management apart from workloads**: a small cluster for Argo CD, metrics
  and dashboards (here `c0`), outside the mesh and the public network.

### AI / ML split

| Workload | Shape | Why |
|----------|-------|-----|
| Training | One large GPU cluster per GPU pod (group of racks on one high-speed fabric) | Gang-scheduled jobs need many GPUs at once; NCCL/RDMA traffic must stay inside one fabric and one cluster |
| Inference | The same deployment in two or more clusters (zones or regions) | To survive a cluster outage, test both removal of unreachable backends and client routing to a healthy Gateway |
| Batch across clusters | Dispatch jobs to whichever cluster has capacity (e.g. Kueue MultiKueue) | Recovers some of the utilization lost by splitting |

### Training clusters and the compute fabric

This fabric is the frontend network. GPU-to-GPU traffic of a training job
runs on a separate compute fabric: rail-optimized RoCE or InfiniBand, one NIC
per GPU, lossless or congestion-controlled. This repository does not model it;
[rdma-fabric-lab](https://github.com/ziwon/rdma-fabric-lab) does. A training
cluster spans both:

| Network | Carries | Managed by |
|---------|---------|------------|
| Frontend (this fabric) | Node IPs, pods, storage access, ingress, control planes | Cilium (BGP, native routing) |
| Compute (rails) | NCCL / RDMA between GPUs | Multus + NVIDIA Network Operator (RDMA device plugin, IPAM), not Cilium |

- **One training cluster per compute fabric.** A job must not span two
  fabrics, and the cluster boundary is where that is enforced. For example,
  make `c2` the training cluster and keep inference in `c1`.
- **Keep rail NICs out of Cilium.** `devices` lists only `eth0`, `prv+` and
  `pub+`, so rail NICs get no Cilium program. Do not switch to device
  auto-detection on GPU nodes.
- **GPU nodes are private-only on the frontend** (no `edge: true`). Ingress
  belongs on CPU edge nodes.
- **Do not carry RDMA over this EVPN/VXLAN fabric.** A small deployment may
  share switches between frontend and compute, but on separate ports and
  traffic classes with plain L3 RoCE (PFC/ECN), not through VXLAN.
- **Training namespaces stay local.** No `clustermesh.cilium.io/global`, a
  cluster-local policy like the `training` example below, and egress denied
  by default: model weights and datasets are what needs protecting.

### Scaling one cluster on this fabric

The generator groups BGP peers by rack and node role. Dynamic neighbors
avoid per-node switch configuration. Capacity still depends on the address
plan, the number of peers and prefixes per leaf, and the amount of remote
state held by each node.

- With a `/16` pool and `/24` per node, each cluster has 256 node subnets.
  Check [pool sizes and filters](02-ip-plan.md#validating-changes) before scaling.
- Track API and etcd load alongside BPF map pressure and ipcache size.
- Consider `ciliumEndpointSlice.enabled` to batch endpoint updates. Measure
  the effect on watch load and convergence in the target environment.

## 2. What to share across the ClusterMesh

The lab opts into sharing. Both clusters set `defaultGlobalNamespace: false`.
Only [`demo`](../platform/stacks/05-workloads/overlays/mesh/namespaces.yaml)
is global. The following example applies the same model to an inference
namespace.

```yaml
# Cilium values (all mesh clusters)
clustermesh:
  defaultGlobalNamespace: false
```

```yaml
# Export the identities and endpoints that remote clusters need
apiVersion: v1
kind: Namespace
metadata:
  name: inference
  annotations:
    clustermesh.cilium.io/global: "true"
```

Limiting exports reduces the number of remote endpoints and identities
held by each cluster. It does not change the fabric's PodCIDR routes.

### Rules

1. **Share both ends for identity-aware policy.** Mark the caller and backend
   namespaces global when peers need remote workload identities. The
   [direct pod IP experiment](05-verification.md#clustermesh-namespace-sharing)
   shows why discovery and reachability need separate checks.
2. **A global service needs both** a global namespace and the service
   annotation `service.cilium.io/global: "true"`.
3. **Sharing is mesh-wide.** A global namespace is visible to every connected
   cluster. For pairwise or per-service exposure, split the mesh into groups or
   use MCS-API (`ServiceExport` / `ServiceImport`, `clustermesh.mcsapi.enabled`).
4. **Churn costs everyone.** Every pod start/stop in a global namespace is sent
   to every cluster. For large, fast-autoscaling deployments, consider exposing
   them through a Gateway or LB IP instead of the mesh.
5. **Enforce isolation with policy.** In the lab a caller from an unshared
   namespace could still reach a remote training pod by IP before policy
   enforcement. The destination saw the source as `world`. The
   [training policy](../platform/stacks/05-workloads/overlays/mesh/training.yaml)
   permits same-namespace callers in the local cluster and host probes.

   ```yaml
   apiVersion: cilium.io/v2
   kind: CiliumNetworkPolicy
   metadata:
     name: cluster-local-only
     namespace: training
   spec:
     endpointSelector: {}
     ingress:
       - fromEndpoints: [{}]     # same namespace, this cluster (policyDefaultLocalCluster)
       - fromEntities: [host]    # kubelet probes
   ```

   Add `monitoring` to `fromEndpoints` if the pods expose metrics.
6. **Switching an existing mesh** removes remote state for namespaces that are
   not annotated. Inventory cross-cluster calls first (Hubble flows with
   `cluster` labels) and annotate before flipping the default.
7. **Namespaces created by Argo CD** (`CreateNamespace=true`) need the
   annotation declared in Git: the lab owns them in one app
   (`platform/stacks/05-workloads/overlays/mesh/namespaces.yaml`) so the
   sharing decision is reviewed like any other change.

### Example

| Namespace | Global | Reason |
|-----------|--------|--------|
| `inference` | yes | Model endpoints in both clusters behind a global Service for load sharing and local readiness failover |
| Callers of inference (`app`, API gateway) | yes | Remote ingress policy selects the caller's identity |
| Shared data services (online feature store, model registry) | if needed | Share only where remote discovery or identity matters |
| `training` | no | Keep jobs inside one cluster and restrict ingress by policy |
| `monitoring`, `kube-system`, `argocd`, `envoy-gateway-system` | no | Cluster-local |
| `demo` (lab) | yes | Global `podinfo` service (stands in for `inference`) |
| `training` (lab) | no | `trainer` Service with a global annotation that has no effect; cluster-local policy |

### Measured in the lab

The [original namespace experiment](05-verification.md#clustermesh-namespace-sharing)
measured what `c1` held about `c2` before and after enabling opt-in sharing.
Only `demo` was annotated.

| | Before (all namespaces global) | After (`demo` only) |
|---|---|---|
| Remote endpoints (KVStoreMesh) | 16 | 4 |
| Remote identities | 13 (`demo`, `envoy-gateway-system`, `kube-system`, `monitoring`) | 5 (`demo`) |
| ipcache entries for c2 pod IPs (one node) | 25 | 13 |
| `trainer` global Service from c1 | c1 and c2 backends | c1 backends only |
| `podinfo` global Service from c1 | c1 and c2 | c1 and c2 (unchanged) |
| Metrics on `c0` | c0, c1, c2 | c0, c1, c2 (unchanged) |

Order used: annotate the namespaces first, then flip the default (rule 6). The
flip is a Cilium config change, so agents and `clustermesh-apiserver` roll once.

### When a remote backend disappears

Treat readiness, mesh connectivity and client access to a Gateway as
separate signals.

| Failure | Observation in the lab |
|---|---|
| Local podinfo backends unready | [All 30 requests reached `c2`](05-verification.md#clustermesh-and-hub-availability) in each run, including the case with `c0` paused and the `c2` mesh API stopped. |
| All `c2` processes paused | At the default `0s` TTL, timeouts continued through the last second of the 180 s window. A 30 s TTL removed the remote service about 137 s after the pause. |
| One cluster's public Gateway unreachable | The Gateways have different IPs. The lab does not redirect clients between them. |

The [cache comparison](05-verification.md#remote-cluster-outage) measured
one freeze per setting. Detection time varied. A pod-network partition
could leave mesh connections up, so cache expiry alone cannot establish
application health. Use the [runbook](04-runbook.md#compare-clustermesh-cache-settings)
to repeat the comparison.

## 3. Metrics, logs and traces

Each vmagent scrapes its own cluster and sends metrics to VictoriaMetrics
on `c0` (`10.90.3.30`) over the private VRF. This path works independently
of ClusterMesh and namespace sharing. A future logging or tracing stack
could use the same pattern with local collectors and a central store.

| If you ... | Then |
|------------|------|
| Scrape pods of another cluster directly (central pull) | Check routes and ingress policy. Share `monitoring` if the policy needs its remote identity. |
| Inspect traffic from an unshared namespace in another cluster | Hubble may show `world` or a bare IP without namespace and workload labels. |
| Write policies that select another cluster's `monitoring` | That namespace must be global |

## 4. How teams work with it

| Team | Owns | How |
|------|------|-----|
| Platform | Clusters, Cilium, BGP/fabric config, gateways, observability, the management cluster | GitOps: `lab/plan.yaml` + `platform/`; upgrades canary one cluster first |
| Service / ML teams | Their namespaces (or a dedicated cluster when they need special hardware, CRD versions or compliance) | App definitions under `platform/stacks/*/overlays/*` and quotas per namespace |
| Network team | Leaves, spines, prefix filters | Review plan changes that add racks, VRFs or prefixes |

### Suggested working agreements for teams

- Keep changes in Git and use the [day-2 workflow](04-runbook.md#day-2-change-cilium).
  Use [break-glass recovery](04-runbook.md#break-glass-argo-cd-unavailable-or-a-bad-cilium-change)
  when the controller cannot reconcile.
- Each cluster has a named owning team and on-call.
- Review which services and identities a new cross-cluster call needs.
  Document the namespace sharing decision and the policy that permits the call.
- New clusters are added through the plan (IDs, CIDRs, racks) so addressing
  and mesh membership stay consistent.
