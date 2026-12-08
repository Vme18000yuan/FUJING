# /// script
# requires-python = ">=3.10"
# dependencies = ["maxminddb>=2.6,<4", "psycopg[binary]>=3.2,<4"]
# ///
"""Read-only, loopback dashboard for one FUJING tenant or trusted event file."""

from contextlib import closing
import argparse
import ipaddress
import json
import math
import os
import random
import re
import secrets
import sqlite3
import threading
import time
from collections import Counter, defaultdict
from datetime import datetime, timezone
from functools import lru_cache
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from uuid import UUID
import mimetypes
from page_store import CATALOG, LABELS, PageError, PageStore, draft_fields, render_page
from runtime import Runtime
import scene_author
import signal
from lab import Lab
from local_services import EdgeBridge, Services

BASE = Path(__file__).resolve().parent
WINDOWS = {"15m": 900, "1h": 3600, "24h": 86400}
KINDS = ("auth_attempt", "policy_denied", "token_seen")
BINS = 24
FEED = 120
PAGE_ROUTE = re.compile(
    r"/api/pages/([0-9a-f-]{36})(?:/(save|publish|unpublish|rollback|history))?"
)
PUBLIC_ROUTE = re.compile(r"/p/([0-9a-f-]{36})")
DEMO_REGIONS = {
    "US": 30,
    "CN": 17,
    "DE": 13,
    "SG": 11,
    "KR": 9,
    "JP": 8,
    "NL": 7,
    "BR": 5,
    "GB": 5,
    "IN": 5,
    "FR": 4,
    "AU": 3,
    "CA": 3,
    "ZA": 2,
    "RU": 3,
    "ID": 2,
    "AE": 2,
    "CL": 1,
    "MX": 1,
    "SE": 1,
}
SAMPLE_IPS = ("192.0.2", "198.51.100", "203.0.113")
DEMO_NODE = dict(
    name="上海 · 演示蜜罐", ip="203.0.113.250", lon=121.47, lat=31.23, precision="demo"
)


def normalized_ip(value):
    try:
        addr = ipaddress.ip_address(value) if isinstance(value, str) else None
        if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped:
            addr = addr.ipv4_mapped
        return str(addr) if addr else ""
    except ValueError:
        return ""


def epoch(value):
    if isinstance(value, (int, float)) and math.isfinite(value):
        return int(value)
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        raise ValueError("timestamp requires a time zone")
    return int(dt.timestamp())


class Geo:
    def __init__(self, path, regions):
        self.regions = regions
        self.db = None
        if path.is_file():
            import maxminddb

            self.db = maxminddb.open_database(str(path))

    @lru_cache(maxsize=65536)
    def country(self, ip):
        if not ip or not self.db or not ipaddress.ip_address(ip).is_global:
            return ""
        country = ((self.db.get(ip) or {}).get("country") or {}).get("iso_code", "")
        return country if country in self.regions else ""


class Totals:
    def __init__(self, now, seconds, geo):
        self.now, self.seconds, self.geo = now, seconds, geo
        self.start = now - seconds
        self.bins = [Counter() for _ in range(BINS)]
        self.bin_ips = [set() for _ in range(BINS)]
        self.bin_codes = [set() for _ in range(BINS)]
        self.ips, self.unmapped = set(), 0
        self.region_hits = Counter()
        self.region_ips = defaultdict(set)
        self.last = defaultdict(int)

    def add(self, bucket, t, peer, kind, count=1, code=None):
        code = self.geo.country(peer) if code is None else code
        bucket = min(BINS - 1, max(0, int(bucket)))
        values = self.bins[bucket]
        values["events"] += count
        if kind == "token_seen":
            values["tokens"] += count
        if peer:
            self.ips.add(peer)
            self.bin_ips[bucket].add(peer)
        if code:
            self.bin_codes[bucket].add(code)
            self.region_hits[code] += count
            self.region_ips[code].add(peer)
            self.last[code] = max(self.last[code], t)
        else:
            self.unmapped += count
        return code

    def snapshot(self, mode, connected, recent, node):
        sources = [
            {
                "code": c,
                "count": n,
                "ips": len(self.region_ips[c]),
                "last": self.last[c],
            }
            for c, n in self.region_hits.most_common()
        ]
        buckets = [
            dict(
                events=b["events"],
                tokens=b["tokens"],
                ips=len(self.bin_ips[i]),
                regions=len(self.bin_codes[i]),
            )
            for i, b in enumerate(self.bins)
        ]
        stats = dict(
            events=sum(b["events"] for b in buckets),
            ips=len(self.ips),
            regions=len(sources),
            tokens=sum(b["tokens"] for b in buckets),
        )
        return dict(
            mode=mode,
            connected=connected,
            time=self.now,
            window_seconds=self.seconds,
            geoip_ready=bool(self.geo.db),
            stats=stats,
            buckets=buckets,
            sources=sources,
            recent=recent,
            unmapped=self.unmapped,
            node=node,
        )


