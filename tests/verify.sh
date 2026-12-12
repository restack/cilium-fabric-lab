#!/usr/bin/env bash
# End-to-end verification of the fabric lab.
#
# Everything is read-only except two checks that restore what they change:
#   - mesh failover   : marks c1 podinfo pods unready via /readyz/disable
#   - BGP failover    : takes one node's pub0 down for ~30s (skip: --quick)
set -uo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
export KUBECONFIG="${ROOT}/.kube/config"
LAB="$(python3 -c 'import sys, yaml; print(yaml.safe_load(open(sys.argv[1]))["lab"]["name"])' "${ROOT}/lab/plan.yaml")"
QUICK=false
[[ "${1:-}" == "--quick" ]] && QUICK=true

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

# plan facts: "<kind> <fields...>" rows
plan() {
  python3 - "${ROOT}/lab/plan.yaml" <<'PY'
import sys, yaml
p = yaml.safe_load(open(sys.argv[1]))
leaves = {l["name"]: l for l in p["fabric"]["leaves"]}
for s in p["fabric"]["spines"]:
    print("router", s["name"], len(p["fabric"]["leaves"]))
for l in p["fabric"]["leaves"]:
    servers = sum(1 for c in p["clusters"] for n in c["nodes"] if n["leaf"] == l["name"])
    print("router", l["name"], len(p["fabric"]["spines"]))
    print("leaf", l["name"], l["loopback"], servers)
for c in p["clusters"]:
    print("cluster", c["name"], len(c["nodes"]), c["gatewayIPs"]["edge"], c["gatewayIPs"]["ops"])
print("hub", p["gitops"]["hub"])
PY
}
PLAN="$(plan)"
CLUSTERS=$(awk '$1=="cluster"{print $2}' <<<"${PLAN}")
HUB=$(awk '$1=="hub"{print $2}' <<<"${PLAN}")
vtep_of_leaf() { awk -v l="$1" '$1=="leaf" && $2==l {print $3}' <<<"${PLAN}"; }
edge_ip() { awk -v c="$1" '$1=="cluster" && $2==c {print $4}' <<<"${PLAN}"; }
ops_ip() { awk -v c="$1" '$1=="cluster" && $2==c {print $5}' <<<"${PLAN}"; }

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
while read -r _ leaf _ servers; do
  [[ "${servers}" == "0" ]] && continue
  for vrf in public private; do
    n=$(vtysh "${leaf}" "show bgp vrf ${vrf} summary json" \
      | jq '[.ipv4Unicast.peers[]? | select(.state=="Established")] | length')
    if [[ "${n}" == "${servers}" ]]; then pass "${leaf}/${vrf}: ${n}/${servers} nodes"; else fail "${leaf}/${vrf}: ${n}/${servers} nodes"; fi
  done
done < <(awk '$1=="leaf"' <<<"${PLAN}")

# ---------------------------------------------------------------------------
section "Clusters"
for c in ${CLUSTERS}; do
  want=$(awk -v c="${c}" '$1=="cluster" && $2==c {print $3}' <<<"${PLAN}")
  ready=$(kc "${c}" get nodes --no-headers | awk '$2=="Ready"' | wc -l)
  if [[ "${ready}" == "${want}" ]]; then pass "${c}: ${ready}/${want} nodes Ready"; else fail "${c}: ${ready}/${want} nodes Ready"; fi
  expect "${c}: cilium status healthy" cilium --context "${LAB}-${c}" status --wait --wait-duration 2m
  expect "${c}: clustermesh connected" cilium --context "${LAB}-${c}" clustermesh status --wait --wait-duration 2m
  dp=$(kc "${c}" -n kube-system exec ds/cilium -c cilium-agent -- cilium-dbg status 2>/dev/null \
    | sed -n -e 's/^Device Mode: *//p' -e 's/^Routing: *//p' | tr -s ' ' | paste -sd '|')
  info "${c} datapath: ${dp}"
done

