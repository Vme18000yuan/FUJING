"""Read-only event rate report. No visitor addresses or request content are returned."""

import argparse
import json
import os
from pathlib import Path
import sqlite3
import time
from uuid import UUID


def main():
    root = Path(__file__).resolve().parent.parent
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--minutes", type=int, default=60)
    parser.add_argument("--db", type=Path)
    args = parser.parse_args()
    if not 1 <= args.minutes <= 1440:
        parser.error("窗口范围为 1 至 1440 分钟")
    tenant = os.getenv("AGENTSHIELD_TENANT_ID", "local")
    if tenant != "local":
        tenant = str(UUID(tenant))
    path = (
        args.db
        or Path(os.getenv("FUJING_DATA_DIR", root / "web/.local"))
        / f"runtime-{tenant}.sqlite3"
    )
    end = int(time.time())
    start = end - 60 * args.minutes
    uri = path.resolve().as_uri() + "?mode=ro"
    with sqlite3.connect(uri, uri=True, timeout=2) as db:
        rows = db.execute(
            """SELECT CAST(e.at AS INTEGER),count(*) FROM events e JOIN sessions s ON s.id=e.session_id
            WHERE e.at>=? AND e.at<? AND s.mode='wild' GROUP BY CAST(e.at AS INTEGER)""",
            (start, end),
        ).fetchall()
    amounts = sorted([0] * (60 * args.minutes - len(rows)) + [r[1] for r in rows])
    print(
        json.dumps(
            dict(
                from_epoch=start,
                to_epoch=end,
                window_minutes=args.minutes,
                committed_events=sum(amounts),
                avg_eps=round(sum(amounts) / len(amounts), 2),
                peak_1s_eps=amounts[-1],
                p95_1s_eps=amounts[(len(amounts) * 95 + 99) // 100 - 1],
                db_bytes=path.stat().st_size,
            ),
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    main()
