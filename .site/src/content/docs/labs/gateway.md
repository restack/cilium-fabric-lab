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