# ---------------------------------------------------------------------------
section "Route separation at the border (north-south vs east-west)"
pub="$(vtysh border 'show ip route vrf public json')"
prv="$(vtysh border 'show ip route vrf private json')"
leak_pub=$(jq '[keys[] | select(startswith("10."))] | length' <<<"${pub}")
leak_prv=$(jq '[keys[] | select(startswith("198.19."))] | length' <<<"${prv}")
if [[ "${leak_pub}" == "0" ]]; then pass "VRF public carries no private prefixes"; else fail "VRF public leaks ${leak_pub} private prefixes"; fi
if [[ "${leak_prv}" == "0" ]]; then pass "VRF private carries no public LB prefixes"; else fail "VRF private leaks ${leak_prv} public prefixes"; fi
for c in ${CLUSTERS}; do
  missing=0
  for cidr in $(kc "${c}" get ciliumnodes -o jsonpath='{range .items[*]}{.spec.ipam.podCIDRs[0]}{" "}{end}'); do
    jq -e --arg k "${cidr}" 'has($k)' <<<"${prv}" >/dev/null || missing=$((missing + 1))
  done
  if [[ "${missing}" == "0" ]]; then pass "${c}: every node PodCIDR is in VRF private"; else fail "${c}: ${missing} PodCIDRs missing from VRF private"; fi
done

section "externalTrafficPolicy=Local: only leaves with ready endpoints attract traffic"
for c in ${CLUSTERS}; do
  ip=$(kc "${c}" -n demo get svc echo -o jsonpath='{.status.loadBalancer.ingress[0].ip}')
  want=$(for node in $(kc "${c}" -n demo get pods -l app.kubernetes.io/name=echo -o jsonpath='{.items[*].spec.nodeName}'); do
    vtep_of_leaf "$(kc "${c}" get node "${node}" -o jsonpath='{.metadata.labels.fabric\.lab/leaf}')"
  done | sort -u | tr '\n' ' ')
  got=$(vtysh border "show ip route vrf public ${ip}/32 json" \
    | jq -r '.[] | .[] | .nexthops[]?.ip' | sort -u | tr '\n' ' ')
  if [[ -n "${got}" && "${got}" == "${want}" ]]; then
    pass "${c} echo ${ip}: border next hops [${got% }] == leaves hosting echo pods"
  else
    fail "${c} echo ${ip}: border next hops [${got% }] != expected [${want% }]"
  fi
done

# ---------------------------------------------------------------------------
section "North-south from the external client (VRF public)"
for c in ${CLUSTERS}; do
  ip=$(kc "${c}" -n demo get svc echo -o jsonpath='{.status.loadBalancer.ingress[0].ip}')
  src=$(on_client curl -s -m3 "http://${ip}/clientip")
  if [[ "${src}" == 203.0.113.10:* ]]; then pass "${c} echo sees client source ${src} (no SNAT)"; else fail "${c} echo client source: '${src}'"; fi
  body=$(on_client curl -s -m3 -H 'Host: podinfo.fabric.lab' "http://$(edge_ip "${c}")/")
  if grep -q 'served by cluster' <<<"${body}"; then
    pass "${c} edge Gateway $(edge_ip "${c}") -> HTTPRoute podinfo ($(jq -r .message <<<"${body}"))"
  else
    fail "${c} edge Gateway $(edge_ip "${c}") did not answer"
  fi
done

section "Isolation"
c1pod=$(kc "${HUB}" -n demo get pod -l app.kubernetes.io/name=podinfo -o jsonpath='{.items[0].status.podIP}')
expect "client cannot reach a pod IP (${c1pod})" bash -c "! docker exec clab-${LAB}-client curl -s -m2 http://${c1pod}:9898/"
expect "client cannot reach the ops Gateway ($(ops_ip "${HUB}"))" bash -c "! docker exec clab-${LAB}-client curl -s -m2 http://$(ops_ip "${HUB}")/"
for c in ${CLUSTERS}; do
  code=$(on_ops curl -s -m3 -o /dev/null -w '%{http_code}' -H "Host: hubble-${c}.ops.fabric.lab" "http://$(ops_ip "${c}")/")
  if [[ "${code}" == "200" ]]; then pass "ops host -> ${c} ops Gateway -> Hubble UI (200)"; else fail "ops host -> ${c} Hubble UI: ${code}"; fi
