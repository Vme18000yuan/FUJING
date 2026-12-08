"""Closed-loop measurement of a disposable local FUJING deployment; never targets an existing service."""

import concurrent.futures
import hashlib
import http.client
import json
import math
import os
from pathlib import Path
import platform
import socket
import sqlite3
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from collections import Counter
from datetime import datetime, timezone
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parent.parent
SECONDS = 12


def port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def percentile(values, p):
    return round(sorted(values)[math.ceil(len(values) * p) - 1], 1)


def trial(admin, site, dbpath, clients):
    def count():
        with sqlite3.connect(f"file:{dbpath}?mode=ro", uri=True) as db:
            return db.execute(
                "SELECT count(*) FROM events WHERE kind='auth_attempt'"
            ).fetchone()[0]

    before = count()
    times = []
    statuses = Counter()
    reads = []
    ready = threading.Barrier(clients + 2)
    finish = threading.Event()

    def read_map():
        ready.wait()
        while not finish.is_set():
            try:
                begin = time.monotonic()
                with urlopen(
                    f"http://127.0.0.1:{admin}/api/attack-map?mode=live&window=1h",
                    timeout=12,
                ) as r:
                    r.read()
                reads.append(round(1000 * (time.monotonic() - begin), 1))
            except OSError:
                reads.append(None)
            finish.wait(5)

    def loop():
        conn = http.client.HTTPConnection("127.0.0.1", site, timeout=12)
        cookie = ""
        local = []
        codes = Counter()
        ready.wait()
        deadline = time.monotonic() + SECONDS
        try:
            while time.monotonic() < deadline:
                t = time.monotonic()
                try:
                    headers = {"Cookie": cookie} if len(local) % 4 and cookie else {}
                    conn.request("POST", "/api/login", body=b"", headers=headers)
                    r = conn.getresponse()
                    r.read()
                    codes[str(r.status)] += 1
                    cookie = (r.getheader("Set-Cookie") or "").split(";")[0]
                except (OSError, http.client.HTTPException):
                    codes["transport_error"] += 1
                    conn.close()
                local.append((time.monotonic() - t) * 1000)
        finally:
            conn.close()
        return local, codes

    reader = threading.Thread(target=read_map)
    reader.start()
    with concurrent.futures.ThreadPoolExecutor(max_workers=clients) as pool:
        work = [pool.submit(loop) for _ in range(clients)]
        ready.wait()
        t = time.monotonic()
        for f in work:
            elapsed, codes = f.result()
            times.extend(elapsed)
            statuses.update(codes)
        duration = time.monotonic() - t
    finish.set()
    reader.join()
    delta = count() - before
    return dict(
        concurrency=clients,
        duration_s=round(duration, 2),
        attempts=len(times),
        expected_401=statuses["401"],
        errors=len(times) - statuses["401"],
        status_counts=dict(statuses),
        committed_events=delta,
        events_per_s=round(delta / duration, 1),
        latency_ms=dict(
            p50=percentile(times, 0.5),
            p95=percentile(times, 0.95),
            p99=percentile(times, 0.99),
            max=round(max(times), 1),
        ),
        map_read_ms=reads,
    )


def main():
    if not (ROOT / ".fujing/bin/fujing-edge").is_file():
        raise SystemExit("先运行 ./scripts/build-go.sh")
    with tempfile.TemporaryDirectory(prefix="fujing-write-check-") as tmp:
        a, b = port(), port()
        while a == b:
            b = port()
        env = {
            k: v
            for k, v in os.environ.items()
            if not k.startswith(("FUJING_", "AGENTSHIELD_"))
        }
        proc = subprocess.Popen(
            [
                sys.executable,
                str(ROOT / "web/server.py"),
                "--port",
                str(a),
                "--site-port",
                str(b),
            ],
            env={**env, "FUJING_DATA_DIR": tmp, "AGENTSHIELD_PAGES_DIR": tmp},
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        try:
            for _ in range(100):
                try:
                    with urlopen(f"http://127.0.0.1:{a}/healthz", timeout=1) as r:
                        json.load(r)
                    break
                except OSError:
                    time.sleep(0.05)
            else:
                raise RuntimeError("local service startup failed")
            path = Path(tmp) / "runtime-local.sqlite3"
            result = dict(
                timestamp=datetime.now(timezone.utc).isoformat(),
                kernel=platform.release(),
                sqlite=sqlite3.sqlite_version,
                workers_cpu=len(os.sched_getaffinity(0)),
                edge_sha256=hashlib.sha256(
                    (ROOT / ".fujing/bin/fujing-edge").read_bytes()
                ).hexdigest(),
                results=[],
            )
            for n in (4, 16, 32):
                result["results"].append(trial(a, b, path, n))
            print(json.dumps(result, ensure_ascii=False, indent=2))
        finally:
            proc.terminate()
            proc.wait(timeout=10)


if __name__ == "__main__":
    main()
