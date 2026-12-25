# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""The Crawler screen's routes: ``POST /api/look`` (a write: preview, then confirm) and ``GET /api/live`` (an NDJSON stream)."""
from __future__ import annotations

import asyncio
import http.client
import json
import threading
import time

import httpx
import pytest

from ninshubur import live, web, webscreen
from ninshubur.replay import replay_resolver, replay_transport
from tests.conftest import SAMPLES
from tests.test_web import Page, data, populated  # noqa: F401 - fixtures
from tests.test_webstate import snapshot


@pytest.fixture
def page(data, monkeypatch):  # noqa: F811
    monkeypatch.setattr(webscreen, "look_network", lambda: (replay_transport(SAMPLES), replay_resolver))
    p = Page(data)
    yield p
    run = getattr(p.site, "looks", None) and p.site.looks.run
    if run is not None:
        run.thread.join(10)
    p.close()


def sleeper(started: list | None = None, cancelled: list | None = None, first: dict | None = None, over: threading.Event | None = None):
    """A look that never ends by itself: it may emit one event, then waits until it is cancelled (or ``over`` is set)."""
    async def run(home, source):
        if first:
            live.HUB.emit(first["step"], source=source)
        (started if started is not None else []).append(source)
        try:
            for _ in range(3000):
                if over is not None and over.is_set():
                    break
                await asyncio.sleep(0.01)
        except asyncio.CancelledError:
            (cancelled if cancelled is not None else []).append(source)
            raise
        return 0
    return run


def live_lines(page, *, token="auto", origin=None, host=None, path="/api/live"):  # noqa: S107 - "auto": the page's own token
    headers = {} if token is None else {web.TOKEN_HEADER: page.site.token if token == "auto" else token}
    if origin:
        headers["Origin"] = origin
    status, hdrs, body = page.call("GET", path, headers=headers, host=host)
    if status != 200:
        return status, hdrs, json.loads(body)
    return status, hdrs, [json.loads(x) for x in body.splitlines() if x.strip()]


def wait_done(page, timeout=30):
    end = time.time() + timeout
    while time.time() < end:
        run = page.site.looks.run
        if run is not None and run.ended is not None:
            return run
        time.sleep(0.05)
    raise AssertionError("the look did not end")


# --- POST /api/look ------------------------------------------------------------------------------
def test_api_look_is_guarded_like_every_write(page):
    assert page.post("/api/look", {"source": "acme-jobs"}, host="evil.example")[0] == 421
    assert page.post("/api/look", {"source": "acme-jobs"}, token=None)[0] == 403
    assert page.post("/api/look", {"source": "acme-jobs"}, token="wrong")[0] == 403
    assert page.post("/api/look", {"source": "acme-jobs"}, origin="https://evil.example")[0] == 403
    assert page.post("/api/look", {"source": "acme-jobs"}, origin=None)[0] == 403
    assert getattr(page.site, "looks", None) is None or page.site.looks.run is None, "nothing started"


def test_api_look_preview_names_source_host_and_rate_limit_and_writes_nothing(page):
    before = snapshot(page.site.home)
    status, _, body = page.post("/api/look", {"source": "acme-jobs"})
    out = json.loads(body)
    assert status == 200 and out["written"] is False and out["title"] == "Look at acme-jobs now?"
    assert out["source"] == "acme-jobs" and out["host"] == "boards-api.greenhouse.io" and out["every_s"] == 600
    assert any("one look per source per 10 min" in line for line in out["lines"])
    assert snapshot(page.site.home) == before
    assert page.site.looks.run is None


def test_api_look_preview_says_why_a_source_is_refused(page):
    status, _, body = page.post("/api/look", {"source": "nope"})
    assert status == 409 and json.loads(body)["code"] == "not_admitted"
    status, _, body = page.post("/api/look", {"source": "event-sites"})
    assert status == 409 and json.loads(body)["code"] == "not_lookable"
    assert page.post("/api/look", {"source": "line\nbreak"})[0] == 400
    assert page.post("/api/look", {})[0] == 400


def test_api_look_confirm_streams_the_looks_events_on_api_live(page):
    log = page.site.home / "logs" / "fetch.jsonl"
    lines_before = log.read_text().count("\n")
    status, _, body = page.post("/api/look", {"source": "acme-jobs", "confirm": True})
    out = json.loads(body)
    assert status == 200 and out["written"] is True and out["started"] is True
    status, headers, events = live_lines(page)
    assert status == 200 and headers["content-type"] == "application/x-ndjson"
    steps = [e["step"] for e in events]
    assert steps[:6] == ["robots", "request", "response", "transport_check", "byte_check", "page"], steps
    assert steps[-1] == "done" and events[-1]["verdict"] == "ok"
    assert next(e for e in events if e["step"] == "page")["kind"] == "json"
    assert wait_done(page).exit == 0
    assert log.read_text().count("\n") == lines_before + 1
    # a page that asks a moment after the look ended still gets all of it
    assert [e["step"] for e in live_lines(page)[2]] == steps



