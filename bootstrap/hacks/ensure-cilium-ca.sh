#!/usr/bin/env bash
# Seed kube-system/cilium-ca before Cilium is installed. certgen
# (tls.auto.method=cronJob) reuses it to issue ClusterMesh and Hubble
# certificates, so every cluster in the mesh trusts the same root and the CA
# never has to live in Git or Helm values.
set -euo pipefail

CONTEXT="${1:?kube context}"
HACKS="$(cd "$(dirname "$0")" && pwd)"
DIR="${HACKS}/../secrets"

"${HACKS}/gen-cilium-ca.sh" >/dev/null
kubectl --context "${CONTEXT}" -n kube-system create secret generic cilium-ca \
  --from-file=ca.crt="${DIR}/cilium-ca.crt" \
  --from-file=ca.key="${DIR}/cilium-ca.key" \
  --dry-run=client -o yaml \
  | kubectl --context "${CONTEXT}" apply --server-side --field-manager=fabric-bootstrap -f -
