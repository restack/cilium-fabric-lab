---
title: "Trace a Gateway request"
sidebar:
  order: 2
---

**Read-only exercise.** Use a running lab with both `c1` edge proxies Ready. The target is `198.19.1.10`. Before running a command, open the [north-south overlay](/architecture.html#ns) and count the top-of-rack switches that can reach its proxies.

## 1. Inspect the border

```bash
just lab vtysh border1 "show ip route vrf public 198.19.1.10"
```

The following lines are an excerpt from the running default lab. The asterisks mark installed next hops. FRR can print a second copy of each candidate because both spines relay the route.

```text
Routing entry for 198.19.1.10/32
  Known via "bgp", distance 20, metric 0, vrf public, best
  * 10.255.0.11, via br50001 onlink, weight 1
  * 10.255.0.12, via br50001 onlink, weight 1
  * 10.255.0.21, via br50001 onlink, weight 1
  * 10.255.0.22, via br50001 onlink, weight 1
```

Match the addresses to the [VTEP table](/reference/ip-plan/#racks-and-tors). The first pair belongs to rack 1 and reaches `c1-w1`. The other pair belongs to rack 2 and reaches `c1-w2`.

### Why do four next hops appear for one VIP?

In **Cilium Fabric Lab**, each of the two racks has two ToRs with distinct VTEPs. That gives border1 four ways into `c1` for `198.19.1.10/32`. The global Service can still select a backend in either `c1` or `c2`. The management cluster `c0` stays outside ClusterMesh.

Compare [EVPN Fabric Lab 08](https://evpn.restack.tech/labs/08-kubernetes-cilium/#move-the-backend-and-withdraw-the-vip). There, moving the only ready backend changes which leaf originates `172.30.80.10/32` under `Local`. Under `Cluster`, leaf1 and leaf2 both keep originating it. Each leaf contributes two reflected paths, so four BGP paths give `border1` **two** distinct next hops. [Lab 04](https://evpn.restack.tech/labs/04-symmetric-irb/eve-ng/#check-both-sides-of-the-handoff) traces two reflected paths back to a single VTEP.

The EVPN examples include offline recordings. A live Lab 08 run uses its own kind cluster. You can finish this Gateway exercise with Cilium Fabric Lab alone.

## 2. Ask the application

```bash
just lab curl 198.19.1.10 podinfo.fabric.lab | jq -r .message
```

One observed response was `served by cluster c1`. Try several new requests. A `c2` response is also valid because Envoy can use the global `podinfo` Service. The Gateway IP stays fixed.

## 3. Work backwards if a path is missing

```bash
export KUBECONFIG="$PWD/.kube/config"
just bootstrap bgp c1
just bootstrap routes c1
just platform apps
```

Check the two public sessions on each edge node, then look for the advertised `/32`. If only two next hops are installed, inspect the corresponding rack's sessions and local Envoy endpoints. If all four routes exist but HTTP fails, check Gateway readiness and the `Host` header.

[Inspect the remote backends next](/labs/mesh/).
