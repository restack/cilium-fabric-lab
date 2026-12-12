#!/usr/bin/env bash
# End-to-end verification of the fabric lab.
#
# Read-only except these checks, which restore what they change:
#   - mesh failover    : marks podinfo pods unready via /readyz/disable
#   - resilience       : pauses the management cluster and stops one
#                        clustermesh-apiserver (skip with --quick)
#   - uplink failover  : takes one node's pub0 down for ~40s (skip with --quick)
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

# plan facts as "<kind> <fields...>" rows
plan() {
  python3 - "${ROOT}/lab/plan.yaml" <<'PY'
import sys, yaml
p = yaml.safe_load(open(sys.argv[1]))
for s in p["fabric"]["spines"]:
    print("router", s["name"], len(p["fabric"]["leaves"]))
for l in p["fabric"]["leaves"]:
    servers = sum(1 for c in p["clusters"] for n in c["nodes"] if n["leaf"] == l["name"])
    public = sum(1 for c in p["clusters"] for n in c["nodes"]
                 if n["leaf"] == l["name"] and n.get("edge", False))
    print("router", l["name"], len(p["fabric"]["spines"]))
    print("leaf", l["name"], l["loopback"], public, servers)
for c in p["clusters"]:
    mesh = c.get("mesh", c.get("role", "workload") == "workload")
    gw = c.get("gatewayIPs", {})
    print("cluster", c["name"], len(c["nodes"]), gw.get("edge", "-"), gw.get("ops", "-"),
          "mesh" if mesh else "nomesh", " ".join(n["name"] for n in c["nodes"]))
print("hub", p["gitops"]["hub"])
PY
}
PLAN="$(plan)"
CLUSTERS=$(awk '$1=="cluster"{print $2}' <<<"${PLAN}")
MESH=$(awk '$1=="cluster" && $6=="mesh"{print $2}' <<<"${PLAN}")
HUB=$(awk '$1=="hub"{print $2}' <<<"${PLAN}")
W1=$(head -1 <<<"${MESH}")             # first workload cluster
W2=$(sed -n 2p <<<"${MESH}")           # second workload cluster
vtep_of_leaf() { awk -v l="$1" '$1=="leaf" && $2==l {print $3}' <<<"${PLAN}"; }
edge_ip() { awk -v c="$1" '$1=="cluster" && $2==c {print $4}' <<<"${PLAN}"; }
ops_ip() { awk -v c="$1" '$1=="cluster" && $2==c {print $5}' <<<"${PLAN}"; }
nodes_of() { awk -v c="$1" '$1=="cluster" && $2==c {for (i = 7; i <= NF; i++) print $i}' <<<"${PLAN}"; }
info "hub ${HUB}; workload clusters: $(tr '\n' ' ' <<<"${MESH}")"

