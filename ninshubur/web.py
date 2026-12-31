# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""``ninshubur serve``: Ninshubur's own page, a local web page that shows what the crawler is doing.

Standard library only (``http.server``). The page is a few files under ``static/``; every number on it comes from one JSON,
``GET /api/state``, built by ``webstate.build_state`` (the same builder as ``ninshubur status --json``), and the page draws
every crawled string with ``textContent``, never as markup.

The contract with anyone who frames the page (Lunete shows it inside its own frame):

* it binds 127.0.0.1 only; the default port is 8790 (``--port`` or the config key ``serve.port``);
* ``GET /`` is the page, ``GET /api/state`` its JSON, ``GET /healthz`` is ``{"ok": true, "name": "ninshubur", "version": ...,
  "state": "ok"|"degraded"|"stopped", "since": <epoch s or null>, "why": [{"code", "text", "since"}, ...]}`` (``ok`` stays true
  while this page answers; ``why`` is empty when ``state`` is ``ok``, holds at most 5 rows and carries no page text and no URL (but ``address_gone`` names
  one address as host and path, and ``feed_unread`` a feed's host and a short mark;
  see ``health.py``); other GET paths come from ``GET_ROUTES``, which other modules fill (they can add a path, never replace one of these);
* the ``Content-Security-Policy`` header is ``default-src 'self'`` with no inline script, and ``frame-ancestors 'self'`` plus the
  origins in the config key ``serve.frame_ancestors`` (default ``http://127.0.0.1:8788 http://localhost:8788``);
* ``?parent=<URL>&theme=light|dark``: when the origin of ``parent`` is one of those origins the page drops its own top bar and
  shows ``Nodes ›`` as a link to ``parent`` (``target="_top"``); otherwise it shows a small "Ninshubur" bar. ``theme`` wins over
  the system's light or dark setting.

What guards it: a Host check (only ``127.0.0.1:<port>`` and ``localhost:<port>``, so a web page that makes the browser talk to
this port under another name, "DNS rebinding", gets nothing); no CORS headers, so no other page can read an answer; every POST
needs the token that was made when the server started (it travels in the page's own HTML, which only this origin can read) and
the page's own ``Origin``; and nothing here writes outside the data folder, through the same code the command line uses.
"""
from __future__ import annotations

import hmac
import html
import json
import re
import secrets
import socketserver
import sqlite3
import sys
import time
from collections.abc import Callable
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from . import __version__
from .config import Config, ConfigError, load_config
from .db import connect_readonly
from .home import data_home
from .policy import Policy, PolicyError
from .webstate import build_state, clean

DEFAULT_PORT = 8790
DEFAULT_FRAME_ANCESTORS = ("http://127.0.0.1:8788", "http://localhost:8788")
MAX_POST = 16 * 1024
_HALF = re.compile("[\ud800-\udfff]")
TOKEN_HEADER = "X-Ninshubur-Token"  # noqa: S105 - the name of a header, not a secret
JS = "text/javascript; charset=utf-8"
STATIC = {"/static/app.js": ("app.js", JS), "/static/writes.js": ("writes.js", JS), "/static/app.css": ("app.css", "text/css; charset=utf-8"),
          "/favicon.svg": ("logo.svg", "image/svg+xml"), "/static/logo.svg": ("logo.svg", "image/svg+xml")}
#: Write routes: path -> function(site, body) -> (status, json-able dict). ``webwrites`` fills it in when a ``Site`` is made.
POST_ROUTES: dict[str, Callable] = {}
#: Read routes: path -> function(site, request) -> (status, json-able dict), or None once the route has answered by itself
#: (a stream: ``request.begin_stream(ctype)``, then write to ``request.wfile``). ``request`` is the handler, so a route can
#: read ``request.headers`` (``request.has_token()`` checks the page's token), the query is ``urlsplit(request.path).query``.
#: The Host check runs before any route; the fixed paths above and the static files win over the registry; a route that
#: raises gets the same 503 (policy or config unreadable) or 500 (anything else, the exception type only) as ``/api/state``.
GET_ROUTES: dict[str, Callable] = {}


# --- the contract's small pieces ----------------------------------------------------------------
def origin_of(url: str) -> str | None:
    """``scheme://host[:port]`` of an http(s) URL, or None. No user name, no IPv6 literal (WebKit rejects one in a CSP source
    list), nothing that could carry a second CSP source or a directive."""
    try:
        sp = urlsplit(url.strip())
        port = sp.port
    except ValueError:
        return None
    host = sp.hostname or ""
    if sp.scheme not in ("http", "https") or not host or ":" in host or sp.username or sp.password:
        return None
    if not all((c.isascii() and c.isalnum()) or c in ".-" for c in host):  # a header is latin-1: "日本" would fail every answer
        return None
    return f"{sp.scheme}://{host}" + (f":{port}" if port else "")


def parse_frame_ancestors(value) -> tuple[tuple[str, ...], list[str]]:
    """The config value (a list or a space-separated string) as clean origins, plus what was dropped and why."""
    if value is None:
        return DEFAULT_FRAME_ANCESTORS, []
    items = value.split() if isinstance(value, str) else list(value) if isinstance(value, (list, tuple)) else None
    if items is None:
        return DEFAULT_FRAME_ANCESTORS, ["serve.frame_ancestors must be a list of origins like http://127.0.0.1:8788; using the default"]
    good, problems = [], []
    for it in items:
        o = origin_of(str(it)) if isinstance(it, str) else None
        if o is None or o != it.rstrip("/"):
            problems.append(f"serve.frame_ancestors: {str(it)[:60]!r} is not an origin like http://127.0.0.1:8788 (scheme, host, port; nothing else); left out")
        elif o not in good:
            good.append(o)
    return tuple(good), problems


def csp(frame_ancestors: tuple[str, ...]) -> str:
    """No inline script and no inline style: the page is files under ``static/``, so an injected tag or handler cannot run."""
    return ("default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; "
            "base-uri 'none'; form-action 'none'; object-src 'none'; frame-ancestors " + " ".join(("'self'", *frame_ancestors)))


def framed_parent(query: str, frame_ancestors: tuple[str, ...]) -> str:
    """The ``parent`` URL when its origin may frame this page (then the page links back to it), else ""."""
    raw = (parse_qs(query).get("parent") or [""])[0]
    if not raw or len(raw) > 2000 or origin_of(raw) not in frame_ancestors:
        return ""
    return urlsplit(raw)._replace(fragment="").geturl()


def theme_of(query: str) -> str:
    t = (parse_qs(query).get("theme") or [""])[0]
    return t if t in ("light", "dark") else ""


def _finite(obj):
    """``obj`` with every NaN and infinity replaced by None."""
    if isinstance(obj, float):
        return obj if obj - obj == 0 else None
    if isinstance(obj, dict):
        return {k: _finite(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_finite(v) for v in obj]
    return obj


def json_bytes(obj) -> bytes:
    """JSON that stays JSON wherever it ends up: ``<``, ``>`` and ``&`` are written as escapes, so a crawled ``<script>``
    is never a tag even to a reader that wrongly treats the answer as HTML."""
    try:
        s = json.dumps(obj, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    except ValueError:  # NaN or an infinity is not JSON: a browser's JSON.parse refuses the whole answer
        s = json.dumps(_finite(obj), ensure_ascii=False, separators=(",", ":"))
    return s.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026").encode("utf-8", "replace")


def read_state(home: Path, now: float) -> dict:
    """The page's state: the same builder as ``ninshubur status --json``, over a read-only connection."""
    policy = Policy.load(home)
    cfg = load_config(home, policy=policy, quiet_overlay=True)
    tz = str(cfg.get("timezone", default="UTC"))
    try:
        ZoneInfo(tz)
    except (ZoneInfoNotFoundError, ValueError):
        tz = "UTC"
    try:
        conn = connect_readonly(home)
    except (FileNotFoundError, sqlite3.Error):
        conn = None
    try:
        return build_state(home, policy, cfg, conn, now, tz=tz)
    finally:
        if conn is not None:
            conn.close()


def serve_settings(home: Path) -> tuple[int | None, tuple[str, ...], list[str]]:
    """``serve.port`` and ``serve.frame_ancestors`` from the config (defaults when it can't be read), plus what to warn about."""
    try:
        cfg = load_config(home, policy=Policy.load(home), quiet_overlay=True)
    except (PolicyError, ConfigError, OSError) as e:
        return None, DEFAULT_FRAME_ANCESTORS, [f"the config could not be read ({clean(e, 120)}); serving with the default port and frame origins"]
    return _serve_keys(cfg)


def _serve_keys(cfg: Config) -> tuple[int | None, tuple[str, ...], list[str]]:
    problems: list[str] = []
    port = cfg.get("serve", "port")
    if port is not None and not (type(port) is int and 1024 <= port <= 65535):
        problems.append("serve.port must be a whole number from 1024 to 65535; using the default")
        port = None
    anc, more = parse_frame_ancestors(cfg.get("serve", "frame_ancestors"))
    return port, anc, problems + more


# --- the server ---------------------------------------------------------------------------------
def _whole_text(body: object) -> object:
    """``body`` with each half of an emoji (a lone surrogate, left when a paste is cut in the middle of one) as U+FFFD: it can't be
    written as UTF-8, so an action would be done and then fail at its log line."""
    text = json.dumps(body, ensure_ascii=False)
    return json.loads(_HALF.sub("\ufffd", text)) if _HALF.search(text) else body


class Site(ThreadingHTTPServer):
    """One server, one data folder, one token. ``port=0`` takes a free port (tests)."""

    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, home: Path, port: int = DEFAULT_PORT, frame_ancestors: tuple[str, ...] = DEFAULT_FRAME_ANCESTORS, *,
                 now: Callable[[], float] = time.time, token: str | None = None):
        from . import webwrites  # noqa: F401 - registers the write routes in POST_ROUTES (it imports this module, so not at the top)
        super().__init__(("127.0.0.1", port), _Handler)
        self.home = Path(home)
        self.now = now
        self.frame_ancestors = tuple(frame_ancestors)
        self.token = token or secrets.token_urlsafe(24)
        self.port = self.server_address[1]
        self.allowed_hosts = {f"127.0.0.1:{self.port}", f"localhost:{self.port}"}
        self.allowed_origins = {"http://" + h for h in self.allowed_hosts}
        self.policy_header = csp(self.frame_ancestors)
        pkg = resources.files("ninshubur").joinpath("static")
        self.index = pkg.joinpath("index.html").read_text(encoding="utf-8")
        self.files = {path: (pkg.joinpath(name).read_bytes(), ctype) for path, (name, ctype) in STATIC.items()}

    def server_bind(self) -> None:
        """Without the lookup of this computer's name that HTTPServer does here: it can take half a minute on macOS."""
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]

    def handle_error(self, request, client_address) -> None:
        """A client that left (reset, broken pipe, a stalled read that timed out) is not an error of this page: the standard
        server prints a traceback for it, and a page left open in a browser tab produces thousands. Anything else still prints."""
        if isinstance(sys.exc_info()[1], (ConnectionError, TimeoutError)):
            return
        super().handle_error(request, client_address)

    def healthz(self) -> dict:
        """The ``state``, ``since`` and ``why`` of ``/healthz``. A health check that cannot run is reported, not hidden."""
        from . import health
        now = self.now()
        try:
            return health.read(self.home, now).as_json()
        except Exception:  # noqa: BLE001 - /healthz must answer while the page process lives
            return {"state": "degraded", "since": round(now),
                    "why": [{"code": "health_unreadable", "text": "The health check could not read the data folder.",
                             "since": round(now)}]}

    def render_index(self, query: str) -> bytes:
        parent = framed_parent(query, self.frame_ancestors)
        page = (self.index.replace("{{token}}", self.token).replace("{{parent}}", html.escape(parent, quote=True))
                .replace("{{theme}}", theme_of(query)).replace("{{version}}", html.escape(__version__, quote=True)))
        return page.encode("utf-8")


