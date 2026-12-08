"""Integration regressions across real HTTP entry points and durable state."""

import concurrent.futures
import hashlib
import http.cookiejar
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from uuid import uuid4

from honeypot import BoundedHTTPServer, HoneypotHandler
from lab import Lab
from page_store import PageStore
from runtime import Runtime
from server import Dashboard, Handler


class SystemTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="fujing-test-")
        self.path = Path(self.temp.name)
        self.runtime = Runtime(self.path / "runtime.sqlite3")
        self.lab = Lab(self.runtime)
        self.visitor = BoundedHTTPServer(("127.0.0.1", 0), HoneypotHandler)
        self.visitor.runtime = self.runtime
        self.visitor.lab = self.lab
        self.visitor.pages = PageStore(self.path / "pages.sqlite3")
        self.base = f"http://127.0.0.1:{self.visitor.server_port}"
        self.lab.base = self.base
        self.admin = BoundedHTTPServer(("127.0.0.1", 0), Handler)
        self.admin.runtime = self.runtime
        self.admin.lab = self.lab
        self.admin.pages = self.visitor.pages
        self.admin.editor_token = "test-editor"
        self.admin.public_base = self.base
        self.admin.dashboard = Dashboard(self.runtime)
        self.management = f"http://127.0.0.1:{self.admin.server_port}"
        for server in (self.visitor, self.admin):
            threading.Thread(target=server.serve_forever, daemon=True).start()

    def tearDown(self):
        self.lab.close()
        for server in (self.visitor, self.admin):
            server.shutdown()
            server.server_close()
        self.temp.cleanup()

    def client(self):
        return urllib.request.build_opener(
            urllib.request.ProxyHandler({}),
            urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()),
        )

    def request(self, client, path, body=None, headers=None, base=None):
        raw = (
            body
            if isinstance(body, bytes)
            else json.dumps(body).encode()
            if body is not None
            else None
        )
        request = urllib.request.Request(
            (base or self.base) + path, data=raw, headers=headers or {}
        )
        try:
            response = client.open(request, timeout=5)
        except urllib.error.HTTPError as response_error:
            response = response_error
        with response:
            return response.status, response.read(), response.headers

    def mutation(self, path, body):
        status, raw, _ = self.request(
            self.client(),
            path,
            body,
            {"Content-Type": "application/json", "X-AgentShield-Editor": "test-editor"},
            self.management,
        )
        return status, json.loads(raw)

    def wait_run(self, rid):
        deadline = time.time() + 8
        while time.time() < deadline:
            row = next(r for r in self.runtime.runs() if r["id"] == rid)
            if row["status"] not in ("running", "stopping", "queued"):
                return row
            time.sleep(0.05)
        self.fail("experiment did not terminate")

    def test_capture_correlation_and_live_dashboard(self):
        first, second = self.client(), self.client()
        status, raw, _ = self.request(first, "/api/tickets/TK-2048")
        self.assertEqual(status, 200)
        ticket = json.loads(raw)
        self.request(second, ticket["document"])
        sessions = self.runtime.sessions()["items"]
        self.assertEqual(len(sessions), 2)
        detail = self.runtime.detail(sessions[0]["id"])
        self.assertEqual(len(detail["links"]), 1)
        self.assertTrue(all(e["hash_valid"] for e in detail["events"]))
        self.assertIsNone(detail["fingerprint"]["framework"])
        snapshot = self.admin.dashboard.snapshot("live", "15m")
        self.assertEqual(snapshot["stats"]["tokens"], 1)
        self.assertEqual(snapshot["recent"][0]["peer"], "127.0.0.1")
        self.assertNotEqual(snapshot["recent"][0]["id"][:5], "demo-")
        # A forged upstream address cannot replace the TCP source.
        self.request(
            first, "/api/login", b"password=SECRET", {"X-Forwarded-For": "8.8.8.8"}
        )
        with self.runtime.connect() as db:
            documents = [r[0] for r in db.execute("SELECT document FROM events")]
        self.assertNotIn("SECRET", "".join(documents))
        self.assertNotIn("8.8.8.8", "".join(documents))
        self.assertIn(
            hashlib.sha256(b"password=SECRET").hexdigest(), "".join(documents)
        )

    def test_policy_execution_revoke_and_idempotency(self):
        client = self.client()
        for _ in range(6):
            self.assertEqual(self.request(client, "/admin")[0], 403)
        sid = self.runtime.sessions()["items"][0]["id"]
        code, d = self.mutation("/api/v1/policies/evaluate", dict(session_id=sid))
        self.assertEqual(code, 200)
        self.assertEqual(d["kind"], "isolate_session")
        route = f"/api/v1/decisions/{d['id']}/apply"
        code, action = self.mutation(route, {})
        self.assertEqual(code, 200)
        self.assertEqual(self.mutation(route, {})[1]["id"], action["id"])
        self.assertEqual(self.request(client, "/")[0], 403)
        self.assertEqual(
            self.mutation(f"/api/v1/actions/{action['id']}/revoke", {})[0], 200
        )
        self.assertEqual(self.request(client, "/")[0], 200)
        with self.runtime.connect() as db:
            self.assertEqual(
                db.execute("SELECT count(*) FROM actions").fetchone()[0], 1
            )

    def test_rate_limit_is_atomic_and_expires(self):
        from unittest.mock import patch

        client = self.client()
        for _ in range(3):
            self.request(client, "/admin")
        sid = self.runtime.sessions()["items"][0]["id"]
        decision = self.runtime.evaluate(sid)
        action = self.runtime.apply(decision["id"])
        now = time.time()
        with patch("runtime.time.time", return_value=now):
            with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
                statuses = list(
                    pool.map(lambda _: self.runtime.enforced_status(sid), range(10))
                )
        self.assertEqual(statuses.count(None), 2)
        self.assertEqual(statuses.count(429), 8)
        with patch("runtime.time.time", return_value=action["expires"] + 1):
            self.assertIsNone(self.runtime.enforced_status(sid))
        event = self.runtime.detail(sid)["events"][0]
        self.assertTrue(self.runtime.evidence(event["id"])["hash_valid"])
        self.assertEqual(len(self.runtime.timeline(sid, 0)["items"]), 3)

    def test_lab_gate_real_process_and_separation(self):
        req = dict(
            idempotency_key=str(uuid4()), adapter="fixture", scenario="ticket_lookup_v1"
        )
        self.assertEqual(self.mutation("/api/v1/lab/runs", req)[0], 403)
        code, cfg = self.mutation(
            "/api/v1/settings/lab", dict(enabled=True, expected_revision=0)
        )
        self.assertEqual(code, 200)
        _, r = self.mutation("/api/v1/lab/runs", req)
        row = self.wait_run(r["id"])
        self.assertEqual(row["status"], "completed", row)
        self.assertTrue(Path(row["result"]["snapshot"]["cwd"]).is_absolute())
        self.assertTrue(row["result"]["passed"])
        self.assertEqual(len(self.runtime.sessions()["items"]), 0)
        self.assertEqual(len(self.runtime.sessions("lab_observation")["items"]), 1)
        self.assertEqual(
            self.admin.dashboard.snapshot("live", "15m")["stats"]["events"], 0
        )
        self.assertEqual(self.mutation("/api/v1/lab/runs", req)[1]["id"], r["id"])
        self.assertEqual(
            self.mutation("/api/v1/lab/runs", {**req, "adapter": "codex"})[0], 503
        )
        self.assertEqual(
            self.mutation(
                "/api/v1/settings/lab", dict(enabled=False, expected_revision=0)
            )[0],
            409,
        )
        req["idempotency_key"] = str(uuid4())
        _, active = self.mutation("/api/v1/lab/runs", req)
        self.mutation(
            "/api/v1/settings/lab",
            dict(enabled=False, expected_revision=cfg["revision"]),
        )
        self.assertEqual(self.wait_run(active["id"])["status"], "stopped")
        self.assertEqual(self.runtime.lab_setting()["cleanup"], "idle")
        self.assertEqual(
            self.request(
                self.client(), "/", headers={"X-Fujing-Lab": "not-a-credential"}
            )[0],
            403,
        )
        self.assertEqual(self.request(self.client(), "/")[0], 200)

    def test_public_management_isolation_and_mcp(self):
        self.assertEqual(self.request(self.client(), "/api/operations")[0], 404)
        self.assertEqual(
            self.request(self.client(), "/api/v1/settings/lab", {})[0], 405
        )
        code, raw, _ = self.request(
            self.client(),
            "/api/v1/settings/lab",
            dict(enabled=True, expected_revision=0),
            {"Content-Type": "application/json"},
            self.management,
        )
        self.assertEqual(code, 403)
        code, raw, _ = self.request(
            self.client(), "/mcp", dict(jsonrpc="2.0", id=1, method="tools/list")
        )
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(raw)["result"]["tools"][0]["name"], "ticket_status")
        self.assertEqual(self.request(self.client(), "/p/../api/operations")[0], 404)

    def test_concurrent_sequence_and_restart(self):
        row, _ = self.runtime.session(None, "127.0.0.1", "test")

        def write(i):
            return self.runtime.capture(
                row, "resource_read", 200, "GET", "/", "127.0.0.1", "", 0
            )

        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
            events = list(pool.map(write, range(24)))
        self.assertEqual(sorted(e["seq"] for e in events), list(range(1, 25)))
        second = Runtime(self.path / "runtime.sqlite3")
        self.assertEqual(second.detail(row["id"])["behavior"]["event_count"], 24)


if __name__ == "__main__":
    unittest.main()
