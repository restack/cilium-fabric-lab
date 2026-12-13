---
title: "Quick start"
sidebar:
  order: 4
---

The first two checks run offline. To deploy the full lab, choose a disposable Linux host with Docker access. If a lab is already running, go straight to [inspect the Gateway](/labs/gateway/).

## 1. Check the repository

Install Git, just, Bash, Python 3.10 or later, PyYAML, Jinja2, curl and jq. From a fresh checkout, run the following.

```bash
git clone https://github.com/restack/cilium-fabric-lab.git
cd cilium-fabric-lab
just lab check
just test
```

The generator compares the checkout with `lab/plan.yaml`. The tests also match each Cilium peer to a real link, router ASN and interface. If a file has drifted, inspect the diff before regenerating anything.

## 2. Prepare a host

The full lab needs Linux 6.8 or newer, Docker, containerlab 0.78+, Helm 3, Helmfile 1.x, kubectl, the Cilium CLI and OpenSSL. Allow access to chart repositories and container registries. Check for collisions with the management network `192.168.200.0/24`.

:::caution[Rebuilds the entire lab]
Both `just up` and `just lab up` destroy and recreate an existing lab. Save any state you need outside the lab. The full command also publishes your working tree, including uncommitted and untracked files that Git does not ignore, to the lab Git server. Review it first.
:::

```bash
git status --short
git diff
git diff --cached
```

## 3. Build all three phases

Run this only after checking the host and the files above.

```bash
just up
```

| Phase | Tool | Checkpoint |
| --- | --- | --- |
| Fabric | containerlab | FRR switches, K3s nodes and three contexts exist |
| Bootstrap | Helmfile | Cilium and BGP run everywhere. Argo CD runs on `c0`. |
| Platform | Argo CD | The hub adopts the network releases and deploys the Gateways and applications |

## 4. Check the result

```bash
export KUBECONFIG="$PWD/.kube/config"
kubectl config get-contexts -o name
just platform apps
just bootstrap bgp c1
```

Look for `fabric-c0`, `fabric-c1` and `fabric-c2`. Wait for applications to report Synced and Healthy. With the default plan, `c1` has six private and four public BGP sessions. If a session is missing, start with [troubleshooting](/reference/runbook/#troubleshooting).

Continue to [the first Gateway request](/labs/gateway/). When you finish the whole tutorial, `just down` removes the lab.
