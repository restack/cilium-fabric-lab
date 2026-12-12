#!/usr/bin/env bash
# Create the root CA shared by every cluster in the mesh (ClusterMesh mTLS and
# Hubble). Idempotent: an existing CA is never overwritten.
# Lab only - in production this lives in a secret manager (Infisical, Vault).
set -euo pipefail

OUT_DIR="$(cd "$(dirname "$0")/.." && pwd)/secrets"
mkdir -p "${OUT_DIR}"
CRT="${OUT_DIR}/cilium-ca.crt"
KEY="${OUT_DIR}/cilium-ca.key"

if [[ -f "${CRT}" && -f "${KEY}" ]]; then
  echo "CA exists: ${CRT}"
  exit 0
fi

openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes \
  -keyout "${KEY}" -out "${CRT}" -days 3650 -subj "/CN=Cilium CA" 2>/dev/null
chmod 600 "${KEY}"
echo "CA created: ${CRT}"
