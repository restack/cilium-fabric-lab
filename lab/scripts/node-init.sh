#!/bin/sh
# PID 1 of every K3s node container. Configures the data-plane uplinks the way
# a bare-metal host would boot (networkd/netplan), then execs k3s so it stays
# PID 1 (needed for its cgroup v2 handling).
#
# Every rack has two ToRs and a node has one routed uplink per ToR and VRF:
#   prv0, prv1  east-west   -> VRF private on ToR a / b (every node)
#   pub0, pub1  north-south -> VRF public  on ToR a / b (edge nodes only)
#
# Addresses (all /32, none belongs to a single link):
#   node IP   Kubernetes InternalIP. On node0 (a dummy that never goes down),
#             which Cilium announces over BGP, and on every private uplink,
#             where Cilium looks for its direct-routing device and NodePort
#             SNAT address.
#   link IP   on every uplink; the source of the BGP sessions. FRR refuses a
#             /32 whose next hop is the /32 itself, so it must differ from
#             the node IP.
# Data routes are ECMP over both ToRs and sourced from the node IP. Each ToR's
# own address is pinned to its cable, so a BGP session shares fate with it.
set -eu

wait_link() {
  i=0
  until [ -e "/sys/class/net/$1" ]; do
    i=$((i + 1))
    if [ "$i" -gt 120 ]; then
      echo "node-init: timeout waiting for $1" >&2
      exit 1
    fi
    sleep 1
  done
}

# setup_vrf <link ip> <source ip> "<prefix>..." "<nic>:<tor ip>..."
setup_vrf() {
  addr="$1" src="$2" routes="$3" uplinks="$4" nexthops=""
  for uplink in $uplinks; do
    nic="${uplink%%:*}" tor="${uplink#*:}"
    wait_link "$nic"
    ip link set "$nic" up
    ip addr replace "$addr/32" dev "$nic"
    [ "$src" = "$addr" ] || ip addr replace "$src/32" dev "$nic"
    ip route replace "$tor/32" dev "$nic" scope link src "$addr"
    nexthops="$nexthops nexthop via $tor dev $nic"
  done
  for prefix in $routes; do
    # shellcheck disable=SC2086 # nexthops is a word list on purpose
    ip route replace "$prefix" src "$src" $nexthops
  done
}

# 5-tuple hashing spreads flows over both ToRs; a nexthop whose cable lost
# carrier is skipped at once instead of blackholing its share of flows.
sysctl -qw net.ipv4.fib_multipath_hash_policy=1
sysctl -qw net.ipv4.conf.all.ignore_routes_with_linkdown=1
sysctl -qw net.ipv4.fib_multipath_use_neigh=1

ip link add node0 type dummy 2>/dev/null || true
ip addr replace "$PRV_NODE_IP/32" dev node0
ip link set node0 up

setup_vrf "${PRV_ADDR:?missing private link address}" "$PRV_NODE_IP" "${PRV_ROUTES:-}" "$PRV_UPLINKS"
if [ -n "${PUB_ADDR:-}" ]; then
  setup_vrf "$PUB_ADDR" "$PUB_ADDR" "${PUB_ROUTES:-}" "$PUB_UPLINKS"
fi

# Cilium mounts bpffs and cgroup2 with bidirectional propagation
mount --make-rshared /

exec /bin/k3s "$@"
