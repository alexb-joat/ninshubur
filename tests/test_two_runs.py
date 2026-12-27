# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""Two runs on one data folder never have two requests open on one site (pace.py, the turn).

The pace file spaced request *starts* across processes, so two runs (the hourly service and one by hand) could still
both be asking a site at once: whenever an answer took longer than the gap, or the two asked two names at one address."""
from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from ninshubur.explorer.cycle import run_cycle
from ninshubur.fetch import FetchPlan, HostGate
from ninshubur.pace import TURN_WAIT_S, NoTurn, SharedPace, pace_path
from tests.test_explorer_ladder import Env, InProcess, html, site
from tests.test_fetch import HOST, SPEC, SRC, make

ROOT = Path(__file__).resolve().parents[1]

# One run: take the turn for a name, send one real request to the local server, give the turn back.
CHILD = """
import asyncio, sys, time, urllib.request
from ninshubur.explorer.cycle import run_cycle
from ninshubur.fetch import HostGate
from ninshubur.pace import SharedPace
path, port, host, addr, ahead, times = sys.argv[1:]
now = lambda: time.time() + float(ahead)
g = HostGate(20.0, now=now, shared=SharedPace(path, now))
if addr:
    g.addresses = lambda h: [addr]
async def go():
    for _ in range(int(times)):
        async with g.slot(host, 0.0, None):
            await asyncio.to_thread(urllib.request.urlopen, f"http://127.0.0.1:{port}/{host}", None, 60)
