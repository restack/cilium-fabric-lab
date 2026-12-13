---
title: "Two paths per node"
sidebar:
  order: 1
---

A node needs a stable identity even when it loses a link. The lab gives each server two independent routed uplinks and keeps the node IP on a dummy interface. A rack uses a different autonomous system number (ASN) for each top-of-rack switch.

## Separate the route from its next hop

Look up `c1-cp` in the [IP plan](/reference/ip-plan/#nodes). These addresses do different jobs.

| Address | Job |
| --- | --- |
| `10.80.1.11/32` | Node IP on `node0` and both private uplinks |
| `10.81.1.11` | Source of the BGP sessions to the switches |
| `10.81.1.1` and `10.81.1.2` | Next hops on `prv0` and `prv1` |

FRR must resolve the next hop independently of the route it learns. A separate link address lets the switch install the advertised node `/32`. Before Cilium starts, both leaves already advertise the whole rack's node prefix.

## Who chooses the path?

**Leaving a host**, Linux selects a next hop from a static equal-cost multipath (ECMP) route. Private destinations match `10.64.0.0/10`. The edge nodes also have a route to the simulated Internet over `pub0` and `pub1`.

**Entering a rack**, the fabric uses BGP routes advertised by Cilium. A leaf learns specific node addresses, per-node pod subnets and eligible load balancer addresses. EVPN distributes these prefixes as type-5 routes. VXLAN carries packets between the switches.

The [homepage diagram](/) illustrates the host decision. Select **Disconnect prv0**. Losing carrier removes a next hop locally. A switch with both spine links down can still have carrier at its server port. [See how that affects return traffic](/labs/upstream/).

## Keep the routing tables separate

A virtual routing and forwarding instance (VRF) gives each network its own routing table. The public VRF uses L3VNI 50001 for the client and edge Gateways. The private VRF uses 50002 for pods, node addresses, management and internal services.

[Trace the Cilium datapath](/concepts/cilium/) to see where the two networks meet.
