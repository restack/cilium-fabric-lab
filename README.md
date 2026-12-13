<p align="center">
  <img src="./assets/readme/hero.svg" width="100%" alt="Cilium Fabric Lab models a GPU data center frontend on one host. Two spines connect four racks. Each node has uplinks to both ToRs in its rack. The test disables the server and spine ports on leaf1a and measures new requests through the remaining paths.">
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
`just verify` measures how the lab handles faults.

## Recorded results

On 2026-12-13, the [full suite](docs/05-verification.md#full-suite) passed
**108/108 checks** on the running lab after a change to ToR recovery.
The checks allow bounded losses during link faults. They require every
request to succeed from the first restore command onward.

**Restoring a ToR can interrupt traffic.** Bringing all five data ports
on `leaf1a` back in one batch caused two checks to fail in the first run.
On the second run the verifier restored the spine links, waited for return
routes in both VRFs and then enabled the server ports.

| [ToR recovery](docs/05-verification.md#cable-and-tor-port-loss) | Gateway timeouts | API timeouts |
|---|---:|---:|
| All ports together | 4/35 | 6/35 |
| Spine links first, server links after routes returned | 0/85 | 0/85 |

**One broken cable caused more timeouts than losing all ports on a ToR.**
On a shared segment, 11.5–14.0% of new Gateway requests timed out over
40 s. The last failed requests started 21.1–21.9 s after the cut. With all
data ports down on `leaf1a` for 30 s, the two runs recorded zero and one
Gateway timeout in 150 attempts each.

**Losing only the spine links left the ToR eligible for host ECMP.** In a
[separate 30 s test](docs/05-verification.md#tor-upstream-isolation),
the server links stayed up. During isolation, 54/150 Gateway requests
and 71/150 API requests timed out.

**ClusterMesh failover depends on what failed.** With local backends unready,
[`c2` served all 30 requests](docs/05-verification.md#clustermesh-and-hub-availability)
even with the hub and the `c2` mesh API down. In a separate experiment
with all `c2` nodes paused and a 30 s cache TTL, `c1` detected the disconnect
after 106 s and dropped the remote service around 137 s after the pause.
All 216 subsequent requests before resume succeeded locally. With the
default `0s`, timeouts continued through
the last second of the [180-second test](docs/05-verification.md#remote-cluster-outage).

## How it fits together

<p align="center">
  <img src="./assets/readme/phases.svg" width="100%" alt="lab/plan.yaml drives containerlab, Helmfile and Argo CD. just verify measures new connections during cable and ToR port failures.">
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

Nodes use static ECMP over both ToRs. The [failure domain table](docs/01-architecture.md#planes-and-failure-domains)
distinguishes a frozen workload cluster from an untested network partition.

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

**`just up` rebuilds the entire lab**, including any running clusters. Save
state first. For ongoing changes, see the [runbook](docs/04-runbook.md).

```bash
just test      # offline plan, topology and verifier tests
just up        # fabric -> K3s -> Cilium/BGP -> Argo CD -> platform (~10 min)
just verify    # --quick skips resilience and link faults but still toggles podinfo readiness
```

Run [`just ci`](docs/05-verification.md#pull-request-checks) to reproduce
the PR checks without deploying the lab. Helm needs network access to fetch charts.

A full `just verify` run saves [failover reports and individual HTTP samples](docs/05-verification.md#reading-failover-measurements)
in a new directory under `tests/results/`. The quick run skips these measurements.

Run [`just verify --upstream`](docs/05-verification.md#tor-upstream-isolation)
separately to isolate a ToR from its spines. Expect request loss during this test.
[`just verify --cluster-outage`](docs/05-verification.md#remote-cluster-outage)
pauses all three `c2` nodes for 180 seconds to measure the global Service from `c1`.

Explore the running lab before removing it with `just down`.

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
