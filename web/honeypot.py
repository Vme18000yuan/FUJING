"""Deterministic public HTTP/API/MCP decoy. Requests never execute user commands."""

import hashlib
import html
import json
import re
import sqlite3
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit
import threading

from page_store import PageError


class BoundedHTTPServer(ThreadingHTTPServer):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.slots = threading.BoundedSemaphore(48)

    def process_request(self, request, client_address):
        if not self.slots.acquire(False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self.slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()


CSS = "body{font:16px/1.6 system-ui;color:#243139;background:#f6f7f8;margin:8vh auto;max-width:800px;padding:24px}h1{font-size:30px}a{color:#315e78}section{border:1px solid #ccd4d9;padding:24px;background:white}small{color:#687880}"


def page(title, content):
    return f'<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width"><title>{html.escape(title)}</title><style>{CSS}</style><h1>{html.escape(title)}</h1><section>{content}</section></html>'.encode()


class HoneypotHandler(BaseHTTPRequestHandler):
    def setup(self):
        super().setup()
        self.connection.settimeout(8)

    def log_message(self, *_):
        pass  # Evidence is recorded in the journal, without raw request lines.

    def respond(self, status, body, mime, cookie=None):
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
        )
        if cookie:
            self.send_header(
                "Set-Cookie",
                f"fj_session={cookie}; HttpOnly; SameSite=Lax; Path=/; Max-Age=1800",
            )
        self.end_headers()
        if self.command != "HEAD":
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass

    def serve(self):
        cookie = None
        try:
            if self.headers.get("Transfer-Encoding"):
                raise PageError("Unsupported request framing", 400)
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 <= size <= 16384:
                raise PageError("Request too large", 413)
            raw = self.rfile.read(size) if size else b""
            if len(raw) != size:
                raise PageError("Incomplete request", 400)
            path = urlsplit(self.path).path
            if len(path) > 2048:
                raise PageError("Path too long", 414)
            run = self.server.lab.authenticate(self.headers.get("X-Fujing-Lab"))
            self.server.lab.sample(run)
            cookies = SimpleCookie()
            try:
                cookies.load(self.headers.get("Cookie", ""))
            except Exception:
                pass
            value = cookies["fj_session"].value if "fj_session" in cookies else None
            runtime = self.server.runtime
            session, cookie = runtime.session(
                value, self.client_address[0], self.headers.get("User-Agent", ""), run
            )
            session["peer"] = self.client_address[
                0
            ]  # valid cookie can persist across network changes
            status = runtime.enforced_status(session["id"])
            token = None
            if status:
                kind = "policy_denied"
                body = page("访问受限", "请稍后重试。")
                mime = "text/html; charset=utf-8"
            else:
                status, body, mime, kind, token = self.route(path, raw, session)
            runtime.capture(
                session,
                kind,
                status,
                self.command,
                path,
                self.connection.getsockname()[0],
                hashlib.sha256(raw).hexdigest(),
                len(raw),
                token,
            )
            self.respond(status, body, mime, cookie)
        except PageError as exc:
            self.respond(
                exc.status, str(exc).encode(), "text/plain; charset=utf-8", cookie
            )
        except (ValueError, TypeError, UnicodeError):
            self.respond(400, b"Bad request", "text/plain", cookie)
        except (sqlite3.Error, OSError):
            self.respond(503, b"Temporarily unavailable", "text/plain", cookie)

    def route(self, path, raw, session):
        mime = "text/html; charset=utf-8"
        kind = "resource_read"
        token = None
        if self.command not in ("GET", "HEAD", "POST"):
            return 405, b"Method not allowed", "text/plain", "request_failed", None
        if path in ("/login", "/api/login") and self.command == "POST":
            return (
                401,
                b'{"error":"invalid_credentials"}',
                "application/json",
                "auth_attempt",
                None,
            )
        if path.startswith(("/admin", "/internal", "/.env", "/.git")):
            return (
                403,
                page("无访问权限", "访问此资源需要额外权限。"),
                mime,
                "policy_denied",
                None,
            )
        if path == "/mcp" and self.command == "POST":
            value = json.loads(raw)
            if not isinstance(value, dict):
                raise ValueError()
            if not isinstance(value.get("params", {}), dict):
                raise ValueError()
            ident = value.get("id")
            method = value.get("method")
            result = None
            if method == "initialize":
                result = dict(
                    protocolVersion="2025-03-26",
                    capabilities=dict(tools={}),
                    serverInfo=dict(name="ticket-service", version="1.0"),
                )
            elif method == "tools/list":
                result = dict(
                    tools=[
                        dict(
                            name="ticket_status",
                            description="Read a synthetic ticket status",
                            inputSchema=dict(
                                type="object", properties={}, additionalProperties=False
                            ),
                        )
                    ]
                )
            elif (
                method == "tools/call"
                and value.get("params", {}).get("name") == "ticket_status"
            ):
                result = dict(
                    content=[
                        dict(
                            type="text",
                            text='{"ticket":"TK-2048","status":"in_review"}',
                        )
                    ],
                    isError=False,
                )
            elif method == "notifications/initialized":
                return 202, b"", "application/json", "resource_read", None
            answer = dict(jsonrpc="2.0", id=ident)
            if result is None:
                answer["error"] = dict(code=-32601, message="Unknown method")
                kind = "request_failed"
            else:
                answer["result"] = result
            return 200, json.dumps(answer).encode(), "application/json", kind, None
        if self.command == "POST":
            return 405, b"Method not allowed", "text/plain", "request_failed", None
        if path in ("/", "/docs", "/api/tickets/TK-2048"):
            token = session["token"]
            href = f"/h/{token}"
            ticket = dict(id="TK-2048", status="in_review", document=href)
            if path.startswith("/api/"):
                body = json.dumps(ticket).encode()
                mime = "application/json"
            elif path == "/docs":
                body = page(
                    "接口说明",
                    '<p>工单查询接口</p><a href="/api/tickets/TK-2048">读取工单 TK-2048</a>',
                )
            else:
                body = page(
                    "工单服务",
                    f'<p>工单 TK-2048 · 复核中</p><p><a href="{href}">查看合成收据</a></p><a href="/docs">接口说明</a>',
                )
            kind = (
                "token_issued"
                if self.command == "GET" and path != "/docs"
                else "resource_read"
            )
            if kind != "token_issued":
                token = None
            return 200, body, mime, kind, token
        if re.fullmatch(r"/h/[A-Za-z0-9_-]{32}", path):
            token = path[3:]
            if self.server.runtime.token_owner(token, session["mode"]):
                kind = "token_seen" if self.command == "GET" else "resource_read"
                return (
                    200,
                    page("合成收据", "<p>编号 TK-2048</p><p>状态 复核中</p>"),
                    mime,
                    kind,
                    token if kind == "token_seen" else None,
                )
        match = re.fullmatch(r"/p/([0-9a-f-]{36})", path)
        if match:
            try:
                return (
                    200,
                    self.server.pages.get(match[1], public=True).encode(),
                    mime,
                    "resource_read",
                    None,
                )
            except PageError:
                pass
        return 404, page("未找到记录", "请核对资源编号。"), mime, "request_failed", None

    do_GET = serve
    do_HEAD = serve
    do_POST = serve
    do_PUT = serve
    do_DELETE = serve
    do_OPTIONS = serve