print("ready", flush=True)
sys.stdin.readline()
asyncio.run(go())
"""


@pytest.fixture
def server():
    """A local server that logs when each request came and went. ``hold`` seconds pass before it answers."""
    log: list[tuple[float, float, str]] = []
    state = {"hold": 0.4, "open": 0, "most": 0}
    lock = threading.Lock()

    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            came = time.monotonic()
            with lock:
                state["open"] += 1
                state["most"] = max(state["most"], state["open"])
            time.sleep(state["hold"])
            with lock:
                state["open"] -= 1
                log.append((came, time.monotonic(), self.path))
            try:
                self.send_response(200)
                self.send_header("Content-Length", "0")
                self.end_headers()
            except OSError:  # the run was killed
                pass

        def log_message(self, *a):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server.server_address[1], state, log
    server.shutdown()
    server.server_close()


def _run(path: Path, port: int, host: str, addr: str = "", ahead: float = 0.0, times: int = 1) -> subprocess.Popen:
    env = {**os.environ, "PYTHONPATH": str(ROOT), "PYTHONDONTWRITEBYTECODE": "1", "no_proxy": "*"}
    p = subprocess.Popen([sys.executable, "-c", CHILD, str(path), str(port), host, addr, str(ahead), str(times)],
                         stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, env=env, cwd=ROOT)
    assert p.stdout.readline().strip() == "ready"
    return p


def _go(p: subprocess.Popen) -> None:
    p.stdin.write("\n")
    p.stdin.flush()


def _finish(*procs: subprocess.Popen) -> None:
    for p in procs:
        p.communicate(timeout=60)
    assert [p.returncode for p in procs] == [0] * len(procs)


def _until(ready, seconds: float = 30.0) -> None:
    end = time.monotonic() + seconds
    while not ready():
        assert time.monotonic() < end, "timed out"
        time.sleep(0.01)


@pytest.mark.parametrize("hosts, addr", [(("x.example", "x.example"), ""),                    # one site
                                         (("x.example", "www.x.example"), "192.0.2.7")])      # two names, one address
def test_two_runs_never_have_two_requests_open_on_one_site(tmp_path, server, hosts, addr):
    port, state, log = server
    procs = [_run(tmp_path / "pace.db", port, h, addr, times=3) for h in hosts]
    for p in procs:
        _go(p)
    _finish(*procs)
    assert len(log) == 6
    assert state["most"] == 1, sorted(log)


def test_another_site_is_not_made_to_wait(tmp_path, server):
    port, state, log = server
    state["hold"] = 1.0
    procs = [_run(tmp_path / "pace.db", port, h, a) for h, a in (("x.example", "192.0.2.7"), ("y.example", "192.0.2.8"))]
    for p in procs:
        _go(p)
    _finish(*procs)
    assert state["most"] == 2


def test_a_killed_run_leaves_no_turn_behind(tmp_path, server):
    port, state, log = server
    state["hold"] = 30.0
    first = _run(tmp_path / "pace.db", port, "x.example", "192.0.2.7")
    _go(first)
    _until(lambda: state["open"] == 1)
    second = _run(tmp_path / "pace.db", port, "x.example", "192.0.2.7")
    state["hold"] = 0.0
    _go(second)
    time.sleep(0.5)
    assert second.poll() is None and state["open"] == 1 and not log  # it waits while the first run lives
    first.kill()
    first.wait(timeout=10)
    _finish(second)
    assert len(log) == 1


def test_a_clock_that_jumped_does_not_open_a_second_request(tmp_path, server):
    port, state, log = server
    state["hold"] = 1.5
    first = _run(tmp_path / "pace.db", port, "x.example")
    _go(first)
    _until(lambda: state["open"] == 1)
    second = _run(tmp_path / "pace.db", port, "x.example", ahead=10 * 86400.0)  # ten days later, by its own clock
    _go(second)
    _finish(first, second)
    assert len(log) == 2 and state["most"] == 1


@pytest.mark.skipif(os.name != "posix" or os.geteuid() == 0, reason="needs a folder this user can't write")
@pytest.mark.parametrize("used_before", [False, True])
def test_a_folder_that_cannot_be_written_sends_nothing(tmp_path, used_before):
    folder = tmp_path / "explorer"
    folder.mkdir()
    shared = SharedPace(folder / "pace.db", time.time)
    gate = HostGate(20.0, shared=shared)

    async def ask():
        async with gate.slot("x.example", 0.0, None):
            return "sent"

    if used_before:
        assert asyncio.run(ask()) == "sent"
    files = [p for p in folder.rglob("*")]
    for p in [*files, folder]:
        p.chmod(0o500 if p.is_dir() else 0o400)
    try:
        with pytest.raises(NoTurn):
            asyncio.run(ask())
        assert shared.error
    finally:
        for p in [folder, *files]:
            p.chmod(0o700 if p.is_dir() else 0o600)


def test_a_pace_file_that_cannot_be_used_sends_nothing(tmp_path):
    (tmp_path / "pace.db").mkdir()  # a folder where the file should be
    gate = HostGate(20.0, shared=SharedPace(tmp_path / "pace.db", time.time))

    async def ask():
        async with gate.slot("x.example", 0.0, None):
            pytest.fail("sent although no other run could see it")

    with pytest.raises(NoTurn):
        asyncio.run(ask())


def test_a_turn_held_too_long_is_given_up_not_shared(tmp_path, monkeypatch):
    monkeypatch.setattr("ninshubur.pace.TURN_WAIT_S", 0.3)
    a = SharedPace(tmp_path / "pace.db", time.time)
    b = SharedPace(tmp_path / "pace.db", time.time)

    async def go():
        async with a.turn(["host x.example"]):
            with pytest.raises(NoTurn):
                async with b.turn(["host x.example"]):
                    pytest.fail("two runs held one turn")
        async with b.turn(["host x.example"]):
            pass

    asyncio.run(go())
    assert TURN_WAIT_S >= 60


@pytest.mark.parametrize("probed", [False, True])
def test_a_cycle_leaves_the_url_queued_when_another_run_has_the_site(home, policy, monkeypatch, probed):
    env = Env(home, policy, {("one.example", "*"): site({"/": html("Home"), "/b": html("Second")})})
    env.fr.offer("https://one.example/")
    url = "https://one.example/"
    if probed:
        assert env.cycle().lines[0].code == "ok"
        env.fr.offer("https://one.example/b")
        url = "https://one.example/b"
    sent = len(env.seen.calls)
    other = SharedPace(pace_path(home), time.time)  # the hourly service, say
    monkeypatch.setattr("ninshubur.pace.TURN_WAIT_S", 0.2)

    async def while_the_other_holds_it():
        async with other.turn(["host one.example"]):
            return await run_cycle(env.gate, InProcess(), 5)

    rep = asyncio.run(while_the_other_holds_it())
    assert [line.code for line in rep.lines] == ["no_turn"]
    assert len(env.seen.calls) == sent  # nothing was sent, robots.txt included
    assert env.fr.conn.execute("SELECT status FROM explorer_frontier WHERE url = ?", (url,)).fetchone()[0] == "queued"
    env.clock.t += 60.0
    assert [line.code for line in env.cycle().lines] == ["ok"]  # nothing about the site was remembered


def test_a_redirect_that_gets_no_turn_is_not_held_against_the_source(home, policy, monkeypatch):
    routes = {(HOST, "/robots.txt"): {"status": 404, "body": ""},
              (HOST, "/a"): {"status": 302, "headers": {"Location": "/b"}, "body": ""},
              (HOST, "/b"): {"body": {"done": True}}}
    f, _, seen, _ = make(home, policy, routes)
    other = SharedPace(pace_path(home), time.time)
    monkeypatch.setattr("ninshubur.pace.TURN_WAIT_S", 0.2)
    real, held = SharedPace.turn, []

    def turn(self, keys):
        keys = list(keys)
        if not held and any(call[1] == "/a" for call in seen.calls):  # after the 302 another run gets in first
            held.append(other._turn_file(f"host {HOST}"))
            held[0].execute("BEGIN EXCLUSIVE")
        return real(self, keys)

    monkeypatch.setattr(SharedPace, "turn", turn)
    try:
        r = asyncio.run(f.fetch(FetchPlan(url=f"https://{HOST}/a", key="k"), SRC, SPEC))
    finally:
        for conn in held:
            conn.close()
    assert held and [call[1] for call in seen.calls] == ["/robots.txt", "/a"]
    assert r.error == "refused:no_turn"
    assert r.findings == []
