"""Offline regressions for the same code sent to netshoot by verify.sh."""

import errno
import io
import json
import threading
import unittest
from contextlib import redirect_stdout
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest.mock import patch

import probe

LOCAL = b'{"message":"served by cluster c1"}'
REMOTE = b'{"message":"served by cluster c2"}'


class ProbeTests(unittest.TestCase):
    def service(self, replies: list[bytes | None], *args: str) -> int:
        with (
            patch.object(probe, "request", side_effect=replies) as request,
            patch("time.sleep"),
            redirect_stdout(io.StringIO()),
        ):
            status = probe.main(list(args))
            self.assertEqual(request.call_count, len(replies))
            return status

    def test_remote_only(self) -> None:
        self.assertEqual(self.service([REMOTE] * 30, "podinfo", "c2"), 0)
        for bad in (
            None,
            LOCAL,
            b'{"message":"served by cluster c20"}',
            b"{}",
            b'{"message":null}',
            b"not JSON",
            REMOTE + REMOTE,
        ):
            with self.subTest(bad=bad):
                self.assertNotEqual(self.service([REMOTE] * 29 + [bad], "podinfo", "c2"), 0)
        self.assertNotEqual(self.service([REMOTE] + [None] * 29, "podinfo", "c2"), 0)
        self.assertNotEqual(self.service([None] * 30, "podinfo", "c2"), 0)

    def test_spread_requires_all_samples_and_both_clusters(self) -> None:
        args = ("podinfo", "c1", "c2")
        self.assertEqual(self.service([LOCAL, REMOTE] * 15, *args), 0)
        self.assertNotEqual(self.service([LOCAL] * 30, *args), 0)
        self.assertNotEqual(self.service([LOCAL, REMOTE] + [None] * 28, *args), 0)

    def test_local_service(self) -> None:
        args = ("trainer", "trainer-x", "trainer-y")
        self.assertEqual(self.service([b"trainer-x\n"] * 20, *args), 0)
        for bad in (None, b"trainer-z", b""):
            self.assertNotEqual(self.service([b"trainer-x"] * 19 + [bad], *args), 0)

    def test_http_status_with_real_curl(self) -> None:
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                self.send_response(int(self.path[1:]))
                self.end_headers()
                self.wfile.write(REMOTE)

            def log_message(self, format: str, *args: object) -> None:
                pass

        with HTTPServer(("127.0.0.1", 0), Handler) as server:
            worker = threading.Thread(target=server.serve_forever, daemon=True)
            worker.start()
            try:
                url = f"http://127.0.0.1:{server.server_port}"
                with patch.dict("os.environ", no_proxy="127.0.0.1"):
                    self.assertEqual(probe.request(f"{url}/200", 2), REMOTE)
                    for code in (302, 404, 503):
                        self.assertIsNone(probe.request(f"{url}/{code}", 2))
            finally:
                server.shutdown()
                worker.join()

    def test_overlapping_requests_keep_their_scheduled_slots(self) -> None:
        # Require the second request to start before the first one returns.
        second = threading.Event()
        replies = iter([(28, 0, b""), (0, 503, REMOTE), (0, 200, b"{}")] + [(0, 200, REMOTE)] * 2)

        def slow_first(*args: object) -> tuple[int, int, bytes]:
            reply = next(replies)
            if reply[0] == 28:
                self.assertTrue(second.wait(timeout=1))
            else:
                second.set()
            return reply

        out = io.StringIO()
        with patch.object(probe, "curl", side_effect=slow_first), redirect_stdout(out):
            probe.measure(1, "http://gateway/", {"c1", "c2"})
        rows = sorted(map(json.loads, out.getvalue().splitlines()), key=lambda row: row["slot"])
        self.assertEqual([s["slot"] for s in rows], list(range(5)))
        self.assertEqual([s["error"] for s in rows], ["timeout", "http", "backend", None, None])
        self.assertEqual(rows[1]["http_status"], 503)
        self.assertEqual(rows[0]["curl_exit"], 28)
        for i, row in enumerate(rows):
            self.assertAlmostEqual(row["scheduled"] - rows[0]["scheduled"], i * 0.2)
            self.assertLess(row["started"] - row["scheduled"], 0.2)

    def test_api_probe_requires_version(self) -> None:
        self.assertEqual(probe.backend(b'{"gitVersion":"v1"}', "api"), "api")
        self.assertIsNone(probe.backend(b"{}", "api"))

    def test_api_token_is_only_passed_over_stdin(self) -> None:
        with patch("subprocess.run") as run:
            run.return_value.returncode = 0
            run.return_value.stdout = b'{"gitVersion":"v1"}\n200'
            probe.curl("https://api/version", 0.5, False, ("temporary-token", "/ca.crt"))
            cmd = run.call_args.args[0]
            self.assertNotIn("temporary-token", " ".join(cmd))
            self.assertNotIn("-k", cmd)
            self.assertIn("--cacert", cmd)
            self.assertIn("@-", cmd)
            self.assertEqual(run.call_args.kwargs["input"], b"Authorization: Bearer temporary-token\n")
        with patch("sys.stdin", io.StringIO("")), self.assertRaises(ValueError):
            probe.main(["measure", "5", "https://api/version"])

    def test_isolation_requires_network_failure(self) -> None:
        with patch("socket.socket") as mock_socket:
            connect = mock_socket.return_value.__enter__.return_value.connect
            for error, expected in (
                (None, False),
                (ConnectionRefusedError(), False),
                (PermissionError(), False),
                (OSError(errno.ENETUNREACH, "unreachable"), True),
                (TimeoutError(), True),
            ):
                connect.side_effect = error
                self.assertEqual(probe.blocked("10.90.1.20", 80), expected)
            with self.assertRaises(ValueError):
                probe.blocked("", 80)
