---
title: "Monitor and recover the lab"
sidebar:
  order: 2
---

Start with the path that failed. The management plane, ClusterMesh and packet forwarding can lose connectivity independently.

## Find the affected plane

| Symptom | First check | Next observation |
| --- | --- | --- |
| Gateway has no route | `just bootstrap routes c1` | Public BGP sessions and local proxy readiness |
| Remote backends disappear | `just bootstrap mesh c1` | Check the other direction, then the remote service count |
| Argo CD is unavailable | `just platform apps` | Probe the edge Gateways independently |
| A switch has just restarted | `just lab vtysh leaf1a "show bgp summary"` | Verify return routes before reopening the server links |

## Inspect central metrics

Each cluster runs a local vmagent. It sends samples over the private VRF to VictoriaMetrics on `c0` at `10.90.3.30`. The path works independently of ClusterMesh. If central metrics stop, check local service traffic before declaring a workload outage.

From a lab checkout with its own kubeconfig, open a local port forward.

```bash
export KUBECONFIG="$PWD/.kube/config"
kubectl --context fabric-c0 -n monitoring port-forward svc/grafana 3000:80
```

Open `http://localhost:3000` and stop the forward with Ctrl+C when finished. Use the [access table](/reference/runbook/#access) for Hubble and Argo CD.

## After a fault

Read the run directory first. For a switch fault, check the private and public return routes on the affected device.

```bash
just lab vtysh leaf1a "show ip route vrf public 203.0.113.10"
just lab vtysh leaf1a "show ip route vrf private 10.89.0.10"
```

For a paused cluster, verify container state, node readiness, both mesh directions and Argo CD reconciliation. Follow the [interruption checklist](/reference/runbook/#after-an-interrupted-verification) to restore only the resources changed by the verifier.

Before moving to hardware, revisit the [bare-metal checklist](/reference/design-goals/#moving-to-bare-metal) and [multi-cluster guidelines](/reference/multi-cluster-guidelines/).
