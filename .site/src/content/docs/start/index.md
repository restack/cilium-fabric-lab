---
title: "What the lab teaches"
sidebar:
  order: 1
---

Imagine your monitoring dashboard shows healthy Kubernetes pods, but a client still sees intermittent timeouts. Which switch carried those connections? What happens if the switch can reach the pods but neither of its upstream routers?

You'll work through those questions on a GPU cluster's **frontend network**. It carries API calls, user requests and traffic between services. GPU collectives run on a separate compute network, covered in [RDMA Fabric Lab](https://rdma.restack.tech/).

## Choose a starting point

- **Browser only.** Open the [interactive architecture](/start/architecture/). Trace one request, then [read three fault timelines](/labs/link-loss/). All diagrams and measurements work without a cluster.
- **A clean Linux host.** Follow [Quick start](/start/quick-start/) to validate the plan, build the fabric and reach your first application.
- **An existing lab.** Keep it running. Start with [the Gateway lab](/labs/gateway/) and inspect its installed routes.

## Meet the three clusters

| Cluster | Role | What to look for |
| --- | --- | --- |
| `c0` | Management | Argo CD, Grafana and VictoriaMetrics in the border rack |
| `c1` | Workloads | Two edge nodes in racks 1 and 2, one private control-plane node |
| `c2` | Workloads | Two edge nodes in racks 2 and 3, one private control-plane node |

[Inspect individual nodes and switch ports](/start/plan/) to compare the cluster assignments.

The management cluster sits outside ClusterMesh. Both workload clusters can serve the global `podinfo` Service. Rack 2 hosts an edge node from each. A rack failure can therefore affect both clusters even though they have separate Kubernetes APIs.

## What the numbers mean

The fabric runs FRR, Linux networking and Cilium inside containers on one kernel. The [verification record](/reference/verification/) measures requests during specific faults. It says nothing about physical switch throughput, GPU performance or production availability.

**Next** — [Find the two paths out of a node](/start/architecture/).
