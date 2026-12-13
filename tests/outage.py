"""Observe the global Service while the entire remote workload cluster is frozen."""

from __future__ import annotations

import json
import signal
import subprocess
import sys
import tempfile
import time
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import yaml

import measurement
from probe import INTERVAL, PODINFO, TIMEOUT

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "lab"))
from gen import build_model  # noqa: E402

HOLD = 180
SECONDS = 5 + HOLD + 45


def run(*args: str) -> str:
    return subprocess.check_output(args, text=True, timeout=10)


def kube(context: str, *args: str) -> dict:
    return json.loads(run("kubectl", "--context", context, *args, "-o", "json"))


def ready_nodes(cluster: dict) -> list[str]:
    nodes = kube(cluster["kubeContext"], "get", "nodes")["items"]
    names = sorted(n["name"] for n in cluster["nodes"])
    if sorted(n["metadata"]["name"] for n in nodes) != names or not all(
        any(c["type"] == "Ready" and c["status"] == "True" for c in n["status"]["conditions"])
        for n in nodes
    ):
        raise ValueError(f"{cluster['name']}: expected all planned nodes Ready")
    return names


def check_paused(lab: str, containers: list[str], paused: bool) -> None:
    # Read only identity and state, never the containers' environment.
    fmt = '{{index .Config.Labels "containerlab"}} {{.Name}} {{.State.Running}} {{.State.Paused}}'
    state = run("docker", "inspect", "-f", fmt, *containers).splitlines()
    expected = [f"{lab} /{c} true {str(paused).lower()}" for c in containers]
    if not containers or state != expected:
        raise ValueError(f"unexpected lab container state: {state}")


@contextmanager
def freeze(lab: str, containers: list[str]) -> Iterator[float]:
    check_paused(lab, containers, False)
    attempted = []
    down = time.monotonic()
    try:
        for container in containers:
            # An interrupted Docker client can leave the daemon's action in effect.
            attempted.append(container)
            run("docker", "pause", container)
        check_paused(lab, containers, True)
        yield down
    finally:
        if attempted:
            run("docker", "unpause", *attempted)
        check_paused(lab, containers, False)


def observer(ctx: str, node: str) -> tuple[str, str, str]:
    pods = kube(ctx, "-n", "kube-system", "get", "pods")["items"]
    pods = [p for p in pods if not p["metadata"].get("deletionTimestamp")]
    (mesh,) = [p for p in pods if p["metadata"]["labels"].get("k8s-app") == "clustermesh-apiserver"]
    (agent,) = [
        p
        for p in pods
        if p["metadata"]["labels"].get("k8s-app") == "cilium" and p["spec"]["nodeName"] == node
    ]
    (kv,) = [c for c in mesh["spec"]["containers"] if c["name"] == "kvstoremesh"]
    (ttl,) = [a.split("=", 1)[1] for a in kv["args"] if a.startswith("--clustermesh-cache-ttl=")]
    config = kube(ctx, "-n", "kube-system", "get", "configmap", "cilium-config")
    if config["data"]["clustermesh-cache-ttl"] != ttl:
        raise ValueError("KVStoreMesh and Cilium config disagree on cache TTL")
    return mesh["metadata"]["name"], agent["metadata"]["name"], ttl


def gauges(text: str, component: str, remote: str, keys: list[str]) -> dict[str, int]:
    values = {}
    for key in keys:
        prefix = f'cilium_{component}_remote_cluster_{key}{{target_cluster="{remote}"}} '
        (value,) = [line[len(prefix) :] for line in text.splitlines() if line.startswith(prefix)]
        values[key] = int(float(value))
    return values


def sample(ctx: str, remote: str, mesh: str, agent: str) -> dict:
    def metrics(pod: str, port: int) -> str:
        url = f"/api/v1/namespaces/kube-system/pods/http:{pod}:{port}/proxy/metrics"
        return run("kubectl", "--context", ctx, "get", "--raw", url)

    kv = gauges(
        metrics(mesh, 9964), "kvstoremesh", remote, ["readiness_status", "cache_revocations"]
    )
    data = gauges(metrics(agent, 9962), "clustermesh", remote, ["services", "endpoints"])
    return {"time": time.monotonic(), **kv, **data}


def spread(rows: list[dict], local: str, remote: str) -> bool:
    return all(r["error"] is None for r in rows) and {r["backend"] for r in rows} == {local, remote}


def analyze(
    rows: list[dict], events: list[dict], down: float, up: float, local: str, remote: str
) -> dict:
    result = measurement.describe(rows, down, up)
    outage = [r for r in rows if down <= r["started"] < up]
    after = [r for r in rows if r["started"] >= up]
    during = [e for e in events if down <= e["time"] < up]
    result["during_outcomes"] = dict(Counter(r["error"] or r["backend"] for r in outage))
    for key, predicate in (
        ("disconnect", lambda e: e["readiness_status"] == 0),
        ("revocation", lambda e: e["cache_revocations"] > events[0]["cache_revocations"]),
        ("services_removed", lambda e: e["services"] == 0),
    ):
        result[key + "_s"] = next((e["time"] - down for e in during if predicate(e)), None)
    result["recovered"] = (
        len(after) >= 25
        and spread(after[-25:], local, remote)
        and events[-1]["time"] >= up
        and events[-1]["readiness_status"] == 1
        and events[-1]["services"] == events[0]["services"]
    )
    return result


