---
title: "Operate the GitOps hub"
sidebar:
  order: 1
---

The GitHub repository hosts the project and this tutorial. The Argo CD hub watches a different repository on the lab's private Git server. A push to GitHub alone leaves the running lab untouched.

## Trace ownership

1. `lab/plan.yaml` describes racks, ASNs, addresses and cluster versions. The generator writes the files consumed by containerlab, Helmfile and Argo CD.
2. Helmfile installs Cilium and the BGP resources in each cluster. It bootstraps Argo CD on `c0`.
3. One ApplicationSet per cluster reads the shared and cluster-specific overlays. Argo CD adopts the network releases using the same values, then reconciles the platform.

## Preview a change

Use a separate checkout for a proposed change. Edit the plan for topology or cluster-specific settings. Shared Cilium defaults live in `bootstrap/releases/cilium/values/default.yaml`.

```bash
just lab gen
just lab check
just platform validate
just platform render c2 | less
git status --short
git diff
git diff --cached
```

Review the generated output and all new files. A topology change can require a [full rebuild](/reference/runbook/#add-a-node-or-a-rack). The next step applies to platform updates on an existing lab.

## Publish inside the lab

:::caution[Changes live resources]
The publisher replaces the in-lab Git branch with your working tree. It includes untracked files unless ignored. Exclude credentials and unrelated edits. A Cilium change can restart agents.
:::

```bash
just platform publish
just platform apps
just bootstrap bgp c2
just bootstrap mesh c2
```

Wait for the intended applications to reconcile, check peer counts and replay the [Gateway request](/labs/gateway/). To revert a change, restore its source, regenerate, review and republish. If an ApplicationSet keeps reverting an emergency change, follow [break-glass recovery](/reference/runbook/#break-glass-argo-cd-unavailable-or-a-bad-cilium-change).

Continue to [monitoring and recovery](/operations/recovery/).
