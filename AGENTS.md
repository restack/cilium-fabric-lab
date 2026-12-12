# Cilium Fabric Lab - BGP/EVPN Multi-Cluster Kubernetes

> Emulated bare-metal IDC (FRR EVPN/VXLAN leaf-spine, two ToRs per rack, K3s
> nodes dual-homed with L3 ECMP) running Cilium with BGP-advertised node IPs,
> PodCIDRs and LB IPs, ClusterMesh, Envoy Gateway and Argo CD.
> Same 2-phase layout as ziwon/homelab, plus a phase 0 for the fabric.

## Communication Style

- Call me Aaron.
- Korean: casual speech (평어) only; no honorifics (e.g., ~습니다 / ~합니다).
- Keep responses concise and direct.

## Rules Reference

- Fabric / network / Cilium ownership: @.claude/rules/network.md
- ArgoCD App Templates: @.claude/rules/argocd-apps.md
- Kubernetes Rules: @.claude/rules/kubernetes.md
- Coding Style: @.claude/rules/coding-style.md

## Phases

0. **Lab** (`lab/`): containerlab topology rendered from `lab/plan.yaml`
1. **Bootstrap** (`bootstrap/`): Helmfile per cluster - Cilium, fabric BGP
   resources, Argo CD hub. Everything Argo CD itself depends on.
2. **Platform** (`platform/`): Argo CD on the management cluster `c0`, one
   ApplicationSet per cluster; adopts Cilium and runs gateways, observability,
   workloads. `c1`/`c2` are workload clusters in a ClusterMesh; `c0` is not.

## Directory Structure

```
lab/            plan.yaml (source of truth), gen.py, templates/, configs/ (generated)
bootstrap/      helmfile.yaml, releases/{cilium,cilium-fabric,argocd}, hacks/, bases/envs
platform/       gitops/ (ApplicationSet chart), stacks/NN-*/overlays/{mesh,c1,c2,disabled}
tests/          verify.sh (end-to-end)
docs/           goals, architecture, IP plan, design decisions, runbook, verification, guidelines
```

## Common Commands

```bash
just up / just down / just verify [--quick]
just lab gen | check | up | vtysh <router> "<cmd>" | netshoot <node> | curl <ip> <host>
just bootstrap sync <cluster> | diff <cluster> | bgp <cluster> | mesh <cluster>
just platform render <cluster> | validate | publish | register | root | apps
export KUBECONFIG=$PWD/.kube/config   # contexts fabric-c0, fabric-c1, fabric-c2
```

## Conventions

- Change `lab/plan.yaml`, run `just lab gen`; never hand-edit generated files.
- Cilium values: `bootstrap/releases/cilium/values/default.yaml` (shared) +
  `values/clusters/<cluster>.yaml` (generated). Helmfile and Argo CD read both.
- Platform apps: `platform/stacks/{NN}-{category}/overlays/{all|mesh|<cluster>|disabled}/{app}.yaml`;
  per-cluster facts via `@@key@@` tokens.
- Exposure is opt-in: Service label `bgp.fabric.lab/exposure: public|internal`.
- YAML: 2 spaces; comments in English, explain why.

## Important Notes

- The lab runs on the same host as the production homelab. It only creates
  containers and the `fabric-mgmt` docker network (192.168.200.0/24); it never
  touches the host's K3s or its Cilium.
- `bootstrap/secrets/` (mesh CA) and `.kube/` are git-ignored.
- Host kernel >= 6.17 breaks Cilium's embedded Gateway (TPROXY); keep
  `gatewayAPI.enabled: false` and use Envoy Gateway.
