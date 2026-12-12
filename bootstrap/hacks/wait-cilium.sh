#!/usr/bin/env bash
# Wait until the Cilium datapath is up and the CRDs used by cilium-fabric exist.
set -euo pipefail

CONTEXT="${1:?kube context}"
K=(kubectl --context "${CONTEXT}")

"${K[@]}" -n kube-system rollout status deployment/cilium-operator --timeout=300s
"${K[@]}" -n kube-system rollout status daemonset/cilium --timeout=600s

for crd in ciliumloadbalancerippools ciliumbgpclusterconfigs ciliumbgppeerconfigs ciliumbgpadvertisements; do
  until "${K[@]}" get crd "${crd}.cilium.io" >/dev/null 2>&1; do sleep 2; done
  "${K[@]}" wait --for=condition=Established "crd/${crd}.cilium.io" --timeout=120s
done
"${K[@]}" wait --for=condition=Ready nodes --all --timeout=300s