def test_api_live_a_page_that_saw_the_whole_look_is_not_sent_it_again(page):
    assert page.post("/api/look", {"source": "acme-jobs", "confirm": True})[0] == 200
    events = live_lines(page)[2]
    assert events[-1]["step"] == "done"
    wait_done(page)
    last = events[-1]["ts"]
    again = live_lines(page, path=f"/api/live?since={last}")[2]
    assert [e["step"] for e in again] == ["idle"], "the look ended and the page has its last line: on to the daemon"
    assert [e["step"] for e in live_lines(page, path=f"/api/live?since={last - 0.5}")[2]] == [e["step"] for e in events]
    for junk in ("nan", "inf", "x" * 100, ""):
        assert live_lines(page, path=f"/api/live?since={junk}")[2][-1]["step"] == "done", junk


def test_api_live_the_screens_script_is_served(page):
    status, headers, body = page.get("/static/screen.js")
    assert status == 200 and headers["content-type"].startswith("text/javascript")
    assert body == (web.resources.files("ninshubur") / "static" / "screen.js").read_bytes()
    status, headers, _ = page.get("/static/screen.css")
    assert status == 200 and headers["content-type"].startswith("text/css")

def test_api_look_a_second_look_while_one_runs_is_refused(page, monkeypatch):
    started, over = [], threading.Event()
    monkeypatch.setattr(webscreen, "run_look", sleeper(started, over=over))
    try:
        assert page.post("/api/look", {"source": "acme-jobs", "confirm": True})[0] == 200
        status, _, body = page.post("/api/look", {"source": "claude-status", "confirm": True})
        assert status == 409 and "already running" in json.loads(body)["error"]
        status, _, body = page.post("/api/look", {"source": "claude-status"})
        assert status == 409, "the preview says so too"
    finally:
        over.set()  # a look left running would fail the tests after this one


def test_api_look_the_look_is_stopped_at_the_timeout(page, monkeypatch):
    monkeypatch.setattr(webscreen, "LOOK_TIMEOUT_S", 0.5)
    cancelled: list = []
    monkeypatch.setattr(webscreen, "run_look", sleeper(cancelled=cancelled, first={"step": "robots"}))
    t = time.time()
    assert page.post("/api/look", {"source": "acme-jobs", "confirm": True})[0] == 200
    status, _, events = live_lines(page)
    assert time.time() - t < 10
    assert [e["step"] for e in events] == ["robots", "done"]
    assert events[-1]["verdict"] == "failed" and "longer than 0.5 s" in events[-1]["reason"]
    run = wait_done(page)
    assert run.cancelled and cancelled == ["acme-jobs"], "cancelled, not left running"
    run.thread.join(2)
    assert not run.thread.is_alive()
    assert live.HUB.viewers == 0, "the look's listener is gone with it"


class _Hang(httpx.AsyncByteStream):
    """A page that sends its first bytes, then nothing more until the reader gives up."""
    async def __aiter__(self):
        yield b'{"jobs": ['
        await asyncio.sleep(60)
        yield b"]}"


def _look_lines(page) -> list[dict]:
    log = page.site.home / "logs" / "fetch.jsonl"
    return [json.loads(x) for x in log.read_text().splitlines() if '"look":true' in x]