def feed_row(event, ts, ip, code, protocol, kind, destination_ip=None):
    return dict(
        id=str(event),
        time=ts,
        peer=ip,
        code=code,
        protocol=protocol or "—",
        kind=kind,
        destination_ip=normalized_ip(destination_ip)
        if destination_ip is not None
        else None,
    )


@lru_cache(maxsize=1600)
def demo_minute(minute):
    rng = random.Random(minute)
    rows = []
    n = int(9 + 5 * math.sin(minute / 14) + rng.random() * 12)
    regions = list(DEMO_REGIONS)
    for i, code in enumerate(rng.choices(regions, weights=DEMO_REGIONS.values(), k=n)):
        # Documentation addresses only, synthesized event-to-region associations.
        seed = regions.index(code) * 29 + rng.randrange(29)
        ip = f"{SAMPLE_IPS[seed // 254]}.{seed % 254 + 1}"
        kind = rng.choices(KINDS, weights=[6, 3, 1])[0]
        protocol = (
            rng.choice(["http", "ssh", "mcp"]) if kind != "auth_attempt" else "ssh"
        )
        rows.append(
            feed_row(
                f"demo-{minute}-{i}",
                minute * 60 + rng.randrange(60),
                ip,
                code,
                protocol,
                kind,
            )
        )
    return rows


def summarize_rows(totals, rows):
    recent = []
    for row in rows:
        stamp = row["time"]
        if not totals.start < stamp <= totals.now:
            continue
        code = totals.add(
            (stamp - totals.start) * BINS / totals.seconds,
            stamp,
            row["peer"],
            row["kind"],
            code=row.get("code"),
        )
        recent.append({**row, "code": code})
    recent.sort(key=lambda x: (x["time"], x["id"]), reverse=True)
    return recent[:FEED]


class Journal:
    """Tail complete JSONL records. Handle rename/truncate and repeated event IDs."""

    def __init__(self, path, tenant):
        self.path, self.tenant = path, tenant
        self.signature, self.pos, self.rows = None, 0, {}
        self.cleanup = 0

    def read(self, now):
        with self.path.open("rb") as f:
            st = os.fstat(f.fileno())
            sig = (st.st_dev, st.st_ino)
            if sig != self.signature or st.st_size < self.pos:
                self.pos = 0
                self.signature = sig
            f.seek(self.pos)
            while True:
                line = f.readline()
                if not line.endswith(b"\n"):
                    break
                self.pos = f.tell()
                try:
                    record = json.loads(line)
                    if (
                        record.get("mode", "wild") != "wild"
                        or record["kind"] not in KINDS
                    ):
                        continue
                    if self.tenant and record.get("tenant_id") != self.tenant:
                        continue
                    stamp = epoch(record.get("received_at") or record["observed_at"])
                    if stamp <= now - 86400 or stamp > now + 300:
                        continue
                    event_id = str(UUID(record["event_id"]))
                    if event_id not in self.rows:
                        self.rows[event_id] = feed_row(
                            event_id,
                            stamp,
                            normalized_ip(record.get("peer_ip")),
                            None,
                            record.get("protocol"),
                            record["kind"],
                            record.get("destination_ip"),
                        )
                except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
                    continue
        if now - self.cleanup >= 60:
            self.rows = {k: v for k, v in self.rows.items() if v["time"] > now - 86400}
            self.cleanup = now
        return self.rows.values()


