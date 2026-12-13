"""Gate fault injection and turn the netshoot streams into per-path JSON reports."""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any

from probe import INTERVAL, TIMEOUT

Sample = dict[str, Any]


def read_samples(path: Path, *, live: bool = False) -> list[Sample]:
    # The file can end mid-record while docker exec is writing it. Slow requests
    # can also finish after a newer one, so completion order has no significance.
    with path.open() as stream:
        rows = [json.loads(line) for line in stream if not live or line.endswith("\n")]
    return sorted(rows, key=lambda row: row["slot"])


def wait_for_baseline(paths: list[Path], seconds: int) -> None:
    required = list(range(round(seconds / INTERVAL)))
    deadline = time.monotonic() + seconds + 3
    while time.monotonic() < deadline:
        ready = True
        for path in paths:
            rows = read_samples(path, live=True)
            if any(row["error"] is not None for row in rows):
                raise ValueError(f"{path.name}: unhealthy baseline")
            if [row["slot"] for row in rows[: len(required)]] != required:
                ready = False
        if ready:
            return
        time.sleep(0.05)
    raise ValueError("incomplete baseline, skipping fault injection")


def describe(rows: list[Sample], down: float, up: float) -> dict[str, Any]:
    if not down < up:
        raise ValueError("invalid fault timestamps")
    phases: dict[str, list[Sample]] = {"before": [], "during": [], "after": []}
    for row in rows:
        start = row["started"]
        phase = "before" if start < down else "during" if start < up else "after"
        phases[phase].append(row)
    stats = {}
    for name, samples in phases.items():
        if not samples:
            raise ValueError(f"no samples in {name} phase")
        failures = sum(row["error"] is not None for row in samples)
        stats[name] = {
            "total": len(samples),
            "failed": failures,
            "failure_percent": 100 * failures / len(samples),
        }

    # Use request start times, even for timeouts that finish out of order.
    during = phases["during"]
    last_failure = None
    stable_from = None
    for i in reversed(range(len(during))):
        if during[i]["error"] is not None:
            last_failure = during[i]["started"] - down
            if i + 1 < len(during):
                stable_from = during[i + 1]["started"] - down
            break
    return {
        "phases": stats,
        "last_failure_s": last_failure,
        "success_streak_start_s": stable_from,
    }


def summarize(
    rows: list[Sample], down: float, up: float, max_percent: float, max_last: float
) -> dict[str, Any]:
    result = describe(rows, down, up)
    stats = result["phases"]
    last_failure = result["last_failure_s"]
    result["passed"] = (
        stats["before"]["failed"] == 0
        and stats["after"]["failed"] == 0
        and stats["during"]["failure_percent"] < max_percent
        and (
            last_failure is None
            or (last_failure < max_last and result["success_streak_start_s"] is not None)
        )
    )
    return result


def observe(rows: list[Sample], down: float, up: float) -> dict[str, Any]:
    # Upstream isolation can blackhole traffic throughout the fault. Report
    # that loss independently of whether the experiment recovered cleanly.
    result = describe(rows, down, up)
    after = [row for row in rows if row["started"] >= up]
    last = max((i for i, row in enumerate(after) if row["error"] is not None), default=-1)
    result["clean_tail"] = len(after) - last - 1
    result["last_failure_after_up_s"] = after[last]["started"] - up if last >= 0 else None
    result["recovered"] = result["clean_tail"] >= round(5 / INTERVAL)
    return result


def validated_samples(stream: Path, seconds: int) -> list[Sample]:
    if stream.suffix != ".jsonl" or seconds <= 0:
        raise ValueError("expected a JSONL stream and a positive duration")
    rows = read_samples(stream)
    count = round(seconds / INTERVAL)
    if [row["slot"] for row in rows] != list(range(count)):
        raise ValueError("missing or duplicate samples")
    for i, row in enumerate(rows):
        expected = rows[0]["scheduled"] + i * INTERVAL
        if (
            abs(row["scheduled"] - expected) > 0.001
            or not 0 <= row["started"] - expected < INTERVAL
        ):
            raise ValueError(f"invalid timing at slot {i}")
    return rows


def report(args: argparse.Namespace) -> bool:
    rows = validated_samples(args.stream, args.seconds)
    if args.observe:
        if args.max_percent is not None or args.max_last is not None:
            raise ValueError("specify both thresholds or --observe")
        result = observe(rows, args.down, args.up)
        limits = None
        ok = result["recovered"] and result["phases"]["before"]["failed"] == 0
    else:
        if args.max_percent is None or args.max_last is None:
            raise ValueError("missing required fault thresholds")
        result = summarize(rows, args.down, args.up, args.max_percent, args.max_last)
        limits = {"failure_percent": args.max_percent, "last_failure_s": args.max_last}
        ok = result["passed"]
    restored = args.up
    if args.servers_up is not None:
        if not args.up <= args.servers_up:
            raise ValueError("server restoration preceded fabric restoration")
        restored = result["servers_up"] = args.servers_up
    if sum(row["started"] >= restored for row in rows) < round(5 / INTERVAL):
        raise ValueError("insufficient samples after port restoration")
    data = {
        "path": args.stream.stem,
        "target": args.url,
        "router": args.router,
        "ports": args.ports,
        "gr_seconds": args.gr,
        "interval_s": INTERVAL,
        "timeout_s": TIMEOUT,
        "down": args.down,
        "up": args.up,
        "limits": limits,
        **result,
        "samples": rows,
    }
    output = args.stream.with_suffix(".json")
    output.write_text(json.dumps(data, indent=2, allow_nan=False) + "\n")
    summary = [
        f"{name} {p['failed']}/{p['total']} failed ({p['failure_percent']:.1f}%)"
        for name, p in result["phases"].items()
    ]
    if result["last_failure_s"] is not None:
        summary.append(f"last failure +{result['last_failure_s']:.3f}s")
        if not args.observe and result["success_streak_start_s"] is not None:
            summary.append(f"success streak from +{result['success_streak_start_s']:.3f}s")
    if args.observe:
        if result["last_failure_after_up_s"] is not None:
            summary.append(f"last failure after up +{result['last_failure_after_up_s']:.3f}s")
        summary.append(f"{result['clean_tail']} consecutive successes at end")
    print(", ".join(summary))
    return ok


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    baseline = commands.add_parser("baseline")
    baseline.add_argument("seconds", type=int)
    baseline.add_argument("streams", nargs="+", type=Path)
    save = commands.add_parser("report")
    save.add_argument("stream", type=Path)
    save.add_argument("--seconds", type=int, required=True)
    save.add_argument("--down", type=float, required=True)
    save.add_argument("--up", type=float, required=True)
    save.add_argument("--servers-up", type=float)
    save.add_argument("--observe", action="store_true")
    save.add_argument("--max-percent", type=float)
    save.add_argument("--max-last", type=float)
    save.add_argument("--url", required=True)
    save.add_argument("--router", required=True)
    save.add_argument("--ports", nargs="+", required=True)
    save.add_argument("--gr", type=int, required=True)
    args = parser.parse_args()
    try:
        if args.command == "baseline":
            wait_for_baseline(args.streams, args.seconds)
            return 0
        return int(not report(args))
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(f"measurement error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
