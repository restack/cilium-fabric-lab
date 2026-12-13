---
title: "Inspect ClusterMesh sharing"
sidebar:
  order: 3
---

**Read-only exercise.** Compare `demo/podinfo` and `training/trainer`. Both Services have a global annotation. Predict which one will include remote backends.

## 1. Check both directions

```bash
export KUBECONFIG="$PWD/.kube/config"
just bootstrap mesh c1
just bootstrap mesh c2
```

Expect three connected agents and one connected KVStoreMesh replica per workload cluster in the default lab. Management cluster `c0` stays outside the mesh.

## 2. Compare namespace and Service annotations

```bash
kubectl --context fabric-c1 get ns demo training -o json |
  jq -r '.items[] | [.metadata.name, .metadata.annotations["clustermesh.cilium.io/global"]] | @tsv'
kubectl --context fabric-c1 -n demo get svc podinfo -o yaml
kubectl --context fabric-c1 -n training get svc trainer -o yaml
```

Only `demo` opts into global namespace sharing. The `trainer` annotation has no effect in the unshared namespace. In the [recorded experiment](/reference/verification/#clustermesh-namespace-sharing), remote endpoints fell from 16 to 4 when sharing was narrowed to `demo`.

## 3. Inspect the ingress rule

```bash
kubectl --context fabric-c1 -n training get ciliumnetworkpolicy cluster-local-only -o yaml
```

The empty endpoint selector applies to the whole namespace. Look for the same-namespace source selector and the host exception for kubelet probes. [Discovery and reachability](/concepts/mesh/) explain why the policy matters even when a Service only lists local backends.

## Read the probe results

With both clusters healthy, the second full run split 30 requests between `c1` and `c2`, 13 and 17 respectively. When every local backend was unready, all 30 reached `c2`. Each response had to return HTTP 200 and name the expected cluster.

Repeating that check with `just verify --quick` **changes local backend readiness**. Reserve a maintenance window. A [whole-cluster outage](/labs/cluster-outage/) exercises a different failure mode.