def test_api_look_a_look_stopped_at_the_timeout_still_counts_once(page, monkeypatch):
    replay = replay_transport(SAMPLES)

    async def hang(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return await replay.handle_async_request(request)
        return httpx.Response(200, headers={"Content-Type": "application/json"}, stream=_Hang())
    monkeypatch.setattr(webscreen, "look_network", lambda: (httpx.MockTransport(hang), replay_resolver))
    # 3 s, not 1: on a slow Windows runner a 1 s look was cancelled before it read the first bytes (CI, 9 Dec 2026)
    monkeypatch.setattr(webscreen, "LOOK_TIMEOUT_S", 3.0)
    before = _look_lines(page)
    t = time.time()
    assert page.post("/api/look", {"source": "acme-jobs", "confirm": True})[0] == 200
    run = wait_done(page)
    assert run.cancelled and live_lines(page)[2][-1]["verdict"] == "failed"
    added = _look_lines(page)[len(before):]
    assert len(added) == 1, added  # one line, and no second one from the fetcher
    assert added[0]["source"] == "acme-jobs" and added[0]["error"] == "cancelled" and added[0]["bytes"] == len(b'{"jobs": [')
    status, _, body = page.post("/api/look", {"source": "acme-jobs"})
    out = json.loads(body)
    assert status == 409 and out["code"] == "rate_limit" and "one look per source per 10 min" in out["error"]
    assert out["next_allowed"] == pytest.approx(t + webscreen.LOOK_EVERY_S, abs=3)


def test_api_look_a_look_that_finishes_counts_once(page):
    before = _look_lines(page)
    assert page.post("/api/look", {"source": "acme-jobs", "confirm": True})[0] == 200
    assert wait_done(page).exit == 0
    added = _look_lines(page)[len(before):]
    assert len(added) == 1 and added[0]["status"] == 200 and added[0]["error"] is None


# --- GET /api/live -------------------------------------------------------------------------------
def test_api_live_is_guarded(page):
    assert live_lines(page, host="evil.example")[0] == 421
    assert live_lines(page, token=None)[0] == 403
    assert live_lines(page, token="wrong")[0] == 403
    assert live_lines(page, origin="https://evil.example")[0] == 403
    assert live_lines(page, origin=f"http://127.0.0.1:{page.port}")[0] == 200


def test_api_live_without_a_daemon_says_idle(page):
    status, _, events = live_lines(page)
    assert status == 200 and events == [events[0]] and events[0]["step"] == "idle"
    assert events[0]["reason"] == "daemon not running"


@pytest.mark.skipif(not live.supported(), reason="the live socket needs Unix sockets")
def test_api_live_relays_the_daemon_socket(page):
    home = page.site.home
    loop = asyncio.new_event_loop()
    sock = live.LiveSocket(home, hello=lambda: {"step": "hello", "source": None})
    ready = threading.Event()

    def serve():
        asyncio.set_event_loop(loop)
        loop.run_until_complete(sock.start())
        ready.set()
        loop.run_forever()

    t = threading.Thread(target=serve, daemon=True)
    t.start()
    assert ready.wait(5)
    got: list = []

    def read():
        conn = http.client.HTTPConnection("127.0.0.1", page.port, timeout=10)
        conn.putrequest("GET", "/api/live", skip_host=True)
        conn.putheader("Host", f"127.0.0.1:{page.port}")
        conn.putheader(web.TOKEN_HEADER, page.site.token)
        conn.endheaders()
        r = conn.getresponse()
        while len(got) < 2:
            line = r.fp.readline()
            if not line:
                break
            if line.strip():
                got.append(json.loads(line))
        conn.close()

    reader = threading.Thread(target=read, daemon=True)
    reader.start()
    end = time.time() + 5
    while live.HUB.viewers == 0 and time.time() < end:
        time.sleep(0.02)
    loop.call_soon_threadsafe(lambda: live.HUB.emit("idle", source=None, reason="next fetch in 5 min"))
    reader.join(5)
    asyncio.run_coroutine_threadsafe(sock.close(), loop).result(5)
    loop.call_soon_threadsafe(loop.stop)
    t.join(5)
    assert [e["step"] for e in got] == ["hello", "idle"] and got[1]["reason"] == "next fetch in 5 min"


@pytest.mark.skipif(not live.supported(), reason="the live socket needs Unix sockets")
def test_api_live_a_page_that_leaves_frees_its_daemon_place_at_once(page):
    import socket as so
    loop = asyncio.new_event_loop()
    sock = live.LiveSocket(page.site.home, hello=lambda: {"step": "hello", "source": None})
    ready = threading.Event()

    def serve():
        asyncio.set_event_loop(loop)
        loop.run_until_complete(sock.start())
        ready.set()
        loop.run_forever()

    t = threading.Thread(target=serve, daemon=True)
    t.start()
    assert ready.wait(5)

    def open_live() -> so.socket:
        c = so.create_connection(("127.0.0.1", page.port), timeout=10)
        c.sendall(f"GET /api/live HTTP/1.1\r\nHost: 127.0.0.1:{page.port}\r\n{web.TOKEN_HEADER}: {page.site.token}\r\n\r\n".encode())
        return c

    def wait(cond, s=3.0) -> bool:
        end = time.time() + s
        while not cond() and time.time() < end:
            time.sleep(0.02)
        return cond()

    try:
        pages = [open_live() for _ in range(4)]
        assert wait(lambda: len(sock.writers) == 4)
        t0 = time.time()
        for c in pages:  # the pages reconnect: each old stream is closed by the browser
            c.close()
        assert wait(lambda: len(sock.writers) == 0), "every place is free again"
        assert time.time() - t0 < webscreen.PROBE_S / 3, "well before the relay's 15 s probe"
        fifth = open_live()
        got = b""
        while b'"hello"' not in got:
            chunk = fifth.recv(4096)
            assert chunk, got
            got += chunk
        assert b'"closed"' not in got and len(sock.writers) == 1
        fifth.close()
    finally:
        asyncio.run_coroutine_threadsafe(sock.close(), loop).result(5)
        loop.call_soon_threadsafe(loop.stop)
        t.join(5)


@pytest.mark.skipif(not live.supported(), reason="the live socket needs Unix sockets")
def test_api_live_a_stale_socket_says_idle(page):
    import socket as so
    path = live.socket_path(page.site.home)
    path.parent.mkdir(mode=0o700, exist_ok=True)
    s = so.socket(so.AF_UNIX, so.SOCK_STREAM)
    s.bind(str(path))
    s.close()  # the file stays, nobody listens
    status, _, events = live_lines(page)
    assert status == 200 and [e["step"] for e in events] == ["idle"] and events[0]["reason"] == "daemon not running"
