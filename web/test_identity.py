import ctypes
import json
import os
from pathlib import Path
import platform
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from lab_worker import identity_snapshot

WORKER = Path(__file__).resolve().with_name("lab_worker.py")


class IdentityTests(unittest.TestCase):
    def test_local_diagnostic_samples_its_own_pid_and_directory(self):
        with tempfile.TemporaryDirectory() as folder:
            with subprocess.Popen(
                [sys.executable, "-I", str(WORKER), "--identity-only"],
                cwd=folder,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
            ) as proc:
                data = json.loads(proc.communicate(timeout=5)[0])
                self.assertEqual(proc.returncode, 0)
                self.assertEqual(data["pid"], proc.pid)
            self.assertEqual(Path(data["cwd"]).resolve(), Path(folder).resolve())
            self.assertEqual(data["os"], platform.system())
            self.assertEqual(data["source"], "process_self_report")
            if os.name == "posix":
                self.assertEqual(data["effective_uid"], os.geteuid())
            else:
                self.assertIsNone(data["effective_uid"])
            if data["account_state"] == "observed":
                self.assertTrue(data["effective_user"])

    @unittest.skipUnless(os.name == "posix", "POSIX effective UID")
    def test_unmapped_uid_does_not_fall_back_to_environment(self):
        with (
            patch("pwd.getpwuid", side_effect=KeyError),
            patch.dict(os.environ, {"USER": "untrusted"}),
        ):
            data = identity_snapshot()
        self.assertIsNone(data["effective_user"])
        self.assertEqual(data["effective_uid"], os.geteuid())
        self.assertEqual(data["account_state"], "unmapped")

    def test_windows_unicode_name_and_fallback_contract(self):
        for extended_available in (True, False):

            def extended(fmt, buffer, size):
                self.assertEqual(fmt, 2)
                if extended_available:
                    buffer.value = "LAB" + chr(92) + "测试员"
                return int(extended_available)

            def fallback(buffer, size):
                buffer.value = "测试员"
                return 1

            libs = {
                "secur32": Mock(GetUserNameExW=Mock(side_effect=extended)),
                "advapi32": Mock(GetUserNameW=Mock(side_effect=fallback)),
            }
            with (
                patch("platform.system", return_value="Windows"),
                patch.object(
                    ctypes,
                    "WinDLL",
                    create=True,
                    side_effect=lambda name, **kw: libs[name],
                ),
                patch.object(ctypes, "get_last_error", create=True, return_value=1332),
            ):
                data = identity_snapshot()
            self.assertEqual(
                data["effective_user"],
                ("LAB" + chr(92) if extended_available else "") + "测试员",
            )
            self.assertEqual(
                data["account_method"],
                "GetUserNameExW" if extended_available else "GetUserNameW",
            )
            self.assertIsNone(data["effective_uid"])
