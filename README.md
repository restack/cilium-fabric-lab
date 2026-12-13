<p align="center">
  <img src="./assets/readme/hero.svg" width="100%" alt="Cilium Fabric Lab: the frontend fabric of a GPU data center, built, broken and measured on one host. Two spines and four racks with a ToR pair each; every Kubernetes node has an uplink to both ToRs of its rack, so powering off one ToR leaves the rack running on the other. 108 of 108 checks passed on a lab built from scratch.">
</p>

<p align="center">
  <a href="docs/01-architecture.md">Architecture</a> ·
  <a href="docs/05-verification.md">Verification</a> ·
  <a href="docs/03-design-decisions.md">Decisions</a> ·
  <a href="docs/04-runbook.md">Runbook</a> ·
  <a href="docs/06-multi-cluster-guidelines.md">Multi-cluster guidelines</a> ·
  <a href="LICENSE">MIT</a>
</p>

Cilium Fabric Lab builds the frontend network of a bare-metal GPU data center
on one host: an FRR EVPN/VXLAN leaf-spine with a ToR pair per rack,
Kubernetes nodes dual-homed to both ToRs with plain L3 ECMP, Cilium 1.20
announcing node IPs, PodCIDRs and LB IPs over BGP, a ClusterMesh between the
workload clusters, and a management cluster whose Argo CD owns everything
after day 0. One plan renders every switch, node and Helm config, and
`just verify` proves the result by breaking it.

## Proof

The last recorded full run started from a lab built from scratch with `just up`
on 2026-12-12. It predates the [stricter verification checks](docs/05-verification.md).
The previous verifier could pass partial ClusterMesh results and count HTTP
errors as successful connections. A fresh lab run is pending.

```text
$ just verify
...
108 passed, 0 failed
```

The run logs were summarized as follows in the original report.

- **A ToR powers off.** Every port of `leaf1a` goes down, taking one uplink
  from the c1 API server and from an edge node. 0-1 of ~145 new connections
  to the public Gateway failed, none of 144 to the API server's node IP, and
  every node of the rack kept its session to the other ToR.
- **One cable is pulled.** 12-13% of new connections failed for 21-23 s,
  bounded by the BGP hold time plus graceful restart, against 18-31% before
  the nodes were dual-homed.
- **Isolation.** The external client has no route to pod IPs, node IPs,
  internal LB IPs or the management cluster, and VRF public carries no
  private prefix.
- **ClusterMesh.** A global service spreads over both workload clusters,
  fails over 30/30 when the local backends go unready, and keeps working with
  the management cluster paused and one ClusterMesh API down. Only annotated
  namespaces are shared.
- **GitOps.** 33 Argo CD applications are Synced and Healthy, Cilium included
  on every cluster.

## How it fits together

<p align="center">
  <img src="./assets/readme/phases.svg" width="100%" alt="lab/plan.yaml renders phase 0, the containerlab fabric with FRR ToR pairs and dual-homed K3s nodes, and phases 1 and 2, Helmfile on day 0 and Argo CD after that. just verify runs 108 checks and breaks the fabric on purpose: it pulls a cable and powers off a ToR, then measures what users lose.">
</p>

`lab/plan.yaml` holds addresses, ASNs, racks, versions and toggles.
`just lab gen` renders the containerlab topology, every FRR and K3s config,
the Helmfile environments, the per-cluster Cilium and BGP values and the
Argo CD cluster list from it. Helmfile installs Cilium, the fabric BGP
resources and Argo CD on day 0; from then on Argo CD on the management cluster
owns all of it, Cilium included.

Each Kubernetes node:

| Interface | Where | Carries |
|-----------|-------|---------|
| `node0` | Dummy interface | The node IP, a `/32` that Cilium announces to both ToRs |
| `prv0`, `prv1` | VRF private on ToR a / b | PodCIDR and internal LB IPs; every node |
| `pub0`, `pub1` | VRF public on ToR a / b | Public LB IPs; edge nodes only |

Data routes are ECMP over both ToRs, so losing a ToR or a cable only removes
a next hop. [docs/01-architecture.md](docs/01-architecture.md) has the full
topology and the traffic paths.

## Scope

