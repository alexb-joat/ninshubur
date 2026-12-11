# SPDX-License-Identifier: AGPL-3.0-or-later
# Part of Ninshubur; additional terms under section 7 of the licence are in NOTICE.
"""The Crawler screen's feed: every step of a fetch as a small structured event, while someone is watching.

``HUB`` is one per process. The pipeline calls it at each step (fetch.py, schemas.project, schedule.py, ingest.py, look.py),
always behind the cheap check ``if HUB.on:``, so with nobody watching no event object is ever built. A watcher is a
function that takes the event dict: ``ninshubur look --stream`` subscribes one that prints JSON lines, and the daemon
serves the hub on an owner-only Unix socket, ``<data home>/run/live.sock``, one subscriber per connected viewer. A
watcher sees the events of its own ``channel`` only: one channel everywhere, except that ``ninshubur demo`` puts the
daemon it runs on a thread beside the page's looks on a channel of its own.

An event::

    {"seq": 7, "ts": 1764240000.123, "source": "acme-jobs", "step": "response",
     "url": "https://boards-api.greenhouse.io/v1/boards/acme/jobs?content=",
     "status": 200, "bytes": 41210, "ms": 380, "verdict": "ok", "reason": null}

Steps: ``robots``, ``request``, ``response``, ``transport_check``, ``byte_check``, ``page``, ``field``, ``taint``,
``parse``, ``item``, ``suggestion``, ``done``, and ``idle`` between fetches. ``url`` is scheme, host and path; query values
are dropped (names are kept, ``?content=``). While a viewer is connected, the decoded page text that passed the transport
and byte checks is sent too, as one ``page`` event (``kind`` ``json`` or ``html-text``, at most 256 KB, ``truncated`` when
cut). That text lives in memory and on the socket only: nothing here writes it anywhere, so "raw bodies never stored"
still holds. The existing logs (``logs/fetch.jsonl``, ``logs/policy.jsonl``) are written exactly as before.
"""
from __future__ import annotations

import asyncio
import contextvars
import itertools
import json
import os
import socket
import stat
import threading
import time
from collections.abc import Callable
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

PAGE_CAP = 256 * 1024  # bytes of page text per page event
HTML_INPUT_CAP = 4 * PAGE_CAP  # the most HTML the text tree reads: a 8 MB page costs a bounded parse on the daemon's loop
MAX_VIEWERS = 4
MAX_BUFFER = 1024 * 1024  # bytes queued for one viewer; past this it is dropped, never waited for
FIELD_EVENTS_MAX = 2000  # field events per document; more would flood a viewer without showing more
SOCKET_DIR = "run"
SOCKET_NAME = "live.sock"

#: The source the current task is working on, for events emitted deep in the pipeline (``schemas.project``) that are not
#: told which source they serve. Each asyncio task has its own copy, so concurrent sources don't mix.
current_source: contextvars.ContextVar[str | None] = contextvars.ContextVar("ninshubur_live_source", default=None)

#: The hub channel the current code emits on and subscribes to. Every command uses the one default channel; ``ninshubur
#: demo`` runs the daemon on a thread beside the page's looks and puts it on a channel of its own, so a look never shows
#: the daemon's events and the daemon's viewers never get the look's (nor are written to from the look's thread).
channel: contextvars.ContextVar[str | None] = contextvars.ContextVar("ninshubur_live_channel", default=None)
CALLERS = object()  # ``Hub.subscribe(on=...)`` left out: the subscriber's own channel


def clean_url(url: str | None) -> str | None:
    """Scheme, host and path of ``url``; query values dropped, names kept (``?tags=&page=``); no user info, no fragment."""
    if not url:
        return None
    try:
        sp = urlsplit(url)
        host = sp.hostname or ""
        port = f":{sp.port}" if sp.port else ""
    except ValueError:
        return None
    names = [k for k, _ in parse_qsl(sp.query, keep_blank_values=True)]
    query = ("?" + "&".join(f"{k}=" for k in names)) if names else ""
    return f"{sp.scheme}://{host}{port}{sp.path}{query}"[:2048]


