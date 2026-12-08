"""Real lifecycle test in a disposable project copy, including uninstall."""

import json
import os
from pathlib import Path
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.request

ROOT = Path(__file__).resolve().parent.parent


class LifecycleTest(unittest.TestCase):
    def test_full_lifecycle_without_touching_workspace_data(self):
        with tempfile.TemporaryDirectory(prefix="fujing-lifecycle-") as tmp:
            root = Path(tmp) / "app"
            shutil.copytree(
                ROOT,
                root,
                ignore=shutil.ignore_patterns(
                    "node_modules",
                    "dist",
                    ".local",
                    ".fujing",
                    ".git",
                    ".ruff_cache",
                    "__pycache__",
                    "*.sqlite3*",
                    ".fujing-control.lock",
                ),
            )

            def port():
                with socket.socket() as s:
                    s.bind(("127.0.0.1", 0))
                    return s.getsockname()[1]

            admin, visitor = port(), port()
            while admin == visitor:
                visitor = port()
            env = {
                k: v
                for k, v in os.environ.items()
                if not k.startswith(("FUJING_", "AGENTSHIELD_"))
            }

            def call(*args, code=0):
                result = subprocess.run(
                    [str(root / "fujing.sh"), *args],
                    cwd=root,
                    env=env,
                    text=True,
                    capture_output=True,
                    timeout=90,
                )
                self.assertEqual(result.returncode, code, result.stdout + result.stderr)
                return result.stdout

            running = None
            try:
                call("status", "--json", code=3)
                # Foreign listener must survive start's conflict detection.
                with socket.socket() as listener:
                    listener.bind(("127.0.0.1", admin))
                    listener.listen()
                    call(
                        "start",
                        "--port",
                        str(admin),
                        "--site-port",
                        str(visitor),
                        code=1,
                    )
                    self.assertEqual(listener.getsockname()[1], admin)
                call("start", "--port", str(admin), "--site-port", str(visitor))
                state = json.loads(call("status", "--json"))
                self.assertEqual(state["status"], "running")
                running = state["pid"]
                call("start")
                self.assertEqual(json.loads(call("status", "--json"))["pid"], running)
                with urllib.request.urlopen(f"http://127.0.0.1:{visitor}/") as res:
                    self.assertEqual(res.status, 200)
                data = root / "web/.local"
                sentinel = data / "keep-evidence.txt"
                sentinel.write_text("retained user evidence")
                call("stop")
                running = None
                call("stop")
                call("status", "--json", code=3)
                # Recover if an interrupted manual cleanup removed only the venv.
                shutil.rmtree(root / ".fujing/venv")
                # A stale or unrelated PID must never be signalled.
                process = root / ".fujing/process.json"
                process.write_text(
                    json.dumps(
                        dict(
                            pid=os.getpid(),
                            start_ticks="wrong",
                            instance_id="wrong",
                            port=admin,
                            site_host="127.0.0.1",
                            site_port=visitor,
                        )
                    )
                )
                call("stop")
                self.assertTrue(sentinel.is_file())
                call("start", "--port", str(admin), "--site-port", str(visitor))
                running = json.loads(call("status", "--json"))["pid"]
                os.kill(running, signal.SIGKILL)
                time.sleep(0.25)
                call("status", "--json", code=3)
                call("start", "--port", str(admin), "--site-port", str(visitor))
                running = json.loads(call("status", "--json"))["pid"]
                call("uninstall")
                running = None
                self.assertEqual(sentinel.read_text(), "retained user evidence")
                self.assertFalse((root / ".fujing").exists())
                self.assertFalse((root / "web/node_modules").exists())
                self.assertTrue((root / "web/server.py").is_file())
                # Purge cannot proceed noninteractively without explicit confirmation.
                call("uninstall", "--purge", code=1)
                self.assertTrue(sentinel.is_file())
                call("uninstall", "--purge", "--yes")
                self.assertFalse(data.exists())
                call("status", "--json", code=3)
            finally:
                if running:
                    subprocess.run(
                        [str(root / "fujing.sh"), "stop"],
                        cwd=root,
                        env=env,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        timeout=30,
                    )


if __name__ == "__main__":
    unittest.main()
