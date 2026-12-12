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

# Full lab from scratch
up:
    just lab up
    just bootstrap ca
    just bootstrap sync c1
    just bootstrap sync c2
    just platform publish
    just platform register
    just platform root

down:
    just lab down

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
