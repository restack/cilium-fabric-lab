#!/usr/bin/env python3
"""Render the platform once per cluster and check each manifest before publishing."""

from __future__ import annotations

import argparse
import subprocess
import tempfile
from pathlib import Path

import yaml
from render import ROOT, app_files, render_app

GITOPS = ROOT / "platform" / "gitops"
# The bundled Kubernetes schemas only cover built-ins. Keep exceptions explicit.
CUSTOM_GROUPS = {"argoproj.io", "cilium.io", "gateway.envoyproxy.io", "gateway.networking.k8s.io"}


def check_manifests(text: str, source: str, schema: bool) -> int:
    count = 0
    for obj in yaml.safe_load_all(text):
        if obj is None:
            continue
        if not (
            isinstance(obj, dict)
            and isinstance(obj.get("metadata"), dict)
            and all(
                isinstance(v, str) and v.strip()
                for v in (obj.get("kind"), obj.get("apiVersion"), obj["metadata"].get("name"))
            )
        ):
            raise SystemExit(f"{source}: expected apiVersion, kind and metadata.name")
        count += 1
        if schema and obj["apiVersion"].split("/")[0] not in CUSTOM_GROUPS:
            import kubernetes_validate as k8s

            resource = f"{source}: {obj['kind']}/{obj['metadata']['name']}"
            try:
                k8s.validate(obj, desired_version="1.36.0", strict=True)
            except k8s.SchemaNotFoundError as exc:
                raise SystemExit(f"{resource}: no schema for {obj['apiVersion']}") from exc
            except k8s.ValidationError as exc:
                raise SystemExit(f"{resource}: {exc}") from exc
    if not count:
        raise SystemExit(f"{source}: rendered no resources")
    return count


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--schema", action="store_true", help="validate built-in Kubernetes schemas"
    )
    args = parser.parse_args()
    gitops = subprocess.check_output(
        ["helm", "template", "fabric-platform", str(GITOPS), "-f", str(GITOPS / "clusters.yaml")],
        text=True,
    )
    check_manifests(gitops, "gitops", args.schema)
    check_manifests((GITOPS.parent / "apps-lab.yaml").read_text(), "apps-lab", args.schema)
    inventory = yaml.safe_load((GITOPS / "clusters.yaml").read_text())
    with tempfile.TemporaryDirectory() as charts:
        for cluster in inventory["clusters"]:
            name = cluster["name"]
            params = {str(k): str(v) for k, v in cluster["globals"].items()}
            count = 0
            for path in app_files(name, cluster["overlays"] + ["disabled"]):
                for app in yaml.safe_load(path.read_text()).get("apps", []):
                    text = render_app(app, params, Path(charts))
                    count += check_manifests(text, f"{name}/{app['name']}", args.schema)
            if not count:
                raise SystemExit(f"{name}: no applications")
            print(f"{name}: {count} objects rendered", flush=True)


if __name__ == "__main__":
    main()