MARKS_MAX = 3  # marked spans per field
MARK_CHARS = 120
#: The detector patterns whose match is the span to mark; codes whose finding carries the span as its detail are below.
_MARK_PATTERNS = {"prompt_injection": "_INJECTION", "active_html": "_HTML_ACTIVE", "shell_fragment": "_SHELL",
                  "private_key": "_PRIVATE_KEY", "api_key_like": "_API_KEY"}
_MARK_DETAIL = {"mixed_script", "url_ip_literal", "url_punycode", "url_userinfo"}


def taint_detail(raw, found) -> dict:
    """What one field's text set off, for its ``field`` event: ``taint``, the codes, and, while a viewer takes the page
    text, ``marks``: the parts of that text that matched, so the screen can mark the span itself. The marks are cut from
    the same text the viewer already gets in the ``page`` event, and like it they go nowhere else."""
    codes = list(dict.fromkeys(f.code for f in found))
    out: dict = {"taint": codes}
    if not HUB.wants_page or not isinstance(raw, str):
        return out
    from . import detectors
    marks: list[str] = []
    for f in found:
        hit = None
        pattern = getattr(detectors, _MARK_PATTERNS.get(f.code, ""), None)
        if pattern is not None:
            m = pattern.search(raw)
            hit = m.group(0) if m else None
        elif f.code in _MARK_DETAIL and f.detail:
            hit = f.detail
        elif f.code == "lookalike_host" and f.detail:
            hit = f.detail.split(" ~ ")[0]
        if hit and hit in raw and hit[:MARK_CHARS] not in marks:
            marks.append(hit[:MARK_CHARS])
        if len(marks) >= MARKS_MAX:
            break
    if marks:
        out["marks"] = marks
    return out