class _Handler(BaseHTTPRequestHandler):
    server: Site
    server_version = "ninshubur"
    sys_version = ""
    timeout = 30  # a half-open local connection cannot hold a thread forever

    def log_message(self, *args) -> None:  # keep the terminal quiet
        pass

    # -- answering ----------------------------------------------------------------------------
    def _send(self, status: int, ctype: str, body: bytes) -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", self.server.policy_header)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, obj, status: int = 200) -> None:
        self._send(status, "application/json; charset=utf-8", json_bytes(obj))

    def begin_stream(self, ctype: str, status: int = 200) -> bool:
        """Start an answer whose length is not known yet (the connection closes when it ends), with the same headers as
        every other answer. False for a HEAD request: the headers went out and the route should write nothing."""
        self._streaming = True
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", self.server.policy_header)
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        return self.command != "HEAD"

    def has_token(self) -> bool:
        """The request carries this start's token in its header (what every POST needs; a GET route may ask for it too)."""
        return hmac.compare_digest(self.headers.get(TOKEN_HEADER, "").encode(), self.server.token.encode())

    def _foreign_host(self) -> bool:
        if self.headers.get("Host", "") in self.server.allowed_hosts:
            return False
        self._json({"error": "this page answers only to 127.0.0.1 and localhost on its own port"}, HTTPStatus.MISDIRECTED_REQUEST)
        return True

    # -- GET ----------------------------------------------------------------------------------
    def do_GET(self) -> None:
        if self._foreign_host():
            return
        sp = urlsplit(self.path)
        site = self.server
        if sp.path == "/":
            return self._send(200, "text/html; charset=utf-8", site.render_index(sp.query))
        if sp.path == "/healthz":
            return self._json({"ok": True, "name": "ninshubur", "version": __version__, **site.healthz()})
        if sp.path == "/api/state":
            try:
                return self._json(read_state(site.home, site.now()))
            except (PolicyError, ConfigError) as e:
                return self._json({"error": "the policy or config could not be read", "detail": clean(e, 300)}, HTTPStatus.SERVICE_UNAVAILABLE)
            except Exception as e:  # noqa: BLE001 - the page says plainly that it could not read, and what kind of failure it was
                return self._json({"error": "the state could not be read", "detail": type(e).__name__}, HTTPStatus.INTERNAL_SERVER_ERROR)
        if sp.path in site.files:
            body, ctype = site.files[sp.path]
            return self._send(200, ctype, body)
        route = GET_ROUTES.get(sp.path)
        if route is None:
            return self._json({"error": "not found"}, HTTPStatus.NOT_FOUND)
        self._streaming = False
        try:
            answer = route(site, self)
        except (PolicyError, ConfigError) as e:
            if not self._streaming:
                self._json({"error": "the policy or config could not be read", "detail": clean(e, 300)}, HTTPStatus.SERVICE_UNAVAILABLE)
            return None
        except Exception as e:  # noqa: BLE001 - the same plain answer as /api/state: it failed, and what kind of failure it was
            if not self._streaming:
                self._json({"error": "the request failed", "detail": type(e).__name__}, HTTPStatus.INTERNAL_SERVER_ERROR)
            return None
        if answer is not None and not self._streaming:
            status, out = answer
            self._json(out, status)
        return None

    do_HEAD = do_GET

    # -- POST: Host, Origin, token, JSON, size; only then the route ---------------------------
    def _drop_body(self) -> None:
        """Take the body of a request that was refused before it was read, for at most a second. A connection closed on an
        unread body is reset, and Windows then drops the answer that was already sent."""
        length = self.headers.get("Content-Length", "")
        left = min(int(length), MAX_POST) if length.isascii() and length.isdigit() else 0
        until = time.monotonic() + 1
        try:
            while left > 0 and (wait := until - time.monotonic()) > 0:
                self.connection.settimeout(wait)
                got = len(self.rfile.read1(left))
                left = left - got if got else 0
        except OSError:  # it sent less than it said, or it is gone
            pass
        self.close_connection = True

    def do_POST(self) -> None:
        self._body_read = False
        self._post()
        if not self._body_read:
            self._drop_body()

    def _post(self) -> None:
        site = self.server
        if self._foreign_host():
            return
        if self.headers.get("Origin") not in site.allowed_origins:
            return self._json({"error": "a write must come from this page itself"}, HTTPStatus.FORBIDDEN)
        if not self.has_token():
            return self._json({"error": "missing or wrong token: reload the page"}, HTTPStatus.FORBIDDEN)
        if (self.headers.get("Content-Type") or "").split(";")[0].strip().lower() != "application/json":
            return self._json({"error": "send JSON"}, HTTPStatus.UNSUPPORTED_MEDIA_TYPE)
        length = self.headers.get("Content-Length", "")
        if not (length.isascii() and length.isdigit()) or int(length) > MAX_POST:  # "²".isdigit() is True and int("²") raises
            return self._json({"error": "body missing or too large"}, HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
        self._body_read = True
        try:
            body = _whole_text(json.loads(self.rfile.read(int(length)) or b"{}"))
        except (ValueError, RecursionError):  # a deeply nested body is not JSON this page will read
            return self._json({"error": "body must be JSON"}, HTTPStatus.BAD_REQUEST)
        route = POST_ROUTES.get(urlsplit(self.path).path)
        if route is None or not isinstance(body, dict):
            return self._json({"error": "no such action"}, HTTPStatus.NOT_FOUND)
        try:
            status, out = route(site, body)
        except Exception as e:  # noqa: BLE001 - a failed write says so, and nothing more than the kind of failure
            return self._json({"error": "the action failed", "detail": type(e).__name__}, HTTPStatus.INTERNAL_SERVER_ERROR)
        self._json(out, status)

    def _not_allowed(self) -> None:
        if not self._foreign_host():
            self._json({"error": "method not allowed"}, HTTPStatus.METHOD_NOT_ALLOWED)
        self._drop_body()

    do_PUT = do_DELETE = do_PATCH = do_OPTIONS = _not_allowed


# The Performance tab's route and its script register themselves (score.py), after the registries above exist.
from . import score as _score  # noqa: E402

_score.register()

# The Orders tab's read routes and script (the writes are in webwrites.py, which a Site imports).
from . import webstate as _webstate  # noqa: E402

_webstate.register_orders()


# --- the command --------------------------------------------------------------------------------
def run(port: int | None = None) -> int:
    """``ninshubur serve``: bind 127.0.0.1 and answer until Ctrl+C. Nothing is created or changed in the data folder."""
    if port is not None and not 1024 <= port <= 65535:
        print("--port must be a whole number from 1024 to 65535", file=sys.stderr)
        return 2
    home = data_home()
    cfg_port, ancestors, problems = serve_settings(home)
    for p in problems:
        print(f"warning: {p}", file=sys.stderr)
    want = port or cfg_port or DEFAULT_PORT
    try:
        site = Site(home, want, ancestors)
    except OSError as e:
        print(f"cannot listen on 127.0.0.1:{want}: {e.strerror or e}. Pick another with `ninshubur serve --port N` or the config key serve.port "
              "(8787 to 8789 belong to Trioditis and Lunete).", file=sys.stderr)
        return 2
    print(f"Ninshubur page: http://127.0.0.1:{site.port}/   (this machine only; data folder {home}; Ctrl+C stops it)", flush=True)
    try:
        site.serve_forever()
    except KeyboardInterrupt:
        print("stopped")
    finally:
        site.server_close()
    return 0
