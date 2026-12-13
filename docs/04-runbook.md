# Runbook

[Docs](README.md) · [Build](#bring-up) · [Change Cilium](#day-2-change-cilium) · [Recover](#after-an-interrupted-verification) · [Troubleshoot](#troubleshooting)

## Inspect a running lab

Run these commands from the repository root. If the lab already exists
but this checkout has no `.kube/config`, use `just lab kubeconfig` to
collect its contexts. Keep the resulting admin credentials out of Git.

```bash
export KUBECONFIG="$PWD/.kube/config"
kubectl config get-contexts -o name
just platform apps
just bootstrap bgp c1
just bootstrap mesh c1
just bootstrap mesh c2
just lab vtysh border1 "show ip route vrf public 198.19.1.10"
just lab curl 198.19.1.10 podinfo.fabric.lab
```

Expect `fabric-c0`, `fabric-c1` and `fabric-c2`. In the default topology
`c1` has ten established node peers across three nodes. Both mesh members
should report three connected agents and one connected KVStoreMesh replica.
The public route should be installed through the [rack 1 and 2 VTEPs](02-ip-plan.md#racks-and-tors).
The HTTP response should name a workload cluster.

For an intentional disruption, choose a [verification mode](05-verification.md#running-the-checks).
For a fresh deployment, check the [host requirements](../README.md#quick-start) first.

## Bring-up

Run from the repository root. **Both `just up` and `just lab up` destroy and
recreate an existing lab.** The [lab recipe](../lab/Justfile) passes
`--reconfigure` to containerlab. Save any state you need outside the lab first.
Use [day-2 changes](#day-2-change-cilium) for a running cluster.
Review the working tree before `just up` because it includes the publish
step described below.

```bash
just lab check                        # run just lab gen first if the plan changed
just up                               # rebuild and bootstrap all clusters
export KUBECONFIG="$PWD/.kube/config" # for direct kubectl commands below
just platform apps                    # wait for Synced and Healthy
just verify --quick                   # still toggles local podinfo readiness
```

The [root recipe](../Justfile) runs the following steps. It assumes generated
files are current. Run `just down` only when ready to remove the entire lab.

| Step | Command | Result |
|------|---------|--------|
| 1 | `just lab up` | Fabric + K3s nodes; kubeconfig in `.kube/config` (contexts `fabric-c0`, `fabric-c1`, `fabric-c2`) |
| 2 | `just bootstrap ca` | Shared mesh CA in `bootstrap/secrets/` (git-ignored) |
| 3 | `just bootstrap sync c0` / `c1` / `c2` | Cilium, cilium-fabric (BGP + LB IPAM); Argo CD on `c0` (synced first) |
| 4 | `just platform publish` | Working tree -> in-fabric Git (`http://192.168.200.30:23232`) |
| 5 | `just platform register` | `c1`, `c2` -> Argo CD on `c0` (cluster Secrets) |
| 6 | `just platform root` | Root Application; Argo CD adopts Cilium and deploys the rest |

Before any publish, review `git status --short`, `git diff` and `git diff --cached`.
The [publisher](../platform/hacks/publish.sh) force-pushes a snapshot to the
lab Git branch, including uncommitted edits and untracked, non-ignored files.
Keep unrelated changes and secrets out of that snapshot.

## Day-2: change Cilium

Cilium is owned by Argo CD after step 6. Helmfile is for day 0 and break-glass.

1. Edit `bootstrap/releases/cilium/values/default.yaml` (all clusters) or the
   toggles / versions in `lab/plan.yaml` (then `just lab gen`).
2. Run `just lab check` and `just platform validate`. Inspect the render with
   `just platform render c1 | less`. `just bootstrap diff c1` needs a live cluster.
3. Run `just platform publish`. Watch `just platform apps` for the affected
   Applications. Shared values also affect `cilium-c0`.

For a canary, edit the existing `c2` entry in the plan. Keep its other
fields. The example shows only the optional version override.

```yaml
# lab/plan.yaml
clusters:
  - name: c2
    versions:
      cilium: 1.20.6   # Example only. Confirm chart availability before use.
```

Check version compatibility across the mesh before the rollout.
Remove the canary override once the shared version pin catches up.

## Day-2: change BGP

Changing a shared `CiliumBGPPeerConfig` can reset sessions across the cluster.
The [historical GR toggle test](05-verification.md#changing-a-bgp-peer-config-through-git)
recorded 1 failed request with graceful restart and 4 without. Allow for
disruption. Rolling a change by rack requires separate peer configs per rack.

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
3. Run `just platform validate` and `just platform publish`. Check with
   `kubectl --context fabric-c1 -n kube-system exec deploy/clustermesh-apiserver -c kvstoremesh -- clustermesh-apiserver kvstoremesh-dbg status`.

Namespaces that stay local are hidden from other clusters but still routable;
give them a cluster-local `CiliumNetworkPolicy` (see `training`).

## When the management cluster is down

Deployments, drift repair and central monitoring pause. Check both workload
Gateways and `just bootstrap mesh c1` independently. The
[hub pause test](05-verification.md#clustermesh-and-hub-availability)
left both workload clusters running.

For a temporary outage, restore `c0` and check `just platform apps`. If the hub
lost its Argo CD state, first recover its K3s API and the original mesh CA.
With the correct snapshot in lab Git, run `just bootstrap sync c0`, then
`just platform register` and `just platform root`. Running `just up` here would
also rebuild the workload clusters.

## Break-glass (Argo CD unavailable or a bad Cilium change)

The root `fabric-platform` reconciles the [ApplicationSet template](../platform/gitops/templates/appsets.yaml).
`fabric-c1` in turn owns `cilium-c1` with auto-sync and self-heal enabled.
Patching the child Application or its live ApplicationSet can be undone on
the next reconciliation.

**If the application controller is running**, roll back through Git. Restore
the known-good values or version pin in the source files, regenerate after a
plan edit, then follow [day-2 changes](#day-2-change-cilium). The controller
can still reconcile during a UI outage. If the hub API is available, inspect
the application controller with `kubectl --context fabric-c0 -n argocd get pods`.

**Use Helmfile only while the controller is confirmed stopped** and can stay
stopped through the repair. For a bad Cilium configuration on `c1`, restore
the known-good inputs locally first. The bootstrap hook applies the CA from
`bootstrap/secrets/`. Recover the original certificate and key if missing,
since the hook would generate a new CA. The lab kubeconfig reaches the K3s
API over the management network.

```bash
kubectl --context fabric-c1 get --raw=/readyz
just lab check
just platform validate
just platform publish
```

Confirm the corrected snapshot was published before allowing reconciliation
to resume. If lab Git is also unavailable, keep the controller stopped until
you can publish the fix. For an urgent local repair, run only the affected
release from the same working tree.

```bash
just bootstrap sync-for c1 cilium
just bootstrap status c1
just bootstrap bgp c1
just bootstrap mesh c1
```

After the hub returns, use `just platform apps` to check `fabric-platform`,
`cilium-c1` and `cilium-fabric-c1` are Synced and Healthy. Confirm the Git
revision in `cilium-c1` matches the published snapshot and check the Gateway.

```bash
kubectl --context fabric-c0 -n argocd get application cilium-c1 \
  -o jsonpath='{.status.sync.revisions}{"\n"}'
just lab curl 198.19.1.10 podinfo.fabric.lab
```

## Add a node or a rack

Schedule a **full rebuild** and save any state you need first.

1. Add the node (and, for a new rack, the rack with its two ToRs) to
   `lab/plan.yaml`. Set `edge: true` only if it should take public traffic
   (it then gets `pub0`/`pub1`, public BGP sessions and the `fabric.lab/edge`
   label).
2. Run `just lab gen`, `just lab check`, `just test` and `just platform validate`.
   Review the new links to both ToRs, peer selectors and generated addresses.
3. Run `just up` once for the [full sequence](#bring-up). Stopping after
   `just lab up` and a Git publish would leave K3s without Cilium, the hub,
   spoke registrations or the root Application.
4. Check `kubectl --context fabric-c1 get nodes -o wide` and
   `just bootstrap bgp c1` for the affected cluster. Expect a Ready node with
   two private sessions and, for an edge node, two public sessions. Wait for
   `just platform apps` to converge before `just verify --quick`.

The lab leaves accept dynamic BGP neighbors on each rack segment. Each
node needs two private links and each edge node also needs two public links.

## Take a ToR out of service

The [all-port test](05-verification.md#cable-and-tor-port-loss) drops both
server and spine links. Shutting only spine links or BGP sessions can leave
the ToR eligible for static ECMP on servers. Plan for possible packet loss.
The separate [`just verify --upstream` experiment](05-verification.md#tor-upstream-isolation)
reproduces this failure on the lab. Expect disruption on both the Gateway
and the workload API.

1. Before working on `leaf1a`, check `just lab vtysh leaf1b "show bgp summary"`
   and `just bootstrap bgp c1`. Confirm the twin has both spines and all
   expected server sessions. Check Gateway and API reachability.
2. Take the server ports down **on the ToR** while its upstream paths still
   work. Check that hosts see carrier loss and traffic passes through the
   twin before disconnecting the spines. Never set a node NIC administratively
   down, as this can remove its static routes.
3. Restore the spine links first. Check both underlay and EVPN sessions.
   In the [staged recovery run](05-verification.md#cable-and-tor-port-loss)
   both sessions were Established before the return routes appeared.
   Check the routes to `client` and `ops` before enabling server ports.
   Recheck both ToRs, BGP peers and traffic.

   ```bash
   just lab vtysh leaf1a "show bgp summary"
   just lab vtysh leaf1a "show ip route vrf public 203.0.113.10"
   just lab vtysh leaf1a "show ip route vrf private 10.89.0.10"
   ```

## Compare ClusterMesh cache settings

Schedule two interruptions of the second workload cluster. Keep the hub
running. The [outage test](05-verification.md#remote-cluster-outage) reads the
live TTL and never edits Cilium. A TTL change rolls the Cilium agents and
mesh API on the observing cluster.

1. Check `just bootstrap mesh c1`, `just bootstrap mesh c2` and
   `just platform apps`. Run `just verify --cluster-outage` with the default
   `0s`. Save the printed report directory.
2. Uncomment `clustermeshCacheTTLSeconds: 30` on **c1** in `lab/plan.yaml`.
   Follow [day-2 changes](#day-2-change-cilium), including regeneration,
   validation and publishing. Wait for `cilium-c1` to be Synced and Healthy
   and the mesh to reconnect in both directions.
3. Run `just verify --cluster-outage` again. Confirm the new report says
   `30s`. Compare disconnect, cache revocation, remote service removal and
   request failures across the runs.
4. Remove the override, regenerate, validate and publish again. Confirm the
   `clustermesh-cache-ttl` value in `fabric-c1`'s `kube-system/cilium-config`
   is back to `0s`. Check both mesh directions and Argo CD applications.

If a `c2` Application still shows `Unknown` after the cluster recovers,
inspect its conditions. A comparison against the paused API can leave a
cached TLS handshake timeout. Once the API is reachable, run
`just platform refresh` and recheck `just platform apps`.

## After an interrupted verification

`just verify` attempts cleanup on exit, including Ctrl+C. A forced kill or
failed cleanup can leave a fault active. Use the run log and
[measurement files](05-verification.md#reading-failover-measurements) to
identify the affected hosts and ports. Check the following before retrying.

- For `--cluster-outage`, inspect the containers printed by the test with
  `docker inspect -f '{{.Name}} {{.State.Paused}}' clab-fabric-c2-{cp,w1,w2}`
  on the default topology. Use `docker unpause` only for containers the run
  left paused. Confirm all `c2` nodes are Ready, the temporary
  `mesh-outage-*` pod in `c1/demo` is gone and both mesh directions recovered.
  Restore any temporary TTL override through Git.
- Restore only the ToR ports disabled by the run. For an all-port fault,
  [restore the spines and verify the return routes](#take-a-tor-out-of-service)
  before enabling server ports. Check BGP on both ToRs.
  For `--upstream`, use the `target` and `ports` in the run's `before.json`.
  Confirm that the private route to `ops` and the public route to `client`
  are installed again.
- Check `kubectl --context fabric-c1 -n demo get pods`. If readiness is still
  disabled, POST to `/readyz/enable` on each affected podinfo pod (port 9898).
- Check `kubectl --context fabric-c2 -n kube-system get deploy clustermesh-apiserver`.
  Restore the previous replica count (one in the shared Cilium values).
- Check `docker inspect -f '{{.State.Paused}}' clab-fabric-c0-cp`. If the test
  left it paused, run `docker unpause clab-fabric-c0-cp`. Recheck
  `just bootstrap mesh c1` and `just platform apps`.

## Enable Tetragon

```bash
mkdir -p platform/stacks/03-security/overlays/all
git mv platform/stacks/03-security/overlays/disabled/tetragon.yaml \
       platform/stacks/03-security/overlays/all/tetragon.yaml
just platform validate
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
| Traffic drops as a ToR returns | Inspect `tor-recovery.jsonl` and compare `up` with `servers_up` in [the reports](05-verification.md#reading-failover-measurements). Check both VRFs before reopening server ports. |
| Global Service times out after a remote cluster freeze | Compare `disconnect_s` and `services_removed_s` in [`outage.json`](05-verification.md#remote-cluster-outage). Check remote pod reachability separately. |
| Gateway 503/timeout | `kubectl --context fabric-c1 -n envoy-gateway-system get pods` and check backend reachability pod-to-pod |
