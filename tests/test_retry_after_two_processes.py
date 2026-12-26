# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""Two real processes on one data folder and a local server: a run that is already waiting for its turn when another run
is told to wait must read that wait again before its request leaves. It sent the request 12 s after a 20 minute answer."""
from __future__ import annotations

import sqlite3
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from ninshubur.pace import pace_path

ROOT = Path(__file__).parent.parent
CHILD = """
import asyncio, sys
from pathlib import Path
import httpx
from ninshubur.adapters.base import FetchPlan
from ninshubur.config import load_config
from ninshubur.db import connect
from ninshubur.fetch import Fetcher
from ninshubur.policy import Policy
from tests.conftest import public_resolver
from tests.test_fetch import HOST, SPEC, SRC

home, port, path = Path(sys.argv[1]), int(sys.argv[2]), sys.argv[3]

class Local(httpx.AsyncBaseTransport):
    inner = httpx.AsyncHTTPTransport(trust_env=False)
    async def handle_async_request(self, request):
        request.url = request.url.copy_with(scheme="http", host="127.0.0.1", port=port)
        return await self.inner.handle_async_request(request)

async def main():
    policy = Policy.load(home)
    f = Fetcher(connect(home), policy, load_config(home, policy=policy), home, transport=Local(), resolve=public_resolver)
    r = await f.fetch(FetchPlan(url=f"https://{HOST}{path}", key=path), SRC, SPEC)
    print(r.status, r.error)

asyncio.run(main())
"""


def booked(home: Path) -> float:
    """The last start any process booked, 0.0 before the first."""
    try:
        conn = sqlite3.connect(f"file:{pace_path(home)}?mode=ro", uri=True)
        try:
            return conn.execute("SELECT COALESCE(MAX(last_at), 0) FROM pace").fetchone()[0]
        finally:
            conn.close()
    except sqlite3.Error:
        return 0.0


def two_runs(home: Path, retry_after: int) -> tuple[list[tuple[str, float]], float, str, str]:
    """Run A asks /x and is answered 429; the answer is held back until run B has booked its own turn. Returns what the
    server was asked and when, when the 429 left, and what each run printed."""
    asked: list[tuple[str, float]] = []
    in_x, release, told = threading.Event(), threading.Event(), [0.0]

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            asked.append((self.path, time.time()))
            status, body, extra = 200, b"{}", {}
            if self.path == "/robots.txt":
                body = b"User-agent: *\nCrawl-delay: 4\n"
            elif self.path == "/x":
                in_x.set()
                release.wait(30)
                status, extra = 429, {"Retry-After": str(retry_after)}
                told[0] = time.time()
            self.send_response(status)
            for k, v in {"Content-Type": "text/plain" if self.path == "/robots.txt" else "application/json",
                         "Content-Length": str(len(body)), **extra}.items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()

    def start(path: str) -> subprocess.Popen:
        return subprocess.Popen([sys.executable, "-c", CHILD, str(home), str(server.server_port), path], cwd=ROOT,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

    procs = []
    try:
        procs.append(start("/x"))
        assert in_x.wait(30), "run A never asked /x"
        before = booked(home)
        procs.append(start("/y"))
        until = time.time() + 30
        while booked(home) <= before:
            assert time.time() < until and procs[1].poll() is None, "run B never booked a turn"
            time.sleep(0.02)
        release.set()
        (a, a_err), (b, b_err) = (p.communicate(timeout=60) for p in procs)
    finally:
        release.set()
        for p in procs:
            if p.poll() is None:
                p.kill()
        server.shutdown()
        server.server_close()
    assert a.strip(), a_err
    assert b.strip(), b_err
    return asked, told[0], a.strip(), b.strip()


@pytest.fixture
def ready(home):
    from tests.conftest import write_config
    write_config(home, {})
    return home


def test_a_waiting_run_sends_nothing_after_another_was_told_to_wait_long(ready):
    asked, told, a, b = two_runs(ready, 1200)
    assert a.startswith("429")
    assert [p for p, t in asked if t > told] == [], asked
    assert b == "None refused:retry_after"


def test_a_waiting_run_waits_out_a_short_wait_another_was_told(ready):
    asked, told, _, b = two_runs(ready, 8)
    later = [(p, t - told) for p, t in asked if t > told]
    assert later and all(after >= 7.9 for _, after in later), later
    assert b.startswith("200"), b
