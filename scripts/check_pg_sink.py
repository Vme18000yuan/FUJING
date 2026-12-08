"""Check the optional event projection against a disposable PostgreSQL cluster."""

import json, os, socket, sqlite3, subprocess, sys, tempfile, time, urllib.request, urllib.error
from pathlib import Path
from uuid import uuid4
import psycopg

ROOT = Path(__file__).resolve().parent.parent


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def wait(test, timeout=12):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            if test():
                return
        except OSError:
            pass
        time.sleep(0.15)
    raise RuntimeError("condition timed out")


def main():
    ns = str(uuid4())
    with tempfile.TemporaryDirectory(prefix="fj-pg-") as tmp:
        p = Path(tmp)
        dat = p / "db"
        bindir = Path(
            os.getenv(
                "PG_BINDIR",
                subprocess.check_output(["pg_config", "--bindir"], text=True).strip(),
            )
        )

        def pg(name, *args):
            subprocess.run(
                [bindir / name, *args], check=True, stdout=subprocess.DEVNULL
            )

        pg(
            "initdb",
            "-D",
            dat,
            "--no-locale",
            "--encoding=UTF8",
            "-A",
            "trust",
            "-U",
            "check",
        )
        pg(
            "pg_ctl",
            "-D",
            dat,
            "-l",
            p / "pg.log",
            "-o",
            f"-c listen_addresses='' -k {tmp}",
            "-w",
            "start",
        )
        try:
            dsn = f"host={tmp} dbname=postgres user=check"
            a, b = free_port(), free_port()
            while a == b:
                b = free_port()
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
                env={
                    **env,
                    "FUJING_DATA_DIR": tmp,
                    "AGENTSHIELD_PAGES_DIR": tmp,
                    "FUJING_PG_SINK_DSN": dsn,
                    "FUJING_PG_NAMESPACE": ns,
                },
                stdout=subprocess.DEVNULL,
            )
            try:

                def get(port, path):
                    with urllib.request.urlopen(
                        f"http://127.0.0.1:{port}{path}", timeout=3
                    ) as resp:
                        return resp.read()

                wait(lambda: get(a, "/healthz"))
                get(b, "/api/tickets/TK-2048")
                health = lambda: json.loads(get(a, "/api/v1/monitoring/health"))
                wait(lambda: health()["queue_pending"] == 1)
                # Install the target schema after capture: the queued record must catch up.
                with psycopg.connect(dsn, autocommit=True) as con:
                    con.execute((ROOT / "db/001_core.sql").read_text(), prepare=False)
                    wait(lambda: health()["queue_pending"] == 0)
                    row = con.execute(
                        "SELECT event_id,seq,kind,body FROM core.event WHERE tenant_id=%s",
                        (ns,),
                    ).fetchone()
                    assert (
                        row
                        and row[1:3] == (1, "token_issued")
                        and row[3]["peer_ip"] == "127.0.0.1"
                    )
                    with sqlite3.connect(p / "runtime-local.sqlite3") as db:
                        db.execute("UPDATE pg_delivery SET delivered=NULL")
                    wait(lambda: health()["queue_pending"] == 0)
                    assert (
                        con.execute("SELECT count(*) FROM core.event").fetchone()[0]
                        == 1
                    )
                    print(
                        "PostgreSQL: queued before schema availability, committed, acknowledged, replayed without duplication."
                    )
            finally:
                proc.terminate()
                proc.wait(timeout=10)
        finally:
            pg("pg_ctl", "-D", dat, "-m", "immediate", "-w", "stop")


if __name__ == "__main__":
    main()
