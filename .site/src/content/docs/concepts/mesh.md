---
title: "Discovery, routing and policy"
sidebar:
  order: 3
---

Three independent decisions determine whether a caller reaches a pod in another cluster.

## Can the caller discover a backend?

The two workload clusters use ClusterMesh with KVStoreMesh. A local agent reads a local cache of remote state. With `clustermesh.defaultGlobalNamespace: false`, the mesh shares endpoints and identities only for namespaces marked global. The global Service annotation opts a Service into sharing inside that scope.

## Can the fabric route a packet?

A node advertises its pod subnet to the private VRF. Namespace membership does not enter the leaf's routing decision. A caller that already knows a remote pod IP can therefore have a route even if service discovery is local.

![Private paths from a pod in c1 to a pod in c2](/figures/topology-east-west.svg)

## Will the destination accept it?

Before policy enforcement, a caller reached a remote training pod by IP. The destination saw an unshared source as `world`. The training policy now admits same-namespace sources from the local cluster and host probes. The remote attempt timed out while a second local pod reached the destination.

That distinction also explains why a mesh connection alone cannot prove application health. A partition could affect a pod route while the cache remains connected.

[Inspect both namespaces](/labs/mesh/) or [see what happens when c2 freezes](/labs/cluster-outage/).
