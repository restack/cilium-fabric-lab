"""Run inside the netshoot pod/host via python3 -c. Keep dependencies local to the image."""

from __future__ import annotations

import errno
import ipaddress
import json
import socket
import subprocess
import sys
import time
from collections import Counter

PODINFO = "http://podinfo.demo.svc:9898/"
TRAINER = "http://trainer.training.svc:8080/hostname"


def request(url: str, timeout: float, *, gateway: bool = False) -> bytes | None:
    headers = ["-H", "Host: podinfo.fabric.lab"] if gateway else []
    result = subprocess.run(
        ["curl", "-sk", "-m", str(timeout), "-w", "\n%{http_code}", *headers, url],
        stdout=subprocess.PIPE,
    )
    body, _, code = result.stdout.rpartition(b"\n")
    return body if result.returncode == 0 and code == b"200" else None


def backend(body: bytes | None, service: str) -> str | None:
    if body is None:
        return None
    try:
        if service == "trainer":
            return body.decode().removesuffix("\n")
        data = json.loads(body)
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    if service == "api":
        return "api" if isinstance(data.get("gitVersion"), str) and data["gitVersion"] else None
    message = data.get("message")
    prefix = "served by cluster "
    if isinstance(message, str) and message.startswith(prefix):
        return message[len(prefix) :]
    return None


def check_service(service: str, url: str, count: int, allowed: set[str]) -> bool:
    seen: Counter[str] = Counter()
    for _ in range(count):
        body = request(url, 3 if service == "edge" else 2, gateway=service == "edge")
        name = backend(body, service)
        if name in allowed:
            seen[name] += 1
    # A global Service should exercise every expected cluster. A single Gateway
    # request or a local trainer probe may legitimately use just one backend.
    ok = seen.total()
    valid = ok == count and count > 0 and (service != "podinfo" or set(seen) == allowed)
    status = "OK" if valid else "FAIL"
    print(f"{status} {ok}/{count} valid, {count - ok} failed, backends={dict(seen)}")
    return valid


def measure(seconds: float, url: str, clusters: set[str]) -> None:
    service = "edge" if clusters else "api"
    allowed = clusters or {"api"}
    ok, bad, last = 0, 0, 0.0
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        started = time.time()
        body = request(url, 0.5, gateway=service == "edge")
        if backend(body, service) in allowed:
            ok += 1
        else:
            bad, last = bad + 1, started
        time.sleep(0.2)
    if not ok + bad:
        raise SystemExit("no HTTP samples")
    print(ok, bad, last)


def blocked(address: str, port: int) -> bool:
    # A refused connection proves the target is reachable. A probe execution
    # error must also fail the test, even if no application data came back.
    ip = ipaddress.IPv4Address(address)
    with socket.socket() as sock:
        sock.settimeout(2)
        try:
            sock.connect((str(ip), port))
        except TimeoutError:
            return True
        except OSError as exc:
            return exc.errno in (errno.ENETUNREACH, errno.EHOSTUNREACH)
    return False


def main(args: list[str]) -> int:
    mode, *params = args
    if mode == "blocked":
        return int(not blocked(params[0], int(params[1])))
    if mode == "measure":
        measure(float(params[0]), params[1], set(params[2:]))
        return 0
    if mode == "edge":
        return int(not check_service(mode, params[0], 1, set(params[1:])))
    url, count = {"podinfo": (PODINFO, 30), "trainer": (TRAINER, 20)}[mode]
    time.sleep(2)  # Allow DNS and networking to settle in a newly created probe pod.
    return int(not check_service(mode, url, count, set(params)))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