def encode(ev: dict) -> bytes:
    """One event as one line of JSON that stays data wherever it lands: every non-ASCII character, control character and
    bidi override is a ``\\u`` escape, and so are ``<``, ``>`` and ``&``. A crawled ``<script>`` or an ESC sequence can't
    act in a terminal, a log viewer or a page that wrongly reads the line as markup."""
    s = json.dumps(ev, ensure_ascii=True, separators=(",", ":"), default=str)
    return (s.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026") + "\n").encode("ascii")


def _cut(text: str, cap: int) -> tuple[str, bool]:
    raw = text.encode("utf-8")
    if len(raw) <= cap:
        return text, False
    return raw[:cap].decode("utf-8", errors="ignore"), True


def html_text(body: bytes) -> tuple[str, bool]:
    """HTML as the crawler's parser sees it: one line per element that holds text, indented by depth, ``tag: text``, and a
    link's target as plain text after it. Scripts, styles, frames and other active content never enter the tree
    (``parse.htmltree`` drops them), and character references are already decoded, so ``&lt;b&gt;`` is the text ``<b>``."""
    from .parse.htmltree import iter_nodes, parse_html
    cut = len(body) > HTML_INPUT_CAP
    doc = parse_html(body[:HTML_INPUT_CAP])
    lines: list[str] = []
    for n in iter_nodes(doc.root):
        t = n.own_text()
        href = n.attrs.get("href")
        if not t and not href:
            continue
        line = "  " * min(max(n.depth - 1, 0), 40) + f"{n.tag}: {t}"
        if href:
            line += f"  [link: {href}]"
        lines.append(line)
    return "\n".join(lines), cut or doc.limited


def page_event_fields(body: bytes, content_type: str | None) -> dict:
    """``kind``, ``text``, ``truncated`` and ``bytes`` for a page event. JSON is sent as its decoded text (the page draws it as
    a tree); anything else goes through the HTML text tree. Undecodable bytes become U+FFFD."""
    ct = (content_type or "").lower()
    head = body[:64].lstrip()
    if "json" in ct or head[:1] in (b"{", b"["):
        text, cut = _cut(body[: PAGE_CAP * 2].decode("utf-8", errors="replace"), PAGE_CAP)
        return {"kind": "json", "text": text, "truncated": cut or len(body) > PAGE_CAP * 2, "bytes": len(body)}
    tree, cut_in = html_text(body)
    text, cut = _cut(tree, PAGE_CAP)
    return {"kind": "html-text", "text": text, "truncated": cut or cut_in, "bytes": len(body)}


class Hub:
    """Fan-out of pipeline events to whoever is watching. ``on`` is the only thing a caller asks when nobody is."""

    def __init__(self) -> None:
        self._sinks: dict[int, tuple[Callable[[dict], None], bool, str | None]] = {}
        self._ids = itertools.count(1)
        self._seq = itertools.count(1)
        self._lock = threading.Lock()
        self.on = False  # a plain attribute, so the check at each step is one attribute read
        self.wants_page = False

    def subscribe(self, sink: Callable[[dict], None], *, page: bool = True, on: str | None | object = CALLERS) -> int:
        """Add a watcher. ``page=False``: it never gets the page text (``look`` without ``--stream``). ``on``: the channel
        it watches, the caller's own (``channel``) unless named. Returns its id."""
        on = channel.get() if on is CALLERS else on
        with self._lock:
            sid = next(self._ids)
            self._sinks[sid] = (sink, page, on)
            self._update()
        return sid

    def unsubscribe(self, sid: int) -> None:
        with self._lock:
            self._sinks.pop(sid, None)
            self._update()

    def _update(self) -> None:
        self.on = bool(self._sinks)
        self.wants_page = any(p for _, p, _ in self._sinks.values())

    @property
    def viewers(self) -> int:
        return len(self._sinks)

    def emit(self, step: str, *, source: str | None = None, url: str | None = None, status: int | None = None,
             nbytes: int | None = None, ms: int | None = None, verdict: str | None = None, reason: str | None = None,
             **extra) -> None:
        """Build one event and hand it to every watcher. A watcher that raises is dropped; a fetch never fails for it."""
        if not self.on:
            return
        ev = {"seq": next(self._seq), "ts": round(time.time(), 3), "source": source or current_source.get(), "step": step,
              "url": clean_url(url), "status": status, "bytes": nbytes, "ms": ms, "verdict": verdict, "reason": reason, **extra}
        self._deliver(ev, page=False)

    def page(self, *, source: str | None, url: str | None, body: bytes, content_type: str | None) -> None:
        """The decoded page text, to the watchers that take it. Called only after the transport and byte checks passed."""
        if not self.wants_page:
            return
        ev = {"seq": next(self._seq), "ts": round(time.time(), 3), "source": source or current_source.get(), "step": "page",
              "url": clean_url(url), "status": 200, "bytes": len(body), "ms": None, "verdict": "ok", "reason": None,
              **page_event_fields(body, content_type)}
        self._deliver(ev, page=True)

    def _deliver(self, ev: dict, *, page: bool) -> None:
        here = channel.get()
        with self._lock:
            sinks = list(self._sinks.items())
        for sid, (sink, takes_page, on) in sinks:
            if on != here or (page and not takes_page):
                continue
            try:
                sink(ev)
            except Exception:  # noqa: BLE001 - a broken or slow viewer is dropped, never allowed to stop a fetch
                self.unsubscribe(sid)


HUB = Hub()


# --- the daemon's socket -----------------------------------------------------------------------
def socket_path(home: Path) -> Path:
    return Path(home) / SOCKET_DIR / SOCKET_NAME


def supported() -> bool:
    """Unix sockets: Linux and macOS. Elsewhere the daemon runs without a live feed (the page says "no viewer socket")."""
    return os.name == "posix" and hasattr(socket, "AF_UNIX")


class _Dropped(Exception):
    pass


class LiveSocket:
    """The hub on ``<data home>/run/live.sock``: owner-only (0600 socket in a 0700 folder), at most ``MAX_VIEWERS`` viewers,
    removed when the daemon stops. Viewers only read: each gets one ``idle`` line on connect (``hello``) and then every
    event as a JSON line. A viewer that falls ``MAX_BUFFER`` bytes behind is cut off; the daemon never waits for one.
    A viewer past the cap takes the place of the one connected longest, which gets one ``closed`` line and is closed:
    every viewer is this user's own, and the newest is the one most likely still watching (a relay whose page left
    holds its place until it notices)."""

    def __init__(self, home: Path, *, hub: Hub = HUB, hello: Callable[[], dict] | None = None,
                 max_viewers: int = MAX_VIEWERS, max_buffer: int = MAX_BUFFER, log: Callable[[dict], None] | None = None):
        self.path = socket_path(home)
        self.hub = hub
        self.hello = hello
        self.max_viewers = max_viewers
        self.max_buffer = max_buffer
        self.log = log or (lambda rec: None)
        self.server: asyncio.base_events.Server | None = None
        self.writers: dict[asyncio.StreamWriter, None] = {}  # in the order they connected
        self.dropped = 0
        self.channel = channel.get()  # its viewers watch the channel of the daemon that built it

    async def start(self) -> bool:
        """Listen. False (and one policy-log line) when this system has no Unix sockets, the folder is not this user's, or
        another daemon already serves the socket."""
        if not supported():
            return False
        folder = self.path.parent
        try:
            folder.mkdir(mode=0o700, exist_ok=True)
            st = os.lstat(folder)
            if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid():
                self.log({"event": "live_socket_refused", "reason": f"{folder} is not a folder owned by this user"})
                return False
            os.chmod(folder, 0o700)
            if os.path.lexists(self.path):
                if not stat.S_ISSOCK(os.lstat(self.path).st_mode):
                    self.log({"event": "live_socket_refused", "reason": f"{self.path.name} exists and is not a socket"})
                    return False
                if _answers(self.path):
                    self.log({"event": "live_socket_refused", "reason": "another daemon already serves the live socket"})
                    return False
                os.unlink(self.path)  # left behind by a daemon that did not stop cleanly
            self.server = await asyncio.start_unix_server(self._viewer, path=str(self.path))
            os.chmod(self.path, 0o600)
        except OSError as e:
            self.log({"event": "live_socket_refused", "reason": f"{type(e).__name__}: {e.strerror or e}"[:200]})
            self.server = None
            return False
        return True

    async def close(self) -> None:
        for w in list(self.writers):
            w.transport.abort()
        if self.server is not None:
            self.server.close()
            try:
                await asyncio.wait_for(self.server.wait_closed(), timeout=2)
            except (TimeoutError, OSError):
                pass
            self.server = None
            try:
                os.unlink(self.path)
            except OSError:
                pass

    async def _viewer(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        while len(self.writers) >= self.max_viewers:
            oldest = next(iter(self.writers))
            self.writers.pop(oldest)
            try:
                oldest.write(encode({"step": "closed", "reason": f"a newer viewer took this place; at most {self.max_viewers} "
                                                                 "watch at once"}))
            except (ConnectionError, OSError, RuntimeError):
                pass
            oldest.transport.close()  # the line goes out first; a viewer that reads nothing is cut off a moment later
            asyncio.get_running_loop().call_later(1.0, oldest.transport.abort)
        self.writers[writer] = None

        def send(ev: dict) -> None:
            if writer.is_closing():
                raise _Dropped
            writer.write(encode(ev))
            if writer.transport.get_write_buffer_size() > self.max_buffer:
                self.dropped += 1
                writer.transport.abort()
                raise _Dropped

        sid = None
        try:
            if self.hello is not None:
                try:
                    writer.write(encode(self.hello()))
                except Exception:  # noqa: BLE001, S110 - a hello that can't be built leaves the viewer with the live events
                    pass
            sid = self.hub.subscribe(send, on=self.channel)
            while await reader.read(4096):  # a viewer only reads; anything it sends is discarded, EOF ends it
                pass
        except (ConnectionError, OSError):
            pass
        finally:
            if sid is not None:
                self.hub.unsubscribe(sid)
            self.writers.pop(writer, None)
            writer.transport.abort()


def _answers(path: Path) -> bool:
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(0.5)
    try:
        s.connect(str(path))
        return True
    except OSError:
        return False
    finally:
        s.close()
