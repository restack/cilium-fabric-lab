---
title: "From BGP to an Envoy proxy"
sidebar:
  order: 2
---

Cilium has two jobs in this request. Its BGP control plane makes a service address reachable from the fabric. Its eBPF datapath selects a local proxy when the packet reaches an edge node.

## Advertise only the intended addresses

The plan assigns a public load balancer pool to each workload cluster. In `c1` the pool is `198.19.1.0/24`. The edge Gateway uses `198.19.1.10`. Cilium LB IPAM allocates the address and advertisement selectors match Services by exposure label.

| Session | Peers | Advertisements |
| --- | --- | --- |
| Private | Every node to both ToRs | Node `/32`, per-node PodCIDR and internal LB addresses |
| Public | Edge nodes to both ToRs | Public LB addresses for eligible Services |

The switch checks the prefix length and allowed range. A valid pool in Kubernetes still needs to fit the [switch prefix filters](/reference/ip-plan/#validating-changes).

## Follow the HTTP flow

![Public paths to the c1 edge Gateway through racks 1 and 2](/figures/topology-north-south.svg)

1. The border sends the request to one of four leaf tunnel endpoints.
2. The leaf forwards it to an edge node. Cilium processes traffic arriving on both `pub0` and `pub1`. With `externalTrafficPolicy: Local`, the receiving node selects a local Envoy proxy and preserves the client IP.
3. Envoy matches the HTTP host name and opens a backend connection. A global Service can select a pod in either workload cluster. That leg uses the private fabric.
4. The proxy's response to the client leaves through a public uplink.

For Kubernetes Services, Cilium replaces kube-proxy. Envoy Gateway supplies the Gateway API implementation. The [design decisions](/reference/design-decisions/#gateway-api) explain the host-kernel constraint that led to this split.

**Check your understanding.** A `c2` response through the `c1` Gateway tells you where the backend ran. It cannot identify which public link carried the request.

[Explore cluster identity](/concepts/mesh/) or [inspect the live route](/labs/gateway/).
