"""Private Unix services for the Go listeners on a single Linux host."""

from contextlib import closing
from http.server import BaseHTTPRequestHandler
import hmac
import json
import os
from pathlib import Path
import socket
from socketserver import ThreadingMixIn, UnixStreamServer
import sqlite3
import subprocess
import tempfile
import threading
import time
from uuid import uuid4
from page_store import PageError


class UnixHTTP(ThreadingMixIn, UnixStreamServer):
    daemon_threads = True
    request_queue_size = 64


class EdgeBridge(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= 65536:
                raise PageError("invalid request", 400)
            payload = json.loads(self.rfile.read(size))
            status, result = 200, self.dispatch(payload)
        except PageError as exc:
            status, result = exc.status, {"error": str(exc)}
        except (ValueError, KeyError, TypeError):
            status, result = 400, {"error": "invalid request"}
        except sqlite3.Error:
            status, result = 503, {"error": "store unavailable"}
        raw = json.dumps(result, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def dispatch(self, p):
        rt = self.server.runtime
        if self.path == "/import-event":
            return rt.import_observation(p)
        if self.path == "/heartbeat":
            with closing(rt.connect()) as db, db:
                db.execute(
                    "UPDATE edge_health SET last_seen=? WHERE slot=1", (time.time(),)
                )
            return True
        if self.path == "/page":
            return self.server.pages.for_session(p["id"], p["sid"])
        run = self.server.lab.authenticate(p.get("lab") or None)
        if self.path == "/admit":
            self.server.lab.sample(run)
            s, cookie = rt.session(p["cookie"], p["peer"], p["ua"], run)
            return dict(
                session=s["id"],
                cookie=cookie,
                token=s["token"],
                status=rt.enforced_status(s["id"]) or 0,
            )
        if self.path == "/receipt":
            return bool(
                rt.token_owner(p["token"], "lab_observation" if run else "wild")
            )
        if self.path == "/record":
            sid = p["sid"]
            if not hmac.compare_digest(p["cookie"], sid + "." + rt.signature(sid)):
                raise PageError("invalid session", 403)
            with closing(rt.connect()) as db:
                row = db.execute("SELECT * FROM sessions WHERE id=?", (sid,)).fetchone()
            if not row or row["run_id"] != run:
                raise PageError("invalid session scope", 403)
            s = dict(row)
            s["peer"] = p["peer"]
            rt.capture(
                s,
                p["kind"],
                p["status"],
                p["method"],
                p["path"],
                p["destination"],
                p["body_sha256"],
                p["body_bytes"],
                p["token"] or None,
            )
            return True
        raise PageError("unknown operation", 404)


class Services:
    def __init__(self, root):
        self.sockets = tempfile.TemporaryDirectory(prefix="fj-")
        self.root = root
        self.unix = []
        self.children = {}
        self.stopping = threading.Event()

    def listen_private(self, name, handler):
        addr = os.path.join(self.sockets.name, name + ".sock")
        srv = UnixHTTP(addr, handler)
        self.unix.append(srv)
        return srv, addr

    def listen_go(self, name, addr, environment):
        with socket.socket() as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind(addr)
            sock.listen(128)
            env = {**environment, "FUJING_LISTEN_FD": str(sock.fileno())}
            self.spawn(name, env, (sock.fileno(),))

    def spawn(self, name, env, pass_fds=()):
        exe = self.root / ".fujing" / "bin" / name
        self.children[name] = subprocess.Popen(
            [str(exe)], env=env, pass_fds=pass_fds, stdin=subprocess.PIPE
        )

    def start_private(self):
        for server in self.unix:
            threading.Thread(target=server.serve_forever, daemon=True).start()

    def wait(self):
        while not self.stopping.wait(0.25):
            for name, proc in self.children.items():
                if proc.poll() is not None:
                    raise RuntimeError(f"{name} exited {proc.returncode}")

    def close(self):
        for p in self.children.values():
            p.stdin.close()
        for p in self.children.values():
            try:
                p.wait(timeout=5)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait()
        for s in self.unix:
            s.server_close()
        self.sockets.cleanup()
