# Shared by verify.sh and the offline regression tests.
# shellcheck shell=bash

# Only a successful API query with no object establishes absence.
absent() {
  local result
  result=$(kc "$@" --ignore-not-found -o name) && [[ -z "${result}" ]]
}

training_blocked() {
  local result
  [[ -n "$1" && -n "$2" ]] || return 1
  if result=$(kc "${W1}" -n training exec "$1" -- /agnhost connect "$2:8080" --timeout 3s 2>&1); then
    return 1
  fi
  # agnhost emits TIMEOUT on stderr. kubectl may append its own exit status.
  grep -Fxq TIMEOUT <<<"${result}"
}

applications_healthy() {
  jq -e --argjson expected "${EXPECTED_APPS}" '
    (.items | map(.metadata.name) | sort) == ($expected | sort)
    and (.items | all(.status.sync.status == "Synced" and .status.health.status == "Healthy"))
  ' >/dev/null
}

check_service() { # check_service <description> <podinfo|trainer|edge> <probe args...>
  local desc="$1" mode="$2" ns=demo result
  shift 2
  if [[ "${mode}" == edge ]]; then
    result=$(on_client python3 -c "${PROBE}" edge "$@") || { fail "${desc}: ${result}"; return; }
  else
    [[ "${mode}" == trainer ]] && ns=training
    result=$(kc "${W1}" -n "${ns}" run "mesh-probe-$RANDOM" --rm -i --quiet --restart=Never \
      --image=nicolaka/netshoot:v0.15 --command -- python3 -c "${PROBE}" "${mode}" "$@") \
      || { fail "${desc}: ${result:-probe failed}"; return; }
  fi
  # Require evidence from the process in the pod, even if kubectl exits zero.
  if [[ "${result}" == "OK "* ]]; then pass "${desc}: ${result#OK }"; else fail "${desc}: ${result:-no samples}"; fi
}

set_podinfo_ready() {
  local action="$1" selector=app.kubernetes.io/name=podinfo condition=Ready pods p failed=0
  pods=$(kc "${W1}" -n demo get pod -l "${selector}" -o name) || return 1
  [[ -n "${pods}" ]] || return 1
  for p in ${pods}; do
    kc "${W1}" -n demo exec "${p}" -- wget -q -O- --post-data= \
      "http://localhost:9898/readyz/${action}" >/dev/null || failed=1
  done
  (( failed == 0 )) || return 1
  [[ "${action}" == disable ]] && condition=Ready=false
  kc "${W1}" -n demo wait --for="condition=${condition}" pod -l "${selector}" --timeout=60s >/dev/null
}

# Check IFF_UP on each port. Carrier alone does not tell us the administrative state.
ports() { # ports <router> <check|up|down> <port>...
  local router="$1"
  shift
  # shellcheck disable=SC2016 # Variables belong to the router's shell.
  docker exec "clab-${LAB}-${router}" sh -c '
    action=$1
    shift
    [ "$#" -gt 0 ] || exit 1
    failed=0
    want=1
    if [ "$action" = down ]; then want=0; fi
    for p do
      if [ "$action" != check ]; then ip link set "$p" "$action" || failed=1; fi
      flags=$(cat "/sys/class/net/$p/flags") || { failed=1; continue; }
      [ "$((flags & 1))" = "$want" ] || failed=1
    done
    exit "$failed"
  ' sh "$@"
}