def postgres_snapshot(totals, dsn, tenant):
    import psycopg

    start = datetime.fromtimestamp(totals.start, timezone.utc)
    stop = datetime.fromtimestamp(totals.now, timezone.utc)
    scope = """ FROM core.event e JOIN core.session s USING (tenant_id, session_id)
                WHERE e.tenant_id=%s AND s.mode='wild' AND e.received_at>%s AND e.received_at<=%s
                  AND e.kind = ANY(%s) """
    args = (tenant, start, stop, list(KINDS))
    with psycopg.connect(
        dsn,
        connect_timeout=4,
        options="-c default_transaction_read_only=on -c statement_timeout=6000",
    ) as con:
        with con.cursor() as cur:
            cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            cur.execute(
                """SELECT floor(extract(epoch FROM (e.received_at - %s::timestamptz)) * %s / %s),
                         e.body->>'peer_ip', e.kind, count(*), max(e.received_at)"""
                + scope
                + " GROUP BY 1,2,3",
                (start, BINS, totals.seconds, *args),
            )
            for bucket, ip, kind, count, latest in cur:
                totals.add(
                    bucket, int(latest.timestamp()), normalized_ip(ip), kind, count
                )
            cur.execute(
                """SELECT e.event_id,e.received_at,e.body->>'peer_ip',e.body->>'protocol',e.kind,
                          e.body->>'destination_ip'"""
                + scope
                + " ORDER BY e.received_at DESC, e.event_id DESC LIMIT %s",
                (*args, FEED),
            )
            return [
                feed_row(
                    i,
                    int(ts.timestamp()),
                    normalized_ip(ip),
                    totals.geo.country(normalized_ip(ip)),
                    p,
                    k,
                    destination_ip,
                )
                for i, ts, ip, p, k, destination_ip in cur
            ]


