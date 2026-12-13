"""Run inside the netshoot pod/host via python3 -c. Keep dependencies local to the image."""

from __future__ import annotations

import errno
import ipaddress
import json
import socket
import subprocess
import sys
import tempfile
import threading
import time
from collections import Counter, deque
from concurrent.futures import ThreadPoolExecutor

PODINFO = "http://podinfo.demo.svc:9898/"
TRAINER = "http://trainer.training.svc:8080/hostname"


INTERVAL = 0.2
TIMEOUT = 0.5


def curl(
    url: str, timeout: float, gateway: bool, auth: tuple[str, str] | None = None
) -> tuple[int, int, bytes]:
    headers = ["-H", "Host: podinfo.fabric.lab"] if gateway else []
    stdin = None
    if auth:
        token, ca = auth
        headers = ["--cacert", ca, "-H", "@-"]
        stdin = f"Authorization: Bearer {token}\n".encode()
    result = subprocess.run(
        ["curl", "-s", "-m", str(timeout), "-w", "\n%{http_code}", *headers, url],
        input=stdin,
        stdout=subprocess.PIPE,
    )
    body, _, code = result.stdout.rpartition(b"\n")
    return result.returncode, int(code or 0), body


def request(url: str, timeout: float, *, gateway: bool = False) -> bytes | None:
    rc, status, body = curl(url, timeout, gateway)
    return body if rc == 0 and status == 200 else None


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


def measure(
    seconds: int, url: str, clusters: set[str], auth: tuple[str, str] | None = None
) -> None:
    """Stream one record per scheduled request, even when several are in flight."""
    if seconds <= 0:
        raise ValueError("measurement duration must be positive")
    service = "podinfo" if url == PODINFO else "edge" if clusters else "api"
    allowed = clusters or {"api"}
    output = threading.Lock()

    def sample(slot: int, scheduled: float) -> None:
        started = time.monotonic()
        if started - scheduled >= INTERVAL:
            raise RuntimeError(f"missed probe slot {slot}")
        started_unix = time.time()
        rc, status, body = curl(url, TIMEOUT, service == "edge", auth)
        duration = time.monotonic() - started
        name = backend(body, service)
        error = None
        if rc:
            error = "timeout" if rc == 28 else "curl"
        elif status != 200:
            error = "http"
        elif name not in allowed:
            error = "backend"
        record = {
            "slot": slot,
            "scheduled": scheduled,
            "started": started,
            "started_unix": started_unix,
            "duration_ms": round(duration * 1000, 3),
            "curl_exit": rc,
            "http_status": status,
            "backend": name,
            "error": error,
        }
        with output:
            print(json.dumps(record), flush=True)

    # Three requests can overlap at a 500 ms timeout. Bound the work queue
    # and surface missed deadlines rather than replaying a burst of requests.
    with ThreadPoolExecutor(max_workers=4) as workers:
        start = time.monotonic()
        pending = deque()
        for slot in range(round(seconds / INTERVAL)):
            if len(pending) == 4:
                pending.popleft().result()
            scheduled = start + slot * INTERVAL
            time.sleep(max(0.0, scheduled - time.monotonic()))
            pending.append(workers.submit(sample, slot, scheduled))
        for task in pending:
            task.result()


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
        seconds, url, *clusters = params
        if clusters:
            if url == PODINFO:
                time.sleep(2)  # Allow kubectl attach and pod DNS to settle.
            measure(int(seconds), url, set(clusters))
            return 0
        # K3s rejects anonymous /version. Only the public CA goes to disk.
        token = sys.stdin.readline().strip()
        pem = sys.stdin.read().strip()
        if not token or not pem or not url.startswith("https://"):
            raise ValueError("API measurement needs HTTPS, a service account token and CA")
        with tempfile.NamedTemporaryFile(mode="w") as ca:
            ca.write(pem + "\n")
            ca.flush()
            measure(int(seconds), url, set(), (token, ca.name))
        return 0
    if mode == "edge":
        return int(not check_service(mode, params[0], 1, set(params[1:])))
    url, count = {"podinfo": (PODINFO, 30), "trainer": (TRAINER, 20)}[mode]
    time.sleep(2)  # Allow DNS and networking to settle in a newly created probe pod.
    return int(not check_service(mode, url, count, set(params)))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
