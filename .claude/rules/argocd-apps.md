# Argo CD Application Rules

## Where apps live

```
platform/stacks/{NN}-{category}/overlays/{overlay}/{app}.yaml
```

| Overlay | Deployed to |
|---------|-------------|
| `mesh` | every cluster |
| `c1`, `c2`, ... | that cluster only |
| `disabled` | nowhere (kept for reference / opt-in) |

Stacks: `00-core` (CNI, gateways), `02-o11y`, `03-security`, `05-workloads`.

The hub Argo CD renders one ApplicationSet per cluster
(`platform/gitops/templates/appsets.yaml`); each entry becomes an Application
named `<app>-<cluster>`.

## App file schema

```yaml
apps:
  - name: <app-name>            # required, unique per cluster
    namespace: <namespace>      # required
    project: fabric             # default: fabric
    syncWave: "10"              # optional
    ignoreDifferences: []       # optional, passed through (RespectIgnoreDifferences is on)
    source:                     # single source ...
      repoURL: https://bedag.github.io/helm-charts
      chart: raw
      targetRevision: 2.0.2
      helm:
        releaseName: <app-name>
        values: |
          resources: []
    sources: []                 # ... or multi-source (e.g. chart + $values ref)
```

## Per-cluster values: tokens

App files may contain `@@key@@` tokens. The ApplicationSet replaces them with
the cluster's `globals` from `platform/gitops/clusters.yaml`:

| Token | Example (c1) |
|-------|--------------|
| `@@cluster@@` | `c1` |
| `@@gatewayIPs.edge@@` | `198.19.1.10` |
| `@@gatewayIPs.ops@@` | `10.90.1.20` |
| `@@metricsIP@@` | `10.90.1.30` |

Add new globals in `lab/plan.yaml` + `lab/templates/gitops-clusters.yaml.j2`.

## Rules

1. Raw manifests use `bedag/raw` **2.0.2** (`resources:` list).
2. Pin every chart version; never `latest`.
3. Set requests/limits, probes and a restrictive securityContext.
4. Exposure is opt-in via the Service label `bgp.fabric.lab/exposure`; prefer an
   HTTPRoute on the `edge` (public) or `ops` (internal) Gateway over a new LB IP.
5. Charts that generate random secrets must declare `ignoreDifferences`.
6. Validate before publishing: `just platform validate`.
