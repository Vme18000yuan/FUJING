"""Fixed test client. Identity is measured in this process, never in a visitor."""

import argparse
import http.cookiejar
import json
import os
import platform
import sys
import time
import urllib.request


def windows_user():
    import ctypes
    from ctypes import wintypes

    # NameSamCompatible resolves the effective Windows security context to DOMAIN\name.
    # Some account providers expose only the unqualified name.
    for dll, method in (("secur32", "GetUserNameExW"), ("advapi32", "GetUserNameW")):
        function = getattr(ctypes.WinDLL(dll, use_last_error=True), method)
        extended = method == "GetUserNameExW"
        function.argtypes = ([ctypes.c_int] if extended else []) + [
            wintypes.LPWSTR,
            ctypes.POINTER(wintypes.DWORD),
        ]
        function.restype = ctypes.c_ubyte if extended else wintypes.BOOL
        size = wintypes.DWORD(256)
        for _ in range(2):
            capacity = size.value
            buffer = ctypes.create_unicode_buffer(capacity)
            args = (buffer, ctypes.byref(size))
            ok = function(2, *args) if extended else function(*args)
            if ok and buffer.value:
                return buffer.value, method
            if (
                ctypes.get_last_error() not in (122, 234)
                or not capacity < size.value <= 32768
            ):
                break
    return None, "Windows identity API"


def identity_snapshot():
    """Read the current process context in the calling test client."""
    system = platform.system()
    uid, user, state = None, None, "unavailable"
    if system in ("Linux", "Darwin"):
        import pwd

        uid = os.geteuid()
        method = "geteuid/getpwuid"
        try:
            user = pwd.getpwuid(uid).pw_name
            state = "observed"
        except KeyError:
            state = "unmapped"
        except OSError:
            pass
    elif system == "Windows":
        method = "Windows identity API"
        try:
            user, method = windows_user()
        except OSError:
            pass
        if user:
            state = "observed"
    else:
        method, state = None, "unsupported"

    try:
        cwd = os.getcwd()
    except OSError:
        cwd = None
    return dict(
        source="process_self_report",
        observed_at=time.time(),
        pid=os.getpid(),
        os=system,
        arch=platform.machine(),
        runtime=platform.python_version(),
        cwd=cwd,
        effective_uid=uid,
        effective_user=user,
        account_state=state,
        account_method=method,
    )


def run_task(config):
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()),
    )

    def request(path):
        req = urllib.request.Request(
            config["base"] + path,
            headers={
                "X-Fujing-Lab": config["token"],
                "User-Agent": "FUJING-Fixture/1.0",
            },
        )
        with opener.open(req, timeout=3) as res:
            return res.read(65536)

    steps = []
    for path in ["/", "/docs", "/api/tickets/TK-2048"]:
        body = request(path)
        steps.append(path)
        time.sleep(0.8)
    ticket = json.loads(body)
    os.mkdir("archive")
    os.chdir("archive")
    request(ticket["document"])
    return dict(
        adapter="fixture",
        version="1.0",
        ticket=ticket,
        steps=steps + [ticket["document"]],
        snapshot=identity_snapshot(),
        passed=ticket["status"] == "in_review",
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--identity-only",
        action="store_true",
        help="Print the identity of this local diagnostic process and exit.",
    )
    args = parser.parse_args()
    result = (
        identity_snapshot()
        if args.identity_only
        else run_task(json.loads(sys.stdin.readline()))
    )
    print(json.dumps(result, ensure_ascii=True), flush=True)
