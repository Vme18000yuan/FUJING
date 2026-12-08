"""Exercise the actual Go listeners and Unix helpers with disposable runtime data."""

import http.cookiejar
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from uuid import uuid4
from datetime import datetime, timezone, timedelta

ROOT = Path(__file__).resolve().parent.parent


def port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def client():
    return urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()),
    )


def fetch(op, url, data=None, headers=None):
    r = urllib.request.Request(
        url,
        data=json.dumps(data).encode() if data is not None else None,
        headers={"Content-Type": "application/json", **(headers or {})},
    )
    try:
        resp = op.open(r, timeout=6)
    except urllib.error.HTTPError as exc:
        resp = exc
    with resp:
        return resp.status, resp.read()


class GoDeploymentTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.temp.cleanup)
        a, b = port(), port()
        while a == b:
            b = port()
        cls.admin = f"http://127.0.0.1:{a}"
        cls.site = f"http://127.0.0.1:{b}"
        cls.client = client()
        env = {
            k: v
            for k, v in os.environ.items()
            if not k.startswith(("AGENTSHIELD_", "FUJING_"))
        }
        cls.proc = subprocess.Popen(
            [
                sys.executable,
                str(ROOT / "web/server.py"),
                "--port",
                str(a),
                "--site-port",
                str(b),
            ],
            env={
                **env,
                "FUJING_DATA_DIR": cls.temp.name,
                "AGENTSHIELD_PAGES_DIR": cls.temp.name,
                "FUJING_INGEST_TOKEN": "fixture",
            },
            stdout=subprocess.DEVNULL,
        )
        cls.addClassCleanup(cls.stop_service)
        for _ in range(100):
            if cls.proc.poll() is not None:
                raise RuntimeError("Go listeners failed to start")
            try:
                status, raw = fetch(cls.client, cls.admin + "/api/operations")
                if status == 200:
                    cls.token = json.loads(raw)["token"]
                    return
            except OSError:
                pass
            time.sleep(0.05)
        raise RuntimeError("readiness timeout")

    @classmethod
    def stop_service(cls):
        cls.proc.terminate()
        cls.proc.wait(timeout=10)

    def post(self, path, body):
        code, raw = fetch(
            self.client, self.admin + path, body, {"X-AgentShield-Editor": self.token}
        )
        self.assertLess(code, 300, raw)
        return json.loads(raw)

    def get(self, path):
        code, raw = fetch(self.client, self.admin + path)
        self.assertEqual(code, 200, raw)
        return json.loads(raw)

    def test_real_route_evidence(self):
        a, b = client(), client()
        self.assertEqual(fetch(a, self.site + "/docs")[0], 200)
        ticket = json.loads(fetch(a, self.site + "/api/tickets/TK-2048")[1])
        self.assertEqual(fetch(b, self.site + ticket["document"])[0], 200)
        items = self.get("/api/v1/sessions")["items"]
        issuer = next(
            s
            for s in items
            if any(
                e["path"] == "/docs"
                for e in self.get("/api/v1/sessions/" + s["id"])["events"]
            )
        )
        detail = self.get("/api/v1/sessions/" + issuer["id"])
        self.assertEqual(
            [(e["path"], e["kind"]) for e in detail["events"]],
            [("/docs", "resource_read"), ("/api/tickets/TK-2048", "token_issued")],
        )
        self.assertEqual(detail["links"][0]["issue_event"], detail["events"][1]["id"])
        self.assertEqual(fetch(a, self.site + "/api/operations")[0], 404)

    def test_frozen_and_idempotent(self):
        now = datetime.now(timezone.utc)

        def ingest(payload):
            code, raw = fetch(
                self.client,
                self.admin + "/ingest/v1/observations",
                payload,
                {"Authorization": "Bearer fixture"},
            )
            return code

        sid, eid, token = map(str, [uuid4(), uuid4(), uuid4()])
        body = dict(
            session_id=sid,
            event_id=eid,
            seq=2,
            observed_at=now.isoformat(),
            protocol="ssh",
            kind="token_seen",
            token_ref=token,
            peer_ip="192.0.2.1",
        )
        self.assertEqual(ingest(body), 201)
        self.assertEqual(ingest(body), 200)
        self.assertEqual(ingest({**body, "seq": 3}), 409)
        self.assertEqual(ingest({**body, "event_id": str(uuid4())}), 409)
        prior = {**body, "seq": 1, "event_id": str(uuid4()), "kind": "resource_read"}
        del prior["token_ref"]
        self.assertEqual(ingest(prior), 201)
        self.assertEqual(ingest({**prior, "cwd": "/work"}), 400)
        other = {
            **body,
            "session_id": str(uuid4()),
            "seq": 1,
            "event_id": str(uuid4()),
            "kind": "token_issued",
            "observed_at": (now - timedelta(seconds=2)).isoformat(),
        }
        self.assertEqual(ingest(other), 201)
        self.assertTrue(self.get("/api/v1/sessions/" + sid)["links"])
        from urllib.parse import urlencode

        params = dict(
            mode="wild",
            **{
                "from": (now - timedelta(minutes=3)).isoformat(),
                "to": (now + timedelta(minutes=3)).isoformat(),
            },
        )
        snap = self.get("/api/v1/monitoring/overview?" + urlencode(params))
        new = {**prior, "session_id": str(uuid4()), "event_id": str(uuid4())}
        self.assertEqual(ingest(new), 201)
        q = {**params, "snapshot_id": snap["snapshot_id"], "limit": 1}
        found = []
        while True:
            page = self.get("/api/v1/sessions?" + urlencode(q))
            found.extend(r["session_id"] for r in page["items"])
            if not page["next_cursor"]:
                break
            q["cursor"] = page["next_cursor"]
        self.assertEqual(len(set(found)), snap["totals"]["sessions"])
        self.assertNotIn(new["session_id"], found)
        health = self.get("/api/v1/monitoring/health")
        self.assertEqual(health["sensors"][0]["state"], "healthy")

    def test_passive_sensor_import(self):
        source = Path(self.temp.name) / "ssh.jsonl"
        source.write_text(
            json.dumps(
                dict(
                    eventid="cowrie.login.failed",
                    timestamp=datetime.now(timezone.utc).isoformat(),
                    session="sample1",
                    src_ip="192.0.2.19",
                    password="EXCLUDE_THIS",
                )
            )
            + "\n"
        )
        sensor = str(uuid4())
        args = [
            sys.executable,
            str(ROOT / "scripts/import_sensor.py"),
            "cowrie",
            str(source),
            "--sensor-id",
            sensor,
            "--port",
            self.admin.rsplit(":", 1)[1],
        ]
        env = {**os.environ, "FUJING_INGEST_TOKEN": "fixture"}
        self.assertEqual(
            json.loads(subprocess.check_output(args, env=env)), {"created": 1}
        )
        self.assertEqual(
            json.loads(subprocess.check_output(args, env=env)), {"replayed": 1}
        )
        source.write_text(
            json.dumps(
                {
                    "ts": time.time(),
                    "method": "GET",
                    "status_code": 403,
                    "uid": "z",
                    "id.orig_h": "192.0.2.20",
                    "id.resp_h": "192.0.2.50",
                }
            )
            + "\n"
        )
        args[2] = "zeek-http"
        args.extend(["--destination-ip", "192.0.2.51"])
        self.assertEqual(
            json.loads(subprocess.check_output(args, env=env)), {"skipped": 1}
        )
        args[-1] = "192.0.2.50"
        self.assertEqual(
            json.loads(subprocess.check_output(args, env=env)), {"created": 1}
        )

    def test_release_pinning_and_revert(self):
        draft = dict(title="内部", scenario="ticket", source="<p>{{title}}</p>")
        created = self.post("/api/pages", draft)
        pid = created["id"]
        root = "/api/pages/" + pid
        a, b, c = client(), client(), client()
        url = self.site + "/p/" + pid
        v1 = self.post(root + "/publish", dict(revision=created["revision"]))
        html1 = fetch(a, url)[1]
        v2 = self.post(
            root + "/save",
            {**draft, "revision": v1["revision"], "source": "<p>{{status}}</p>"},
        )
        v2 = self.post(root + "/publish", dict(revision=v2["revision"]))
        self.assertEqual(fetch(a, url)[1], html1)
        html2 = fetch(b, url)[1]
        self.assertNotEqual(html1, html2)
        rolled = self.post(
            root + "/rollback",
            dict(revision=v2["revision"], version=v1["published_revision"]),
        )
        self.assertEqual(fetch(c, url)[1], html1)
        self.assertEqual(fetch(b, url)[1], html2)
        self.post(root + "/unpublish", dict(revision=rolled["revision"]))
        self.assertEqual(fetch(a, url)[0], 404)

    def test_go_lab_and_policy(self):
        setting = self.get("/api/v1/settings/lab")
        setting = self.post(
            "/api/v1/settings/lab",
            dict(enabled=True, expected_revision=setting["revision"]),
        )
        run = self.post(
            "/api/v1/lab/runs", dict(adapter="fixture", idempotency_key=str(uuid4()))
        )
        for _ in range(100):
            row = next(
                r for r in self.get("/api/v1/lab/runs")["items"] if r["id"] == run["id"]
            )
            if row["status"] == "completed":
                break
            time.sleep(0.05)
        self.assertEqual(row["status"], "completed", row)
        samples = row["result"]["supervisor_snapshots"]
        self.assertEqual([s["phase"] for s in samples], ["start", "checkpoint"])
        self.assertEqual(samples[1]["cwd"], samples[0]["cwd"] + "/archive")
        self.assertEqual(samples[0]["env_fingerprint"], samples[1]["env_fingerprint"])
        reported = row["result"]["snapshot"]
        self.assertEqual(reported["source"], "process_self_report")
        self.assertEqual(reported["effective_uid"], samples[1]["effective_uid"])
        self.assertEqual(reported["cwd"], samples[1]["cwd"])
        if samples[1]["effective_user"]["state"] == "observed":
            self.assertEqual(
                reported["effective_user"], samples[1]["effective_user"]["value"]
            )
        self.assertEqual(len(row["result"]["evidence_ids"]), 2)
        self.post(
            "/api/v1/settings/lab",
            dict(enabled=False, expected_revision=setting["revision"]),
        )
        a = client()
        for i in range(6):
            self.assertEqual(fetch(a, self.site + "/admin")[0], 403)
        sid = self.get("/api/v1/sessions")["items"][0]["id"]
        decision = self.post("/api/v1/policies/evaluate", dict(session_id=sid))
        act = self.post("/api/v1/decisions/" + decision["id"] + "/apply", {})
        self.assertEqual(fetch(a, self.site + "/")[0], 403)
        self.post("/api/v1/actions/" + act["id"] + "/revoke", {})
        self.assertEqual(fetch(a, self.site + "/")[0], 200)


if __name__ == "__main__":
    unittest.main()