done
code=$(on_ops curl -s -m3 -o /dev/null -w '%{http_code}' -H 'Host: argocd.ops.fabric.lab' "http://$(ops_ip "${HUB}")/")
if [[ "${code}" == "200" ]]; then pass "ops host -> Argo CD UI on hub (200)"; else fail "ops host -> Argo CD UI: ${code}"; fi

# ---------------------------------------------------------------------------
section "GitOps (Argo CD hub)"
apps=$(kc "${HUB}" -n argocd get applications -o json)
total=$(jq '.items | length' <<<"${apps}")
bad=$(jq -r '.items[] | select(.status.sync.status!="Synced" or .status.health.status!="Healthy") | "\(.metadata.name)=\(.status.sync.status)/\(.status.health.status)"' <<<"${apps}")
if [[ "${total}" -gt 0 && -z "${bad}" ]]; then pass "${total} applications Synced/Healthy"; else fail "${total} applications, not converged: ${bad//$'\n'/ }"; fi
for c in ${CLUSTERS}; do
  st=$(jq -r --arg n "cilium-${c}" '.items[] | select(.metadata.name==$n) | "\(.status.sync.status)/\(.status.health.status)"' <<<"${apps}")
  if [[ "${st}" == "Synced/Healthy" ]]; then pass "Argo CD owns Cilium on ${c} (cilium-${c} ${st})"; else fail "cilium-${c}: ${st:-missing}"; fi
done

# ---------------------------------------------------------------------------
section "ClusterMesh global service"
probe() {
  kc "${HUB}" -n demo run "mesh-probe-$RANDOM" --rm -i --quiet --restart=Never \
    --image=nicolaka/netshoot:v0.15 --command -- sh -c \
    'sleep 2; for i in $(seq 1 30); do curl -s -m2 http://podinfo.demo.svc:9898/ | jq -r .message; done' 2>/dev/null \
    | sort | uniq -c
}
seen="$(probe)"
info "$(tr '\n' ';' <<<"${seen}")"
if [[ $(grep -c 'served by cluster' <<<"${seen}") -ge 2 ]]; then pass "requests from ${HUB} are spread over both clusters"; else fail "global service did not span clusters"; fi

for p in $(kc "${HUB}" -n demo get pod -l app.kubernetes.io/name=podinfo -o name); do
  kc "${HUB}" -n demo exec "${p}" -- wget -q -O- --post-data= http://localhost:9898/readyz/disable >/dev/null 2>&1
done
# Readiness flips after periodSeconds x failureThreshold; wait for it instead of guessing
kc "${HUB}" -n demo wait --for=condition=Ready=false pod -l app.kubernetes.io/name=podinfo --timeout=60s >/dev/null
sleep 3
seen="$(probe)"
info "local backends unready: $(tr '\n' ';' <<<"${seen}")"
if grep -q "served by cluster ${HUB}" <<<"${seen}" || [[ -z "${seen}" ]]; then
  fail "no failover to the remote cluster"
else
  pass "all requests failed over to the remote cluster"
fi
for p in $(kc "${HUB}" -n demo get pod -l app.kubernetes.io/name=podinfo -o name); do
  kc "${HUB}" -n demo exec "${p}" -- wget -q -O- --post-data= http://localhost:9898/readyz/enable >/dev/null 2>&1
done
kc "${HUB}" -n demo wait --for=condition=Ready pod -l app.kubernetes.io/name=podinfo --timeout=60s >/dev/null

# ---------------------------------------------------------------------------
section "Hubble"
flows=$(kc "${HUB}" -n kube-system exec ds/cilium -c cilium-agent -- hubble observe --last 20 -o compact 2>/dev/null | wc -l)
if [[ "${flows}" -gt 0 ]]; then pass "hubble observe returns flows (${flows})"; else fail "no hubble flows"; fi

