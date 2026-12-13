---
title: "Freeze a workload cluster"
sidebar:
  order: 6
---

Local readiness failover sent 30 of 30 requests to `c2`. Now reverse the situation. A caller on `c1-cp` keeps contacting the global `podinfo.demo.svc:9898` while the entire remote cluster freezes. This path bypasses the public Gateway.

## Two clocks govern removal

Cilium starts the remote cache timer when it detects the disconnect. The following observations are relative to the instant the verifier began pausing the three `c2` nodes.

| Milestone | Default TTL of 0 s | TTL of 30 s |
| --- | ---: | ---: |
| Mesh disconnect observed | 84.97 s | 106.45 s |
| Remote service removed | Never observed | 136.84 s |
| Last timeout started | 179.99 s | 134.36 s |
| Timeouts during the pause | 471 / 900 | 315 / 900 |

In the second run, 106.45 seconds elapsed before detection. Another 30.39 seconds elapsed before the remote service disappeared. All 216 requests from then until resume reached `c1`.

A zero TTL retains cached data indefinitely after disconnection. This helps when the mesh API stops but the workloads remain healthy. A shorter TTL can evict those healthy backends too. The [comparison](/reference/verification/#cache-ttl-comparison-on-2026-12-13) has one run per setting, with different detection times.

## Repeat the default run

:::danger[Freezes all workloads and control-plane processes in c2]
Schedule a maintenance window. The verifier pauses all three `c2` containers for 180 seconds. Their interfaces and the host kernel stay up. A network partition could behave differently.
:::

```bash
just bootstrap mesh c1
just bootstrap mesh c2
just platform apps
```

Once both clusters are healthy and connected, run the experiment separately.

```bash
just verify --cluster-outage
```

```bash
run=tests/results/REPLACE_WITH_RUN_ID
jq '{ttl, disconnect_s, revocation_s, services_removed_s, during_outcomes, recovered}' "$run"/outage.json
```

Recheck the mesh in both directions. The verifier reads the active TTL. For the second run, follow the [cache settings runbook](/reference/runbook/#compare-clustermesh-cache-settings), including restoration of the default on `c1`. Changing the TTL rolls the agents and mesh API on the observing cluster.