probe_global() { # probe_global <cluster>: 30 requests to the global podinfo service
  kc "$1" -n demo run "mesh-probe-$RANDOM" --rm -i --quiet --restart=Never \
    --image=nicolaka/netshoot:v0.15 --command -- sh -c \
    'sleep 2; for i in $(seq 1 30); do curl -s -m2 http://podinfo.demo.svc:9898/ | jq -r .message; done' 2>/dev/null \
    | sort | uniq -c
}
set_podinfo_ready() { # set_podinfo_ready <cluster> enable|disable
  for p in $(kc "$1" -n demo get pod -l app.kubernetes.io/name=podinfo -o name); do
    kc "$1" -n demo exec "${p}" -- wget -q -O- --post-data= "http://localhost:9898/readyz/$2" >/dev/null 2>&1
  done
  if [[ "$2" == "disable" ]]; then
    # readiness flips after periodSeconds x failureThreshold; wait for it
    kc "$1" -n demo wait --for=condition=Ready=false pod -l app.kubernetes.io/name=podinfo --timeout=60s >/dev/null
    sleep 3
  else
    kc "$1" -n demo wait --for=condition=Ready pod -l app.kubernetes.io/name=podinfo --timeout=60s >/dev/null
  fi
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
while read -r _ leaf _ public servers; do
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
section "Edge nodes: only they have a public NIC and a public BGP session"
for c in ${CLUSTERS}; do
  edges=$(kc "${c}" get nodes -l fabric.lab/edge=true -o jsonpath='{.items[*].metadata.name}')
  racks=$(kc "${c}" get nodes -l fabric.lab/edge=true -o jsonpath='{range .items[*]}{.metadata.labels.topology\.kubernetes\.io/zone}{"\n"}{end}' | sort -u | grep -c .)
  for n in $(nodes_of "${c}"); do
    has_pub=no
    docker exec "clab-${LAB}-${n}" ip link show pub0 >/dev/null 2>&1 && has_pub=yes
    is_edge=no
    grep -qw "${n}" <<<"${edges}" && is_edge=yes
    if [[ "${has_pub}" == "${is_edge}" ]]; then pass "${c}/${n}: edge=${is_edge}, pub0=${has_pub}"; else fail "${c}/${n}: edge=${is_edge} but pub0=${has_pub}"; fi
  done
  pub_peers=$(cilium --context "${LAB}-${c}" bgp peers 2>/dev/null \
    | awk '$1 !~ /^[0-9]/ && $1!="Node" {node=$1} /198\.18\./ {print node}' | sort -u | tr '\n' ' ')
  if [[ "$(tr ' ' '\n' <<<"${pub_peers}" | grep . | sort)" == "$(tr ' ' '\n' <<<"${edges}" | grep . | sort)" ]]; then
    pass "${c}: public BGP sessions only from edge nodes [${pub_peers% }]"
  else
    fail "${c}: public sessions [${pub_peers% }] != edge nodes [${edges}]"
  fi
  if grep -qx "${c}" <<<"${MESH}"; then
    if [[ $(wc -w <<<"${edges}") -ge 2 && "${racks}" -ge 2 ]]; then pass "${c}: $(wc -w <<<"${edges}") edge nodes in ${racks} racks"; else fail "${c}: edge nodes not spread (${edges} / ${racks} racks)"; fi
    off=$(kc "${c}" -n envoy-gateway-system get pods -l gateway.envoyproxy.io/owning-gateway-name=edge -o jsonpath='{range .items[*]}{.spec.nodeName}{"\n"}{end}' | grep -vxF -f <(tr ' ' '\n' <<<"${edges}") | grep -c .)
    if [[ "${off}" == "0" ]]; then pass "${c}: edge Gateway proxies only on edge nodes"; else fail "${c}: ${off} edge proxies off edge nodes"; fi
    off=$(kc "${c}" -n demo get pods -l app.kubernetes.io/name=echo -o jsonpath='{range .items[*]}{.spec.nodeName}{"\n"}{end}' | grep -vxF -f <(tr ' ' '\n' <<<"${edges}") | grep -c .)
    if [[ "${off}" == "0" ]]; then pass "${c}: ETP=Local echo pods only on edge nodes"; else fail "${c}: ${off} echo pods off edge nodes"; fi
  fi
done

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
      bash -c "! kubectl --context ${LAB}-${c} -n kube-system get deploy clustermesh-apiserver"
  fi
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
for c in ${MESH}; do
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
for c in ${MESH}; do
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
wpod=$(kc "${W1}" -n demo get pod -l app.kubernetes.io/name=podinfo -o jsonpath='{.items[0].status.podIP}')
hubnode=$(kc "${HUB}" get nodes -o jsonpath='{.items[0].status.addresses[?(@.type=="InternalIP")].address}')
expect "client cannot reach a pod IP (${wpod})" bash -c "! docker exec clab-${LAB}-client curl -s -m2 http://${wpod}:9898/"
expect "client cannot reach the management cluster (${hubnode}:6443)" \
  bash -c "! docker exec clab-${LAB}-client curl -sk -m2 https://${hubnode}:6443/"
for c in ${CLUSTERS}; do
  expect "client cannot reach ${c} ops Gateway ($(ops_ip "${c}"))" bash -c "! docker exec clab-${LAB}-client curl -s -m2 http://$(ops_ip "${c}")/"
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
bad=$(jq -r '.items[] | select(.status.sync.status!="Synced" or .status.health.status!="Healthy") | "\(.metadata.name)=\(.status.sync.status)/\(.status.health.status)"' <<<"${apps}")
if [[ "${total}" -gt 0 && -z "${bad}" ]]; then pass "${total} applications Synced/Healthy"; else fail "${total} applications, not converged: ${bad//$'\n'/ }"; fi
for c in ${CLUSTERS}; do
  st=$(jq -r --arg n "cilium-${c}" '.items[] | select(.metadata.name==$n) | "\(.status.sync.status)/\(.status.health.status)"' <<<"${apps}")
  if [[ "${st}" == "Synced/Healthy" ]]; then pass "Argo CD owns Cilium on ${c} (cilium-${c} ${st})"; else fail "cilium-${c}: ${st:-missing}"; fi
done
expect "no workload apps on the management cluster" \
  bash -c "! kubectl --context ${LAB}-${HUB} get ns demo"

# ---------------------------------------------------------------------------
section "ClusterMesh global service"
seen="$(probe_global "${W1}")"
info "$(tr '\n' ';' <<<"${seen}")"
if [[ $(grep -c 'served by cluster' <<<"${seen}") -ge 2 ]]; then pass "requests from ${W1} are spread over both workload clusters"; else fail "global service did not span clusters"; fi
set_podinfo_ready "${W1}" disable
seen="$(probe_global "${W1}")"
info "local backends unready: $(tr '\n' ';' <<<"${seen}")"
if grep -q "served by cluster ${W1}" <<<"${seen}" || [[ -z "${seen}" ]]; then
  fail "no failover to the remote cluster"
else
  pass "all requests failed over to the remote cluster"
fi
set_podinfo_ready "${W1}" enable

# ---------------------------------------------------------------------------
section "ClusterMesh namespace sharing (only annotated namespaces are global)"
global_ns=$(kc "${W1}" get ns -o json | jq -r '.items[] | select(.metadata.annotations["clustermesh.cilium.io/global"]=="true") | .metadata.name' | sort | tr '\n' ' ')
remote_ns=$(kc "${W1}" -n kube-system exec ds/cilium -c cilium-agent -- cilium-dbg identity list -o json 2>/dev/null \
  | jq -r --arg c "k8s:io.cilium.k8s.policy.cluster=${W2}" '.[] | select(any(.labels[]; . == $c)) | .labels[] | select(startswith("k8s:io.kubernetes.pod.namespace=")) | sub("k8s:io.kubernetes.pod.namespace=";"")' \
  | sort -u | tr '\n' ' ')
info "global namespaces: ${global_ns}; ${W2} identities known in ${W1}: ${remote_ns}"
leaked=$(comm -13 <(tr ' ' '\n' <<<"${global_ns}" | sort -u) <(tr ' ' '\n' <<<"${remote_ns}" | sort -u) | grep . | tr '\n' ' ')
if [[ -n "${remote_ns// /}" && -z "${leaked}" ]]; then pass "${W1} only holds ${W2} identities from global namespaces"; else fail "non-global namespaces exported: ${leaked}"; fi
# probe from inside training: its cluster-local policy only admits its own namespace
hosts=$(kc "${W1}" -n training run "local-probe-$RANDOM" --rm -i --quiet --restart=Never --image=nicolaka/netshoot:v0.15 --command -- sh -c \
  'sleep 2; for i in $(seq 1 20); do curl -s -m2 http://trainer.training.svc:8080/hostname; echo; done' 2>/dev/null | sort -u | grep .)
w1_trainers=$(kc "${W1}" -n training get pods -o jsonpath='{.items[*].metadata.name}' | tr ' ' '\n' | sort -u)
if [[ -n "${hosts}" && -z "$(comm -23 <(echo "${hosts}") <(echo "${w1_trainers}"))" ]]; then
  pass "global annotation in a local namespace stays local (training served only by ${W1})"
else
  fail "training service reached another cluster: $(tr '\n' ' ' <<<"${hosts}")"
fi
src=$(kc "${W1}" -n training get pod -o jsonpath='{.items[0].metadata.name}')
dst=$(kc "${W2}" -n training get pod -o jsonpath='{.items[0].status.podIP}')
expect "${W1} training cannot reach ${W2} training pod ${dst} (arrives as world, cluster-local policy drops it)" \
  bash -c "! kubectl --context ${LAB}-${W1} -n training exec ${src} -- /agnhost connect ${dst}:8080 --timeout 3s"
peer=$(kc "${W2}" -n training get pod -o jsonpath='{.items[1].metadata.name}')
expect "${W2} training pods still reach each other" \
  kubectl --context "${LAB}-${W2}" -n training exec "${peer}" -- /agnhost connect "${dst}:8080" --timeout 3s

# ---------------------------------------------------------------------------
section "Hubble"
flows=$(kc "${W1}" -n kube-system exec ds/cilium -c cilium-agent -- hubble observe --last 20 -o compact 2>/dev/null | wc -l)
if [[ "${flows}" -gt 0 ]]; then pass "hubble observe returns flows (${flows})"; else fail "no hubble flows"; fi

# ---------------------------------------------------------------------------
if [[ "${QUICK}" == "false" ]]; then
  section "Resilience: management cluster down + ${W2} ClusterMesh API down"
  for n in $(nodes_of "${HUB}"); do docker pause "clab-${LAB}-${n}" >/dev/null; done
  info "paused ${HUB} (Argo CD, metrics, dashboards)"
  for c in ${MESH}; do
    body=$(on_client curl -s -m3 -H 'Host: podinfo.fabric.lab' "http://$(edge_ip "${c}")/")
    if grep -q 'served by cluster' <<<"${body}"; then pass "hub down: ${c} still serves users through its edge Gateway"; else fail "hub down: ${c} edge Gateway failed"; fi
  done
  seen="$(probe_global "${W1}")"
  if [[ $(grep -c 'served by cluster' <<<"${seen}") -ge 2 ]]; then pass "hub down: cross-cluster global service still spans both clusters"; else fail "hub down: global service broken ($(tr '\n' ';' <<<"${seen}"))"; fi

  kc "${W2}" -n kube-system scale deploy/clustermesh-apiserver --replicas=0 >/dev/null
  kc "${W2}" -n kube-system wait --for=delete pod -l k8s-app=clustermesh-apiserver --timeout=60s >/dev/null 2>&1
  sleep 10
  mesh_state=$(cilium --context "${LAB}-${W1}" clustermesh status 2>&1 | grep -E 'configured|connected' | head -2 | tr -s ' ' | paste -sd ';')
  # A deleted pod sends no FIN: W1 notices only when its etcd session times out
  info "${W2} clustermesh-apiserver stopped; ${W1} still reports: ${mesh_state}"
  set_podinfo_ready "${W1}" disable
  seen="$(probe_global "${W1}")"
  info "${W1} backends unready, ${W2} mesh API down: $(tr '\n' ';' <<<"${seen}")"
  if grep -q "served by cluster ${W2}" <<<"${seen}" && ! grep -q "served by cluster ${W1}" <<<"${seen}"; then
    pass "cached remote state keeps ${W1} -> ${W2} traffic working without ${W2}'s mesh API"
  else
    fail "${W1} lost ${W2} backends when the mesh API stopped"
  fi
  set_podinfo_ready "${W1}" enable
  kc "${W2}" -n kube-system scale deploy/clustermesh-apiserver --replicas=1 >/dev/null
  kc "${W2}" -n kube-system rollout status deploy/clustermesh-apiserver --timeout=180s >/dev/null

  for n in $(nodes_of "${HUB}"); do docker unpause "clab-${LAB}-${n}" >/dev/null; done
  info "unpaused ${HUB}; waiting for Argo CD to converge"
  converged=false
  for _ in $(seq 1 60); do
    st=$(kc "${HUB}" -n argocd get applications -o json 2>/dev/null \
      | jq -r '[.items[] | select(.status.sync.status!="Synced" or .status.health.status!="Healthy")] | length' 2>/dev/null)
    [[ "${st}" == "0" ]] && { converged=true; break; }
    sleep 5
  done
  if [[ "${converged}" == "true" ]]; then pass "${HUB} back: every application Synced/Healthy again"; else fail "${HUB} back but applications not converged"; fi
  expect "${W1} <-> ${W2} ClusterMesh reconnected" cilium --context "${LAB}-${W1}" clustermesh status --wait --wait-duration 2m

  # ---------------------------------------------------------------------------
  section "Failover: lose one node's public uplink"
  gw=$(edge_ip "${W1}")
  node=$(kc "${W1}" -n envoy-gateway-system get pods -l gateway.envoyproxy.io/owning-gateway-name=edge \
    -o jsonpath='{.items[0].spec.nodeName}')
  leaf=$(kc "${W1}" get node "${node}" -o jsonpath='{.metadata.labels.fabric\.lab/leaf}')
  gr=$(kc "${W1}" get ciliumbgppeerconfig public -o jsonpath='{.spec.gracefulRestart.restartTimeSeconds}')
  [[ "$(kc "${W1}" get ciliumbgppeerconfig public -o jsonpath='{.spec.gracefulRestart.enabled}')" == "true" ]] || gr=0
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
      if cilium --context "${LAB}-${W1}" bgp peers 2>/dev/null \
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
