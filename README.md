<p align="center">
  <img src="./assets/readme/request.svg" width="100%" alt="Cilium Fabric Lab. The Gateway at 198.19.1.10 in c1 can reach podinfo in c1 or c2. The recorded response named c1.">
</p>

**Which cluster answered your request, and why?** Follow a request through
a Kubernetes Gateway and Cilium ClusterMesh. [Replay a recorded request](https://cilium.restack.tech/)
in your browser or run three K3s clusters on one Linux host.

<p align="center">
  <a href="https://cilium.restack.tech/labs/gateway/">Trace the Gateway</a> ·
  <a href="#quick-start">Quick start</a> ·
  <a href="docs/01-architecture.md">Architecture</a> ·
  <a href="docs/05-verification.md">Experiments</a> ·
  <a href="docs/04-runbook.md">Runbook</a> ·
  <a href="docs/README.md">All docs</a>
</p>

## One Gateway, two possible answers

The [recorded Gateway response](.site/src/content/docs/labs/gateway.md)
says `served by cluster c1`. On `border1`, four distinct next hops in the
public VRF lead to the same VIP, `198.19.1.10/32`. They reach Envoy in
`c1` through two racks. The global `podinfo` Service can also send a
request to `c2`. The response identifies the serving cluster. The exact
switch and Pod for that request are unknown.

Try a different path in the [ClusterMesh exercise](https://cilium.restack.tech/labs/mesh/).
An internal caller in `c1` contacted the Service directly. With every local
backend unready, [all 30 requests reached `c2`](docs/05-verification.md#clustermesh-and-hub-availability).
The management cluster `c0` stays outside the mesh.

## Why did one cable cause more timeouts than a ToR outage?

When all data ports on a top-of-rack (ToR) switch go down, servers lose
carrier and skip that next hop. Pull one cable on a shared segment and
the switch's bridge stays up. The switch can keep forwarding to the
broken link until BGP withdraws the route.

<p align="center">
  <img src="./assets/readme/timeouts.svg" width="100%" alt="Gateway timeouts during each fault. All ToR ports down, 1 of 150. One shared-segment cable down, 28 of 200. Only the two spine links down, 54 of 150.">
</p>

The client opened a new connection every 200 ms with a 500 ms timeout.
The chart shows one example per fault on 2026-12-13. Each bar ends when
recovery begins. See the [full results](docs/05-verification.md#cable-and-tor-port-loss)
for both runs and the recovery windows.

- **One cable.** Across two runs, 23 and 28 of 200 Gateway requests timed out.
  The last failed requests started 21.1–21.9 s after the cut.
- **All ToR ports.** The same runs saw zero and one timeout in 150 requests
  each. [Bringing the ports back](docs/04-runbook.md#take-a-tor-out-of-service)
  also mattered. Restoring server links after the return routes appeared
  avoided the timeouts seen during simultaneous recovery.
- **Only the spine links.** In a [separate experiment](docs/05-verification.md#tor-upstream-isolation),
  servers could still reach the isolated ToR. It remained eligible for ECMP
  and 54 of 150 Gateway requests timed out.

## Quick start

From the repository root, check the generated files and run the offline
tests. These commands need just, Bash, Python 3.10+ with PyYAML and Jinja2,
curl and jq.

```bash
just lab check
just test
```

To run the lab, use Linux 6.8+ with Docker, containerlab 0.78+, Helm 3,
Helmfile 1.x, kubectl, the Cilium CLI, Git and OpenSSL. Allow access to
container images and chart repositories.

> **Before running `just up`** save any existing lab state. It rebuilds
> the whole lab and publishes a working-tree snapshot to the lab's Git server.
> Check that `192.168.200.0/24` is free. For a running lab, follow the
> [runbook](docs/04-runbook.md#inspect-a-running-lab) instead.

```bash
just up
just platform apps
```

Once the applications are Synced and Healthy, inspect the route to the
public Gateway and send a request from the external client.

```bash
just lab vtysh border1 "show ip route vrf public 198.19.1.10"
just lab curl 198.19.1.10 podinfo.fabric.lab
```

Look for the installed `/32` on the border and a `message` naming the
serving cluster in the JSON response. [Follow the packet](docs/01-architecture.md#traffic-paths)
or [choose a fault experiment](docs/05-verification.md#running-the-checks).
Even `just verify --quick` temporarily marks local backends unready.
Use `just down` when you're ready to remove the lab.

## How it fits together

<p align="center">
  <img src="./assets/readme/phases.svg" width="100%" alt="Containerlab builds the network and K3s nodes. Helmfile bootstraps Cilium, BGP and Argo CD. Argo CD then manages Cilium and deploys the platform.">
</p>

[`lab/plan.yaml`](lab/plan.yaml) defines the racks, addresses, ASNs and
clusters. [The generator](lab/gen.py) renders the topology, FRR and K3s
configs, Helmfile environments, Cilium values and Argo CD inventory.
After editing the plan, run `just lab gen` and `just lab check`.
[`just ci`](docs/05-verification.md#pull-request-checks) also renders and
validates the platform manifests without a running lab.

- **Management.** [Helmfile](bootstrap/) installs [Argo CD](platform/) on `c0`.
  The hub manages all three clusters from the private network.
  `c0` also hosts VictoriaMetrics and Grafana and stays outside ClusterMesh.
- **Workloads.** `c1` and `c2` share the `demo` namespace through ClusterMesh.
  Only edge nodes have public links. The [`training` namespace](docs/06-multi-cluster-guidelines.md#2-what-to-share-across-the-clustermesh)
  uses network policy to restrict traffic even though pod IPs are routable.

On the [FRR EVPN/VXLAN fabric](docs/01-architecture.md#fabric), each of
the seven K3s nodes peers with [both ToRs in its rack](assets/readme/hero.svg).
Cilium advertises routes over BGP. Linux uses equal-cost paths (ECMP)
across independent links, without MLAG or LACP.

## What if a whole cluster stops responding?

In a [separate outage experiment](https://cilium.restack.tech/labs/cluster-outage/),
a Pod on `c1-cp` queried `podinfo.demo.svc:9898` every 200 ms, bypassing
the public Gateway. During a 180 s freeze of `c2`, 315 of 900 requests
timed out. The 30 s cache TTL starts when the mesh detects the disconnect.
In this run, the verifier sampled mesh metrics about every two seconds.
It first saw the disconnect at 106.45 s and the remote service count drop
to zero at 136.84 s, measured from the first pause command. The last failed
request started at 134.36 s. Between observed removal and resume,
[all 216 requests reached `c1`](docs/05-verification.md#cache-ttl-comparison-on-2026-12-13).

## Scope

The lab covers frontend Ethernet traffic for applications, Kubernetes APIs
and cluster operations. It runs FRR, K3s and Cilium in containers. It
does not measure physical NIC throughput or require GPUs. See
[rdma-fabric-lab](https://github.com/ziwon/rdma-fabric-lab) for GPU-to-GPU
communication over a separate compute fabric.

For the [IP plan](docs/02-ip-plan.md), [design decisions](docs/03-design-decisions.md),
[bare-metal considerations](docs/00-design-goals.md#moving-to-bare-metal)
and [versions](docs/README.md#versions), start with the [documentation index](docs/README.md).

[MIT license](LICENSE)
