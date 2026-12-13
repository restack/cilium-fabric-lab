---
title: "Isolate a ToR from both spines"
sidebar:
  order: 5
---

A reachable next hop can lose the rest of its network. In this experiment `leaf1a` loses both spine links. Its three server-facing ports stay up, and the hosts can still reach the switch.

## Predict the return path

Open the [control-plane overlay](/architecture.html#ctl). An operator at `10.89.0.10` contacts the API on `10.80.1.11`. A request can arrive through the surviving path, yet the node can send the reply through the isolated switch. Neither carrier nor neighbor reachability tells Linux whether that switch has a route to the operator.

## Compare both probes

In [the recorded run](/reference/verification/#observation-on-2026-12-13), the isolated leaf lost its routes to both `client` and `ops`. The twin retained them.

| New requests | During isolation | After restoration began |
| --- | ---: | ---: |
| Gateway timeouts | 54 / 150 | 9 / 75 |
| API timeouts | 71 / 150 | 8 / 75 |

The node still chose `leaf1a` for 21 of 32 example TCP route lookups. Those lookups establish eligibility. They do not identify the path of a particular timed-out request.

## Repeat the isolation

:::danger[Interrupts Gateway and API traffic]
Use a disposable lab. This separate experiment disconnects both upstream links for 30 seconds. Keep access to the Docker host for [recovery](/reference/runbook/#after-an-interrupted-verification).
:::

```bash
just verify --upstream
```

Replace the directory name with the one printed by the verifier.

```bash
run=tests/results/REPLACE_WITH_RUN_ID
jq '{target, ports, leaves, node}' "$run"/isolated.json
jq '{path, phases, clean_tail, recovered}' "$run"/upstream-*.json
```

Compare `before.json`, `isolated.json` and `restored.json`. This experiment checks a healthy baseline and at least 25 consecutive successes at the end of each path. A successful recovery verdict can coexist with heavy loss during isolation.

For planned work, [restore the two spine sessions and return routes](/reference/runbook/#take-a-tor-out-of-service) before reconnecting servers.
