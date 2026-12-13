---
title: "Choose a lab"
sidebar:
  order: 1
---

Start with the first two read-only exercises. The remaining pages explain recorded experiments and include commands for repeating them during a maintenance window.

| Lab | Question | Effect if repeated |
| --- | --- | --- |
| [Gateway](/labs/gateway/) | Why does one IP have four next hops? | Read routes and send HTTP requests |
| [ClusterMesh](/labs/mesh/) | What does an unshared namespace hide? | Read mesh status, policy and Service metadata |
| [Link loss](/labs/link-loss/) | Why did one cable cause more loss than all ToR ports? | Interrupt backends, hub, mesh API and switch ports |
| [Upstream isolation](/labs/upstream/) | Can a server keep choosing a stranded ToR? | Disconnect both spine links for 30 seconds |
| [Remote cluster outage](/labs/cluster-outage/) | When does a remote backend disappear? | Pause all three nodes in `c2` for 180 seconds |

For live exercises, use the [default plan](/reference/ip-plan/) and run commands from the repository root. Complete each recovery check before starting another experiment. Keep the [interruption checklist](/reference/runbook/#after-an-interrupted-verification) handy.

The browser has no connection to your Docker daemon. Changing an overlay or link on this site changes only the illustration.
