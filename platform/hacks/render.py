#!/usr/bin/env python3
"""Render the platform apps of one cluster exactly as the ApplicationSet would.

Used for offline validation (`just platform render <cluster>`). @@key@@ tokens
are replaced with the cluster's globals from gitops/clusters.yaml, and
multi-source `$values/...` value files resolve to this checkout - the same
inputs the ApplicationSet feeds Argo CD.
"""

from __future__ import annotations

import argparse
import glob
import subprocess
import sys
import tempfile
from functools import cache
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[2]
STACKS = ROOT / "platform" / "stacks"


def cluster_entry(cluster: str) -> dict[str, Any]:
    data = yaml.safe_load((ROOT / "platform" / "gitops" / "clusters.yaml").read_text())
    for entry in data["clusters"]:
        if entry["name"] == cluster:
            return entry
    raise SystemExit(f"unknown cluster {cluster}")


def substitute(text: str, params: dict[str, str]) -> str:
    for key, value in params.items():
        text = text.replace(f"@@{key}@@", value)
    if "@@" in text:
        raise SystemExit(f"unresolved token in: {text[text.index('@@'):][:40]}")
    return text


def app_files(cluster: str, overlays: list[str]) -> list[Path]:
    files: list[Path] = []
    for overlay in overlays + [cluster]:
        files += sorted(Path(p) for p in glob.glob(str(STACKS / "*" / "overlays" / overlay / "*.yaml")))
    return files


@cache
def pull_chart(directory: Path, chart: tuple[str, ...], version: str) -> Path:
    # A separate folder per source prevents name collisions between repositories.
    destination = Path(tempfile.mkdtemp(dir=directory))
    subprocess.run(
        ["helm", "pull", *chart, "--version", version, "--destination", str(destination)],
        check=True,
    )
    (archive,) = destination.glob("*.tgz")
    return archive


def render_app(
    app: dict[str, Any], params: dict[str, str], chart_dir: Path | None = None
) -> str:
    sources = app.get("sources") or [app["source"]]
    chart_src = next((src for src in sources if "chart" in src), None)
    if chart_src is None:
        raise SystemExit(f"{app['name']}: only Helm sources can be rendered offline")
    helm = chart_src.get("helm", {})
    repo = chart_src["repoURL"]
    if "://" in repo:
        chart_ref = [chart_src["chart"], "--repo", repo]
    else:
        chart_ref = [f"oci://{repo}/{chart_src['chart']}"]
    version = str(chart_src["targetRevision"])
    if chart_dir is not None:
        chart_ref = [str(pull_chart(chart_dir, tuple(chart_ref), version))]
    else:
        chart_ref.extend(["--version", version])
    cmd = [
        "helm",
        "template",
        helm.get("releaseName", app["name"]),
        *chart_ref,
        "--namespace",
        app["namespace"],
    ]
    for value_file in helm.get("valueFiles", []):
        cmd += ["-f", str(ROOT / value_file.removeprefix("$values/"))]
    with tempfile.NamedTemporaryFile("w", suffix=".yaml") as values:
        values.write(substitute(helm.get("values", ""), params))
        values.flush()
        cmd += ["-f", values.name]
        out = subprocess.run(cmd, capture_output=True, text=True)
        if out.stderr:
            print(f"{app['name']} ({version}): {out.stderr.rstrip()}", file=sys.stderr)
        out.check_returncode()
    return out.stdout


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cluster")
    parser.add_argument("--overlay", action="append", default=[], help="extra overlays, e.g. disabled")
    parser.add_argument("--app", action="append", help="only render these app names")
    parser.add_argument("--list", action="store_true", help="list apps instead of rendering")
    args = parser.parse_args()

    entry = cluster_entry(args.cluster)
    params = {str(k): str(v) for k, v in entry["globals"].items()}
    for path in app_files(args.cluster, entry["overlays"] + args.overlay):
        for app in yaml.safe_load(path.read_text()).get("apps", []):
            if args.app and app["name"] not in args.app:
                continue
            if args.list:
                print(f"{app['name']:<24} {app['namespace']:<14} {path.relative_to(ROOT)}")
                continue
            print(f"# Source: {path.relative_to(ROOT)} ({app['name']})")
            print(render_app(app, params))
    return 0


if __name__ == "__main__":
    sys.exit(main())
