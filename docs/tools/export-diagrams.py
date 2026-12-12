#!/usr/bin/env python3
"""Export docs/architecture.html views as static SVGs for docs/images/.

The interactive page builds its SVGs in JavaScript, so a headless Chromium
renders each view (via the page's #hash deep links), the resulting <svg> is
cut out of the DOM and wrapped with the page's diagram styles. The output
uses the light fallback palette and a white background so it reads the same
on GitHub in light and dark mode.

    CHROME=/path/to/chrome-headless-shell python3 docs/tools/export-diagrams.py
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

DOCS = Path(__file__).resolve().parents[1]
PAGE = DOCS / "architecture.html"
OUT = DOCS / "images"

# (output name, page hash, svg element id)
VIEWS = [
    ("topology.svg", "", "topo"),
    ("topology-north-south.svg", "ns", "topo"),
    ("topology-east-west.svg", "ew", "topo"),
    ("topology-control-planes.svg", "ctl", "topo"),
    ("topology-isolation.svg", "iso", "topo"),
    ("clusters.svg", "logic", "logic"),
]

# Page rules that apply to the diagrams; animation and UI chrome are dropped.
SVG_STYLE = """
:root { --c-pub: #2563eb; --c-prv: #0d9488; --c-c1: #d97706; --c-c2: #7c3aed; --c-c0: #e11d48; --c-bad: #dc2626; }
text { font-family: system-ui, -apple-system, "Segoe UI", Helvetica, Arial, sans-serif; }
.box { fill: #fff; stroke: #d4d4d4; stroke-width: 1.2; }
.t { fill: #171717; font-weight: 600; font-size: 13px; }
.t2 { fill: #171717; font-weight: 600; font-size: 12.5px; }
.s { fill: #737373; font-size: 11px; }
.mono { font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace !important; font-size: 10.5px; }
.halo { paint-order: stroke; stroke: #fff; stroke-width: 4px; stroke-linejoin: round; }
.ul { stroke: #a3a3a3; stroke-width: 1.1; opacity: .5; fill: none; }
.lpub { stroke: var(--c-pub); stroke-width: 1.6; fill: none; }
.lprv { stroke: var(--c-prv); stroke-width: 1.6; fill: none; }
.pill-pub { fill: #dbe6fd; stroke: var(--c-pub); stroke-width: 1.2; }
.pill-prv { fill: #d6efed; stroke: var(--c-prv); stroke-width: 1.2; }
.pill-t { fill: #171717; font-size: 10.5px; font-weight: 500; }
.ip-pub { fill: var(--c-pub); }
.ip-prv { fill: var(--c-prv); }
.n-c1 { stroke: var(--c-c1); stroke-width: 2.2; }
.n-c2 { stroke: var(--c-c2); stroke-width: 2.2; }
.n-c0 { stroke: var(--c-c0); stroke-width: 2.2; }
.n-host { stroke-dasharray: 4 3; }
svg.focus .base { opacity: .35; }
.flow { fill: none; stroke-width: 3.6; stroke-linecap: round; stroke-dasharray: 9 6; }
.flow.ctl { stroke-dasharray: 3 6; stroke-width: 3; }
.tag { font-size: 11px; font-weight: 600; }
.arrow { fill: none; stroke: #525252; stroke-width: 1.4; }
.arrow.day0 { stroke-dasharray: 5 4; }
.conn { fill: none; stroke-width: 2; }
.row { fill: #fafafa; stroke: #e5e5e5; }
.row.opt { stroke-dasharray: 4 3; fill: #fff; }
"""

# Tokens with a fallback -> the fallback (the static file has no Orca theme)
VAR_FALLBACK = re.compile(r"var\(--[a-z0-9-]+,\s*([^()]+?)\)")


def find_chrome() -> str:
    for candidate in (os.environ.get("CHROME"), "chrome-headless-shell", "chromium", "google-chrome"):
        if candidate and (shutil.which(candidate) or Path(candidate).is_file()):
            return candidate
    sys.exit("set CHROME to a headless Chromium binary")


def render_dom(chrome: str, page_hash: str) -> str:
    url = PAGE.as_uri() + (f"#{page_hash}" if page_hash else "")
    out = subprocess.run(
        [chrome, "--no-sandbox", "--disable-gpu", "--dump-dom", url],
        check=True,
        capture_output=True,
        text=True,
    )
    return out.stdout


def extract_svg(dom: str, svg_id: str) -> str:
    match = re.search(rf'<svg id="{svg_id}"(.*?)>(.*?)</svg>', dom, re.S)
    if not match:
        sys.exit(f"svg #{svg_id} not found")
    attrs, body = match.groups()
    # Keep only the overlay that is shown; hidden ones are dead weight.
    body = re.sub(r'<g class="path">.*?</g>', "", body, flags=re.S)
    body = body.replace('class="path show"', 'class="path"')
    body = VAR_FALLBACK.sub(lambda m: m.group(1).strip(), body)
    view_box = re.search(r'viewBox="([^"]+)"', attrs).group(1)
    width, height = view_box.split()[2:]
    focus = ' class="focus"' if 'class="focus"' in attrs else ""
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="{view_box}" width="{width}" '
        f'height="{height}"{focus}>\n<style>{SVG_STYLE}</style>\n'
        f'<rect width="100%" height="100%" fill="#ffffff"/>\n{body}\n</svg>\n'
    )


def main() -> int:
    chrome = find_chrome()
    OUT.mkdir(exist_ok=True)
    for name, page_hash, svg_id in VIEWS:
        svg = extract_svg(render_dom(chrome, page_hash), svg_id)
        (OUT / name).write_text(svg)
        print(f"wrote docs/images/{name} ({len(svg) // 1024} KiB)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
