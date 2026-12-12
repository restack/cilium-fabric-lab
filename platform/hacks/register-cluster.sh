#!/usr/bin/env bash
# Register a spoke cluster with the hub Argo CD (what `argocd cluster add`
# does, without the CLI): a cluster-admin ServiceAccount token on the spoke,
# stored as an Argo CD cluster Secret on the hub. The API server is reached
# on its node IP over the private VRF, so it does not depend on Cilium LB/BGP.
set -euo pipefail

HUB_CONTEXT="${1:?hub kube context}"
SPOKE_CONTEXT="${2:?spoke kube context}"
NAME="${3:?cluster name}"
SERVER="${4:?API server URL reachable from the hub}"

kubectl --context "${SPOKE_CONTEXT}" apply -f - <<YAML
apiVersion: v1
kind: ServiceAccount
metadata:
  name: argocd-manager
  namespace: kube-system
---
apiVersion: rbac.authorization.k8s.io/v1
kind: ClusterRoleBinding
metadata:
  name: argocd-manager
roleRef:
  apiGroup: rbac.authorization.k8s.io
  kind: ClusterRole
  name: cluster-admin
subjects:
  - kind: ServiceAccount
    name: argocd-manager
    namespace: kube-system
---
apiVersion: v1
kind: Secret
metadata:
  name: argocd-manager-token
  namespace: kube-system
  annotations:
    kubernetes.io/service-account.name: argocd-manager
type: kubernetes.io/service-account-token
YAML

TOKEN=""
for _ in $(seq 1 30); do
  TOKEN="$(kubectl --context "${SPOKE_CONTEXT}" -n kube-system get secret argocd-manager-token -o jsonpath='{.data.token}' | base64 -d)"
  [[ -n "${TOKEN}" ]] && break
  sleep 1
done
[[ -n "${TOKEN}" ]] || { echo "token not issued" >&2; exit 1; }
CA_DATA="$(kubectl --context "${SPOKE_CONTEXT}" -n kube-system get secret argocd-manager-token -o jsonpath='{.data.ca\.crt}')"

kubectl --context "${HUB_CONTEXT}" apply -f - <<YAML
apiVersion: v1
kind: Secret
metadata:
  name: cluster-${NAME}
  namespace: argocd
  labels:
    argocd.argoproj.io/secret-type: cluster
type: Opaque
stringData:
  name: ${NAME}
  server: ${SERVER}
  config: |
    {"bearerToken": "${TOKEN}", "tlsClientConfig": {"insecure": false, "caData": "${CA_DATA}"}}
YAML
echo "registered ${NAME} (${SERVER}) with hub ${HUB_CONTEXT}"
