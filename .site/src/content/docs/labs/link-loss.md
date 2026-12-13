---
title: "One cable or an entire switch?"
sidebar:
  order: 4
---

A server loses carrier when all ports on its top-of-rack switch go down. Linux can exclude that next hop immediately. With a single cable down on a shared segment, the switch's bridge can stay up and the fabric can keep forwarding toward an unreachable server.

## Read the timeline

![Gateway request timeouts on all-port, shared-cable and upstream failures](/figures/timeouts.svg)

Each tick marks when a new request that ultimately timed out **started**. The client opened a connection every 200 ms, even while a previous request was waiting for its 500 ms timeout. The bars end at the first restore command.

| Fault | Timed out during the fault | Last timed-out start |
| --- | ---: | ---: |
| All data ports on `leaf1a` | 1 of 150 | 0.114 s |
| One public cable on `leaf2a` | 28 of 200 | 21.909 s |
| Only the spine links on `leaf1a` | 54 of 150 | 29.501 s |

The first two rows come from [the second full run](/reference/verification/#cable-and-tor-port-loss) on December 13, 2026. The third comes from the [separate upstream run](/reference/verification/#tor-upstream-isolation) that day. Probe timing bounds what we know about recovery.

## Explain the difference

One public link on `c1-w2` went down for 40 seconds. The 9-second BGP hold timer and 15-second graceful restart window could keep stale routes around for up to 24 seconds. The final timeout began inside that window. The first run also had a late failure at 21.112 seconds.

The all-port test lasted 30 seconds. Both rack nodes retained their private sessions to `leaf1b`. **Restoration was a separate risk.** Restoring all ports together produced four Gateway and six API timeouts after restoration started in the first run. In the second, server ports reopened only after both return routes appeared. All 85 recovery requests per path succeeded.

## Repeat on a disposable lab

:::danger[Disruptive full suite]
This also changes pod readiness, pauses the hub and stops the remote mesh API. Plan a maintenance window and read the [interruption checklist](/reference/runbook/#after-an-interrupted-verification) first.
:::

```bash
just verify
```

Use the run directory printed by the command.

```bash
run=tests/results/REPLACE_WITH_RUN_ID
jq '{path, phases, last_failure_s, passed}' "$run"/{cable,tor-north,tor-east}.json
```

Check the healthy baseline and the recovery phase separately. All requests starting at or after the first restore command must succeed. Read the [verdict rules](/reference/verification/#reading-failover-measurements) before comparing percentages.

**Next** — [Leave the server cables connected and remove the spine links](/labs/upstream/).
