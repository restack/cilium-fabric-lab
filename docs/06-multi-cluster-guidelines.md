# Multi-Cluster Guidelines

How to size and split clusters, what to share across the ClusterMesh, and how
teams work with the result. The lab (`c0` management + `c1`/`c2` workload) is
one instance of these rules; [01-architecture.md](01-architecture.md) shows how
it is built and [05-verification.md](05-verification.md) what was measured.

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
| Tenant isolation | Namespaces, RBAC, quotas (soft); CRD and operator versions shared by all | Hard boundary; per-team versions possible |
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

The fabric design does not change with cluster size: one
`CiliumBGPClusterConfig` per rack and dynamic BGP neighbors on the leaves work
for three nodes or hundreds. What does change for a large single cluster:

- Kubernetes' published limits (5,000 nodes, 150,000 pods, 110 pods per node)
  are ceilings; API and etcd pressure is felt well before them.
- Every node holds identities and ipcache entries for every pod; watch
  `cilium_bpf_map_pressure`.
- Enable `ciliumEndpointSlice.enabled` to batch endpoint updates and reduce API
  server watch load from cilium-agents.

## 2. What to share across the ClusterMesh

By default (`clustermesh.defaultGlobalNamespace: true`) every namespace is
global: each cluster receives every remote pod's endpoint and identity, even
for `kube-system` or `monitoring`. For production, invert it:

```yaml
# Cilium values (all mesh clusters)
clustermesh:
  defaultGlobalNamespace: false
```

```yaml
# Only namespaces that talk across clusters
apiVersion: v1
kind: Namespace
metadata:
  name: inference
  annotations:
    clustermesh.cilium.io/global: "true"
```

Why: less state per node (ipcache, BPF map pressure), less churn propagated to
every cluster, more headroom in the mesh-wide identity space (about 65,000 with
255 clusters), and pods in local namespaces are invisible to other clusters.

### Rules

1. **Share both ends.** A caller in cluster A and a backend in cluster B only
   connect if *both* namespaces are global.
2. **A global service needs both** a global namespace and the service
   annotation `service.cilium.io/global: "true"`.
3. **Sharing is mesh-wide.** A global namespace is visible to every connected
   cluster. For pairwise or per-service exposure, split the mesh into groups or
   use MCS-API (`ServiceExport` / `ServiceImport`, `clustermesh.mcsapi.enabled`).
4. **Churn costs everyone.** Every pod start/stop in a global namespace is sent
   to every cluster. For large, fast-autoscaling deployments, consider exposing
   them through a Gateway or LB IP instead of the mesh.
5. **Local is not isolated.** Endpoints and identities of local namespaces are
   not synced, so nothing can *discover* them - but on a natively routed
   fabric a pod in another cluster can still *reach* their pod IPs. Measured:
   the connection succeeds and the receiving cluster sees the source as a bare
   IP with identity `world`. Isolate with a policy, as the lab does for
   `training`:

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
| Callers of inference (`app`, API gateway) | yes | Rule 1: both ends |
| Shared data services (feature store online store, model registry) | only if called from another cluster | Per service, only when needed |
| `training` | no | Jobs stay inside one cluster; GPU traffic never crosses clusters |
| `monitoring`, `kube-system`, `argocd`, `envoy-gateway-system` | no | Cluster-local |
| `demo` (lab) | yes | Global `podinfo` service (stands in for `inference`) |
| `training` (lab) | no | `trainer` Service with a global annotation that has no effect; cluster-local policy |

### Measured in the lab

Switching an existing mesh to `defaultGlobalNamespace: false` with only `demo`
annotated (what c1 holds about c2):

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

## 3. Metrics, logs and traces

Collection here is **push from every cluster to `c0`**: vmagent scrapes only its
own cluster and remote-writes to VictoriaMetrics on `c0` (`10.90.3.30`) over
VRF private. That path does not use the ClusterMesh (`c0` is not even a
member), so the sharing rules above do not affect it. Keep logs (a node agent
shipping to a store on `c0`) and traces on the same push model.

| If you ... | Then |
|------------|------|
| Scrape pods of another cluster directly (central pull) | `monitoring` must be global and policies must allow it - prefer per-cluster agents |
| Read Hubble flows or Hubble metrics for traffic to a local remote namespace | The peer shows as `world` / a bare IP; namespace and workload labels are empty |
| Write policies that select another cluster's `monitoring` | That namespace must be global |

## 4. How teams work with it

| Team | Owns | How |
|------|------|-----|
| Platform | Clusters, Cilium, BGP/fabric config, gateways, observability, the management cluster | GitOps: `lab/plan.yaml` + `platform/`; upgrades canary one cluster first |
| Service / ML teams | Their namespaces (or a dedicated cluster when they need special hardware, CRD versions or compliance) | PRs adding apps under `platform/stacks/*/overlays/*`; quotas per namespace |
| Network team | Leaves, spines, prefix filters | Review plan changes that add racks, VRFs or prefixes |

Working agreements:

- Every change is a Git PR; nobody `helm upgrade`s or `kubectl edit`s a
  cluster (break-glass excepted, see the runbook).
- Each cluster has a named owning team and on-call.
- New cross-cluster calls come with a request to make both namespaces global.
- New clusters are added through the plan (IDs, CIDRs, racks) so addressing
  and mesh membership stay consistent.