This is the **frontend fabric** of a GPU data center: Kubernetes, storage
access, ingress and control-plane traffic on Ethernet. GPU-to-GPU traffic of
training jobs runs on a separate compute fabric (rail-optimized RoCE or
InfiniBand, one NIC per GPU) that this fabric does not carry and Cilium does
not manage. [rdma-fabric-lab](https://github.com/ziwon/rdma-fabric-lab) covers
that side: RDMA, subnet management, congestion control and rail networks for
pods.

To combine them, make one cluster per compute fabric the training cluster
(for example `c2`): its GPU nodes keep their frontend uplinks here and also
attach to the rails through Multus and the NVIDIA Network Operator. Inference
stays in the other clusters, joined by the ClusterMesh. See
[docs/06-multi-cluster-guidelines.md](docs/06-multi-cluster-guidelines.md#training-clusters-and-the-compute-fabric).

## Deployability

Emulated, not simulated: FRR, K3s, Cilium and Argo CD run unmodified, and
only the servers and switches are containers. BGP sessions, ECMP and failover
timings come from the real software.

| Layer | On bare metal |
|-------|---------------|
| `bootstrap/` (Helmfile: Cilium, BGP and LB IPAM resources, Argo CD) | Deploys as is, rendered from the same plan |
| `platform/` (Argo CD ApplicationSets, Gateways, observability) | Deploys as is; the demo workloads are optional |
| Switch configs (`lab/configs/<router>/`) | `frr.conf` is reusable on FRR-based NOSes (SONiC, Cumulus). The VRF, VXLAN and bridge setup in `init.sh` is Linux `ip` commands and needs a per-NOS renderer; other vendors need a translation |
| Host networking (`lab/scripts/node-init.sh`) | Lab only: it runs as the container's PID 1. On bare metal the same settings (`node0`, `/32` on the uplinks, ECMP routes, sysctls) belong in netplan or systemd-networkd, rendered from the plan |
| K3s config (`lab/configs/<node>/config.yaml`) | Usable as `/etc/rancher/k3s/config.yaml`; installing the OS, packages and Kubernetes on bare metal is not covered |

Lab-only settings to replace before a real deployment:

- `cilium.containerNodes: false` in the plan (cgroup root, bandwidth manager)
- the `fabric.lab` label domain, with a domain you own
- the in-fabric soft-serve with anonymous push, with your Git server
- the default K3s token, the `client` / `ops` hosts and the management bridge
- Argo CD `server.insecure` (the ops Gateway has no TLS yet)
- the mesh CA in `bootstrap/secrets/`, with a secret manager
- the default StorageClass (K3s `local-path`)

Host provisioning for a GPU region (inventory, interface naming, containerd,
kubeadm) is what the fleet code of
[rdma-fabric-lab](https://github.com/ziwon/rdma-fabric-lab) does; the two
combine.

## Quick start

You need Docker, containerlab >= 0.78, just, helm 3, helmfile 1.x, kubectl,
cilium-cli, jq and python3 with PyYAML and Jinja2, on Linux >= 6.8 (netkit).

```bash
just test      # offline plan, topology and verifier tests
just up        # fabric -> K3s -> Cilium/BGP -> Argo CD -> platform (~10 min)
just verify    # --quick skips resilience and link faults but still toggles podinfo readiness
just down      # remove every container of the lab
```

Run [`just ci`](docs/05-verification.md#pull-request-checks) to reproduce
the PR checks without deploying the lab. Helm needs network access to fetch charts.

A full `just verify` run saves [failover reports and individual HTTP samples](docs/05-verification.md#reading-failover-measurements)
in a new directory under `tests/results/`. The quick run skips these measurements.

Then look around:

```bash
export KUBECONFIG=$PWD/.kube/config      # contexts: fabric-c0, fabric-c1, fabric-c2
just lab vtysh border1 "show ip route vrf public"
just lab curl 198.19.1.10 podinfo.fabric.lab
just bootstrap bgp c1
just platform apps
```

## Docs

Reading paths by role are in [docs/README.md](docs/README.md).

| Document | What it holds |
|----------|---------------|
| [Design goals](docs/00-design-goals.md) | Target environment, requirements and the pitfalls the design must handle |
| [Architecture](docs/01-architecture.md) | Clusters and failure domains, fabric, nodes, traffic paths; interactive in `docs/architecture.html` |
| [IP and ASN plan](docs/02-ip-plan.md) | Address families, racks and ToRs, every node's addresses |
| [Design decisions](docs/03-design-decisions.md) | 28 decisions with their trade-offs, measured where it matters |
| [Runbook](docs/04-runbook.md) | Bring-up, day-2 Cilium and BGP changes, adding nodes, taking a ToR out of service |
| [Verification](docs/05-verification.md) | Every check, the failover measurements and the findings made while building |
| [Multi-cluster guidelines](docs/06-multi-cluster-guidelines.md) | Sizing, mesh sharing, training clusters and the compute fabric, team model |

## Repository

| Path | Contents |
|------|----------|
| `lab/` | Phase 0: `plan.yaml`, `gen.py` and its templates, the generated FRR and K3s configs and the containerlab topology |
| `bootstrap/` | Phase 1: Helmfile per cluster for Cilium, the fabric BGP and LB IPAM resources, and Argo CD on the management cluster |
| `platform/` | Phase 2: one ApplicationSet per cluster and the stacks it deploys (`00-core`, `02-o11y`, `03-security`, `05-workloads`) |
| `tests/verify.sh` | End-to-end checks, including the cable and ToR failovers |
| `docs/` | Goals, architecture, IP plan, decisions, runbook, verification and guidelines |

The layout follows [ziwon/homelab](https://github.com/ziwon/homelab):
Helmfile bootstrap, then an Argo CD app-of-apps over
`platform/stacks/*/overlays/*`.

## Safety

The lab creates only containers and the `fabric-mgmt` Docker network
(192.168.200.0/24). It never touches the host's own Kubernetes or Cilium, and
`just down` removes every container of the lab, including those of routers
renamed in the plan since the last deploy.

## Versions

| Component | Version |
|-----------|---------|
| Cilium | 1.20.5 |
| K3s | v1.36.7+k3s1 |
| FRR | 10.7.1 |
| Envoy Gateway | 1.10.1 (Gateway API v1.6) |
| Argo CD | chart 10.20.9 (v3.6.6) |
| Tetragon (opt-in) | 1.8.0 |
| containerlab | 0.78.0 |

## License

MIT (`LICENSE`).
