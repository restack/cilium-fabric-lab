# Runbook

## Bring-up

```bash
just up        # lab up -> CA -> helmfile c1, c2 -> publish Git -> register c2 -> root app
just verify    # full end-to-end checks (add --quick to skip the failover tests)
just down      # destroy the lab (also containers of routers renamed in the plan)
```

Step by step (what `just up` runs):

| Step | Command | Result |
|------|---------|--------|
| 0 | `just lab gen` | Re-render generated files after editing `lab/plan.yaml` |
| 1 | `just lab up` | Fabric + K3s nodes; kubeconfig in `.kube/config` (contexts `fabric-c0`, `fabric-c1`, `fabric-c2`) |
| 2 | `just bootstrap ca` | Shared mesh CA in `bootstrap/secrets/` (git-ignored) |
| 3 | `just bootstrap sync c0` / `c1` / `c2` | Cilium, cilium-fabric (BGP + LB IPAM); Argo CD on `c0` (synced first) |
| 4 | `just platform publish` | Working tree -> in-fabric Git (`http://192.168.200.30:23232`) |
| 5 | `just platform register` | `c1`, `c2` -> Argo CD on `c0` (cluster Secrets) |
| 6 | `just platform root` | Root Application; Argo CD adopts Cilium and deploys the rest |

## Day-2: change Cilium

Cilium is owned by Argo CD after step 6. Helmfile is for day 0 and break-glass.

1. Edit `bootstrap/releases/cilium/values/default.yaml` (all clusters) or the
   toggles / versions in `lab/plan.yaml` (then `just lab gen`).
2. Review offline: `just platform render c1 | less` or `just bootstrap diff c1`.
3. `just platform publish` (in a real setup: merge the PR).
4. Argo CD syncs `cilium-c1` and `cilium-c2`. Watch with `just platform apps`.

Canary upgrade: pin a version on one cluster first.

```yaml
# lab/plan.yaml
clusters:
  - name: c2
    versions:
      cilium: 1.20.6   # c2 first; drop the override once c1 follows
```

ClusterMesh tolerates one minor version of skew between clusters.

## Day-2: change BGP

Any change to a `CiliumBGPPeerConfig` (timers, graceful restart, families)
resets every session that uses it, on every node at once. With graceful
restart on this costs ~1 request (measured); without it, a ~1.6 s outage.
When GR is off, split the change per rack (one PeerConfig per rack) and roll
it rack by rack. Advertisement and pool changes do not reset sessions.

Graceful restart time: `cilium.bgpGracefulRestartSeconds` in `lab/plan.yaml`
(trade-off measured in [05-verification.md](05-verification.md)).

## Share a namespace across clusters

The mesh shares nothing by default (`clustermesh.defaultGlobalNamespace: false`).

1. Annotate the namespace in
   `platform/stacks/05-workloads/overlays/mesh/namespaces.yaml`:
   `clustermesh.cilium.io/global: "true"` - for **both** the callers' and the
   backends' namespaces.
2. For a global Service also add `service.cilium.io/global: "true"` (and
   `service.cilium.io/shared: "true"` where both clusters serve it).
3. `just platform publish`; check with
   `kubectl --context fabric-c1 -n kube-system exec deploy/clustermesh-apiserver -c kvstoremesh -- clustermesh-apiserver kvstoremesh-dbg status`.

Namespaces that stay local are hidden from other clusters but still routable;
give them a cluster-local `CiliumNetworkPolicy` (see `training`).

## When the management cluster is down

Nothing user-facing stops: workloads, Gateways, BGP and ClusterMesh do not
depend on `c0`. Only deployments, drift repair and central metrics pause.
Fix or rebuild `c0` (`just bootstrap sync c0`, `just platform register`,
`just platform root`); Argo CD re-adopts the existing releases without
touching running workloads. If a change cannot wait, use Helmfile directly
against the workload cluster (break-glass below).

## Break-glass (Argo CD unavailable or a bad Cilium change)

Node and API reachability do not depend on Cilium: node IPs sit on the
private segment and every node has a static route over the fabric.

```bash
# stop Argo CD from re-applying the bad revision
kubectl --context fabric-c0 -n argocd patch application cilium-c1 --type merge \
  -p '{"spec":{"syncPolicy":{"automated":null}}}'
# re-apply known-good values directly
just bootstrap sync-for c1 cilium
# fix Git, publish, then restore automated sync (or let the root app do it)
```

