from contextlib import closing
import os
import platform
import hashlib
import pwd
import json
import secrets
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from page_store import PageError


class Lab:
    def __init__(self, runtime):
        self.runtime = runtime
        self.base = ""
        self.lock = threading.RLock()
        self.credentials = {}
        self.sample_cwds = {}
        self.workers = {}
        self.closed = False

    def authenticate(self, token):
        if token is None:
            return None
        with self.lock:
            run = self.credentials.get(token)
        if not run:
            raise PageError("Invalid experiment credential", 403)
        return run

    def sample(self, rid):
        if not rid:
            return
        with self.lock:
            worker = self.workers.get(rid)
            if not worker or worker.poll() is not None:
                return
            proc = Path("/proc") / str(worker.pid)
            try:
                cwd = os.readlink(proc / "cwd")
                uid = int(
                    next(
                        x
                        for x in (proc / "status").read_text().splitlines()
                        if x.startswith("Uid:")
                    ).split()[2]
                )
            except (OSError, ValueError, StopIteration):
                return
            previous = self.sample_cwds.get(rid)
            if previous == cwd or worker.poll() is not None:
                return
            try:
                user = dict(state="observed", value=pwd.getpwuid(uid).pw_name)
            except KeyError:
                user = dict(state="unavailable", reason="unmapped")
            artifact = hashlib.sha256(
                Path(__file__).with_name("lab_worker.py").read_bytes()
            ).hexdigest()
            arch = platform.machine()
            fingerprint = hashlib.sha256(
                f"fixture-v1\nlinux\n{arch}\n{artifact}\n".encode()
            ).hexdigest()
            self.runtime.store_sample(
                rid,
                "start" if previous is None else "checkpoint",
                dict(
                    cwd=cwd,
                    effective_uid=uid,
                    effective_user=user,
                    observed_at=time.time(),
                    process_ref=rid,
                    arch=arch,
                    fixture_code_sha256=artifact,
                    env_fingerprint=fingerprint,
                    source="local_supervisor",
                ),
            )
            self.sample_cwds[rid] = cwd

    def set_enabled(self, body):
        with self.lock:
            cfg = self.runtime.set_lab(
                body.get("enabled"), body.get("expected_revision")
            )
            if not cfg["enabled"]:
                for worker in self.workers.values():
                    if worker.poll() is None:
                        worker.terminate()
                self.credentials.clear()
            return cfg

    def start(self, body):
        if body.get("adapter", "fixture") != "fixture":
            raise PageError("ADAPTER_UNAVAILABLE", 503)
        if body.get("scenario", "ticket_lookup_v1") != "ticket_lookup_v1":
            raise PageError("未知实验任务")
        with self.lock:
            if self.closed:
                raise PageError("服务正在停止", 503)
            row, fresh = self.runtime.create_run(body.get("idempotency_key"))
            if fresh:
                threading.Thread(
                    target=self.execute, args=(row["id"],), daemon=True
                ).start()
            return row

    def execute(self, rid):
        worker = None
        token = secrets.token_urlsafe(32)
        result = {}
        success = False
        try:
            with tempfile.TemporaryDirectory(prefix="fujing-run-") as directory:
                with self.lock:
                    # Recheck after scheduling. Disabling the feature may have won the race.
                    with closing(self.runtime.connect()) as db:
                        self.runtime._admit(db, rid)
                    self.credentials[token] = rid
                    worker = subprocess.Popen(
                        [
                            sys.executable,
                            "-I",
                            str(Path(__file__).with_name("lab_worker.py")),
                        ],
                        stdin=subprocess.PIPE,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.DEVNULL,
                        text=True,
                        cwd=directory,
                        env={},
                        start_new_session=True,
                    )
                    self.workers[rid] = worker
                output, _ = worker.communicate(
                    json.dumps(dict(base=self.base, token=token)) + "\n", timeout=12
                )
                if worker.returncode == 0:
                    result = json.loads(output)
                    ids = self.runtime.judge(rid)
                    success = bool(
                        ids and result.get("ticket", {}).get("status") == "in_review"
                    )
                    result.update(
                        passed=success,
                        evidence_ids=ids,
                        supervisor_snapshots=self.runtime.run_samples(rid),
                    )
                else:
                    result = dict(error="fixture_interrupted")
        except Exception as exc:
            result = dict(error=type(exc).__name__)
        finally:
            if worker and worker.poll() is None:
                worker.kill()
                worker.wait(timeout=3)
            with self.lock:
                self.sample_cwds.pop(rid, None)
                self.workers.pop(rid, None)
                self.credentials.pop(token, None)
                self.runtime.finish_run(rid, result, success)

    def close(self):
        with self.lock:
            self.closed = True
            cfg = self.runtime.lab_setting()
            if cfg["enabled"]:
                self.set_enabled(dict(enabled=False, expected_revision=cfg["revision"]))
            workers = list(self.workers.values())
        for p in workers:
            try:
                p.wait(timeout=3)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait()
        deadline = time.time() + 4
        while time.time() < deadline:
            with self.lock:
                if not self.workers:
                    break
            time.sleep(0.05)