# ---------------------------------------------------------------------------
if [[ "${QUICK}" == "false" ]]; then
  section "Failover: lose one node's public uplink"
  gw=$(edge_ip "${HUB}")
  node=$(kc "${HUB}" -n envoy-gateway-system get pods -l gateway.envoyproxy.io/owning-gateway-name=edge \
    -o jsonpath='{.items[0].spec.nodeName}')
  leaf=$(kc "${HUB}" get node "${node}" -o jsonpath='{.metadata.labels.fabric\.lab/leaf}')
  gr=$(kc "${HUB}" get ciliumbgppeerconfig public -o jsonpath='{.spec.gracefulRestart.restartTimeSeconds}')
  [[ "$(kc "${HUB}" get ciliumbgppeerconfig public -o jsonpath='{.spec.gracefulRestart.enabled}')" == "true" ]] || gr=0
  probe_gw() { # probe_gw <seconds>: new connection every 200ms -> "ok bad last_fail_epoch"
    on_client python3 -c '
import subprocess, sys, time
gw, ok, bad, last = sys.argv[1], 0, 0, 0.0
end = time.time() + float(sys.argv[2])
while time.time() < end:
    t = time.time()
    rc = subprocess.run(["curl", "-s", "-m0.5", "-o", "/dev/null", "-H", "Host: podinfo.fabric.lab", f"http://{gw}/"]).returncode
    if rc == 0:
        ok += 1
    else:
        bad, last = bad + 1, t
    time.sleep(0.2)
print(ok, bad, last)
' "${gw}" "$1"
  }
  read -r ok bad _ < <(probe_gw 5)
  if [[ "${bad}" != "0" ]]; then
    fail "baseline unhealthy before failover (${bad}/$((ok + bad)) failed) - skipping measurement"
  else
    info "graceful restart ${gr}s; taking ${node}:pub0 (${leaf}) down, new connection every 200ms for 40s"
    out="$(mktemp)"
    probe_gw 40 >"${out}" &
    loop=$!
    sleep 3
    t_down=$(python3 -c 'import time; print(time.time())')
    docker exec "clab-${LAB}-${node}" ip link set pub0 down
    wait "${loop}"
    read -r ok bad last <"${out}"
    rm -f "${out}"
    # Restore the link and the static routes the kernel dropped with it
    # (on bare metal, networkd/netplan re-applies them on carrier up).
    docker exec "clab-${LAB}-${node}" sh -c \
      'ip link set pub0 up; for p in $PUB_ROUTES; do ip route replace "$p" via "$PUB_GW" dev pub0; done'
    window=0
    [[ "${bad}" -gt 0 ]] && window=$(python3 -c "print(f'{${last} - ${t_down}:.1f}')")
    share=$(python3 -c "print(round(100 * ${bad} / max(1, ${ok} + ${bad})))")
    info "${ok} ok / ${bad} failed new connections; last failure ${window}s after link down"
    if python3 -c "import sys; sys.exit(0 if ${window} < 30 and ${share} < 50 else 1)"; then
      pass "GR ${gr}s: ${share}% of new connections failed, reconverged ${window}s after the uplink failure"
    else
      fail "GR ${gr}s: ${share}% of new connections failed, still failing ${window}s after the uplink failure"
    fi
    restored=false
    for _ in $(seq 1 30); do
      if cilium --context "${LAB}-${HUB}" bgp peers 2>/dev/null \
        | awk -v n="${node}" '$1==n {cur=1} $1!=n && $1!="" && $1 !~ /^[0-9]/ {cur=0} cur && /198\.18\./ && /established/ {f=1} END {exit !f}'; then
        restored=true
        break
      fi
      sleep 2
    done
    read -r ok bad _ < <(probe_gw 5)
    if [[ "${restored}" == "true" && "${bad}" == "0" ]]; then
      pass "${node} public session re-established and traffic healthy again"
    else
      fail "${node} after restore: session=${restored}, ${bad}/$((ok + bad)) failed"
    fi
  fi
fi

printf '\n\033[1m%d passed, %d failed\033[0m\n' "${PASS}" "${FAIL}"
[[ "${FAIL}" == "0" ]]
