set quiet

# Cilium Fabric Lab - BGP/EVPN multi-cluster Kubernetes on an emulated IDC

mod lab 'lab'
mod bootstrap 'bootstrap'
mod platform 'platform'

default:
    echo "Cilium Fabric Lab"
    echo ""
    echo "  just up       fabric -> clusters -> Cilium/BGP -> Argo CD -> platform"
    echo "  just verify   end-to-end checks (fabric, BGP, isolation, mesh, failover)"
    echo "  just down     destroy everything"
    echo ""
    just --list --list-submodules

# Full lab from scratch (the hub is listed first in the plan and synced first)
up:
    #!/usr/bin/env bash
    set -euo pipefail
    just lab up
    just bootstrap ca
    for c in $(python3 -c 'import yaml; [print(c["name"]) for c in yaml.safe_load(open("lab/plan.yaml"))["clusters"]]'); do
      just bootstrap sync "$c"
    done
    just platform publish
    just platform register
    just platform root

down:
    just lab down

# Offline regression tests for verification (no lab required)
test:
    python3 -m unittest discover -s tests
    bash tests/test_checks.sh

verify *args:
    ./tests/verify.sh {{args}}

# ─── short aliases ───

[private]
l *args:
    just lab {{args}}

[private]
b *args:
    just bootstrap {{args}}

[private]
p *args:
    just platform {{args}}
