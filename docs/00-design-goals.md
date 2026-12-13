# Design goals and constraints

[Docs](README.md) · [Architecture](01-architecture.md) · [Design decisions](03-design-decisions.md) · [Measurements](05-verification.md)

The lab explores how to connect Kubernetes clusters to a GPU data center's
frontend network when the operator owns the servers, switches and load
balancers. It emulates the network on one host. The target deployment and
the measured environment differ in scale, hardware and failure domains.

## Target environment

- Several Kubernetes clusters with independent upgrade schedules and their
  own pod and Service address ranges.
- An EVPN/VXLAN leaf-spine fabric with separate public and private VRFs.
  Every server has two private uplinks. Edge servers also have two public
  uplinks for ingress.
- No dependency on cloud load balancers or a managed VPC. A restricted
  site would also need local sources for charts and container images.
- A separate [compute fabric](06-multi-cluster-guidelines.md#training-clusters-and-the-compute-fabric)
  for GPU-to-GPU traffic. The frontend carries Kubernetes APIs, application
  traffic and access to services such as storage.

## Requirements

| Goal | Design | What the lab can establish |
|---|---|---|
| Keep traffic moving after a link fails | BGP to both ToRs and static host ECMP | [New connections during link loss and recovery](05-verification.md#cable-and-tor-port-loss). An isolated ToR with live server links can still attract traffic. |
| Separate users from internal services | VRFs, advertisement selectors and prefix filters | [Which routes and destinations each client can reach](01-architecture.md#traffic-paths) |
| Expose applications over HTTP | Envoy Gateway and Cilium LB IPAM | The public Gateway serves requests. The echo Service preserves the client IP. |
| Limit the impact of management outages | Run Argo CD and metrics on a separate cluster | [Service availability during a hub pause](05-verification.md#clustermesh-and-hub-availability) |
| Keep changes consistent across racks and clusters | Generate configs from one plan and hand off from Helmfile to Argo CD | [Plan checks](02-ip-plan.md#validating-changes) and [GitOps adoption](01-architecture.md#gitops) |
| Support high throughput | Native routing, netkit, BPF host routing and optional XDP | Datapath selection only. NIC throughput and hardware offload require physical tests. |

## How the lab models a bare-metal IDC

| Component | Default lab |
|---|---|
| Switches | Two FRR spines, six workload leaves and two border leaves in containerlab |
| Servers | Three K3s nodes in each of `c1` and `c2`, one in `c0`. Rack 2 contains nodes from both workload clusters. |
| External and operator access | `client` on the public VRF and `ops` on the private VRF, both behind the border pair |
| ClusterMesh | `c1` and `c2` share `demo`. The management cluster `c0` stays outside the mesh. |
| Management network | Docker bridge `fabric-mgmt` for host access, image pulls and the lab's Git server |

Every cluster has one K3s server. A host outage would affect the entire lab.
The experiments do not establish control-plane high availability, capacity
at hundreds of nodes or survival of established TCP connections.

## Pitfalls the design must handle

1. **Reachability.** Cilium advertises prefixes over BGP. The host still
   needs [routes to remote pods](03-design-decisions.md#4-how-nodes-reach-remote-podcidrs---done).
2. **Withdrawal and recovery.** Carrier loss, BGP timers and installed
   routes change at different times. Probe both directions during a fault
   and keep probing while restoring links.
3. **Isolation.** Check the actual route tables, source addresses and policy
   decisions. A local namespace can still contain routable pod IPs.
4. **Datapath.** Check driver support for XDP, watch BPF map pressure and
   account for netkit bypassing `cilium_host` when capturing traffic.
   [Allow for fabric VXLAN overhead](02-ip-plan.md#mtu) even with native routing.
5. **Mesh state.** A cached backend can outlive a disconnected cluster.
   Mesh mTLS covers control-plane traffic. The default plan leaves pod
   traffic unencrypted.

## Moving to bare metal

Use the lab as a design reference. The measured runs used container nodes.
Review these changes before attempting a physical deployment.

| Layer | What to adapt |
|---|---|
| Switches | Review generated `frr.conf` against the switch OS. Translate the Linux VRF, bridge and VXLAN commands in `init.sh` for that platform. |
| Hosts | Provision the OS and Kubernetes separately. Move `node0`, uplink addresses, ECMP routes and sysctls from [node-init.sh](../lab/scripts/node-init.sh) into persistent host networking. |
| Cilium | Set `cilium.containerNodes: false`, regenerate and review the cgroup, bandwidth manager and device settings on the actual NICs. |
| GitOps | Replace anonymous lab Git, the K3s token and local CA storage. Review the chart and image sources, administrative access and TLS on the ops Gateway. |
| Platform | Choose a domain, storage class, control-plane redundancy and backup plan. Replace the Docker management network and lab clients with the site's networks. |

See the [multi-cluster guidelines](06-multi-cluster-guidelines.md) for
training and inference placement and the [runbook](04-runbook.md) for
the deployment sequence used in the lab.