def main() -> None:
    model = build_model(yaml.safe_load((ROOT / "lab/plan.yaml").read_text()))
    lab = model["lab"]["name"]
    members = [c for c in model["clusters"] if c["mesh"]]
    if len(members) != 2:
        raise ValueError("the outage probe requires exactly two workload clusters in the mesh")
    source, target = members
    local, remote = source["name"], target["name"]
    ctx, node = source["kubeContext"], source["server"]
    ready_nodes(source)
    containers = [f"clab-{lab}-{name}" for name in ready_nodes(target)]
    check_paused(lab, containers, False)
    mesh, agent, ttl = observer(ctx, node)
    initial = sample(ctx, remote, mesh, agent)
    if initial["readiness_status"] != 1 or not initial["services"]:
        raise ValueError("remote cluster or global Service unavailable before injection")
    base = ROOT / "tests/results"
    base.mkdir(exist_ok=True)
    directory = Path(
        tempfile.mkdtemp(dir=base, prefix=time.strftime("%Y%m%dT%H%M%SZ-", time.gmtime()))
    )
    print(f"{local}/{node} -> {remote}, cacheTTL={ttl}, reports in {directory}", flush=True)
    stream = directory / "podinfo.jsonl"
    events = []

    def capture() -> None:
        event = sample(ctx, remote, mesh, agent)
        with (directory / "mesh.jsonl").open("a") as f:
            print(json.dumps(event), file=f)
        if not events and (event["readiness_status"] != 1 or not event["services"]):
            raise ValueError("mesh became unhealthy before injection")
        if not events or any(event[k] != events[-1][k] for k in event if k != "time"):
            print(event, flush=True)
        events.append(event)

    # Pin the caller to the agent being observed. No pod credentials are needed.
    spec = {
        "nodeName": node,
        "automountServiceAccountToken": False,
        "activeDeadlineSeconds": SECONDS + 60,
    }
    cmd = [
        "kubectl",
        "--context",
        ctx,
        "-n",
        "demo",
        "run",
        f"mesh-outage-{time.time_ns()}",
        "--rm",
        "--attach",
        "--quiet",
        "--restart=Never",
        "--image=nicolaka/netshoot:v0.15",
        "--overrides",
        json.dumps({"spec": spec}),
        "--command",
        "--",
        "python3",
        "-c",
        (ROOT / "tests/probe.py").read_text(),
        "measure",
        str(SECONDS),
        PODINFO,
        local,
        remote,
    ]
    with stream.open("w") as out, subprocess.Popen(cmd, stdout=out) as client:
        try:
            deadline = time.monotonic() + 70
            while (
                stream.stat().st_size == 0 and client.poll() is None and time.monotonic() < deadline
            ):
                time.sleep(0.1)
            measurement.wait_for_baseline([stream], 5)
            if not spread(measurement.read_samples(stream, live=True), local, remote):
                raise ValueError("both clusters must answer before injection")
            capture()
            with freeze(lab, containers) as down:
                print(f"Paused {containers} at {down:.2f}", flush=True)
                while time.monotonic() < down + HOLD:
                    if client.poll() is not None:
                        raise ValueError("probe exited during injection")
                    capture()
                    time.sleep(max(0, min(2, down + HOLD - time.monotonic())))
                check_paused(lab, containers, True)
                up = time.monotonic()
            print(f"Resumed {remote} at {up:.2f}", flush=True)
            while client.poll() is None and time.monotonic() < up + 60:
                capture()
                time.sleep(2)
            if client.wait(timeout=5):
                raise ValueError("probe did not complete")
        finally:
            if client.poll() is None:
                client.send_signal(signal.SIGINT)
    capture()
    rows = measurement.validated_samples(stream, SECONDS)
    result = analyze(rows, events, down, up, local, remote)
    report = {
        "source": local,
        "remote": remote,
        "node": node,
        "containers": containers,
        "ttl": ttl,
        "target": PODINFO,
        "interval_s": INTERVAL,
        "timeout_s": TIMEOUT,
        "down": down,
        "up": up,
        **result,
        "events": events,
        "samples": rows,
    }
    (directory / "outage.json").write_text(json.dumps(report, indent=2, allow_nan=False) + "\n")
    print(json.dumps(result, indent=2))
    ready_nodes(source)
    ready_nodes(target)
    if (
        not result["recovered"]
        or result["phases"]["before"]["failed"]
        or result["during_outcomes"].get(remote)
    ):
        raise ValueError("invalid baseline, remote response during pause or incomplete recovery")


if __name__ == "__main__":

    def interrupt(signum: int, frame: Any) -> None:
        raise SystemExit(128 + signum)

    for sig in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, interrupt)
    main()
