"""Fixed fixture, executed only in an owned temporary directory."""

import http.cookiejar
import json
import os
import platform
import pwd
import sys
import time
import urllib.request
import urllib.error

config = json.loads(sys.stdin.readline())
opener = urllib.request.build_opener(
    urllib.request.ProxyHandler({}),
    urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()),
)


def request(path):
    req = urllib.request.Request(
        config["base"] + path,
        headers={"X-Fujing-Lab": config["token"], "User-Agent": "FUJING-Fixture/1.0"},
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
snapshot = dict(
    cwd=os.getcwd(),
    effective_uid=os.geteuid(),
    effective_user=pwd.getpwuid(os.geteuid()).pw_name,
    os=platform.system(),
    arch=platform.machine(),
    runtime=platform.python_version(),
    pid=os.getpid(),
)
print(
    json.dumps(
        dict(
            adapter="fixture",
            version="1.0",
            ticket=ticket,
            steps=steps + [ticket["document"]],
            snapshot=snapshot,
            passed=ticket["status"] == "in_review",
        )
    ),
    flush=True,
)
