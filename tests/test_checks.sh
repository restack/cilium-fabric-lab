#!/usr/bin/env bash
# Exercise the decision logic without access to any cluster or Docker daemon.
set -euo pipefail
# shellcheck source=tests/checks.sh
source "$(dirname "$0")/checks.sh"

reject() {
  if "$@"; then echo "unexpected success: $*" >&2; exit 1; fi
}

W1=c1
LAB=fixture
PROBE=fixture
EXPECTED_APPS='["fabric-platform","cilium-c1"]'
apps=$(jq -n --argjson names "${EXPECTED_APPS}" '{items: [$names[] |
  {metadata: {name: .}, status: {sync: {status:"Synced"}, health: {status:"Healthy"}}}]}')
applications_healthy <<<"${apps}"
for filter in '.items=[]' 'del(.items[0])' '.items[0].metadata.name="other"' \
    '.items[0].status.sync.status="OutOfSync"' '.items[0].status.health.status="Degraded"'; do
  reject applications_healthy < <(jq "${filter}" <<<"${apps}")
done

pass() { verdict=pass; }
fail() { verdict=fail; }
kc() { echo "${output}"; return "${rc}"; }
docker() { echo "${output}"; return "${rc}"; }

output=""
rc=0
absent c0 get ns demo
check_service test podinfo c2
[[ "${verdict}" == fail ]]
output="OK 30/30 valid"
check_service test podinfo c2
[[ "${verdict}" == pass ]]
rc=1
check_service test podinfo c2
[[ "${verdict}" == fail ]]
output=""
reject absent c0 get ns demo
reject ports leaf down eth1
output="error: unable to connect to the server"
reject training_blocked pod 10.10.0.1
output=REFUSED
reject training_blocked pod 10.10.0.1
output=$'TIMEOUT\ncommand terminated with exit code 1'
training_blocked pod 10.10.0.1

rc=0
output="0 0 0.0"
reject healthy_probe client 3 test
output="10 0 0.0"
healthy_probe client 3 test
rc=1
reject healthy_probe client 3 test
check_measurement test /dev/stdin 100 10 5 <<<"91 9 104"
[[ "${verdict}" == pass ]]
check_measurement test /dev/stdin 100 10 5 <<<"90 10 104"
[[ "${verdict}" == fail ]]
check_measurement test /dev/stdin 100 10 5 <<<"91 9 105"
[[ "${verdict}" == fail ]]

# Run the router script with only sh builtins. Simulate partial command
# failure and a successful command that left the interface unchanged.
docker() {
  local program="$5"
  shift 5
  PATH="" /bin/sh -c '
    ip() { [ "$3" != broken ]; }
    cat() { case "$1" in */stuck/*) echo 0x1;; *) echo 0x0;; esac; }
  '"${program}" "$@"
}
ports leaf down good
reject ports leaf down broken good
reject ports leaf down stuck good
reject ports leaf down
echo "Shell verification checks passed"
