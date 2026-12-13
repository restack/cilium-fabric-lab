#!/usr/bin/env bash
# End-to-end verification of the fabric lab.
#
# --upstream runs only the spine-link isolation experiment.
# --cluster-outage pauses every node of the second workload cluster.
# The regular suite restores the following changes on exit:
#   - mesh failover    : marks podinfo pods unready via /readyz/disable
#   - resilience       : pauses the management cluster and stops one
#                        clustermesh-apiserver (skip with --quick)
#   - cable failover   : pulls one edge node's public cable at its ToR for
#                        ~40s (skip with --quick)
#   - ToR failover     : disables all spine and server ports on one ToR for ~30s
#                        (skip with --quick)
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
# shellcheck source=tests/checks.sh
source "${ROOT}/tests/checks.sh"
PROBE=$(<"${ROOT}/tests/probe.py")
export KUBECONFIG="${ROOT}/.kube/config"
LAB="$(python3 -c 'import sys, yaml; print(yaml.safe_load(open(sys.argv[1]))["lab"]["name"])' "${ROOT}/lab/plan.yaml")"
QUICK=false
UPSTREAM=false
case "$#:${1:-}" in
  0:) ;;
  1:--quick) QUICK=true ;;
  1:--upstream) UPSTREAM=true ;;
  1:--cluster-outage) exec python3 "${ROOT}/tests/outage.py" ;;
  *) echo "usage: just verify [--quick | --upstream | --cluster-outage]" >&2; exit 2 ;;
esac

PASS=0
FAIL=0
pass() { printf '  \033[32mPASS\033[0m %s\n' "$*"; PASS=$((PASS + 1)); }
fail() { printf '  \033[31mFAIL\033[0m %s\n' "$*"; FAIL=$((FAIL + 1)); }
info() { printf '       %s\n' "$*"; }
section() { printf '\n\033[1m== %s\033[0m\n' "$*"; }
expect() { # expect "<description>" <command...>
  local desc="$1"
  shift
  if "$@" >/dev/null 2>&1; then pass "${desc}"; else fail "${desc}"; fi
}

vtysh() { docker exec "clab-${LAB}-$1" vtysh -c "$2"; }
kc() { kubectl --context "${LAB}-$1" "${@:2}"; }
on_client() { docker exec "clab-${LAB}-client" "$@"; }
on_ops() { docker exec "clab-${LAB}-ops" "$@"; }

# plan facts as "<kind> <fields...>" rows, from the same model gen.py renders
plan() {
  python3 - "${ROOT}" <<'PY2'
import json
import sys
from pathlib import Path
sys.path.insert(0, f"{sys.argv[1]}/lab")
import yaml
from gen import build_model
sys.path.insert(0, f"{sys.argv[1]}/platform/hacks")
from render import app_files, cluster_entry
m = build_model(yaml.safe_load(open(f"{sys.argv[1]}/lab/plan.yaml")))
for s in m["spines"]:
    print("router", s["name"], len(m["leaves"]))
for l in m["leaves"]:
    nodes = [n for n in m["k8sNodes"] if n["rack"] == l["rack"]]
    print("router", l["name"], len(m["spines"]))
    print("serverports", l["name"], *(p for p in l["allPorts"] if p not in l["fabricPorts"]))
    print("spineports", l["name"], *l["fabricPorts"])
    print("leaf", l["name"], l["loopback"], l["rack"], sum(n["edge"] for n in nodes), len(nodes))
for r in m["racks"]:
    print("rack", r["name"], *(t["loopback"] for t in r["tors"]))
for c in m["clusters"]:
    gw = c.get("gatewayIPs", {})
    print("cluster", c["name"], len(c["nodes"]), gw.get("edge", "-"), gw.get("ops", "-"),
          "mesh" if c["mesh"] else "nomesh", " ".join(n["name"] for n in c["nodes"]))
    print("apiserver", c["name"], c["apiServerHost"], c["server"])
leaf = {l["name"]: l for l in m["leaves"]}
for n in m["k8sNodes"]:
    # a leaf outside the node's rack sees it only through the fabric
    vantage = next(l["name"] for l in m["leaves"] if l["rack"] != n["rack"])
    print("node", n["name"], n["cluster"], n["rack"], n["private"]["nodeIP"],
          "edge" if n["edge"] else "core", len(n["private"]["uplinks"]), vantage)
    for vrf in ("public", "private"):
        for u in (n[vrf] or {}).get("uplinks", []):
            # last field: how many cables share that ToR segment (bridge)
            print("uplink", n["name"], vrf, u["nic"], u["leaf"], u["leafPort"],
                  len(leaf[u["leaf"]]["segments"][vrf]["ports"]))
for h in m["hosts"]:
    print("host", h["name"], h["link"]["uplinks"][0]["leaf"], h["link"]["hostIP"])
print("hub", m["gitops"]["hub"])
root = yaml.safe_load((Path(sys.argv[1]) / "platform/apps-lab.yaml").read_text())
apps = [root["metadata"]["name"]]
for c in m["clusters"]:
    name = c["name"]
    for path in app_files(name, cluster_entry(name)["overlays"]):
        for app in yaml.safe_load(path.read_text()).get("apps", []):
            apps.append(f"{app['name']}-{name}")
print("applications", json.dumps(sorted(apps)))
PY2
}
PLAN="$(plan)" || { echo "cannot read the plan" >&2; exit 1; }
EXPECTED_APPS=$(sed -n 's/^applications //p' <<<"${PLAN}")
CLUSTERS=$(awk '$1=="cluster"{print $2}' <<<"${PLAN}")
MESH=$(awk '$1=="cluster" && $6=="mesh"{print $2}' <<<"${PLAN}")
HUB=$(awk '$1=="hub"{print $2}' <<<"${PLAN}")
BORDER=$(awk '$1=="host" && $2=="client"{print $3}' <<<"${PLAN}")   # ToR the client hangs off
W1=$(head -1 <<<"${MESH}")             # first workload cluster
W2=$(sed -n 2p <<<"${MESH}")           # second workload cluster
vteps_of_rack() { awk -v r="$1" '$1=="rack" && $2==r {for (i = 3; i <= NF; i++) print $i}' <<<"${PLAN}" | sort | tr '\n' ' '; }
edge_ip() { awk -v c="$1" '$1=="cluster" && $2==c {print $4}' <<<"${PLAN}"; }
ops_ip() { awk -v c="$1" '$1=="cluster" && $2==c {print $5}' <<<"${PLAN}"; }
nodes_of() { awk -v c="$1" '$1=="cluster" && $2==c {for (i = 7; i <= NF; i++) print $i}' <<<"${PLAN}"; }
node_field() { awk -v n="$1" -v f="$2" '$1=="node" && $2==n {print $f}' <<<"${PLAN}"; }   # 3 cluster 4 rack 5 ip 6 kind 7 tors
# sessions <cluster> <node> <vrf>: established BGP sessions of a node in a VRF
sessions() {
  kc "$1" get ciliumbgpnodeconfig "$2" -o json 2>/dev/null \
    | jq --arg v "-$3" '[.status.bgpInstances[]?.peers[]? | select((.name | endswith($v)) and .peeringState == "established")] | length'
}
# nexthops <router> <vrf> <prefix>: sorted next hops of the selected route
nexthops() {
  vtysh "$1" "show ip route vrf $2 $3 json" \
    | jq -r '.[] | .[] | select(.selected == true) | .nexthops[]?.ip' | sort -u | tr '\n' ' '
}
info "hub ${HUB}; workload clusters: $(tr '\n' ' ' <<<"${MESH}")"

