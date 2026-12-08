"""Import a closed Cowrie or Zeek HTTP JSONL segment into the local Go API."""

import argparse
from collections import Counter
from datetime import datetime, timezone
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import urllib.request
import urllib.error
from uuid import UUID, uuid5


def address(value):
    try:
        return str(ipaddress.ip_address(value))
    except (ValueError, TypeError):
        return None


def observation(record, source):
    if source == "cowrie":
        kinds = {
            "cowrie.session.connect": "resource_read",
            "cowrie.login.failed": "auth_attempt",
            "cowrie.login.success": "auth_attempt",
            "cowrie.session.closed": "session_end",
        }
        kind = kinds.get(record.get("eventid"))
        sid = record.get("session")
        peer = address(record.get("src_ip"))
        dest = address(record.get("dst_ip"))
        when = record.get("timestamp")
        protocol = "ssh"
    else:
        if "method" not in record or "status_code" not in record:
            return None
        code = int(record["status_code"])
        kind = {401: "auth_attempt", 403: "policy_denied"}.get(
            code, "request_failed" if code >= 400 else "resource_read"
        )
        sid = record.get("uid")
        peer = address(record.get("id.orig_h"))
        dest = address(record.get("id.resp_h"))
        when = datetime.fromtimestamp(float(record["ts"]), timezone.utc).isoformat()
        protocol = "http"
    if not kind or not isinstance(sid, str) or not sid or not isinstance(when, str):
        return None
    if datetime.fromisoformat(when.replace("Z", "+00:00")).tzinfo is None:
        raise ValueError("timestamp needs timezone")
    fields = dict(protocol=protocol, kind=kind, observed_at=when)
    if peer:
        fields["peer_ip"] = peer
    if dest:
        fields["destination_ip"] = dest
    return sid, fields


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", choices=("cowrie", "zeek-http"))
    parser.add_argument("file", type=Path)
    parser.add_argument("--sensor-id", type=UUID, required=True)
    parser.add_argument("--port", type=int, default=8768)
    parser.add_argument("--destination-ip", type=ipaddress.ip_address)
    args = parser.parse_args()
    if args.source == "zeek-http" and not args.destination_ip:
        parser.error("Zeek 日志需指定蜜罐 --destination-ip")
    secret = os.getenv("FUJING_INGEST_TOKEN")
    if not secret:
        parser.error("需要 FUJING_INGEST_TOKEN")
    # Use a stable segment identity even if the closed log file has been renamed.
    sha = hashlib.sha256()
    with args.file.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            sha.update(block)
    segment = uuid5(args.sensor_id, args.source + "/" + sha.hexdigest())

    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args, **kwargs):
            return None

    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect)
    counts = Counter()
    seq = Counter()
    with args.file.open("rb") as f:
        for line_no, line in enumerate(f, 1):
            try:
                entry = observation(json.loads(line), args.source)
            except (KeyError, AttributeError, TypeError, ValueError, OverflowError):
                entry = None
            if not entry:
                counts["skipped"] += 1
                continue
            sid, body = entry
            if args.destination_ip and body.get("destination_ip") != str(
                args.destination_ip
            ):
                counts["skipped"] += 1
                continue
            seq[sid] += 1
            body.update(
                event_id=str(uuid5(segment, str(line_no))),
                session_id=str(uuid5(segment, sid)),
                seq=seq[sid],
            )
            req = urllib.request.Request(
                f"http://127.0.0.1:{args.port}/ingest/v1/observations",
                data=json.dumps(body).encode(),
                headers={
                    "Authorization": "Bearer " + secret,
                    "Content-Type": "application/json",
                },
            )
            try:
                with opener.open(req, timeout=10) as res:
                    result = json.load(res)
                    counts["replayed" if result["replayed"] else "created"] += 1
            except (OSError, ValueError) as exc:
                raise SystemExit(f"第 {line_no} 行未确认，修复后可重跑整段：{exc}")
    print(json.dumps(counts, ensure_ascii=False))


if __name__ == "__main__":
    main()
