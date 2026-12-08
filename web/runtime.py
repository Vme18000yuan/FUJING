"""Single-node capture, evidence, session analysis and lab admission."""

from contextlib import closing
from collections import Counter
from datetime import datetime
import hashlib
import hmac
import json
import re
import secrets
import sqlite3
import time
from pathlib import Path
from statistics import median
from uuid import uuid4
from page_store import PageError


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def digest(value):
    return hashlib.sha256(encode(value).encode()).hexdigest()


class Runtime:
    def __init__(self, path: Path, pg_delivery=False):
        self.pg_delivery = pg_delivery
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        with closing(self.connect()) as db:
            db.executescript("""
            PRAGMA journal_mode=WAL;
            CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY,value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS edge_health(slot INTEGER PRIMARY KEY CHECK(slot=1),sensor_id TEXT NOT NULL,last_seen REAL);
            CREATE TABLE IF NOT EXISTS sessions(id TEXT PRIMARY KEY,mode TEXT NOT NULL,run_id TEXT,
              peer TEXT NOT NULL,ua TEXT NOT NULL,created REAL NOT NULL,last REAL NOT NULL,token TEXT UNIQUE NOT NULL);
            CREATE TABLE IF NOT EXISTS events(id TEXT PRIMARY KEY,session_id TEXT NOT NULL REFERENCES sessions(id),
              seq INTEGER NOT NULL,at REAL NOT NULL,kind TEXT NOT NULL,action TEXT NOT NULL,status INTEGER NOT NULL,
              document TEXT NOT NULL,hash TEXT NOT NULL,UNIQUE(session_id,seq));
            CREATE TABLE IF NOT EXISTS pg_delivery(event_id TEXT PRIMARY KEY REFERENCES events(id),queued REAL NOT NULL,delivered REAL);
            CREATE INDEX IF NOT EXISTS pg_pending ON pg_delivery(queued) WHERE delivered IS NULL;
            CREATE INDEX IF NOT EXISTS events_time ON events(at);
            CREATE INDEX IF NOT EXISTS sessions_time ON sessions(last);
            CREATE TABLE IF NOT EXISTS imported_sessions(id TEXT PRIMARY KEY REFERENCES sessions(id));
            CREATE TABLE IF NOT EXISTS imported_events(id TEXT PRIMARY KEY REFERENCES events(id),request_hash TEXT NOT NULL,token TEXT,observed REAL NOT NULL);
            CREATE INDEX IF NOT EXISTS imported_token ON imported_events(token) WHERE token IS NOT NULL;
            CREATE TABLE IF NOT EXISTS links(source TEXT NOT NULL REFERENCES sessions(id),target TEXT NOT NULL REFERENCES sessions(id),
              token TEXT NOT NULL,issue_event TEXT NOT NULL,hit_event TEXT NOT NULL,PRIMARY KEY(source,target,token));
            CREATE TABLE IF NOT EXISTS decisions(id TEXT PRIMARY KEY,session_id TEXT NOT NULL REFERENCES sessions(id),
              kind TEXT NOT NULL,ttl INTEGER NOT NULL,evidence TEXT NOT NULL,created REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS actions(id TEXT PRIMARY KEY,decision_id TEXT UNIQUE NOT NULL REFERENCES decisions(id),
              session_id TEXT NOT NULL,kind TEXT NOT NULL,state TEXT NOT NULL,created REAL NOT NULL,expires REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS rate_state(session_id TEXT PRIMARY KEY REFERENCES sessions(id),
              tokens REAL NOT NULL,at REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS run_samples(id TEXT PRIMARY KEY,run_id TEXT NOT NULL,phase TEXT NOT NULL,document TEXT NOT NULL,
              UNIQUE(run_id,phase));
            CREATE TABLE IF NOT EXISTS audit(id INTEGER PRIMARY KEY AUTOINCREMENT,at REAL NOT NULL,operation TEXT NOT NULL,details TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS runs(id TEXT PRIMARY KEY,idem TEXT UNIQUE NOT NULL,revision INTEGER NOT NULL,
              status TEXT NOT NULL,created REAL NOT NULL,finished REAL,result TEXT);
            """)
            db.execute(
                "INSERT OR IGNORE INTO edge_health VALUES(1,?,NULL)", (str(uuid4()),)
            )
            db.execute(
                "INSERT OR IGNORE INTO settings VALUES('secret',?)",
                (secrets.token_hex(32),),
            )
            db.execute(
                "INSERT OR IGNORE INTO settings VALUES('lab',?)",
                (encode(dict(enabled=False, revision=0, cleanup="idle")),),
            )
            with db:
                db.execute(
                    "UPDATE runs SET status='failed',finished=?,result=? WHERE status IN ('running','queued','stopping')",
                    (time.time(), encode(dict(error="service_restarted"))),
                )
                cfg = json.loads(
                    db.execute("SELECT value FROM settings WHERE key='lab'").fetchone()[
                        0
                    ]
                )
                cfg["cleanup"] = "idle"
                db.execute(
                    "UPDATE settings SET value=? WHERE key='lab'", (encode(cfg),)
                )
            self.secret = (
                db.execute("SELECT value FROM settings WHERE key='secret'")
                .fetchone()[0]
                .encode()
            )

    def connect(self):
        db = sqlite3.connect(self.path, timeout=8)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        return db

    def signature(self, sid):
        return hmac.new(self.secret, sid.encode(), hashlib.sha256).hexdigest()

    def session(self, cookie, peer, ua, run=None):
        now = time.time()
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            mode = "lab_observation" if run else "wild"
            if run:
                self._admit(db, run)
            sid = (cookie or "").split(".")[0]
            valid = bool(
                cookie and hmac.compare_digest(cookie, f"{sid}.{self.signature(sid)}")
            )
            row = (
                db.execute("SELECT * FROM sessions WHERE id=?", (sid,)).fetchone()
                if valid
                else None
            )
            if row and (
                row["mode"] != mode or row["run_id"] != run or row["last"] < now - 1800
            ):
                row = None
            if row is None:
                sid = str(uuid4())
                db.execute(
                    "INSERT INTO sessions VALUES(?,?,?,?,?,?,?,?)",
                    (
                        sid,
                        mode,
                        run,
                        peer,
                        ua[:512],
                        now,
                        now,
                        secrets.token_urlsafe(24),
                    ),
                )
                row = db.execute("SELECT * FROM sessions WHERE id=?", (sid,)).fetchone()
            db.execute("UPDATE sessions SET last=? WHERE id=?", (now, sid))
            return dict(row), f"{sid}.{self.signature(sid)}"

    def _admit(self, db, run):
        cfg = json.loads(
            db.execute("SELECT value FROM settings WHERE key='lab'").fetchone()[0]
        )
        row = db.execute("SELECT * FROM runs WHERE id=?", (run,)).fetchone()
        if (
            not cfg["enabled"]
            or not row
            or row["revision"] != cfg["revision"]
            or row["status"] != "running"
        ):
            raise PageError("LAB_DISABLED", 403)

    def capture(
        self,
        session,
        kind,
        status,
        method,
        path,
        destination,
        body_hash,
        body_size,
        token=None,
    ):
        now = time.time()
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if session["run_id"]:
                self._admit(db, session["run_id"])
            seq = db.execute(
                "SELECT COALESCE(max(seq),0)+1 FROM events WHERE session_id=?",
                (session["id"],),
            ).fetchone()[0]
            action = {
                "auth_attempt": "AUTH_ATTEMPT",
                "policy_denied": "TEST",
                "token_seen": "DECOY_ACCESS",
                "token_issued": "DISCOVER",
                "request_failed": "ERROR",
            }.get(kind, "INSPECT")
            eid = str(uuid4())
            event = dict(
                id=eid,
                session_id=session["id"],
                seq=seq,
                time=now,
                mode=session["mode"],
                peer=session["peer"],
                destination_ip=destination,
                protocol="mcp" if path == "/mcp" else "http",
                kind=kind,
                action=action,
                status=status,
                method=method,
                path=path[:2048],
                user_agent=session["ua"],
                body_sha256=body_hash,
                body_bytes=body_size,
                token_ref=token,
            )
            db.execute(
                "INSERT INTO events VALUES(?,?,?,?,?,?,?,?,?)",
                (
                    eid,
                    session["id"],
                    seq,
                    now,
                    kind,
                    action,
                    status,
                    encode(event),
                    digest(event),
                ),
            )
            if self.pg_delivery and session["mode"] == "wild":
                db.execute(
                    "INSERT INTO pg_delivery(event_id,queued) VALUES(?,?)", (eid, now)
                )
            if kind == "token_seen" and token:
                issued = db.execute(
                    """SELECT e.id,e.session_id FROM events e JOIN sessions s ON e.session_id=s.id
                   WHERE s.token=? AND s.mode=? AND e.kind='token_issued' AND json_extract(e.document,'$.path')!='/docs' AND e.at>? ORDER BY e.seq LIMIT 1""",
                    (token, session["mode"], now - 86400),
                ).fetchone()
                if issued and issued["session_id"] != session["id"]:
                    db.execute(
                        "INSERT OR IGNORE INTO links VALUES(?,?,?,?,?)",
                        (issued["session_id"], session["id"], token, issued["id"], eid),
                    )
            return event

    def import_observation(self, p):
        sid, eid, seq = p["session_id"], p["event_id"], p["seq"]
        stamp = datetime.fromisoformat(
            p["observed_at"].replace("Z", "+00:00")
        ).timestamp()
        received = time.time()
        request_hash = digest(p)
        token = p.get("token_ref")
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            old = db.execute(
                "SELECT request_hash FROM imported_events WHERE id=?", (eid,)
            ).fetchone()
            if old:
                if old[0] != request_hash:
                    raise PageError("event conflict", 409)
                return dict(event_id=eid, replayed=True)
            if db.execute(
                "SELECT 1 FROM events WHERE id=? OR (session_id=? AND seq=?)",
                (eid, sid, seq),
            ).fetchone():
                raise PageError("event or sequence conflict", 409)
            if not db.execute(
                "SELECT 1 FROM imported_sessions WHERE id=?", (sid,)
            ).fetchone():
                if db.execute("SELECT 1 FROM sessions WHERE id=?", (sid,)).fetchone():
                    raise PageError("source conflict", 409)
                db.execute(
                    "INSERT INTO sessions VALUES(?,'wild',NULL,?,'',?,?,?)",
                    (sid, p.get("peer_ip", ""), received, received, "import:" + sid),
                )
                db.execute("INSERT INTO imported_sessions VALUES(?)", (sid,))
            db.execute("UPDATE sessions SET last=? WHERE id=?", (received, sid))
            kind = p["kind"]
            action = {
                "auth_attempt": "AUTH_ATTEMPT",
                "policy_denied": "TEST",
                "token_seen": "DECOY_ACCESS",
                "token_issued": "DISCOVER",
                "request_failed": "ERROR",
                "session_end": "END",
            }.get(kind, "INSPECT")
            # Imported telemetry has no HTTP result or method. Preserve that uncertainty.
            doc = dict(
                id=eid,
                session_id=sid,
                seq=seq,
                time=received,
                observed_at=p["observed_at"],
                mode="wild",
                peer=p.get("peer_ip", ""),
                destination_ip=p.get("destination_ip"),
                protocol=p["protocol"],
                kind=kind,
                action=action,
                status=0,
                method="—",
                path=p.get("resource_class", "—"),
                token_ref=token,
                tls_fingerprint=p.get("tls_fingerprint"),
                source="local_sensor",
            )
            db.execute(
                "INSERT INTO events VALUES(?,?,?,?,?,?,?,?,?)",
                (eid, sid, seq, received, kind, action, 0, encode(doc), digest(doc)),
            )
            db.execute(
                "INSERT INTO imported_events VALUES(?,?,?,?)",
                (eid, request_hash, token, stamp),
            )
            if token:
                if (
                    kind == "token_issued"
                    and db.execute(
                        """SELECT 1 FROM imported_events i JOIN events e ON e.id=i.id WHERE i.token=? AND e.kind='token_issued' AND e.session_id<>?""",
                        (token, sid),
                    ).fetchone()
                ):
                    raise PageError("issuer conflict", 409)
                db.execute(
                    """INSERT OR IGNORE INTO links SELECT a.session_id,b.session_id,i.token,a.id,b.id
                   FROM imported_events i JOIN events a ON a.id=i.id
                   JOIN imported_events j ON j.token=i.token JOIN events b ON b.id=j.id
                   WHERE i.token=? AND a.kind='token_issued' AND b.kind='token_seen' AND a.session_id<>b.session_id
                   AND j.observed>=i.observed AND j.observed<i.observed+86400 ORDER BY i.observed,j.observed""",
                    (token,),
                )
            if self.pg_delivery:
                db.execute(
                    "INSERT INTO pg_delivery(event_id,queued) VALUES(?,?)",
                    (eid, received),
                )
            return dict(event_id=eid, replayed=False)

    def token_owner(self, token, mode):
        with closing(self.connect()) as db:
            row = db.execute(
                "SELECT id FROM sessions WHERE token=? AND mode=? AND created>?",
                (token, mode, time.time() - 86400),
            ).fetchone()
            return row["id"] if row else None

    def events_for_map(self, start):
        with closing(self.connect()) as db:
            rows = db.execute(
                """SELECT e.document FROM events e JOIN sessions s ON s.id=e.session_id
                WHERE e.at>? AND s.mode='wild' AND e.kind IN ('auth_attempt','policy_denied','token_seen') ORDER BY e.at""",
                (start,),
            ).fetchall()
        return [json.loads(r[0]) for r in rows]

    def sessions(self, mode="wild", before=None):
        if mode not in ("wild", "lab_observation"):
            raise PageError("未知观测模式")
        with closing(self.connect()) as db:
            rows = db.execute(
                """SELECT s.*, (SELECT count(*) FROM events e WHERE e.session_id=s.id) event_count
              FROM sessions s WHERE s.mode=? AND s.created<? ORDER BY s.created DESC LIMIT 101""",
                (mode, before or time.time() + 1),
            ).fetchall()
            return dict(
                items=[
                    {
                        k: r[k]
                        for k in (
                            "id",
                            "mode",
                            "run_id",
                            "peer",
                            "ua",
                            "created",
                            "last",
                            "event_count",
                        )
                    }
                    for r in rows[:100]
                ],
                next_before=rows[99]["created"] if len(rows) > 100 else None,
            )

    def detail(self, sid):
        with closing(self.connect()) as db:
            session = db.execute("SELECT * FROM sessions WHERE id=?", (sid,)).fetchone()
            if not session:
                raise PageError("会话不存在", 404)
            rows = db.execute(
                "SELECT * FROM events WHERE session_id=? ORDER BY seq DESC LIMIT 201",
                (sid,),
            ).fetchall()[::-1]
            truncated = len(rows) > 200
            rows = rows[-200:]
            events = [
                dict(
                    json.loads(r["document"]),
                    sha256=r["hash"],
                    hash_valid=digest(json.loads(r["document"])) == r["hash"],
                )
                for r in rows
            ]
            links = [
                dict(r)
                for r in db.execute(
                    """SELECT l.*, CASE WHEN json_extract(e.document,'$.path')='/docs' THEN 'needs_review' ELSE 'candidate' END AS review_status
                    FROM links l JOIN events e ON e.id=l.issue_event WHERE source=? OR target=?""",
                    (sid, sid),
                )
            ]
            actions = [
                dict(r)
                for r in db.execute(
                    "SELECT * FROM actions WHERE session_id=? ORDER BY created DESC",
                    (sid,),
                )
            ]
        for a in actions:
            if a["state"] == "active" and a["expires"] <= time.time():
                a["state"] = "expired"
        gaps = [
            max(0, events[i]["time"] - events[i - 1]["time"])
            for i in range(1, len(events))
        ]
        errors = sum(e["status"] >= 400 for e in events)
        retries = sum(
            events[i]["path"] == events[i - 1]["path"]
            and events[i - 1]["status"] >= 400
            for i in range(1, len(events))
        )
        features = {
            "http_user_agent": session["ua"],
            "transport": ",".join(sorted({e["protocol"] for e in events})) or "unknown",
            "tls_fingerprints": sorted(
                {e["tls_fingerprint"] for e in events if e.get("tls_fingerprint")}
            ),
            "client_family": "unknown",
        }
        for family, pattern in [
            ("curl", r"^curl/"),
            ("python", r"^(python-|Python-)"),
            ("browser", r"^Mozilla/"),
            ("fixture", r"^FUJING-Fixture/"),
        ]:
            if re.search(pattern, session["ua"]):
                features["client_family"] = family
                break
        return dict(
            session={
                k: session[k]
                for k in ("id", "mode", "peer", "ua", "created", "last", "run_id")
            },
            fingerprint=dict(
                features=features,
                sha256=digest(features),
                framework=None,
                confidence=None,
                model_status="untrained",
            ),
            behavior=dict(
                event_count=len(events),
                error_count=errors,
                retries=retries,
                median_interval=round(median(gaps), 3) if gaps else None,
                transitions=dict(
                    Counter(
                        f"{a['action']} → {b['action']}"
                        for a, b in zip(events, events[1:])
                    )
                ),
            ),
            events=events,
            links=links,
            actions=actions,
            truncated=truncated,
        )

    def evidence(self, eid):
        with closing(self.connect()) as db:
            row = db.execute(
                "SELECT document,hash FROM events WHERE id=?", (eid,)
            ).fetchone()
            if not row:
                raise PageError("证据不存在", 404)
            doc = json.loads(row["document"])
            return dict(
                event=doc,
                sha256=row["hash"],
                hash_valid=digest(doc) == row["hash"],
                algorithm="sha256/canonical-json-v1",
            )

    def timeline(self, sid, after):
        if type(after) is not int or after < 0:
            raise PageError("无效序号")
        with closing(self.connect()) as db:
            if not db.execute("SELECT 1 FROM sessions WHERE id=?", (sid,)).fetchone():
                raise PageError("会话不存在", 404)
            rows = db.execute(
                "SELECT * FROM events WHERE session_id=? AND seq>? ORDER BY seq LIMIT 101",
                (sid, after),
            ).fetchall()
            return dict(
                items=[
                    dict(event=json.loads(r["document"]), sha256=r["hash"])
                    for r in rows[:100]
                ],
                next_after=rows[99]["seq"] if len(rows) > 100 else None,
            )

    def evaluate(self, sid):
        with closing(self.connect()) as db, db:
            if not db.execute("SELECT 1 FROM sessions WHERE id=?", (sid,)).fetchone():
                raise PageError("会话不存在", 404)
            evidence = [
                r[0]
                for r in db.execute(
                    "SELECT id FROM events WHERE session_id=? AND kind='policy_denied' AND status=403 AND at>?",
                    (sid, time.time() - 60),
                )
            ]
            count = len(evidence)
            kind, ttl = (
                ("isolate_session", 300)
                if count >= 6
                else ("rate_limit_session", 120)
                if count >= 3
                else ("observe", 0)
            )
            did = str(uuid4())
            created = time.time()
            db.execute(
                "INSERT INTO decisions VALUES(?,?,?,?,?,?)",
                (did, sid, kind, ttl, encode(evidence), created),
            )
            return dict(
                id=did,
                session_id=sid,
                kind=kind,
                ttl=ttl,
                evidence=evidence,
                valid_until=created + 60,
                policy_version="session-policy-v1",
            )

    def apply(self, did):
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            old = db.execute(
                "SELECT * FROM actions WHERE decision_id=?", (did,)
            ).fetchone()
            if old:
                return dict(old)
            d = db.execute("SELECT * FROM decisions WHERE id=?", (did,)).fetchone()
            if not d:
                raise PageError("决策不存在", 404)
            needed = 6 if d["kind"] == "isolate_session" else 3
            count = db.execute(
                "SELECT count(*) FROM events WHERE session_id=? AND kind='policy_denied' AND status=403 AND at>?",
                (d["session_id"], time.time() - 60),
            ).fetchone()[0]
            if (
                d["kind"] == "observe"
                or time.time() - d["created"] > 60
                or count < needed
            ):
                raise PageError("决策已失效或仅为观察", 409)
            aid = str(uuid4())
            now = time.time()
            db.execute(
                "INSERT INTO actions VALUES(?,?,?,?,?,?,?)",
                (aid, did, d["session_id"], d["kind"], "active", now, now + d["ttl"]),
            )
            self.audit(db, "action.apply", dict(action_id=aid, decision_id=did))
            return dict(
                db.execute("SELECT * FROM actions WHERE id=?", (aid,)).fetchone()
            )

    def revoke(self, aid):
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM actions WHERE id=?", (aid,)).fetchone()
            if not row:
                raise PageError("动作不存在", 404)
            if row["state"] == "active":
                db.execute("UPDATE actions SET state='revoked' WHERE id=?", (aid,))
                self.audit(db, "action.revoke", dict(action_id=aid))
            return dict(
                db.execute("SELECT * FROM actions WHERE id=?", (aid,)).fetchone()
            )

    def enforced_status(self, sid):
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            now = time.time()
            kinds = {
                r[0]
                for r in db.execute(
                    "SELECT kind FROM actions WHERE session_id=? AND state='active' AND expires>?",
                    (sid, now),
                )
            }
            if "isolate_session" in kinds:
                return 403
            if "rate_limit_session" in kinds:
                row = db.execute(
                    "SELECT * FROM rate_state WHERE session_id=?", (sid,)
                ).fetchone()
                tokens = min(2, row["tokens"] + max(0, now - row["at"])) if row else 2
                allowed = tokens >= 1
                db.execute(
                    "INSERT INTO rate_state VALUES(?,?,?) ON CONFLICT(session_id) DO UPDATE SET tokens=excluded.tokens,at=excluded.at",
                    (sid, tokens - 1 if allowed else tokens, now),
                )
                if not allowed:
                    return 429
            else:
                db.execute("DELETE FROM rate_state WHERE session_id=?", (sid,))
        return None

    def audit(self, db, operation, details):
        db.execute(
            "INSERT INTO audit(at,operation,details) VALUES(?,?,?)",
            (time.time(), operation, encode(details)),
        )

    def lab_setting(self):
        with closing(self.connect()) as db:
            return json.loads(
                db.execute("SELECT value FROM settings WHERE key='lab'").fetchone()[0]
            )

    def set_lab(self, enabled, revision):
        if type(enabled) is not bool or type(revision) is not int:
            raise PageError("无效设置")
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            cfg = json.loads(
                db.execute("SELECT value FROM settings WHERE key='lab'").fetchone()[0]
            )
            if cfg["revision"] != revision:
                raise PageError("STALE_REVISION", 409)
            if enabled and cfg["cleanup"] == "draining":
                raise PageError("LAB_DRAINING", 409)
            if cfg["enabled"] != enabled:
                cfg.update(enabled=enabled, revision=revision + 1)
                if not enabled:
                    db.execute(
                        "UPDATE runs SET status='stopping' WHERE status IN ('queued','running')"
                    )
                    cfg["cleanup"] = (
                        "draining"
                        if db.execute(
                            "SELECT 1 FROM runs WHERE status='stopping'"
                        ).fetchone()
                        else "idle"
                    )
                db.execute(
                    "UPDATE settings SET value=? WHERE key='lab'", (encode(cfg),)
                )
                self.audit(db, "lab.setting", cfg)
            return cfg

    def create_run(self, idem):
        try:
            idem = str(__import__("uuid").UUID(idem))
        except (ValueError, TypeError, AttributeError):
            raise PageError("需要 UUID 幂等键")
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            cfg = json.loads(
                db.execute("SELECT value FROM settings WHERE key='lab'").fetchone()[0]
            )
            if not cfg["enabled"]:
                raise PageError("LAB_DISABLED", 403)
            row = db.execute("SELECT * FROM runs WHERE idem=?", (idem,)).fetchone()
            if row:
                return dict(row), False
            if db.execute(
                "SELECT 1 FROM runs WHERE status IN ('running','queued','stopping')"
            ).fetchone():
                raise PageError("已有实验运行中", 409)
            rid = str(uuid4())
            db.execute(
                "INSERT INTO runs(id,idem,revision,status,created) VALUES(?,?,?,'running',?)",
                (rid, idem, cfg["revision"], time.time()),
            )
            self.audit(db, "lab.start", dict(run_id=rid, adapter="fixture"))
            return dict(
                db.execute("SELECT * FROM runs WHERE id=?", (rid,)).fetchone()
            ), True

    def store_sample(self, rid, phase, data):
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            self._admit(db, rid)
            eid = str(uuid4())
            db.execute(
                "INSERT OR IGNORE INTO run_samples VALUES(?,?,?,?)",
                (eid, rid, phase, encode(dict(data, event_id=eid, phase=phase))),
            )

    def run_samples(self, rid):
        with closing(self.connect()) as db:
            return [
                json.loads(r[0])
                for r in db.execute(
                    "SELECT document FROM run_samples WHERE run_id=? ORDER BY rowid",
                    (rid,),
                )
            ]

    def judge(self, rid):
        with closing(self.connect()) as db:
            pair = db.execute(
                """SELECT a.id,b.id FROM sessions s JOIN events a ON a.session_id=s.id JOIN events b ON b.session_id=s.id
                 WHERE s.mode='lab_observation' AND s.run_id=? AND a.kind='token_issued' AND a.status=200
                 AND json_extract(a.document,'$.path')='/api/tickets/TK-2048' AND b.kind='token_seen' AND b.status=200
                 AND a.seq<b.seq AND json_extract(a.document,'$.token_ref')=json_extract(b.document,'$.token_ref') LIMIT 1""",
                (rid,),
            ).fetchone()
            return list(pair) if pair else []

    def finish_run(self, rid, result, success):
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM runs WHERE id=?", (rid,)).fetchone()
            if row["status"] not in ("running", "stopping"):
                return
            state = (
                "stopped"
                if row["status"] == "stopping"
                else "completed"
                if success
                else "failed"
            )
            db.execute(
                "UPDATE runs SET status=?,finished=?,result=? WHERE id=?",
                (state, time.time(), encode(result), rid),
            )
            self.audit(db, "lab.finish", dict(run_id=rid, status=state))
            cfg = json.loads(
                db.execute("SELECT value FROM settings WHERE key='lab'").fetchone()[0]
            )
            if (
                cfg["cleanup"] == "draining"
                and not db.execute(
                    "SELECT 1 FROM runs WHERE status='stopping'"
                ).fetchone()
            ):
                cfg["cleanup"] = "idle"
                db.execute(
                    "UPDATE settings SET value=? WHERE key='lab'", (encode(cfg),)
                )

    def runs(self):
        with closing(self.connect()) as db:
            return [
                dict(dict(r), result=json.loads(r["result"]) if r["result"] else None)
                for r in db.execute("SELECT * FROM runs ORDER BY created DESC LIMIT 50")
            ]

    def health(self):
        with closing(self.connect()) as db:
            return dict(
                sessions=db.execute(
                    "SELECT count(*) FROM sessions WHERE mode='wild'"
                ).fetchone()[0],
                events=db.execute("SELECT count(*) FROM events").fetchone()[0],
                last_event=db.execute("SELECT max(at) FROM events").fetchone()[0],
                lab=self.lab_setting(),
                model_status="untrained",
                audit=[
                    dict(dict(r), details=json.loads(r["details"]))
                    for r in db.execute("SELECT * FROM audit ORDER BY id DESC LIMIT 20")
                ],
            )