# Arm recovery before each mutation. An unsuccessful setup must stop verification.
podinfo_disabled=false
mesh_replicas=""
paused=()
down_ports=()
probe_jobs=()
timer=""
restore_mesh() {
  kc "${W2}" -n kube-system scale deploy/clustermesh-apiserver --replicas="${mesh_replicas}" >/dev/null &&
    kc "${W2}" -n kube-system rollout status deploy/clustermesh-apiserver --timeout=180s >/dev/null
}
cleanup() {
  local rc=$? n
  trap - EXIT
  if (( ${#down_ports[@]} )); then ports "${router_down}" up "${down_ports[@]}" || rc=1; fi
  if [[ "${podinfo_disabled}" == true ]]; then set_podinfo_ready enable || rc=1; fi
  if [[ -n "${mesh_replicas}" ]]; then restore_mesh || rc=1; fi
  for n in "${paused[@]}"; do docker unpause "${n}" >/dev/null || rc=1; done
  if [[ -n "${timer}" ]]; then
    kill "${timer}" 2>/dev/null || true
    wait "${timer}" 2>/dev/null || true
  fi
  for n in "${probe_jobs[@]}"; do
    kill "${n}" 2>/dev/null || true
    wait "${n}" 2>/dev/null || true
  done
  exit "${rc}"
}
trap cleanup EXIT
trap 'echo "verification aborted at line ${LINENO} (exit $?)" >&2' ERR
trap 'exit 130' INT
trap 'exit 143' TERM
trap 'exit 129' HUP

prepare_probes() {
  mkdir -p "${ROOT}/tests/results"
  probe_dir=$(mktemp -d "${ROOT}/tests/results/$(date -u +%Y%m%dT%H%M%SZ)-XXXXXX")
  info "failover measurements: ${probe_dir}"
  gw=$(edge_ip "${W1}")
  NS=("http://${gw}/" "${W1}" "${W2}")
  gr=$(kc "${W1}" get ciliumbgppeerconfig public -o jsonpath='{.spec.gracefulRestart.restartTimeSeconds}')
  [[ "$(kc "${W1}" get ciliumbgppeerconfig public -o jsonpath='{.spec.gracefulRestart.enabled}')" == "true" ]] || gr=0
  read -r _ _ api server < <(awk -v c="${W1}" '$1=="apiserver" && $2==c' <<<"${PLAN}")
  rack=$(node_field "${server}" 4)
  tor=$(awk -v r="${rack}" '$1=="leaf" && $4==r {print $2; exit}' <<<"${PLAN}")
  read -ra spine_ports < <(awk -v t="${tor}" '$1=="spineports" && $2==t' <<<"${PLAN}" | cut -d' ' -f3-)
  EW="https://${api}:6443/version"
}

start_probe() { # <path> <host> <url> [allowed podinfo clusters...]
  local stream="${probe_dir}/$1.jsonl" host="$2"
  shift 2
  : >"${stream}"
  local -a cmd=(python3 -c "${PROBE}" measure "${seconds}" "$@")
  if [[ "${host}" == ops ]]; then
    # Keep the short-lived lab token out of argv, files and measurement logs.
    {
      kc "${W1}" -n default create token default --duration=10m &&
        printf '\n' &&
        kc "${W1}" -n default get configmap kube-root-ca.crt -o jsonpath='{.data.ca\.crt}'
    } | docker exec -i "clab-${LAB}-ops" "${cmd[@]}" >"${stream}" &
  else
    docker exec "clab-${LAB}-${host}" "${cmd[@]}" >"${stream}" &
  fi
  probe_jobs+=("$!")
}

wait_probes() {
  local pid failed=0
  for pid in "${probe_jobs[@]}"; do wait "${pid}" || failed=1; done
  probe_jobs=()
  if (( failed )); then fail "incomplete measurement, see ${probe_dir}"; exit 1; fi
}

check_measurement() { # <description> <path> <url> <max percent> <max seconds>
  local summary
  local -a limits=(--max-percent "${4:-}" --max-last "${5:-}")
  if [[ "${UPSTREAM}" == true ]]; then limits=(--observe); fi
  if [[ -n "${servers_up:-}" ]]; then limits+=(--servers-up "${servers_up}"); fi
  if summary=$(python3 "${ROOT}/tests/measurement.py" report "${probe_dir}/$2.jsonl" \
    --seconds "${seconds}" --down "${t0}" --up "${t1}" --url "$3" \
    "${limits[@]}" --gr "${gr}" \
    --router "${router_down}" --ports "${fault_ports[@]}"); then
    if [[ "${UPSTREAM}" == true ]]; then info "$1: ${summary}"; else pass "$1: ${summary}"; fi
  else
    fail "$1: ${summary:-invalid measurement}"
  fi
}

# Netshoot and the verifier use the same host monotonic clock.
now() { python3 -c 'import time; print(time.monotonic())'; }
disconnect() {
  router_down="$1"
  shift
  ports "${router_down}" check "$@" || { fail "${router_down}: ports not ready ($*)"; exit 1; }
  fault_ports=("$@")
  down_ports=("$@")
  servers_up=""
  t0=$(now)
  ports "${router_down}" down "${down_ports[@]}" || { fail "${router_down}: could not disable $*"; exit 1; }
}
end_hold() {
  # BGP queries run during the fault. Count that time towards the hold.
  python3 -c 'import sys, time
start, duration = map(float, sys.argv[1:])
time.sleep(max(0, start + duration - time.monotonic()))' "${t0}" "${hold}" &
  timer=$!
  wait "${timer}"
  timer=""
  t1=$(now)
}
reconnect() {
  end_hold
  ports "${router_down}" up "${down_ports[@]}" || { fail "${router_down}: restore failed"; exit 1; }
  down_ports=()
}
snapshot() {
  python3 "${ROOT}/tests/upstream.py" "${probe_dir}" "$1" "${tor}" "${spine_ports[@]}"
}

if [[ "${UPSTREAM}" == true ]]; then
  prepare_probes
  section "Upstream isolation on ${tor}: ${spine_ports[*]} only"
  snapshot before
  hold=30
  seconds=50
  start_probe upstream-north client "${NS[@]}"
  start_probe upstream-east ops "${EW}"
  python3 "${ROOT}/tests/measurement.py" baseline 5 "${probe_dir}"/upstream-{north,east}.jsonl
  disconnect "${tor}" "${spine_ports[@]}"
  sleep 12
  snapshot isolated
  reconnect
  wait_probes
  check_measurement "Gateway" upstream-north "${NS[0]}"
  check_measurement "API" upstream-east "${EW}"
  snapshot restored
  if (( FAIL )); then exit 1; fi
  info "Measurement complete. Both paths recovered. Loss during isolation is reported separately."
  exit 0
fi

check_remote_only() {
  kc "${W1}" -n demo wait --for=condition=Ready pod -l app.kubernetes.io/name=podinfo --timeout=60s >/dev/null
  podinfo_disabled=true
  set_podinfo_ready disable
  sleep 3
  check_service "$1" podinfo "${W2}"
  set_podinfo_ready enable
  podinfo_disabled=false
}

# ---------------------------------------------------------------------------
section "Fabric: underlay + EVPN"
while read -r _ router want; do
  json="$(vtysh "${router}" 'show bgp summary json')"
  up4=$(jq '[.ipv4Unicast.peers[]? | select(.state=="Established")] | length' <<<"${json}")
  upe=$(jq '[.l2VpnEvpn.peers[]? | select(.state=="Established")] | length' <<<"${json}")
  if [[ "${up4}" == "${want}" && "${upe}" == "${want}" ]]; then
    pass "${router}: ${up4}/${want} underlay, ${upe}/${want} EVPN sessions"
  else
    fail "${router}: ${up4}/${want} underlay, ${upe}/${want} EVPN sessions"
  fi
done < <(awk '$1=="router"' <<<"${PLAN}")

section "Fabric: server BGP sessions per VRF (dynamic neighbors)"
while read -r _ leaf _ _ public servers; do
  [[ "${servers}" == "0" ]] && continue
  for vrf in public private; do
    want="${servers}"
    [[ "${vrf}" == "public" ]] && want="${public}"
    [[ "${want}" == "0" ]] && continue
    n=$(vtysh "${leaf}" "show bgp vrf ${vrf} summary json" \
      | jq '[.ipv4Unicast.peers[]? | select(.state=="Established")] | length')
    if [[ "${n}" == "${want}" ]]; then pass "${leaf}/${vrf}: ${n}/${want} nodes"; else fail "${leaf}/${vrf}: ${n}/${want} nodes"; fi
  done
done < <(awk '$1=="leaf"' <<<"${PLAN}")

# ---------------------------------------------------------------------------
section "Edge nodes: only they have public uplinks and public BGP sessions"
for c in ${CLUSTERS}; do
  edges=$(kc "${c}" get nodes -l fabric.lab/edge=true -o jsonpath='{.items[*].metadata.name}')
  racks=$(kc "${c}" get nodes -l fabric.lab/edge=true -o jsonpath='{range .items[*]}{.metadata.labels.topology\.kubernetes\.io/zone}{"\n"}{end}' | sort -u | awk 'NF {n++} END {print n+0}')
  pub_nodes=""
  for n in $(nodes_of "${c}"); do
    nics=$(docker exec "clab-${LAB}-${n}" ls /sys/class/net | awk '/^pub[0-9]/ {n++} END {print n+0}')
    is_edge=no
    grep -qw "${n}" <<<"${edges}" && is_edge=yes
    want=0
    [[ "${is_edge}" == "yes" ]] && want=$(node_field "${n}" 7)
    if [[ "${nics}" == "${want}" ]]; then pass "${c}/${n}: edge=${is_edge}, ${nics} public uplinks"; else fail "${c}/${n}: edge=${is_edge} but ${nics} public uplinks"; fi
    [[ "$(sessions "${c}" "${n}" public)" -gt 0 ]] && pub_nodes="${pub_nodes} ${n}"
  done
  if [[ "$(tr ' ' '\n' <<<"${pub_nodes}" | grep . | sort)" == "$(tr ' ' '\n' <<<"${edges}" | grep . | sort)" ]]; then
    pass "${c}: public BGP sessions only from edge nodes [${pub_nodes# }]"
  else
    fail "${c}: public sessions [${pub_nodes# }] != edge nodes [${edges}]"
  fi
  if grep -qx "${c}" <<<"${MESH}"; then
    if [[ $(wc -w <<<"${edges}") -ge 2 && "${racks}" -ge 2 ]]; then pass "${c}: $(wc -w <<<"${edges}") edge nodes in ${racks} racks"; else fail "${c}: edge nodes not spread (${edges} / ${racks} racks)"; fi
    for target in gateway echo; do
      if [[ "${target}" == gateway ]]; then
        ns=envoy-gateway-system
        selector=gateway.envoyproxy.io/owning-gateway-name=edge
      else
        ns=demo
        selector=app.kubernetes.io/name=echo
      fi
      pods=$(kc "${c}" -n "${ns}" get pods -l "${selector}" -o json)
      if jq -e --arg edges "${edges}" '
        .items | length > 0 and all(.spec.nodeName as $n | ($edges | split(" ") | index($n)) != null)
      ' <<<"${pods}" >/dev/null; then
        pass "${c}: ${target} pods only on edge nodes"
      else
        fail "${c}: missing ${target} pods or unexpected placement"
      fi
    done
  fi
done

# ---------------------------------------------------------------------------
section "Dual ToR: every node is cabled and peered to both ToRs of its rack"
while read -r _ n c rack ip kind tors vantage; do
  want_pub=0
  [[ "${kind}" == "edge" ]] && want_pub="${tors}"
  prv=$(sessions "${c}" "${n}" private)
  pub=$(sessions "${c}" "${n}" public)
  if [[ "${prv}" == "${tors}" && "${pub}" == "${want_pub}" ]]; then
    pass "${n}: ${prv}/${tors} private, ${pub}/${want_pub} public sessions"
  else
    fail "${n}: ${prv}/${tors} private, ${pub}/${want_pub} public sessions"
  fi
  want=$(vteps_of_rack "${rack}")
  got=$(nexthops "${vantage}" private "${ip}/32")
  cidr=$(kc "${c}" get ciliumnode "${n}" -o jsonpath='{.spec.ipam.podCIDRs[0]}')
  got_pod=$(nexthops "${vantage}" private "${cidr}")
  if [[ "${got}" == "${want}" && "${got_pod}" == "${want}" ]]; then
    pass "${n}: node IP ${ip}/32 and PodCIDR ${cidr} ECMP over both ${rack} ToRs at ${vantage}"
  else
    fail "${n}: at ${vantage} node IP via [${got% }], PodCIDR via [${got_pod% }], want [${want% }]"
  fi
done < <(awk '$1=="node"' <<<"${PLAN}")

# ---------------------------------------------------------------------------
section "Clusters"
for c in ${CLUSTERS}; do
  want=$(awk -v c="${c}" '$1=="cluster" && $2==c {print $3}' <<<"${PLAN}")
  ready=$(kc "${c}" get nodes --no-headers | awk '$2=="Ready"' | wc -l)
  if [[ "${ready}" == "${want}" ]]; then pass "${c}: ${ready}/${want} nodes Ready"; else fail "${c}: ${ready}/${want} nodes Ready"; fi
  expect "${c}: cilium status healthy" cilium --context "${LAB}-${c}" status --wait --wait-duration 2m
  if grep -qx "${c}" <<<"${MESH}"; then
    expect "${c}: clustermesh connected" cilium --context "${LAB}-${c}" clustermesh status --wait --wait-duration 2m
  else
    expect "${c}: management cluster stays out of the ClusterMesh" \
      absent "${c}" -n kube-system get deploy clustermesh-apiserver
  fi
  dp=$(kc "${c}" -n kube-system exec ds/cilium -c cilium-agent -- cilium-dbg status 2>/dev/null \
    | sed -n -e 's/^Device Mode: *//p' -e 's/^Routing: *//p' | tr -s ' ' | paste -sd '|')
  info "${c} datapath: ${dp}"
done

# ---------------------------------------------------------------------------
section "Route separation at the border (north-south vs east-west)"
pub="$(vtysh "${BORDER}" 'show ip route vrf public json')"
prv="$(vtysh "${BORDER}" 'show ip route vrf private json')"
leak_pub=$(jq '[keys[] | select(startswith("10."))] | length' <<<"${pub}")
leak_prv=$(jq '[keys[] | select(startswith("198.19."))] | length' <<<"${prv}")
if [[ "${leak_pub}" == "0" ]]; then pass "VRF public carries no private prefixes"; else fail "VRF public leaks ${leak_pub} private prefixes"; fi
if [[ "${leak_prv}" == "0" ]]; then pass "VRF private carries no public LB prefixes"; else fail "VRF private leaks ${leak_prv} public prefixes"; fi
for c in ${CLUSTERS}; do
  cidrs=$(kc "${c}" get ciliumnodes -o json | jq -er '[.items[].spec.ipam.podCIDRs[0]] | unique | .[]')
  missing=0
  for cidr in ${cidrs}; do
    jq -e --arg k "${cidr}" 'has($k)' <<<"${prv}" >/dev/null || missing=$((missing + 1))
  done
  if [[ "${missing}" == 0 && $(wc -w <<<"${cidrs}") == $(nodes_of "${c}" | wc -w) ]]; then
    pass "${c}: every node PodCIDR is in VRF private"
  else
    fail "${c}: incomplete or missing PodCIDRs in VRF private"
  fi
done

section "externalTrafficPolicy=Local: only ToRs of nodes with ready endpoints attract traffic"
for c in ${MESH}; do
  ip=$(kc "${c}" -n demo get svc echo -o jsonpath='{.status.loadBalancer.ingress[0].ip}')
  want=$(for node in $(kc "${c}" -n demo get pods -l app.kubernetes.io/name=echo -o jsonpath='{.items[*].spec.nodeName}'); do
    vteps_of_rack "$(node_field "${node}" 4)" | tr ' ' '\n'
  done | grep . | sort -u | tr '\n' ' ')
  got=$(nexthops "${BORDER}" public "${ip}/32")
  if [[ -n "${got}" && "${got}" == "${want}" ]]; then
    pass "${c} echo ${ip}: ${BORDER} next hops [${got% }] == ToRs of nodes hosting echo pods"
  else
    fail "${c} echo ${ip}: ${BORDER} next hops [${got% }] != expected [${want% }]"
  fi
done

# ---------------------------------------------------------------------------
section "North-south from the external client (VRF public)"
for c in ${MESH}; do
  ip=$(kc "${c}" -n demo get svc echo -o jsonpath='{.status.loadBalancer.ingress[0].ip}')
  src=$(on_client curl -fsS -m3 "http://${ip}/clientip")
  if [[ "${src}" == 203.0.113.10:* ]]; then pass "${c} echo sees client source ${src} (no SNAT)"; else fail "${c} echo client source: '${src}'"; fi
  check_service "${c} edge Gateway -> HTTPRoute podinfo" edge "http://$(edge_ip "${c}")/" "${W1}" "${W2}"
done

section "Isolation"
wpod=$(kc "${W1}" -n demo get pod -l app.kubernetes.io/name=podinfo -o jsonpath='{.items[0].status.podIP}')
hubnode=$(kc "${HUB}" get nodes -o jsonpath='{.items[0].status.addresses[?(@.type=="InternalIP")].address}')
expect "client cannot reach a pod IP (${wpod})" on_client python3 -c "${PROBE}" blocked "${wpod}" 9898
expect "client cannot reach the management cluster (${hubnode}:6443)" \
  on_client python3 -c "${PROBE}" blocked "${hubnode}" 6443
for c in ${CLUSTERS}; do
  expect "client cannot reach ${c} ops Gateway ($(ops_ip "${c}"))" \
    on_client python3 -c "${PROBE}" blocked "$(ops_ip "${c}")" 80
  code=$(on_ops curl -s -m3 -o /dev/null -w '%{http_code}' -H "Host: hubble-${c}.ops.fabric.lab" "http://$(ops_ip "${c}")/")
  if [[ "${code}" == "200" ]]; then pass "ops host -> ${c} ops Gateway -> Hubble UI (200)"; else fail "ops host -> ${c} Hubble UI: ${code}"; fi
done
code=$(on_ops curl -s -m3 -o /dev/null -w '%{http_code}' -H 'Host: argocd.ops.fabric.lab' "http://$(ops_ip "${HUB}")/")
if [[ "${code}" == "200" ]]; then pass "ops host -> Argo CD UI on ${HUB} (200)"; else fail "ops host -> Argo CD UI: ${code}"; fi
code=$(on_ops curl -s -m3 -o /dev/null -w '%{http_code}' -H 'Host: grafana.ops.fabric.lab' "http://$(ops_ip "${HUB}")/login")
if [[ "${code}" == "200" ]]; then pass "ops host -> Grafana on ${HUB} (200)"; else fail "ops host -> Grafana: ${code}"; fi

# ---------------------------------------------------------------------------
section "GitOps (Argo CD on ${HUB})"
apps=$(kc "${HUB}" -n argocd get applications -o json)
total=$(jq '.items | length' <<<"${apps}")
if applications_healthy <<<"${apps}"; then
  pass "${total} applications Synced/Healthy"
else
  fail "expected $(jq length <<<"${EXPECTED_APPS}") Synced/Healthy applications, got ${total} applications"
  jq -r --argjson expected "${EXPECTED_APPS}" '
    (.items | map(.metadata.name)) as $names |
    "missing: \($expected - $names), unexpected: \($names - $expected)",
    (.items[] | select(.status.sync.status!="Synced" or .status.health.status!="Healthy")
      | "\(.metadata.name)=\(.status.sync.status)/\(.status.health.status)")
  ' <<<"${apps}"
fi
for c in ${CLUSTERS}; do
  st=$(jq -r --arg n "cilium-${c}" '.items[] | select(.metadata.name==$n) | "\(.status.sync.status)/\(.status.health.status)"' <<<"${apps}")
  if [[ "${st}" == "Synced/Healthy" ]]; then pass "Argo CD owns Cilium on ${c} (cilium-${c} ${st})"; else fail "cilium-${c}: ${st:-missing}"; fi
done
expect "no demo namespace on the management cluster" absent "${HUB}" get ns demo

# ---------------------------------------------------------------------------
section "ClusterMesh global service"
check_service "requests from ${W1} span both workload clusters" podinfo "${W1}" "${W2}"
check_remote_only "all requests failed over to ${W2}"

# ---------------------------------------------------------------------------
section "ClusterMesh namespace sharing (only annotated namespaces are global)"
global_ns=$(kc "${W1}" get ns -o json | jq -r '.items[] | select(.metadata.annotations["clustermesh.cilium.io/global"]=="true") | .metadata.name' | sort | tr '\n' ' ')
remote_ns=$(kc "${W1}" -n kube-system exec ds/cilium -c cilium-agent -- cilium-dbg identity list -o json 2>/dev/null \
  | jq -r --arg c "k8s:io.cilium.k8s.policy.cluster=${W2}" '.[] | select(any(.labels[]; . == $c)) | .labels[] | select(startswith("k8s:io.kubernetes.pod.namespace=")) | sub("k8s:io.kubernetes.pod.namespace=";"")' \
  | sort -u | tr '\n' ' ')
info "global namespaces: ${global_ns}; ${W2} identities known in ${W1}: ${remote_ns}"
leaked=$(comm -13 <(tr ' ' '\n' <<<"${global_ns}" | sort -u) <(tr ' ' '\n' <<<"${remote_ns}" | sort -u) | awk 'NF' | tr '\n' ' ')
if [[ -n "${remote_ns// /}" && -z "${leaked}" ]]; then pass "${W1} only holds ${W2} identities from global namespaces"; else fail "non-global namespaces exported: ${leaked}"; fi
# probe from inside training: its cluster-local policy only admits its own namespace
trainers=$(kc "${W1}" -n training get pods -l app.kubernetes.io/name=trainer -o jsonpath='{.items[*].metadata.name}')
read -ra trainer_names <<<"${trainers}"
check_service "training served only by ${W1}" trainer "${trainer_names[@]}"
src=$(kc "${W1}" -n training get pod -l app.kubernetes.io/name=trainer -o jsonpath='{.items[0].metadata.name}')
dst=$(kc "${W2}" -n training get pod -l app.kubernetes.io/name=trainer -o jsonpath='{.items[0].status.podIP}')
expect "${W1} training cannot reach ${W2} training pod ${dst}" training_blocked "${src}" "${dst}"
peer=$(kc "${W2}" -n training get pod -l app.kubernetes.io/name=trainer -o jsonpath='{.items[1].metadata.name}')
expect "${W2} training pods still reach each other" \
  kubectl --context "${LAB}-${W2}" -n training exec "${peer}" -- /agnhost connect "${dst}:8080" --timeout 3s

# ---------------------------------------------------------------------------
section "Hubble"
flows=$(kc "${W1}" -n kube-system exec ds/cilium -c cilium-agent -- hubble observe --last 20 -o compact 2>/dev/null | wc -l)
if [[ "${flows}" -gt 0 ]]; then pass "hubble observe returns flows (${flows})"; else fail "no hubble flows"; fi

# ---------------------------------------------------------------------------
if [[ "${QUICK}" == "false" ]]; then
  section "Resilience: management cluster down + ${W2} ClusterMesh API down"
  for n in $(nodes_of "${HUB}"); do
    container="clab-${LAB}-${n}"
    [[ "$(docker inspect -f '{{.State.Paused}}' "${container}")" == false ]] || { fail "${n} not available"; exit 1; }
    paused+=("${container}")
    docker pause "${container}" >/dev/null
    [[ "$(docker inspect -f '{{.State.Paused}}' "${container}")" == true ]] || { fail "${n} did not pause"; exit 1; }
  done
  info "paused ${HUB} (Argo CD, metrics, dashboards)"
  for c in ${MESH}; do
    check_service "hub down: ${c} still serves users" edge "http://$(edge_ip "${c}")/" "${W1}" "${W2}"
  done
  check_service "hub down: global service still spans both clusters" podinfo "${W1}" "${W2}"

  replicas=$(kc "${W2}" -n kube-system get deploy/clustermesh-apiserver -o json \
    | jq -er 'select(.status.readyReplicas > 0) | .spec.replicas')
  [[ "${replicas}" =~ ^[1-9][0-9]*$ ]] || { fail "mesh API not running"; exit 1; }
  mesh_replicas="${replicas}"
  kc "${W2}" -n kube-system scale deploy/clustermesh-apiserver --replicas=0 >/dev/null
  kc "${W2}" -n kube-system wait --for=delete pod -l k8s-app=clustermesh-apiserver --timeout=60s
  sleep 10
  remaining=$(kc "${W2}" -n kube-system get pod -l k8s-app=clustermesh-apiserver -o name)
  [[ -z "${remaining}" ]] || { fail "mesh API pods still present"; exit 1; }
  # The remote etcd session may outlive the API pod. Report it for diagnosis.
  mesh_state=$(cilium --context "${LAB}-${W1}" clustermesh status 2>&1 || true)
  info "${W2} mesh API stopped; ${W1} reports: $(awk '/configured|connected/ && ++n<=2' <<<"${mesh_state}")"
  check_remote_only "cached remote state keeps ${W1} -> ${W2} working without ${W2}'s mesh API"
  restore_mesh
  mesh_replicas=""

  for n in "${paused[@]}"; do docker unpause "${n}" >/dev/null; done
  paused=()
  info "unpaused ${HUB}; waiting for Argo CD to converge"
  converged=false
  for _ in $(seq 1 60); do
    if kc "${HUB}" -n argocd get applications -o json 2>/dev/null | applications_healthy; then
      converged=true
      break
    fi
    sleep 5
  done
  if [[ "${converged}" == true ]]; then pass "${HUB} back: every application Synced/Healthy again"; else fail "${HUB} back but applications not converged"; fi
  expect "${W1} <-> ${W2} ClusterMesh reconnected" cilium --context "${LAB}-${W1}" clustermesh status --wait --wait-duration 2m

  # ---------------------------------------------------------------------------
  prepare_probes
  # A slow BGP recovery can finish after the continuous probe has stopped.
  healthy_after_sessions() {
    local output="${probe_dir}/$1-restored.jsonl"
    docker exec "clab-${LAB}-client" python3 -c "${PROBE}" measure 5 "${NS[@]}" >"${output}" &&
      jq -se '([.[].slot] | sort) == [range(25)] and all(has("error") and .error == null)' "${output}" >/dev/null
  }

  section "Failover: pull one cable (an edge node's public uplink, at its ToR)"
  # Prefer a cable whose ToR segment has other cables: the bridge stays up, so
  # the ToR only notices through BGP timers (the general case). A segment with
  # a single cable goes down with it and the ToR withdraws the routes at once.
  proxies=$(kc "${W1}" -n envoy-gateway-system get pods -l gateway.envoyproxy.io/owning-gateway-name=edge \
    -o jsonpath='{range .items[*]}{.spec.nodeName}{"\n"}{end}')
  read -r _ node _ nic leaf port shared < <(awk 'NR==FNR {p[$1]=1; next} $1=="uplink" && ($2 in p) && $3=="public"' \
    <(echo "${proxies}") <(echo "${PLAN}") | sort -k7,7nr | head -1)
  # Leave five seconds after restoration plus two seconds for setup jitter.
  baseline=5
  hold=40
  seconds=$((baseline + hold + 5 + 2))
  start_probe cable client "${NS[@]}"
  if ! python3 "${ROOT}/tests/measurement.py" baseline "${baseline}" "${probe_dir}/cable.jsonl"; then
    fail "baseline unhealthy before cable failover - skipping measurement"
    exit 1
  fi
  info "GR ${gr}s; pulling ${node}:${nic} (${leaf}:${port}, ${shared} cables on that segment)"
  disconnect "${leaf}" "${port}"
  reconnect
  wait_probes
  check_measurement "cable, GR ${gr}s" cable "${NS[0]}" 50 30
  restored=false
  for _ in $(seq 1 30); do
    [[ "$(sessions "${W1}" "${node}" public)" == "$(node_field "${node}" 7)" ]] && { restored=true; break; }
    sleep 2
  done
  if [[ "${restored}" == true ]] && healthy_after_sessions cable; then
    pass "${node} public sessions re-established and traffic healthy again"
  else
    fail "${node}: sessions restored=${restored}, check client traffic"
  fi

  # ---------------------------------------------------------------------------
  section "Failover: disable all spine and server ports on ${tor} (${rack})"
  baseline=3
  hold=30
  # Allow up to ten seconds for fabric convergence before restoring server links.
  seconds=$((baseline + hold + 10 + 5 + 2))
  start_probe tor-north client "${NS[@]}"
  start_probe tor-east ops "${EW}"
  if ! python3 "${ROOT}/tests/measurement.py" baseline "${baseline}" "${probe_dir}"/tor-{north,east}.jsonl; then
    fail "baseline unhealthy before ToR failover - skipping measurement"
    exit 1
  fi
  read -ra server_ports < <(awk -v t="${tor}" '$1=="serverports" && $2==t' <<<"${PLAN}" | cut -d' ' -f3-)
  (( ${#server_ports[@]} && ${#spine_ports[@]} )) || { fail "${tor}: missing ports"; exit 1; }
  info "probing ${gw} from client and ${W1} API ${api} from ops during ${tor} port loss"
  disconnect "${tor}" "${spine_ports[@]}" "${server_ports[@]}"
  sleep 12
  other=0
  mapfile -t rack_nodes < <(awk -v r="${rack}" '$1=="node" && $4==r {print $2}' <<<"${PLAN}")
  for n in "${rack_nodes[@]}"; do
    c=$(node_field "${n}" 3)
    if kc "${c}" get ciliumbgpnodeconfig "${n}" -o json | jq -e --arg down "${tor}-private" '
      any(.status.bgpInstances[]?.peers[]?; .peeringState == "established"
        and (.name | endswith("-private")) and .name != $down)
    ' >/dev/null; then
      other=$((other + 1))
    fi
  done
  # Count recovery from the first restore command. Keep cleanup armed for all
  # ports until the second stage succeeds, including on timeout or Ctrl+C.
  end_hold
  ports "${tor}" up "${spine_ports[@]}"
  snapshot fabric-ready
  ports "${tor}" up "${server_ports[@]}"
  servers_up=$(now)
  down_ports=()
  wait_probes
  check_measurement "north-south through ${gw}" tor-north "${NS[0]}" 10 5
  check_measurement "east-west to the API server node IP ${api}" tor-east "${EW}" 10 5
  want=${#rack_nodes[@]}
  if [[ "${other}" == "${want}" ]]; then pass "all ${want} ${rack} nodes kept a session to the other ToR"; else fail "${other}/${want} ${rack} nodes kept a session to the other ToR"; fi

  restored=false
  for _ in $(seq 1 45); do
    up=$(vtysh "${tor}" 'show bgp vrf all summary json' 2>/dev/null \
      | jq '[.. | objects | select(has("state")) | select(.state == "Established")] | length')
    json="$(vtysh "${tor}" 'show bgp summary json' 2>/dev/null)"
    fab=$(jq '[.ipv4Unicast.peers[]? | select(.state=="Established")] | length' <<<"${json}")
    srv=0
    for n in "${rack_nodes[@]}"; do
      [[ "$(sessions "$(node_field "${n}" 3)" "${n}" private)" == "$(node_field "${n}" 7)" ]] && srv=$((srv + 1))
    done
    [[ "${fab}" == "$(awk -v l="${tor}" '$1=="router" && $2==l {print $3}' <<<"${PLAN}")" && "${srv}" == "${want}" ]] && { restored=true; break; }
    sleep 2
  done
  if [[ "${restored}" == true ]] && healthy_after_sessions tor; then
    pass "${tor} back: fabric and server sessions re-established, traffic healthy"
  else
    fail "${tor} back: sessions restored=${restored} (${up:-?} established), check client traffic"
  fi
fi

printf '\n\033[1m%d passed, %d failed\033[0m\n' "${PASS}" "${FAIL}"
if (( FAIL )); then exit 1; fi
