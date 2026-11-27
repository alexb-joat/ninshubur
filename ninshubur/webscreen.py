"""The Crawler screen's two routes: ``POST /api/look`` starts a look, ``GET /api/live`` streams what the crawler does.

``POST /api/look`` is a write like every other (Host, Origin and token checked by ``web``; preview, then ``confirm: true``).
The preview names the source, its host and the rate limit, or says why a look would be refused, and writes nothing. A
confirmed look runs ``python -m ninshubur look SOURCE --stream`` as a child process (one at a time, stopped after 60 s);
its output lives in this process's memory only, for as long as the look runs and a short while after.

``GET /api/live`` answers with newline-delimited JSON, one event per line, until the page closes it: the look's events
while one runs (from its first line, so a page that asks a moment late misses nothing), otherwise the events of the
daemon's live socket (``<data home>/run/live.sock``), otherwise one ``{"step": "idle", "reason": ...}`` line. It needs the
page's token in the ``X-Ninshubur-Token`` header (``fetch()`` can send one, ``EventSource`` cannot), and a request that
names another origin is refused. Page text is relayed as the JSON strings the crawler wrote; nothing here parses or
renders it, and nothing here writes it anywhere.
"""
from __future__ import annotations

import os
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import ninshubur

from . import control, live
from .look import LOOK_EVERY_S, open_db, preflight
from .web import GET_ROUTES, POST_ROUTES, Site
from .webstate import ALIVE_MIN_S, ALIVE_TICKS
from .webwrites import _config, _confirmed, _ok, _one_line, _refuse, _stamp

LOOK_TIMEOUT_S = 60.0
LINGER_S = 30.0  # a finished look's events stay readable this long, for a page that asks a moment late
MAX_LINE = 2 * 1024 * 1024  # 256 KB of page text, every character escaped, fits with room to spare
PROBE_S = 15.0  # with nothing to relay for this long, an empty line checks that the page is still reading
NDJSON = "application/x-ndjson"


def child_argv(source: str) -> list[str]:
    """The look's command line (tests replace this to run against fixtures, or to run a child that never ends)."""
    return [sys.executable, "-m", "ninshubur", "look", source, "--stream"]


class LookRun:
    """One running look: the child, the lines it printed, and who is waiting for more."""

    def __init__(self, source: str, argv: list[str], home: Path, timeout: float, now: Callable[[], float]):
        self.source = source
        self.started = now()
        self.ended: float | None = None
        self.exit: int | None = None
        self.lines: list[bytes] = []
        self.cond = threading.Condition()
        self._now = now
        env = {**os.environ, "NINSHUBUR_HOME": str(home), "PYTHONUNBUFFERED": "1"}
        # the child runs this very copy of the code, whatever is installed on the path
        env["PYTHONPATH"] = os.pathsep.join([str(Path(ninshubur.__file__).resolve().parent.parent), env.get("PYTHONPATH", "")]).rstrip(os.pathsep)
        self.proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,  # noqa: S603 - our own command line, no shell
                                     env=env, start_new_session=True)
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()
        threading.Thread(target=self._watch, args=(timeout,), daemon=True).start()

    def _add(self, line: bytes) -> None:
        with self.cond:
            self.lines.append(line)
            self.cond.notify_all()

    def _read(self) -> None:
        out = self.proc.stdout
        if out is None:
            return
        for raw in iter(lambda: out.readline(MAX_LINE + 1), b""):
            line = raw.rstrip(b"\r\n")
            if len(raw) > MAX_LINE or not (line.startswith(b"{") and line.endswith(b"}")):
                continue  # only whole event lines are relayed
            self._add(line + b"\n")

    def _watch(self, timeout: float) -> None:
        try:
            code = self.proc.wait(timeout)
            timed_out = False
        except subprocess.TimeoutExpired:
            self.proc.kill()
            code = self.proc.wait()
            timed_out = True
        self.reader.join(2)  # the reader takes the last lines first
        if timed_out:
            self._add(live.encode({"step": "done", "source": self.source, "verdict": "failed", "look": True,
                                   "reason": f"the look took longer than {timeout:g} s and was stopped"}))
        elif code and not any(b'"step":"done"' in x for x in self.lines[-3:]):
            self._add(live.encode({"step": "done", "source": self.source, "verdict": "failed", "look": True,
                                   "reason": f"the look ended with exit code {code} before saying why"}))
        with self.cond:
            self.exit = code
            self.ended = self._now()
            self.cond.notify_all()

    def alive(self, now: float) -> bool:
        return self.ended is None or now - self.ended < LINGER_S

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
             "nothing is stored: no items, no suggestions, no page text; one line in logs/fetch.jsonl, "
             "counted in today's byte budget"]
    if not _confirmed(body):
        return _ok(f"Look at {name} now?", lines, written=False, **facts)
    with looks.lock:
        busy = looks.current(time.time())
        if busy is not None and busy.ended is None:
            return _refuse(f"a look at {busy.source} is already running; one look at a time", source=name)
        looks.run = LookRun(name, child_argv(name), site.home, LOOK_TIMEOUT_S, time.time)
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
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        s.settimeout(PROBE_S)
        s.connect(str(path))
        buf = b""
        while True:
            try:
                chunk = s.recv(65536)
            except TimeoutError:
                if not _write(request, b"\n"):
                    return
                continue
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
        s.close()


def live_route(site: Site, request) -> tuple[int, dict] | None:
    origin = request.headers.get("Origin")
    if origin is not None and origin not in site.allowed_origins:
        return 403, {"error": "the live stream is for this page itself"}
    if not request.has_token():
        return 403, {"error": "missing or wrong token: reload the page"}
    run = _looks(site).current(time.time())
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