## Add a node or a rack

1. Add the node (and, for a new rack, the rack with its two ToRs) to
   `lab/plan.yaml`. Set `edge: true` only if it should take public traffic
   (it then gets `pub0`/`pub1`, public BGP sessions and the `fabric.lab/edge`
   label).
2. `just lab gen` - a new rack also gets a new `CiliumBGPClusterConfig` with
   one peer per ToR. The node is cabled to every ToR of its rack.
3. Redeploy the lab (`just lab up`), then `just platform publish`.

Leaves use BGP dynamic neighbors per rack segment, so in a real fabric adding
a node to an existing rack needs no switch change beyond patching two ports.

## Take a ToR out of service

The two ToRs of a rack are independent, so one can be upgraded or replaced
while the other carries the rack.

1. Check the twin first: every node of the rack has an established session to
   it (`just bootstrap bgp c1`, or `just lab vtysh leaf1b "show bgp vrf all summary"`).
2. Drain the ToR gracefully: shut its server sessions and spine sessions
   (`neighbor ... shutdown` / `bgp graceful-shutdown`) so traffic moves before
   the box goes away. Nodes keep sending to it until the cables go down, so
   power it off (or shut its ports) only after the fabric has converged.
3. Power it off, do the work, bring it back. Nodes re-establish their sessions
   on their own (connect retry 5 s).

An unplanned ToR failure needs no action: the spines and the nodes see the
links go down and stop using it (measured in [05-verification.md](05-verification.md)).

## Enable Tetragon

```bash
git mv platform/stacks/03-security/overlays/disabled/tetragon.yaml \
       platform/stacks/03-security/overlays/all/tetragon.yaml
just platform publish
kubectl --context fabric-c1 -n kube-system logs ds/tetragon -c export-stdout -f
```

## Access

| What | From | How |
|------|------|-----|
| Apps (edge Gateway) | `client` | `just lab curl 198.19.1.10 podinfo.fabric.lab` |
| Hubble UI | `ops` | `docker exec clab-fabric-ops curl -H 'Host: hubble-c1.ops.fabric.lab' http://10.90.1.20/` |
| Argo CD UI | `ops` / host | `curl -H 'Host: argocd.ops.fabric.lab' http://10.90.3.20/` from `ops`, or `kubectl --context fabric-c0 -n argocd port-forward svc/argocd-server 8080:80` |
| Argo CD password | host | `just bootstrap argocd-password` |
| Grafana | `ops` / host | `curl -H 'Host: grafana.ops.fabric.lab' http://10.90.3.20/` from `ops`, or `kubectl --context fabric-c0 -n monitoring port-forward svc/grafana 3000:80` |

## Troubleshooting

| Symptom | Check |
|---------|-------|
| Node NotReady after `lab up` | `docker logs clab-fabric-<node>`; `just lab vtysh <leaf>` (is the rack's node IP prefix in EVPN?) |
| BGP session down | `just bootstrap bgp c1`; `just lab vtysh leaf1a "show bgp vrf all summary"` (each node has one session per ToR and VRF) |
| Node IP `/32` "inaccessible" on a ToR | The session runs from the node IP itself; it must come from the link address (`ip route get <tor ip>` on the node shows `src 10.81.x.x`) |
| LB IP not reachable | Service label `bgp.fabric.lab/exposure`? `just lab vtysh border1 "show ip route vrf public"`; with ETP=Local, are endpoints ready? |
| Prefix rejected by leaf | `just lab vtysh leaf1a "show bgp vrf private neighbors <ip> received-routes"` vs prefix lists |
| Cross-cluster traffic fails | `just bootstrap mesh c1`; is the remote PodCIDR in `show ip route vrf private`? |
| Packet path | `just lab netshoot <node>` then `tcpdump -ni any`; pod traffic exits `prv0`/`prv1`, LB traffic enters `pub0`/`pub1` (5-tuple hash) |
| Traffic only on one uplink | `ip route show 10.64.0.0/10` on the node: both next hops present, neither `dead`/`linkdown`? |
| Gateway 503/timeout | `kubectl -n envoy-gateway-system get pods`; backend reachable pod-to-pod? |
