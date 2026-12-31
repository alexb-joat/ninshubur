# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""The Crawler screen's two routes: ``POST /api/look`` starts a look, ``GET /api/live`` streams what the crawler does.

``POST /api/look`` is a write like every other (Host, Origin and token checked by ``web``; preview, then ``confirm: true``).
The preview names the source, its host and the rate limit, or says why a look would be refused, and writes nothing. A
confirmed look is the same look as ``ninshubur look SOURCE --stream`` (``look.look``), run inside this server on a worker
thread with its own event loop: one at a time, cancelled after 60 s. No process is started (SECURITY.md: the package
starts none outside the explorer's sandbox). Its events live in this process's memory only, for as long as the look runs
and a short while after.

``GET /api/live`` answers with newline-delimited JSON, one event per line, until the page closes it: the look's events
while one runs (from its first line, so a page that asks a moment late misses nothing), otherwise the events of the
daemon's live socket (``<data home>/run/live.sock``), otherwise one ``{"step": "idle", "reason": ...}`` line. It needs the
page's token in the ``X-Ninshubur-Token`` header (``fetch()`` can send one, ``EventSource`` cannot), and a request that
names another origin is refused. ``?since=<ts>`` names the last event the page already has: a finished look whose
last event is that old is not sent again, so a page that reconnects goes back to the daemon's feed. Page text is relayed
as the JSON strings the crawler wrote; nothing here parses or renders it, and nothing here writes it anywhere.
"""
from __future__ import annotations

import asyncio
import math
import selectors
import socket
import threading
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

from . import control, live
from .config import load_config
from .look import LOOK_EVERY_S, look, open_db, preflight
from .policy import Policy
from .web import GET_ROUTES, JS, POST_ROUTES, STATIC, Site
from .webstate import ALIVE_MIN_S, ALIVE_TICKS
from .webwrites import _config, _confirmed, _ok, _one_line, _refuse, _stamp

LOOK_TIMEOUT_S = 60.0
LINGER_S = 30.0  # a finished look's events stay readable this long, for a page that asks a moment late
MAX_LINE = 2 * 1024 * 1024  # 256 KB of page text, every character escaped, fits with room to spare
PROBE_S = 15.0  # with nothing to relay for this long, an empty line checks that the page is still reading
NDJSON = "application/x-ndjson"


def look_network() -> tuple[Any, Any]:
    """The transport and resolver a look uses: the network (None, None). Tests and screenshots swap in replay fixtures."""
    return None, None


async def run_look(home: Path, source: str) -> int:
    """One look, as ``ninshubur look SOURCE`` runs it, with this data folder's policy and config."""
    policy = Policy.load(home)
    cfg = load_config(home, policy=policy, quiet_overlay=True)
    conn = open_db(home)
    transport, resolve = look_network()
    try:
        return await look(home, policy, cfg, conn, source, now=time.time, transport=transport, resolve=resolve)
    finally:
        conn.close()


class LookRun:
    """One look on its worker thread: the event lines it produced, and who is waiting for more."""

    def __init__(self, home: Path, source: str, timeout: float,
                 runner: Callable[[Path, str], Awaitable[int]] | None = None):
        self.source = source
        self.started = time.time()
        self.ended: float | None = None
        self.exit: int | None = None
        self.cancelled = False
        self.last_ts: float | None = None  # the time stamp of its last event: a page that saw it isn't sent the look again
        self.lines: list[bytes] = []
        self.cond = threading.Condition()
        self.thread = threading.Thread(target=self._work, args=(home, timeout, runner or run_look), daemon=True,
                                       name=f"look-{source}")
        self.thread.start()

    def _add(self, line: bytes) -> None:
        with self.cond:
            self.lines.append(line)
            self.cond.notify_all()

    def _sink(self, ev: dict) -> None:
        line = live.encode(ev)
        if len(line) <= MAX_LINE:
            self.last_ts = ev.get("ts")
            self._add(line)

    def _work(self, home: Path, timeout: float, runner) -> None:
        sid = live.HUB.subscribe(self._sink, page=True)  # nothing else crawls on this channel (the demo's daemon has its own)
        code: int | None = None
        why: str | None = None
        try:
            code = asyncio.run(asyncio.wait_for(runner(home, self.source), timeout))
        except TimeoutError:
            self.cancelled = True
            why = f"the look took longer than {timeout:g} s and was stopped"
        except Exception as e:  # noqa: BLE001 - the screen says the look failed and what kind of failure it was
            why = f"the look failed ({type(e).__name__})"
        finally:
            live.HUB.unsubscribe(sid)
        if why:
            self.last_ts = round(time.time(), 3)
            self._add(live.encode({"step": "done", "ts": self.last_ts, "source": self.source, "verdict": "failed",
                                   "look": True, "reason": why}))
        with self.cond:
            self.exit = code
            self.ended = time.time()
            self.cond.notify_all()

    def alive(self, now: float) -> bool:
        return self.ended is None or now - self.ended < LINGER_S

    def seen_by(self, since: float | None) -> bool:
        """True when the look has ended and a page that read up to ``since`` already has its last event."""
        return self.ended is not None and since is not None and self.last_ts is not None and since >= self.last_ts

    def follow(self, timeout: float):
        """Every line from the first, then each new one as it comes, until the look has ended. Yields b"" after
        ``timeout`` seconds without a line, so the caller can check that its reader is still there."""
        i = 0
        while True:
            with self.cond:
                if i >= len(self.lines) and self.ended is None:
                    self.cond.wait(timeout)
                batch = self.lines[i:]
                done = self.ended is not None
            i += len(batch)
            yield from batch
            if not batch and not done:
                yield b""
            if done and i >= len(self.lines):
                return


class Looks:
    """At most one look at a time, per server."""

    def __init__(self):
        self.lock = threading.Lock()
        self.run: LookRun | None = None

    def current(self, now: float) -> LookRun | None:
        r = self.run
        return r if r is not None and r.alive(now) else None


def _looks(site: Site) -> Looks:
    if not hasattr(site, "looks"):
        site.looks = Looks()  # type: ignore[attr-defined]
    return site.looks  # type: ignore[attr-defined]


# --- POST /api/look -----------------------------------------------------------------------------
def look_route(site: Site, body: dict) -> tuple[int, dict]:
    name, why = _one_line(body.get("source"), 80, "source")
    if why or not name:
        return _refuse(why or "say which source to look at", 400)
    looks = _looks(site)
    busy = looks.current(time.time())
    if busy is not None and busy.ended is None:
        return _refuse(f"a look at {busy.source} is already running (started {max(0, int(time.time() - busy.started))} s ago); "
                       "one look at a time", source=name)
    now = site.now()
    cfg = _config(site)
    conn = open_db(site.home)
    try:
        pf = preflight(site.home, cfg, conn, name, now)
    finally:
        conn.close()
    facts: dict[str, Any] = {"source": name, "host": pf.host, "url": pf.url, "every_s": LOOK_EVERY_S,
                             "last_look": pf.last_look, "next_allowed": pf.next_allowed}
    if pf.refusal:
        return _refuse(pf.refusal, code=pf.code, **facts)
    last = f"the last one was at {_stamp(site, pf.last_look)}" if pf.last_look else "none yet today or yesterday"
    lines = [f"fetch {pf.url} once, now, through every policy gate, robots.txt and every detector",
             f"host: {pf.host}",
             f"rate limit: one look per source per {LOOK_EVERY_S // 60} min ({last})",
             "nothing is stored: no items, no suggestions, no page text; one line in logs/fetch.jsonl (robots.txt "
             "and redirect requests in logs/requests.jsonl), "
             "counted in today's byte budget"]
    if not _confirmed(body):
        return _ok(f"Look at {name} now?", lines, written=False, **facts)
    with looks.lock:
        busy = looks.current(time.time())
        if busy is not None and busy.ended is None:
            return _refuse(f"a look at {busy.source} is already running; one look at a time", source=name)
        looks.run = LookRun(site.home, name, LOOK_TIMEOUT_S)
    return _ok(f"Looking at {name}", lines[:2] + ["the steps stream to the screen (GET /api/live)"], written=True,
               started=True, timeout_s=LOOK_TIMEOUT_S, **facts)


# --- GET /api/live ------------------------------------------------------------------------------
def _write(request, line: bytes) -> bool:
    try:
        request.wfile.write(line)
        request.wfile.flush()
        return True
    except OSError:
        return False


def _idle(reason: str, **extra) -> bytes:
    return live.encode({"step": "idle", "reason": reason, **extra})


def _daemon_alive(home: Path, now: float) -> bool:
    beat = control.read_heartbeat(home)
    if beat is None:
        return False
    return 0 <= now - beat["at"] <= max(ALIVE_MIN_S, ALIVE_TICKS * (beat["tick_s"] or 30))


def _relay_socket(request, path: Path) -> None:
    """The daemon socket's event lines, relayed to the page. The page's own connection is watched too: the moment the page
    closes it (it reconnects often), the daemon socket is closed and its viewer place is free again, not 15 s later."""
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sel = selectors.DefaultSelector()
    try:
        s.settimeout(PROBE_S)
        s.connect(str(path))
        sel.register(s, selectors.EVENT_READ, "daemon")
        sel.register(request.connection, selectors.EVENT_READ, "page")
        buf = b""
        while True:
            ready = sel.select(PROBE_S)
            if not ready:
                if not _write(request, b"\n"):
                    return
                continue
            if any(key.data == "page" for key, _ in ready):
                return  # the page closed its end, or sent bytes, which a page reading a stream never does
            chunk = s.recv(65536)
            if not chunk:
                return
            buf += chunk
            *whole, buf = buf.split(b"\n")
            if len(buf) > MAX_LINE:
                return
            out = b"".join(x + b"\n" for x in whole if x.startswith(b"{") and x.endswith(b"}"))
            if out and not _write(request, out):
                return
    finally:
        sel.close()
        s.close()


def _since(request) -> float | None:
    """``?since=<ts>``: the time stamp of the last event the page has. A finished look it has already seen is skipped."""
    raw = parse_qs(urlsplit(request.path).query).get("since", [""])[0][:32]
    try:
        v = float(raw)
    except ValueError:
        return None
    return v if math.isfinite(v) else None


def live_route(site: Site, request) -> tuple[int, dict] | None:
    origin = request.headers.get("Origin")
    if origin is not None and origin not in site.allowed_origins:
        return 403, {"error": "the live stream is for this page itself"}
    if not request.has_token():
        return 403, {"error": "missing or wrong token: reload the page"}
    run = _looks(site).current(time.time())
    if run is not None and run.seen_by(_since(request)):
        run = None
    if not request.begin_stream(NDJSON):
        return None
    if run is not None:
        for line in run.follow(PROBE_S):
            if not _write(request, line or b"\n"):
                return None
        return None
    path = live.socket_path(site.home)
    alive = _daemon_alive(site.home, time.time())
    if not live.supported() or not path.exists():
        _write(request, _idle("daemon not running" if not alive else "no viewer socket"))
        return None
    try:
        _relay_socket(request, path)
    except OSError:
        _write(request, _idle("daemon not running" if not alive else "no viewer socket"))
    return None


POST_ROUTES["/api/look"] = look_route
GET_ROUTES["/api/live"] = live_route
# The panel's files; web.Site reads STATIC after this module is imported, so they are served like app.js.
STATIC["/static/screen.js"] = ("screen.js", JS)
STATIC["/static/screen.css"] = ("screen.css", "text/css; charset=utf-8")
