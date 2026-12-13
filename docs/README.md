# Docs

The [repository README](../README.md) says what this lab is and lists every
document. This page says what to read first and how the docs are kept.

## Reading paths

| You are | Read | You get |
|---------|------|---------|
| New here | [00](00-design-goals.md) → [01](01-architecture.md) → [05](05-verification.md) | The problem, the design, and the evidence that it works |
| On the network team | [02](02-ip-plan.md) → [03](03-design-decisions.md) #1-7, #25, #27-28 → [04](04-runbook.md) | Addressing and ASNs, the fabric and BGP decisions, how to add a node or take a ToR out of service |
| On the platform or Kubernetes team | [01](01-architecture.md) → [03](03-design-decisions.md) #8-24 → [06](06-multi-cluster-guidelines.md) → [04](04-runbook.md) | Cilium datapath, Gateway API, ClusterMesh and GitOps decisions, cluster sizing, day-2 changes |
| Planning a GPU data center | [00](00-design-goals.md) → [06](06-multi-cluster-guidelines.md) → [Deployability](../README.md#deployability) | Scope against the compute fabric, training and inference clusters, what deploys to bare metal |
| Debugging the lab | [04](04-runbook.md) (Troubleshooting) → [05](05-verification.md) (Findings) | Known symptoms, their causes and fixes |

## Diagrams

[`architecture.html`](architecture.html) is the source of every diagram: open it
in a browser for the interactive view (deep links `#ns`, `#ew`, `#ctl`, `#iso`,
`#logic`). The SVGs in [`images/`](images/) are exported from it, so edit the
page and regenerate them instead of editing the SVGs:

```bash
CHROME=/path/to/chrome-headless-shell python3 docs/tools/export-diagrams.py
```

The exports use a light palette so they read on GitHub in both themes. The
README visuals in [`../assets/readme/`](../assets/readme/) are hand-written
SVGs in the restack design system and are not generated.

## How the docs are kept

- **Facts come from the plan.** Addresses, ASNs, racks and versions live in
  [`lab/plan.yaml`](../lab/plan.yaml). When the plan changes, update
  [02](02-ip-plan.md) and the diagrams with it.
- **Numbers come from a run.** A measured figure goes into
  [05](05-verification.md) with the date of the run. Other documents quote it
  from there, as a range when runs differ.
- **Decisions say their status.** Each item in [03](03-design-decisions.md)
  is **done**, **measured** or **option**, and a decision that came from a
  failure says so with "(finding)".
- **Only what the repository does.** No claims beyond what the lab built or
  measured, and no references to outside sources the design drew on.
