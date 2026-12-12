#!/usr/bin/env bash
# Collect each cluster's admin kubeconfig into <repo>/.kube/config with
# contexts named <lab>-<cluster>, reachable from the host via the mgmt network.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
OUT="${ROOT}/.kube/config"
TMP="$(mktemp -d)"
trap 'rm -rf "${TMP}"' EXIT
mkdir -p "$(dirname "${OUT}")"

mapfile -t ROWS < <(python3 - "${ROOT}/lab/plan.yaml" <<'PY'
import sys, yaml
plan = yaml.safe_load(open(sys.argv[1]))
for c in plan["clusters"]:
    server = next(n for n in c["nodes"] if n["role"] == "server")
    print(plan["lab"]["name"], c["name"], server["name"], server["mgmt"])
PY
)

FILES=()
for row in "${ROWS[@]}"; do
  read -r LAB CLUSTER SERVER MGMT <<<"${row}"
  CTX="${LAB}-${CLUSTER}"
  for _ in $(seq 1 120); do
    docker exec "clab-${LAB}-${SERVER}" test -s /etc/rancher/k3s/k3s.yaml 2>/dev/null && break
    sleep 2
  done
  docker exec "clab-${LAB}-${SERVER}" cat /etc/rancher/k3s/k3s.yaml \
    | sed -e "s#https://127.0.0.1:6443#https://${MGMT}:6443#" \
          -e "s/: default$/: ${CTX}/" \
    > "${TMP}/${CTX}"
  FILES+=("${TMP}/${CTX}")
done

KUBECONFIG="$(IFS=:; echo "${FILES[*]}")" kubectl config view --flatten > "${OUT}"
chmod 600 "${OUT}"
echo "wrote ${OUT}: $(KUBECONFIG="${OUT}" kubectl config get-contexts -o name | tr '\n' ' ')"