class Dashboard:
    def __init__(self, runtime=None):
        self.runtime = runtime
        regions = json.loads((BASE / "public/data/regions.json").read_text())
        self.geo = Geo(
            Path(
                os.getenv(
                    "AGENTSHIELD_GEOIP_MMDB", BASE / "data/dbip-country-lite.mmdb"
                )
            ),
            regions,
        )
        self.dsn = os.getenv("AGENTSHIELD_DATABASE_URL")
        self.tenant = os.getenv("AGENTSHIELD_TENANT_ID")
        if self.tenant:
            self.tenant = str(UUID(self.tenant))
        path = os.getenv("AGENTSHIELD_EVENT_FILE")
        if self.dsn and (path or not self.tenant):
            raise ValueError("数据库模式必须指定单一租户，且不能同时指定事件文件")
        self.journal = Journal(Path(path), self.tenant) if path else None
        self.configured = bool(self.dsn or self.journal or self.runtime)
        raw_ip = os.getenv("AGENTSHIELD_NODE_IP")
        self.node_ip = normalized_ip(raw_ip)
        if raw_ip and not self.node_ip:
            raise ValueError("AGENTSHIELD_NODE_IP 必须为有效的 IPv4 或 IPv6 地址")
        self.node_name = os.getenv("AGENTSHIELD_NODE_NAME", "蜜罐节点")
        self.node = None
        if os.getenv("AGENTSHIELD_NODE_LOCATION"):
            lon, lat = map(float, os.environ["AGENTSHIELD_NODE_LOCATION"].split(","))
            if not (-180 <= lon <= 180 and -90 <= lat <= 90):
                raise ValueError("蜜罐坐标超出范围")
            self.node = dict(
                name=self.node_name,
                lon=lon,
                lat=lat,
                ip=self.node_ip,
                precision="configured",
            )
        elif self.node_ip:
            self.node = self.target_location(self.node_ip)
        self.lock, self.cache = threading.Lock(), {}

    def target_location(self, ip):
        if self.node and ip == self.node_ip:
            return self.node
        region = self.geo.regions.get(self.geo.country(ip))
        if region:
            return dict(
                name=self.node_name if ip == self.node_ip else "蜜罐节点",
                ip=ip,
                lon=region["lon"],
                lat=region["lat"],
                precision="country",
            )
        return None

    def attach_targets(self, snapshot):
        """Associate each observed pair with its own endpoint before any visual grouping."""
        demo = snapshot["mode"] == "demo"
        default_ip = DEMO_NODE["ip"] if demo else self.node_ip
        node = snapshot["node"]
        targets = {node["ip"]: node} if node and node.get("ip") else {}
        for row in snapshot["recent"]:
            if row["destination_ip"] is None:
                ip = default_ip
                source = "demo" if demo else "configured"
            else:
                ip = row["destination_ip"]
                source = "event"
            row["destination_ip"] = ip or None
            row["destination_source"] = source if ip else None
            if ip and ip not in targets:
                location = self.target_location(ip)
                if location:
                    targets[ip] = location
        snapshot["targets"] = targets

    def snapshot(self, mode, window):
        with self.lock:
            now = time.time()
            key = (mode, window)
            prev = self.cache.get(key)
            if prev and 0 <= now - prev["time"] < 3:
                return prev
            totals = Totals(now, WINDOWS[window], self.geo)
            if mode == "demo":
                rows = (
                    r
                    for m in range(int(totals.start // 60), int(now // 60) + 1)
                    for r in demo_minute(m)
                )
                recent = summarize_rows(totals, rows)
                data = totals.snapshot(
                    mode,
                    True,
                    recent,
                    DEMO_NODE,
                )
            else:
                if self.dsn:
                    recent = postgres_snapshot(totals, self.dsn, self.tenant)
                elif self.journal:
                    recent = summarize_rows(totals, self.journal.read(now))
                elif self.runtime:
                    recent = summarize_rows(
                        totals, self.runtime.events_for_map(totals.start)
                    )
                else:
                    recent = []
                data = totals.snapshot(mode, self.configured, recent, self.node)
            self.attach_targets(data)
            self.cache[key] = data
            return data


class Handler(BaseHTTPRequestHandler):
    def setup(self):
        super().setup()
        self.connection.settimeout(8)

    def address_string(self):
        return "local"

    def log_message(self, fmt, *args):
        if args and str(args[0]).startswith("GET /api/attack-map"):
            return
        super().log_message(fmt, *args)

    def reply(self, code, content, mime, published=False):
        self.send_response(code)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(content)))
        self.send_header(
            "Cache-Control",
            "no-store" if "json" in mime or "html" in mime else "no-cache",
        )
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header(
            "Content-Security-Policy",
            (
                "default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
                if published
                else "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; frame-ancestors 'none'"
            ),
        )
        self.end_headers()
        try:
            self.wfile.write(content)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def json(self, code, data):
        self.reply(
            code,
            json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode(),
            "application/json; charset=utf-8",
        )

    def do_GET(self):
        # Bind exclusively to loopback and reject cross-origin browser hostnames.
        if self.headers.get("Host", "").split(":")[0].lower() not in (
            "localhost",
            "127.0.0.1",
        ):
            return self.json(403, {"error": "仅支持本机管理入口"})
        url = urlsplit(self.path)
        try:
            if url.path == "/healthz":
                if hasattr(self.server, "expected_go") and not all(
                    name in getattr(self.server, "children", {})
                    and self.server.children[name].poll() is None
                    for name in self.server.expected_go
                ):
                    return self.json(503, {"status": "starting"})
                with closing(self.server.runtime.connect()) as db:
                    db.execute("SELECT 1").fetchone()
                return self.json(
                    200,
                    dict(
                        status="ready",
                        product="FUJING",
                        instance_id=os.getenv("FUJING_INSTANCE_ID"),
                        pid=os.getpid(),
                        components={
                            n: p.pid
                            for n, p in getattr(self.server, "children", {}).items()
                            if p.poll() is None
                        },
                    ),
                )
            if url.path == "/api/operations":
                return self.json(
                    200,
                    dict(
                        **self.server.runtime.health(),
                        token=self.server.editor_token,
                        public_base=self.server.public_base,
                        models=[
                            dict(
                                id="fingerprint-rules-v1",
                                status="untrained",
                                framework_classifier=False,
                            )
                        ],
                        runs=self.server.lab.runtime.runs(),
                    ),
                )
            if url.path == "/api/v1/sessions":
                params = parse_qs(url.query)
                before = float(params["before"][0]) if "before" in params else None
                return self.json(
                    200,
                    self.server.runtime.sessions(
                        params.get("mode", ["wild"])[0], before
                    ),
                )
            match = re.fullmatch(r"/api/v1/sessions/([0-9a-f-]{36})", url.path)
            if match:
                return self.json(200, self.server.runtime.detail(match[1]))
            match = re.fullmatch(r"/api/v1/evidence/([0-9a-f-]{36})", url.path)
            if match:
                return self.json(200, self.server.runtime.evidence(match[1]))
            match = re.fullmatch(r"/api/v1/sessions/([0-9a-f-]{36})/timeline", url.path)
            if match:
                after = int(parse_qs(url.query).get("after", ["0"])[0])
                return self.json(200, self.server.runtime.timeline(match[1], after))
            if url.path == "/api/v1/settings/lab":
                return self.json(200, self.server.runtime.lab_setting())
            if url.path == "/api/v1/lab/runs":
                return self.json(200, dict(items=self.server.runtime.runs()))
            if url.path == "/api/pages":
                return self.json(
                    200,
                    dict(
                        pages=self.server.pages.listing(),
                        token=self.server.editor_token,
                        public_base=self.server.public_base,
                        catalog=CATALOG,
                        labels=sorted(LABELS),
                        model_ready=scene_author.configured(),
                    ),
                )
            match = PAGE_ROUTE.fullmatch(url.path)
            if match and match[2] == "history":
                return self.json(200, {"versions": self.server.pages.history(match[1])})
            if match and not match[2]:
                return self.json(200, self.server.pages.get(match[1]))
        except PageError as exc:
            return self.json(exc.status, {"error": str(exc)})
        except (ValueError, TypeError):
            return self.json(400, {"error": "无效查询参数"})
        except sqlite3.Error:
            return self.json(503, {"error": "存储暂时不可用"})
        if url.path == "/api/attack-map/config":
            return self.json(200, {"live_configured": self.server.dashboard.configured})
        if url.path == "/api/attack-map":
            args = parse_qs(url.query)
            mode, window = args.get("mode", ["live"])[0], args.get("window", ["1h"])[0]
            if mode not in ("live", "demo") or window not in WINDOWS:
                return self.json(400, {"error": "不支持的数据源或时间范围"})
            try:
                return self.json(200, self.server.dashboard.snapshot(mode, window))
            except Exception as exc:
                print("读取观测源失败:", type(exc).__name__, flush=True)
                return self.json(503, {"error": "观测源暂时不可用"})
        root = BASE / "dist"
        file = (
            root
            / (
                "index.html"
                if url.path in ("/pages", "/pages/", "/console", "/console/")
                else url.path.lstrip("/") or "index.html"
            )
        ).resolve()
        if not file.is_relative_to(root) or not file.is_file():
            return self.json(404, {"error": "页面不存在"})
        self.reply(
            200,
            file.read_bytes(),
            mimetypes.guess_type(file.name)[0] or "application/octet-stream",
        )

    def do_PUT(self):
        if urlsplit(self.path).path != "/api/v1/settings/lab":
            return self.json(404, {"error": "接口不存在"})
        self.do_POST()

    def do_POST(self):
        host = self.headers.get("Host", "")
        if host.split(":")[0].lower() not in ("localhost", "127.0.0.1"):
            return self.json(403, {"error": "仅支持本机管理入口"})
        origin = self.headers.get("Origin")
        if (origin and origin != f"http://{host}") or not secrets.compare_digest(
            self.headers.get("X-AgentShield-Editor", "").encode(),
            self.server.editor_token.encode(),
        ):
            return self.json(403, {"error": "编辑凭证失效，请刷新管理页"})
        if self.headers.get_content_type() != "application/json":
            return self.json(415, {"error": "需要 JSON 请求"})
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 450000:
                raise PageError("请求体为空或超出大小限制", 413)
            body = json.loads(self.rfile.read(length))
            if not isinstance(body, dict):
                raise PageError("请求体须为对象")
            path = urlsplit(self.path).path
            if path == "/api/v1/settings/lab":
                return self.json(200, self.server.lab.set_enabled(body))
            if path == "/api/v1/lab/runs":
                return self.json(201, self.server.lab.start(body))
            if path == "/api/v1/policies/evaluate":
                return self.json(
                    200, self.server.runtime.evaluate(body.get("session_id"))
                )
            match = re.fullmatch(r"/api/v1/decisions/([0-9a-f-]{36})/apply", path)
            if match:
                return self.json(200, self.server.runtime.apply(match[1]))
            match = re.fullmatch(r"/api/v1/actions/([0-9a-f-]{36})/revoke", path)
            if match:
                return self.json(200, self.server.runtime.revoke(match[1]))
            if path == "/api/pages/generate":
                return self.json(200, scene_author.generate(body))
            if path == "/api/pages/preview":
                _, scenario, source = draft_fields(body)
                return self.json(200, {"html": render_page(source, scenario)})
            if path == "/api/pages":
                return self.json(201, self.server.pages.write(None, "create", body))
            match = PAGE_ROUTE.fullmatch(path)
            if match and match[2]:
                return self.json(200, self.server.pages.write(match[1], match[2], body))
            raise PageError("页面接口不存在", 404)
        except PageError as exc:
            return self.json(exc.status, {"error": str(exc)})
        except (ValueError, UnicodeError, RecursionError):
            return self.json(400, {"error": "无效请求或模板"})
        except sqlite3.Error:
            return self.json(503, {"error": "页面存储暂时不可用"})


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8768)
    parser.add_argument("--site-port", type=int)
    parser.add_argument("--site-host", default="127.0.0.1")
    args = parser.parse_args()
    port = args.port
    services = Services(BASE.parent)
    server, app_socket = services.listen_private("app", Handler)
    bridge, edge_socket = services.listen_private("edge", EdgeBridge)
    tenant = os.getenv("AGENTSHIELD_TENANT_ID", "local")
    if tenant != "local":
        tenant = str(UUID(tenant))
    state_dir = Path(os.getenv("FUJING_DATA_DIR", BASE / ".local"))
    server.runtime = Runtime(
        state_dir / f"runtime-{tenant}.sqlite3",
        pg_delivery=bool(os.getenv("FUJING_PG_SINK_DSN")),
    )
    server.lab = Lab(server.runtime)
    server.dashboard = Dashboard(server.runtime)
    server.pages = PageStore(
        Path(os.getenv("AGENTSHIELD_PAGES_DIR", BASE / ".local"))
        / f"pages-{tenant}.sqlite3"
    )
    server.expected_go = ["fujing-edge", "fujing-api"] + (
        ["fujing-sync"] if server.runtime.pg_delivery else []
    )
    server.editor_token = secrets.token_urlsafe(32)
    bridge.runtime = server.runtime
    bridge.lab = server.lab
    bridge.pages = server.pages
    site_port = args.site_port if args.site_port is not None else port + 1
    public_host = "127.0.0.1" if args.site_host == "0.0.0.0" else args.site_host
    server.public_base = f"http://{public_host}:{site_port}"
    server.lab.base = server.public_base

    def shutdown(*_):
        services.stopping.set()

    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)
    try:
        services.start_private()
        services.listen_go(
            "fujing-edge",
            (args.site_host, site_port),
            {"FUJING_EDGE_SOCKET": edge_socket},
        )
        services.listen_go(
            "fujing-api",
            ("127.0.0.1", port),
            {
                "FUJING_APP_SOCKET": app_socket,
                "FUJING_EDGE_SOCKET": edge_socket,
                "FUJING_INGEST_TOKEN": os.getenv("FUJING_INGEST_TOKEN", ""),
                "FUJING_SINK_ENABLED": "1" if server.runtime.pg_delivery else "0",
                "FUJING_READ_DB": str(server.runtime.path.resolve()),
            },
        )
        if server.runtime.pg_delivery:
            with closing(server.runtime.connect()) as db:
                sensor = db.execute(
                    "SELECT sensor_id FROM edge_health WHERE slot=1"
                ).fetchone()[0]
            namespace = str(
                UUID(
                    os.getenv(
                        "FUJING_PG_NAMESPACE", sensor if tenant == "local" else tenant
                    )
                )
            )
            services.spawn(
                "fujing-sync",
                dict(
                    FUJING_PG_SINK_DSN=os.environ["FUJING_PG_SINK_DSN"],
                    FUJING_READ_DB=str(server.runtime.path.resolve()),
                    FUJING_PG_NAMESPACE=namespace,
                ),
            )
        server.children = services.children
        print(
            f"伏镜 Go API 127.0.0.1:{port} · Go edge {args.site_host}:{site_port}",
            flush=True,
        )
        services.wait()
    finally:
        server.lab.close()
        services.close()
