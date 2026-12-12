#!/bin/sh
# PID 1 of every K3s node container. Configures the two data-plane NICs the
# same way a bare-metal host would boot (bond0/bond1 on real servers),
# then execs k3s so it stays PID 1 (needed for its cgroup v2 handling).
#
#   pub0  north-south  -> leaf VRF public (optional)
#   prv0  east-west    -> leaf VRF private (Kubernetes node IP lives here)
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

# Every node has prv0; pub0 only exists when the node serves north-south
# traffic (the management cluster has none).
wait_link prv0
ip addr replace "$PRV_ADDR" dev prv0
ip link set prv0 up
for prefix in ${PRV_ROUTES:-}; do
  ip route replace "$prefix" via "$PRV_GW" dev prv0
done

if [ -n "${PUB_ADDR:-}" ]; then
  wait_link pub0
  ip addr replace "$PUB_ADDR" dev pub0
  ip link set pub0 up
  for prefix in ${PUB_ROUTES:-}; do
    ip route replace "$prefix" via "$PUB_GW" dev pub0
  done
fi

# Cilium mounts bpffs and cgroup2 with bidirectional propagation
mount --make-rshared /

exec /bin/k3s "$@"
