# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""The only module that opens a network connection.

Per FetchPlan: policy gate -> robots.txt -> per-host pacing -> conditional request with
``follow_redirects=False`` -> streamed read under a byte cap with a decompression guard ->
transport detectors -> fetch_state / ledger / fetches row / fetch.jsonl. Nothing here ever
follows a URL that came out of content; adapters template URLs from identifiers.
"""
from __future__ import annotations

import asyncio
import functools
import hashlib
import ipaddress
import json
import math
import os
import re
import socket
import sqlite3
import string
import time
import zlib
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from http.cookiejar import CookieJar, DefaultCookiePolicy
from pathlib import Path
from urllib.parse import unquote, urljoin, urlsplit

import httpx

from . import detectors
from .adapters.base import AdapterSpec, Fetched, FetchPlan
from .config import ROBOTS_TOKEN, Config, SourceConfig
from .db import ledger_add, ledger_sum
from .live import HUB
from .logs import JsonlLog, now_iso
from .pace import HOLD_MAX_S, NoTurn, SharedPace, pace_path, unreadable_remedy
from .pageview import view_of
from .parse.feedxml import declares_latin1
from .policy import Policy, Refusal, check_url, host_of, resolve_dots, same_site

HARD_CAP = 8_000_000
MAX_VALIDATOR = 1024  # characters of an ETag or Last-Modified kept and sent back
ROBOTS_CAP = 512_000  # RFC 9309 2.5: the parsing limit MUST be at least 500 KiB; this is exactly that
ROBOTS_MAX_HOPS = 5  # RFC 9309 2.3.1.2: follow at least five consecutive redirects
ROBOTS_UNREACHABLE_TTL_S = 600
OTHER_ANSWERS = frozenset(range(201, 300)) - {204, 205}  # to a robots.txt: 2xx with a body, though not a plain 200
CRAWL_DELAY_MAX_S = 600.0  # a robots.txt Crawl-delay longer than this refuses the host's requests (robots_crawl_delay): it is not waited out
REDIRECT_CODES = {301, 302, 303, 307, 308}
HEADERS_AT = "ninshubur_headers_at"  # set on a response while someone watches: when its headers arrived
DECODE_STEP = 65_536  # most bytes one gzip step may produce: a bomb is caught 64 KB past the cap, not 64 MB
BREAKER_ERRORS = 5
BREAKER_WINDOW_S = 600
BREAKER_PAUSE_S = 3600


@dataclass
class HostState:
    last_request_at: float = 0.0
    retry_after_until: float = 0.0
    errors: list[float] = field(default_factory=list)
    paused_until: float = 0.0
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)


def resolve_host(host: str) -> list[str]:
    try:
        return sorted({ai[4][0] for ai in socket.getaddrinfo(host, 443, proto=socket.IPPROTO_TCP)})
    except socket.gaierror:
        return []


def reachable(host: str) -> bool:
    """Whether ``host`` resolves and this machine has a route to it. Both checks stay on this machine: the DNS
    lookup a fetch makes anyway, and a UDP connect, which picks a route without sending anything."""
    for addr in resolve_host(host):
        family = socket.AF_INET6 if ":" in addr else socket.AF_INET
        try:
            with socket.socket(family, socket.SOCK_DGRAM) as s:
                s.connect((addr.split("%", 1)[0], 443))
            return True
        except OSError:
            continue
    return False


RETRY_AFTER_DEFAULT_S = 60.0
RETRY_AFTER_WAIT_MAX_S = 600.0  # a host asking for no more than this is waited for in place; longer and its requests are refused until then
TIMER_EARLY_S = 0.1  # how much before its time a sleep may end
PAUSES_MAX = 5  # a request that paused this often and still finds the wait on is refused
RETRY_AFTER_MAX_S = HOLD_MAX_S  # the longest a Retry-After is kept: a mistaken or hostile header can't park a host for years


class HostHeld(Exception):
    """The host asked, by Retry-After, not to be asked again for longer than is waited out in place. No HTTP or OS
    error: nothing was sent, and it says nothing about the host's health or its robots.txt."""

    def __init__(self, host: str, seconds: float):
        super().__init__(f"{host} asked to wait (Retry-After): not asked for another {seconds:.0f} s")
        self.host = host


def retry_after_s(value: str | None, now: float) -> float:
    """Seconds a ``Retry-After`` header asks for (RFC 9110 10.2.3: a number of seconds or an HTTP date), 60 when it is
    absent or cannot be read. A date in the past, or a negative number, asks for none."""
    value = (value or "").strip()
    if not value:
        return RETRY_AFTER_DEFAULT_S
    try:
        seconds = float(value)
    except ValueError:
        try:
            at = parsedate_to_datetime(value)
        except (TypeError, ValueError, IndexError, OverflowError):
            return RETRY_AFTER_DEFAULT_S
        seconds = at.replace(tzinfo=at.tzinfo or UTC).timestamp() - now
    if math.isnan(seconds):
        return RETRY_AFTER_DEFAULT_S
    return max(0.0, seconds)


def _ms(seconds: float) -> int:
    return max(0, int(round(seconds * 1000)))


def _timing(resp, t_req: float, t_sent: float, t_end: float) -> dict:
    """Where a response's time went, for the Crawler screen: ``pause_ms`` waiting for this host's polite slot (crawl
    delay, one request at a time), ``wait_ms`` from sending until the server's headers arrived, ``recv_ms`` reading the body."""
    out = {"pause_ms": _ms(t_sent - t_req)}
    at = resp.extensions.get(HEADERS_AT) if resp is not None else None
    if isinstance(at, (int, float)):
        out["wait_ms"] = _ms(at - t_sent)
        out["recv_ms"] = _ms(t_end - at)
    return out


def root_cause(e: BaseException) -> str:
    """The innermost reason behind a network error ("[Errno -3] Temporary failure in name resolution"), not
    httpx's wrapper ("All connection attempts failed").

    httpcore's pool re-raises a failed connect ``from None``, which hides the socket error from ``__cause__`` but
    not from ``__context__``. So the innermost error with an errno (a socket or TLS error) is looked for in both;
    without one, ``from None`` is respected and our own messages ("no complete answer within 20 s") stand."""
    x, walked, found = e, set(), None
    while x is not None and id(x) not in walked:
        walked.add(id(x))
        if isinstance(x, OSError) and x.errno is not None:
            found = x
        x = x.__cause__ if x.__cause__ is not None else x.__context__
    if found is not None:
        return str(found)[:160]
    while True:
        inner = e.__cause__ if e.__cause__ is not None else (None if e.__suppress_context__ else e.__context__)
        if inner is None:
            break
        e = inner
    return (str(e) or type(e).__name__)[:160]


# Denied whatever this Python's ipaddress tables say (they changed in 3.11.10/3.12.4/3.13): ranges that tunnel to,
# translate to, or stand for addresses that are not on the public internet.
DENIED_NETWORKS = tuple(ipaddress.ip_network(n) for n in (
    "100.64.0.0/10",    # carrier-grade NAT
    "192.0.0.0/24",     # IETF protocol assignments
    "198.18.0.0/15",    # benchmarking
    "64:ff9b::/96",     # NAT64: a public-looking v6 address that a gateway turns into any v4 one, 127.0.0.1 included
    "64:ff9b:1::/48",   # local-use NAT64
    "2002::/16",        # 6to4: embeds a v4 address
    "2001::/32",        # Teredo: embeds a v4 address
    "fec0::/10",        # site-local (deprecated, still routed on some networks)
    "::/96",            # v4-compatible (deprecated)
    "3fff::/20",        # documentation (RFC 9637); Python 3.11.9's address tables don't list it
))


def is_public_address(addr: str) -> bool:
    try:
        ip = ipaddress.ip_address(addr.split("%", 1)[0])
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        return is_public_address(str(ip.ipv4_mapped))  # by its v4 form: Python 3.11.9 calls every mapped address private
    if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_reserved or ip.is_unspecified:
        return False
    if any(ip.version == n.version and ip in n for n in DENIED_NETWORKS):
        return False
    return True


class AddressRefused(httpx.ConnectError):
    """The pinned-address check refused a connection: an address that is not public, or no address to use."""


class NameNotResolved(httpx.ConnectError):
    """The host's name did not resolve (DNS down, Wi-Fi not back after a wake, or no such name). Nothing was sent.
    Kept apart from ``AddressRefused``: a failed lookup is the network's answer, not an attempt to reach a denied
    address, so the explorer's tripwire must not count it."""


STOPPED = "stopped"  # Fetched.error when the global STOP file (control.py) refused the request


class FetchStopped(httpx.TransportError):
    """The global STOP file exists: no request is sent."""


def validator(value: str | None) -> str | None:
    """``value`` (an ETag or Last-Modified) when it can be sent back as it came: printable ASCII, at most
    ``MAX_VALIDATOR`` characters. Otherwise None: it is neither stored nor sent, and the next request asks for the page."""
    if value and len(value) <= MAX_VALIDATOR and all(" " <= c <= "~" for c in value):
        return value
    return None


def redirect_target(base: str, location: str) -> str | None:
    """The address a ``Location`` header points at, or None when it cannot be read as one."""
    try:
        return urljoin(base, location)
    except ValueError:
        return None


class StopFileTransport(httpx.AsyncBaseTransport):
    """Refuses every request while the global STOP file (or any other it is given) exists. It is the outermost transport, so it is asked right
    before each request (robots.txt and redirect hops included), not once per run."""

    def __init__(self, inner: httpx.AsyncBaseTransport, *stop_files: Path):
        self.inner = inner
        self.stop_files = stop_files

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if any(p.exists() for p in self.stop_files):
            raise FetchStopped(f"{self.stop_files[0].name} exists: all fetching is stopped (`ninshubur resume` starts it again)",
                               request=request)
        return await self.inner.handle_async_request(request)

    async def aclose(self) -> None:
        await self.inner.aclose()


class DeadlineExceeded(httpx.TimeoutException):
    """A request ran past ``fetch.request_deadline_s`` (connect, headers and body together)."""


class PinnedTransport(httpx.AsyncBaseTransport):
    """Connects to the address the gate checked, never to a second DNS answer.

    The URL's host becomes the checked IP; TLS still verifies the certificate against the name (httpcore's
    ``sni_hostname`` extension) and the Host header still names it. Without this, the address check and the
    connection made two DNS lookups, and a name could answer public for the first and private for the second
    (DNS rebinding). The inner transport keeps no idle connections: a connection opened for one name is never
    reused for another name that shares its address."""

    def __init__(self, inner: httpx.AsyncBaseTransport, pin: Callable[[str], list[str]]):
        self.inner = inner
        self.pin = pin

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        url = request.url
        name = url.host
        if url.scheme != "https" or url.port not in (None, 443):
            raise AddressRefused(f"{url.scheme}://{name}:{url.port}: only https on port 443 is fetched", request=request)
        last: httpx.ConnectError | None = None
        for addr in self.pin(name)[:2]:  # at most two tries, IPv4 first; no second lookup, no address the gate didn't check
            ext = dict(request.extensions)
            ext["sni_hostname"] = name
            pinned = httpx.Request(request.method, url.copy_with(host=addr), headers=request.headers,
                                   stream=request.stream, extensions=ext)
            try:
                return await self.inner.handle_async_request(pinned)
            except httpx.ConnectError as e:
                last = e
        raise last or AddressRefused(f"{name}: no address to connect to", request=request)

    async def aclose(self) -> None:
        await self.inner.aclose()


class BoundedDecoder:
    """Content decoding in steps of at most ``DECODE_STEP`` output bytes.

    httpx decodes each network chunk whole, and gzip expands up to about 1000x, so one 64 KB chunk could become 64 MB
    before any cap was checked. Only what the fetcher asks for (``Accept-Encoding: gzip``) is decoded: br, zstd,
    deflate or stacked encodings raise ValueError, and the response is refused unread."""

    def __init__(self, content_encoding: str | None):
        enc = (content_encoding or "").strip().lower()
        self._fed = False
        if enc in ("", "identity"):
            self._z = None
        elif enc in ("gzip", "x-gzip"):
            self._z = zlib.decompressobj(16 + zlib.MAX_WBITS)
        else:
            raise ValueError(enc[:40])

    def steps(self, data: bytes) -> Iterable[bytes]:
        if self._z is None:
            if data:
                yield data
            return
        self._fed = self._fed or bool(data)
        while data:
            if self._z.eof:  # a gzip body may be several members one after another (RFC 1952 2.2); other bytes after one are ignored
                if data[:2] != b"\x1f\x8b" and data != b"\x1f":
                    return
                self._z = zlib.decompressobj(16 + zlib.MAX_WBITS)
            out = self._z.decompress(data, DECODE_STEP)
            data = self._z.unused_data if self._z.eof else self._z.unconsumed_tail
            if out:
                yield out

    def complete(self) -> bool:
        """False when gzip bytes came and the last member never ended: the body was cut short."""
        return self._z is None or not self._fed or self._z.eof


def both_names(host: str) -> set[str]:
    """The two addresses of ``host``'s site, plain and ``www.`` (``same_site``): the one often leads to the other."""
    plain = host.removeprefix("www.")
    return {host, plain, f"www.{plain}"}


class HostGate:
    """Serialises requests per host and enforces the slowest of every delay rule."""

    def __init__(self, per_host_rps: float, sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
                 now: Callable[[], float] = time.time, shared: SharedPace | None = None):
        self.min_gap = 1.0 / max(0.01, per_host_rps)
        self.sleep = sleep
        self.now = now
        self.shared = shared  # pace.py: the same clock in every process on this data folder
        self.hosts: dict[str, HostState] = {}
        # Set by a caller that asks several names at once (the explorer): names that share an address then take turns too.
        self.addresses: Callable[[str], Iterable[str]] | None = None
        self.address_locks: dict[str, asyncio.Lock] = {}

    @asynccontextmanager
    async def _at_address(self, host: str) -> AsyncIterator[None]:
        """Hold the lock of every address ``host`` resolves to, in one order, so two holders can't wait for each other."""
        held: list[asyncio.Lock] = []
        try:
            for addr in sorted(self.addresses(host)) if self.addresses else ():
                lock = self.address_locks.setdefault(addr, asyncio.Lock())
                await lock.acquire()
                held.append(lock)
            yield
        finally:
            for lock in reversed(held):
                lock.release()

    def state(self, host: str) -> HostState:
        return self.hosts.setdefault(host, HostState())

    def paused(self, host: str) -> float:
        st = self.state(host)
        return max(0.0, st.paused_until - self.now())

    async def wait(self, host: str, min_delay: float, crawl_delay: float | None) -> float:
        """Take a turn for ``host`` and wait for it. The host's Retry-After is read again after the turn has come, right
        before the request leaves: another run may have been told to wait while this one slept."""
        st = self.state(host)
        gap = max(self.min_gap, min_delay, crawl_delay or 0.0)
        waited = 0.0
        for _ in range(PAUSES_MAX):
            now = self.now()
            held = self.held(host)
            if held > RETRY_AFTER_WAIT_MAX_S:
                raise HostHeld(host, held)
            due = max(min(st.last_request_at, now) + gap, now + held)  # min: the clock may have gone back since that request
            if self.shared is not None:  # book the start with every other process on this data folder; None: keep our own pace
                booked = self.shared.claim(host, gap, max(now, due))
                if booked is not None:
                    due = booked
            delay = max(0.0, due - now)
            if delay > 0:
                await self.sleep(delay)
                waited += delay
            left = self.held(host)
            if 0 < left <= TIMER_EARLY_S:  # the timer woke a moment before the time: sleep that out, the turn is still ours
                await self.sleep(left)
                left = self.held(host)
            if left <= 0:
                break  # nothing may be awaited between this and the request
        else:  # every pause ended and the wait was still on (a clock set back each time)
            raise HostHeld(host, self.held(host))
        st.last_request_at = self.now()
        return waited

    @asynccontextmanager
    async def slot(self, host: str, min_delay: float, crawl_delay: float | None) -> AsyncIterator[float]:
        """One request at a time per host, across every source sharing this fetcher: hold the host's lock, wait out
        its delays, and keep the lock until the request is done. Yields the delay waited. With ``addresses`` set, the same
        holds for each address the host is at: a redirect to another name can lead where a request is already open.
        With a shared pace all of this holds across processes too (``SharedPace.turn``). Raises ``NoTurn``."""
        async with self.state(host).lock, self._at_address(host):
            if self.shared is None:
                yield await self.wait(host, min_delay, crawl_delay)
                return
            # the name first, then its addresses in one order: nobody who holds an address waits for a name
            addrs = sorted(self.addresses(host)) if self.addresses else []
            async with self.shared.turn([f"host {host}", *(f"address {a}" for a in addrs)]):
                yield await self.wait(host, min_delay, crawl_delay)

    def note_error(self, host: str) -> bool:
        st = self.state(host)
        now = self.now()
        st.errors = [t for t in st.errors if t > now - BREAKER_WINDOW_S] + [now]
        if len(st.errors) >= BREAKER_ERRORS:
            st.paused_until = now + BREAKER_PAUSE_S
            st.errors.clear()
            return True
        return False

    def note_retry_after(self, host: str, seconds: float) -> None:
        st = self.state(host)
        st.retry_after_until = max(st.retry_after_until, self.now() + min(seconds, RETRY_AFTER_MAX_S))
        if self.shared is not None:  # kept on disk, so a restart or another process waits it out too
            self.shared.hold(host, st.retry_after_until)

    def held_hosts(self) -> set[str]:
        """The hosts that are not asked at all for now: their Retry-After is longer than is waited out in place."""
        later = self.now() + RETRY_AFTER_WAIT_MAX_S
        here = {h for h, st in self.hosts.items() if st.retry_after_until > later}
        held = here | (self.shared.holds_past(later) if self.shared is not None else set())
        return {name for host in held for name in both_names(host)}

    def held(self, host: str) -> float:
        """Seconds until ``host``'s Retry-After has passed, 0 when it asked for none, infinite when the stored waits
        can't be read. A wait asked for under one of the site's two names (``both_names``) holds the other too."""
        names = both_names(host)
        until = max(self.hosts[n].retry_after_until if n in self.hosts else 0.0 for n in names)
        if self.shared is not None:
            stored = self.shared.held_until(*names)
            if stored is None:  # another run may have been told to wait and we can't tell: wait, don't send
                return math.inf
            until = max(until, stored)
        return max(0.0, min(until - self.now(), RETRY_AFTER_MAX_S))  # capped again: the clock may have gone back


def reviewed_prefix(path: str, prefixes: tuple[str, ...]) -> str | None:
    """The reviewed prefix that covers ``path`` on whole path segments (``/api`` covers ``/api`` and ``/api/query``, not
    ``/apiary``), or None. Nothing is guessed about how a server would read an odd path: one with a backslash, an escaped
    dot, slash or backslash, a ``;`` or a ``.``, ``..`` or empty segment is covered by nothing."""
    if not prefixes or not path.startswith("/") or "\\" in path or ";" in path:
        return None
    low = path.lower()
    if any(esc in low for esc in ("%2e", "%2f", "%5c")):
        return None
    segs = path[1:].split("/")
    if segs[-1] == "":
        segs = segs[:-1]  # one trailing slash
    if not segs or any(s in ("", ".", "..") for s in segs):
        return None
    for prefix in prefixes:
        want = prefix[1:].rstrip("/").split("/")
        if segs[:len(want)] == want:
            return prefix
    return None


@dataclass
class RobotsGroup:
    """One group of a robots.txt: its user-agent names (lower case), its rules as (allow, pattern) in file order, and
    its Crawl-delay in seconds, if it gives a usable one."""
    agents: list[str] = field(default_factory=list)
    rules: list[tuple[bool, str]] = field(default_factory=list)
    delay: float | None = None


def _robots_lines(body: str) -> list[str]:
    """The lines of a robots.txt after a leading byte order mark. A line ends at LF, CRLF or a lone CR only:
    ``str.splitlines`` also ends one at a form feed, U+2028 and six other characters, which turned the rest of a comment
    line into a live rule (``# note<FF>Allow: /private`` allowed a disallowed path)."""
    return body.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n").split("\n")


def _typos(word: str) -> set[str]:
    """``word`` with one letter missing, doubled or added, wrong, or swapped with its neighbour."""
    cuts = [(word[:i], word[i:]) for i in range(len(word) + 1)]
    letters = string.ascii_lowercase
    return ({a + b[1:] for a, b in cuts if b} | {a + b[1] + b[0] + b[2:] for a, b in cuts if len(b) > 1}
            | {a + c + b[1:] for a, b in cuts if b for c in letters} | {a + c + b for a, b in cuts for c in letters})


# Every spelling of a key that is taken for it when the slips are put right. ``allow`` has none: a doubt never allows.
_SLIPS = {typo: key for key in ("disallow", "useragent", "crawldelay") for typo in _typos(key)} | {
    "dissalow": "disallow", "disallowed": "disallow", "allow": "allow"}
_SLIP_KEYS = tuple(re.compile(rf"\s*({words})([\s:=：]*)(.*)", re.S)
                   for words in (r"[^\s:=：/*]+", r"[^\s:=：/*]+\s+[^\s:=：/*]+"))


def _robots_field(raw: str, slips: bool) -> tuple[str, str] | None:
    """One line's key (lower case, without ``-``, ``_`` and spaces) and value, or None for a line that has none. With
    ``slips``, a line that is no rule as written is read with its slip put right: a missing colon (``Disallow /private``;
    the value is then the first word, which covers every path the whole would) and a misspelt key (``_SLIPS``)."""
    line = raw.split("#", 1)[0]
    key, sep, value = line.partition(":")
    key = key.strip().lower().replace("-", "").replace("_", "").replace(" ", "")
    if slips and not (sep and key in ("useragent", "allow", "disallow", "crawldelay")):
        for pattern in _SLIP_KEYS:
            m = pattern.match(line)
            name = _SLIPS.get("".join(c for c in m[1].lower() if c.isalpha())) if m and len(m[1]) < 40 else None
            if name:
                rest = m[3].strip()
                whole = name == "crawldelay" or not rest or any(c in m[2] for c in ":=：")
                return name, rest if whole else rest.split()[0]
    return (key, value.strip()) if sep else None


_DELAY_RE = re.compile(r"(\d*[.,]?\d+|\d+)[.,]?\s*(?:(?:-|to)\s*(\d*[.,]?\d+))?\s*([a-z]*)", re.I | re.A)


def _loose_delay(value: str) -> float | None:
    """The seconds a Crawl-delay means that is no plain number, or None. A comma is the decimal mark (``1,5``) unless it
    can only part thousands (``1,000``), of a range the longer end counts, and a unit in minutes, hours, days or milliseconds is
    turned into seconds; any other word after the number is taken for seconds."""
    m = _DELAY_RE.match(value.strip("\"'= \t")[:80])
    if m is None:
        return None
    ends = [float(x.replace(",", "") if re.fullmatch(r"[1-9]\d{0,2},\d{3}", x) else x.replace(",", ".")) for x in m.group(1, 2) if x]
    unit = m[3].lower()
    if unit.startswith(("ms", "milli")):
        return max(ends) / 1000
    day = unit == "d" or unit.startswith("day")
    return max(ends) * (86400 if day else 3600 if unit.startswith("h") else 60 if unit == "m" or unit.startswith("min") else 1)


def robots_groups(body: str, *, slips: bool = False, joined: bool = False) -> list[RobotsGroup]:
    """The groups of a robots.txt (RFC 9309 2.2.1). A group is one or more ``User-agent`` lines and the rules after them;
    blank lines and unknown lines do not end it, the next ``User-agent`` line after a rule does. Rules before any
    ``User-agent`` line belong to no group. Keys are read in any case and with or without ``-``, ``_`` or a space
    (``Useragent``, ``User agent``), as Google's parser reads them; a Crawl-delay that is not a finite number of seconds
    of 0 or more is ignored. ``slips``: with the slips of ``_robots_field`` put right. ``joined``: only ``Allow`` and
    ``Disallow`` end a list of names, as RFC 9309 2.2.4 has it; otherwise any line with a key does. A Crawl-delay inside
    such a list is left to the other reading, where it counts for the names before it. Parsed once per body: the same
    robots.txt is asked about every URL of its host."""
    return list(_parsed_groups(body, slips, joined))


@functools.lru_cache(maxsize=64)
def _parsed_groups(body: str, slips: bool, joined: bool = False) -> tuple[RobotsGroup, ...]:
    groups: list[RobotsGroup] = []
    cur: RobotsGroup | None = None
    in_names = False
    for raw in _robots_lines(body):
        found = _robots_field(raw, slips)
        if found is None:
            continue
        key, value = found
        if key == "useragent":
            if not in_names or cur is None:
                cur = RobotsGroup()
                groups.append(cur)
            cur.delay = None  # only ``joined`` can have one here: it stood before this name
            cur.agents.append(unquote(value).lower())
            in_names = True
            continue
        if key in ("allow", "disallow") or not joined:
            in_names = False
        if cur is None:
            continue
        if key in ("allow", "disallow"):
            cur.rules.append((key == "allow", value))
        elif key == "crawldelay":
            try:
                d = float(value)
            except ValueError:
                d = _loose_delay(value) if slips else None
            if d is not None and math.isfinite(d) and d >= 0 and (cur.delay is None or d > cur.delay):
                cur.delay = d
    return tuple(groups)


_UNRESERVED = frozenset(string.ascii_letters + string.digits + "-._~")
_RESERVED = frozenset(":/?#[]@!$&'()*+,;=")
_HEX = frozenset(string.hexdigits)


def robots_encode(text: str) -> str:
    """``text`` in the form RFC 9309 2.2.2 compares: an encoded unreserved character is decoded, other encodings keep
    upper-case hex, non-ASCII is percent-encoded as UTF-8, and so is any ASCII character that is neither reserved nor
    unreserved (a space, a quote). A ``%`` that starts no encoding becomes ``%25``."""
    out: list[str] = []
    i = 0
    while i < len(text):
        c = text[i]
        if c == "%" and i + 2 < len(text) and text[i + 1] in _HEX and text[i + 2] in _HEX:
            ch = chr(int(text[i + 1:i + 3], 16))
            out.append(ch if ch in _UNRESERVED else "%" + text[i + 1:i + 3].upper())
            i += 3
            continue
        if c in _UNRESERVED or c in _RESERVED:
            out.append(c)
        else:
            out.append("".join(f"%{b:02X}" for b in c.encode("utf-8")))
        i += 1
    return "".join(out)


def _robots_match(pattern: str, path: str) -> bool:
    """Whether an encoded rule ``pattern`` matches the encoded ``path`` from its start: ``*`` matches any run of
    characters, a closing ``$`` the end of the path. Leftmost matching of each literal piece is exact for patterns with
    ``*`` only, and costs one ``str.find`` per piece, so no pattern can make it slow."""
    anchored = pattern.endswith("$")
    if anchored:
        pattern = pattern[:-1]
    pieces = pattern.split("*")
    if len(pieces) == 1:
        return path == pattern if anchored else path.startswith(pattern)
    if not path.startswith(pieces[0]):
        return False
    pos = len(pieces[0])
    for piece in pieces[1:-1]:
        if piece:
            pos = path.find(piece, pos)
            if pos < 0:
                return False
            pos += len(piece)
    last = pieces[-1]
    if anchored:
        return len(path) - len(last) >= pos and path.endswith(last)
    return path.find(last, pos) >= 0


@functools.lru_cache(maxsize=65536)
def _rule_forms(raw: str, allow: bool) -> tuple[int, tuple[str, ...]]:
    """A rule's length in octets (its encoded form) and the forms it is matched in. A disallow rule that carries an
    encoded reserved character (``/a%2Fb``) is matched decoded too, as many servers read it; an allow rule only as
    written, so the second reading can only refuse more."""
    pattern = robots_encode(raw)
    forms = (pattern,)
    if not allow and "%" in pattern:
        plain = robots_encode(unquote(pattern))
        if plain != pattern:
            forms = (pattern, plain)
    return len(pattern), forms


@functools.lru_cache(maxsize=64)
def _ranked(rules: tuple[tuple[bool, str], ...]) -> tuple[tuple[bool, tuple[tuple[str, str], ...]], ...]:
    """The non-empty rules (an empty one matches nothing: ``Disallow:`` alone disallows nothing), longest first and
    allow first at equal length, each with its forms and the literal start a path must have to match each form."""
    ranked = []
    for i, (allow, raw) in enumerate(rules):
        if raw:
            length, forms = _rule_forms(raw, allow)
            pairs = tuple((f.split("*", 1)[0].removesuffix("$"), f) for f in forms)
            ranked.append((-length, not allow, i, allow, pairs))
    ranked.sort()
    return tuple((allow, pairs) for _, _, _, allow, pairs in ranked)


def _robots_verdict(rules: list[tuple[bool, str]], path: str) -> bool:
    """The first matching rule in ``_ranked`` order decides: the longest, and allow at equal length."""
    for allow, pairs in _ranked(tuple(rules)):
        if any(path.startswith(start) and _robots_match(form, path) for start, form in pairs):
            return allow
    return True


def asked_path(url: str) -> str | None:
    """The path and query the server is sent for ``url``, or None when no request can be made of it. httpx builds the
    request, so httpx is asked: it resolves ``.`` and ``..`` segments, and keeps a ``?`` with nothing behind it."""
    try:
        return httpx.URL(url).raw_path.decode("ascii")
    except (httpx.InvalidURL, UnicodeError):
        return None


def _robots_readings(asked: str) -> list[str]:
    """The ways a server may read the path it is sent, in ``robots_encode``'s form: as written; decoded once more (``%2F``);
    and of each, the path as many servers resolve it, with ``\\`` as ``/``, doubled slashes as one and the dot segments that
    were encoded (``%2e%2e``) gone. The query is no path: nothing in it is resolved."""
    path, mark, query = asked.partition("?")
    path, query = robots_encode(path), robots_encode(mark + query)
    out: list[str] = []
    for p, q in ((path, query), (robots_encode(unquote(path)), robots_encode(unquote(query)))):
        out.append(p + q)
        p = p.replace("%5C", "/")
        if "//" in p or "/." in p:
            out += [_one_slash(resolve_dots(p)) + q, resolve_dots(_one_slash(p)) + q]
        else:
            out.append(p + q)
    return list(dict.fromkeys(out))


def _one_slash(path: str) -> str:
    return re.sub("//+", "/", path)


def robots_allows(rules: list[tuple[bool, str]], url: str) -> bool:
    """Whether ``rules`` allow ``url`` (RFC 9309 2.2.2): the path and query that are sent for it (``asked_path``), compared
    in ``robots_encode``'s form; the longest matching rule decides and ``allow`` wins a tie; no matching rule allows. It
    must be allowed in every way a server may read it (``_robots_readings``)."""
    asked = asked_path(url)
    return asked is not None and all(_robots_verdict(rules, path) for path in _robots_readings(asked))


@functools.lru_cache(maxsize=64)
def _named_rules_once(body: str, token: str, slips: bool, joined: bool = False) -> tuple[str, ...] | None:
    named = RobotsCache.named_rules(body, token, slips=slips, joined=joined)
    return None if named is None else tuple(named)


@functools.lru_cache(maxsize=32)
def _has_slips(body: str) -> bool:
    return _parsed_groups(body, True) != _parsed_groups(body, False)


@functools.lru_cache(maxsize=32)
def _has_split_names(body: str) -> bool:
    return _parsed_groups(body, True, True) != _parsed_groups(body, True)


class RobotsCache:
    """robots.txt answers per host. ``persist=False`` (a look) keeps new answers in memory: the database is only read."""

    def __init__(self, conn: sqlite3.Connection, ttl_s: float, now: Callable[[], float] = time.time, *, persist: bool = True):
        self.conn = conn
        self.ttl = ttl_s
        self.now = now
        self.persist = persist
        self.memory: dict[str, dict] = {}

    def cached(self, host: str) -> dict | None:
        r = self.memory.get(host) or self.conn.execute(
            "SELECT body, fetched_at, status, crawl_delay FROM robots WHERE host=?", (host,)).fetchone()
        if r is None:
            return None
        if r["status"] in OTHER_ANSWERS and not r["body"]:  # an older version kept no rules of such an answer: read it again
            return None
        ttl = min(self.ttl, ROBOTS_UNREACHABLE_TTL_S) if self.unreachable(r["status"]) else self.ttl
        # Rules from a time still to come were read while the clock was ahead: they would be kept past their day.
        return dict(r) if 0 <= self.now() - r["fetched_at"] < ttl else None

    @staticmethod
    def unreachable(status: int | None) -> bool:
        """A network error, a 5xx or a 429 answer: robots.txt could not be read (RFC 9309 2.3.1.4). Everything on the
        host is disallowed until it can be, and it is asked again after ten minutes, not a day. A 429 is the host
        asking for fewer requests, not a file that is missing, so it is not read as "no rules" like other 4xx answers
        (Alex, 18 Dec 2026). A 3xx stored by an older version (which read a redirect as "no rules") counts as
        unreadable too, so it is asked again soon."""
        return status is None or status >= 500 or status == 429 or 300 <= status < 400

    def store(self, host: str, body: str, status: int | None, crawl_delay: float | None) -> None:
        if not self.persist:
            self.memory[host] = {"body": body, "fetched_at": self.now(), "status": status, "crawl_delay": crawl_delay}
            return
        self.conn.execute("INSERT OR REPLACE INTO robots(host, body, fetched_at, status, crawl_delay) VALUES (?,?,?,?,?)",
                          (host, body, self.now(), status, crawl_delay))

    @staticmethod
    def named_rules(body: str, token: str, *, slips: bool = False, joined: bool = False) -> list[str] | None:
        """The rule lines of every group in ``body`` that names ``token``, or None when no group does. Read wider than the
        standard parser reads it, because a doubt is a refusal: a ``User-agent`` line names us when its name holds the
        token or is part of it, in any case, so ``Ninshubur/0.3.1``, ``NinshuburBot`` and ``ninshubur*`` all count; and
        every group of the file is read (the parser keeps only the first ``*`` group and loses the names listed with a
        later one). A lone ``*`` is not a naming. Blank lines do not end a group. ``joined``: as in ``robots_groups``."""
        me = token.split("/")[0].strip().lower()
        rules: list[str] = []
        found = named = in_names = False
        for raw in _robots_lines(body):
            line = _robots_field(raw, slips)
            if line is None:
                continue
            key, value = line
            if key == "useragent":
                if not in_names:
                    named = False  # a new group starts with its first User-agent line
                while joined and in_names and rules and rules[-1].startswith("crawldelay:"):
                    rules.pop()  # it stood before this name: the other reading counts it
                in_names = True
                ua = unquote(value).lower()
                if ua and ua != "*" and (me in ua or ua in me):
                    named = found = True
            else:
                if key in ("allow", "disallow") or not joined:
                    in_names = False
                if named:
                    rules.append(f"{key}:{value}")
        return rules if found else None

    @staticmethod
    def names_token(body: str, token: str) -> bool:
        """Whether any group in ``body`` names ``token`` (``named_rules`` says what counts as naming). A body that
        cannot be read answers True, so whoever asks refuses."""
        try:
            return any(RobotsCache.named_rules(body, token, slips=slips) is not None for slips in (False, True))
        except Exception:  # noqa: BLE001 - any doubt about the file is a refusal
            return True

    @staticmethod
    def evaluate(body: str, status: int | None, url: str) -> tuple[bool, float | None]:
        """robots.txt's answer for ``url``: (allowed, crawl delay). Rules are read for the product token ``Ninshubur``,
        then ``*``, and matched as RFC 9309 2.2.2 says (``robots_allows``). A file with slips (``_robots_field``) is read
        as written and with them put right, and one with another line inside a list of names (``User-agent: a``, ``Sitemap:
        ...``, ``User-agent: b``) is read with that list in one piece too (``joined``). Every reading must allow, and the
        longest delay counts, so a guess never adds a request."""
        if RobotsCache.unreachable(status) or status in (401, 403):
            return False, None  # unreadable, or the whole host is off limits to robots
        if status >= 400 or not body.strip():
            return True, None
        allowed, delay = RobotsCache._read(body, url, slips=False)
        more = [False] if _has_slips(body) else []
        if _has_split_names(body):
            more.append(True)  # with the slips put right: a misspelt Disallow ends a list like any other
        for joined in more:
            also, longer = RobotsCache._read(body, url, slips=True, joined=joined)
            allowed = allowed and also
            delay = delay if longer is None else max(longer, delay or 0.0)
        return allowed, delay

    @staticmethod
    def _read(body: str, url: str, *, slips: bool, joined: bool = False) -> tuple[bool, float | None]:
        """One reading of a robots.txt for ``evaluate``."""
        token = ROBOTS_TOKEN  # never read from the User-Agent: robots.txt rules for Ninshubur always apply
        groups = robots_groups(body, slips=slips, joined=joined)
        me = token.lower()
        star = [g for g in groups if "*" in g.agents]
        mine = [g for g in groups if me in g.agents]  # the product token exactly (RFC 9309 2.2.1)
        allowed = robots_allows([r for g in (mine or star) for r in g.rules], url)
        star_delay = max((g.delay for g in star if g.delay is not None), default=None)
        mine_delay = max((g.delay for g in mine if g.delay is not None), default=None)
        delay = (mine_delay or star_delay) if mine else star_delay  # a zero or missing delay for us keeps the * one
        # Only a group named exactly ``Ninshubur`` replaces the ``*`` groups. ``named_rules`` reads every other way
        # of naming us (``Ninshubur/0.3.1``, ``NinshuburBot``, part of the name); those rules are read again here and
        # can only refuse or slow down.
        named = _named_rules_once(body, token, slips, joined)
        if named is not None:
            own = robots_groups("\n".join([f"User-agent: {token}", *named]), slips=slips)
            allowed = allowed and robots_allows([r for g in own for r in g.rules], url)
            # One crawler under all these names, or a different one under each? Both are read: the groups of each
            # name alone (RFC 9309 2.2.1 combines the groups of one name) must allow too, so an Allow under one name
            # does not open what another is refused. It can refuse a path the site meant to open under a second name.
            for name in {a for g in groups for a in g.agents if a and a != "*" and (me in a or a in me)}:
                allowed = allowed and robots_allows([r for g in groups if name in g.agents for r in g.rules], url)
            own_delay = max((g.delay for g in own if g.delay is not None), default=0.0)
            if own_delay > (delay or 0.0):
                delay = own_delay
        return allowed, delay


def _log_time(ts) -> float | None:
    """A log line's ``ts`` (``now_iso``: local time with its offset) as epoch seconds, or None."""
    try:
        return datetime.strptime(str(ts), "%Y-%m-%dT%H:%M:%S%z").timestamp()
    except ValueError:
        return None


class LookLedger:
    """The looks in ``logs/fetch.jsonl`` (lines with ``"look": true``): when, which source, how many bytes.

    A look writes nothing to the database, so its bytes count against the day's budget from this log, and its rate limit
    reads its last line here. The log is never rotated, so the first read goes backwards from the end and stops at the
    first line older than ``KEEP_S`` (plus an hour's slack for writers whose lines land a little out of order); later
    reads take only what was appended since."""

    KEEP_S = 2 * 86400
    SLACK_S = 3600
    CHUNK = 1 << 16

    def __init__(self, path: Path):
        self.path = Path(path)
        self.offset = 0
        self.entries: list[tuple[float, str, int]] = []

    def _tail(self, f, size: int, since: float) -> tuple[int, bytes]:
        """The file from the first complete line at or after ``since`` to its end, as (start offset, bytes)."""
        pos, buf = size, b""
        while pos > 0:
            step = min(self.CHUNK, pos)
            pos -= step
            f.seek(pos)
            buf = f.read(step) + buf
            if pos == 0:
                break
            cut = buf.find(b"\n")  # what comes before the first newline may be the end of a longer line: never parsed
            if cut < 0 or cut + 1 >= len(buf):
                continue
            nxt = buf.find(b"\n", cut + 1)
            try:  # the oldest complete line read so far: older than the window, so is everything before it
                rec = json.loads(buf[cut + 1:nxt if nxt >= 0 else len(buf)])
            except ValueError:
                continue
            at = _log_time(rec.get("ts")) if isinstance(rec, dict) else None
            if at is not None and at < since:
                return pos + cut + 1, buf[cut + 1:]
        return 0, buf

    def refresh(self, now: float) -> None:
        try:
            size = os.stat(self.path).st_size
        except OSError:
            return
        if size < self.offset:  # replaced or truncated: read it again from the start
            self.offset, self.entries = 0, []
        if size == self.offset:
            return
        try:
            with open(self.path, "rb") as f:
                if self.offset == 0:
                    start, data = self._tail(f, size, now - self.KEEP_S - self.SLACK_S)
                else:
                    f.seek(self.offset)
                    start, data = self.offset, f.read(size - self.offset)
        except OSError:
            return
        end = data.rfind(b"\n")
        if end < 0:
            return
        self.offset = start + end + 1
        for line in data[:end].split(b"\n"):
            if b'"look":true' not in line:
                continue
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            at = _log_time(rec.get("ts")) if isinstance(rec, dict) and rec.get("look") is True else None
            if at is not None:
                self.entries.append((at, str(rec.get("source") or ""), int(rec.get("bytes") or 0)))
        self.entries = [e for e in self.entries if e[0] > now - self.KEEP_S]

    def bytes_since(self, since: float, now: float) -> int:
        self.refresh(now)
        return sum(b for at, _, b in self.entries if at >= since)

    def last(self, source: str, now: float) -> float | None:
        self.refresh(now)
        return max((at for at, s, _ in self.entries if s == source), default=None)


# check_url's codes for a URL that is only badly formed: on a same-host redirect they make a refused request, not an
# integrity finding (every other code is about where the URL points, and stays one).
MALFORMED_URL_CODES = frozenset({"url_empty", "url_too_long", "url_control_chars", "url_unparseable"})


class Fetcher:
    offline = False  # True only on a replay fetcher (__main__.use_replay): it serves local files and opens no connection

    long_chain_is_a_failure = False  # the crawl sets it: too many redirects on the site is a request to try again

    def __init__(self, conn: sqlite3.Connection, policy: Policy, cfg: Config, home: Path, *,
                 transport: httpx.AsyncBaseTransport | None = None,
                 sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
                 now: Callable[[], float] = time.time,
                 resolve: Callable[[str], list[str]] | None = None,
                 stop_file: Path | None = None, also_stop: Path | None = None, look: bool = False):
        # ``look``: one on-demand fetch for the Crawler screen (look.py). No conditional request, so a page always comes
        # back; robots.txt honoured but its answer kept in memory; nothing written to the database; one fetch-log line
        # marked ``"look": true``, which is how the look's bytes and its rate limit are counted.
        self.look = look
        self.conn = conn
        self.policy = policy
        self.cfg = cfg
        self.home = home
        self.now = now
        self.robots = RobotsCache(conn, float(policy.get("fetch", "robots", "cache_s", default=86400)), now, persist=not look)
        self.fetch_log = JsonlLog(home / "logs" / "fetch.jsonl")
        self.request_log = JsonlLog(home / "logs" / "requests.jsonl")
        self.looks = LookLedger(home / "logs" / "fetch.jsonl")
        self.look_logged = False  # a look's one fetch-log line is written (by _record, or by log_look when it ended early)
        self.received = 0         # page bytes received so far: what a look stopped mid-body is counted with
        self.policy_log = JsonlLog(home / "logs" / "policy.jsonl")
        self.hard_cap = min(HARD_CAP, int(policy.get("fetch", "max_body_bytes_hard", default=HARD_CAP)))
        self.ratio_max = float(policy.get("fetch", "decompression_ratio_max", default=100))
        self.max_hops = int(policy.get("fetch", "max_hops", default=2))
        self.deadline_s = float(policy.get("fetch", "request_deadline_s", default=20))
        self.daily_bytes = int(cfg.get("budgets", "daily_bytes", default=200_000_000))
        self.refuse_private = bool(policy.get("fetch", "refuse_private_addresses", default=True))
        self.resolve = resolve or resolve_host
        self._addr_cache: dict[str, tuple[float, list[str], str | None]] = {}
        self._robots_exceptions: set[tuple[str, str, int]] = set()
        inner = transport or httpx.AsyncHTTPTransport(verify=True, trust_env=False, retries=0,
                                                      limits=httpx.Limits(max_keepalive_connections=0))
        # The global STOP file sits in the data folder. The explorer's fetchers are made with the explorer's own folder
        # as ``home``, so they pass ``stop_file`` to point at the same file.
        self.stop_file = Path(stop_file) if stop_file else Path(home) / "STOP"
        self.stop_files = (self.stop_file, *([Path(also_stop)] if also_stop else []))  # ``explore reach``: the explorer's own too
        # The STOP file's folder is the data folder for the crawler and the explorer alike, so both book from one clock.
        shared = SharedPace(pace_path(self.stop_file.parent), now,
                            on_error=lambda e: self.policy_log.write({"event": "pace_shared_unavailable", "error": e}))
        self.gate = HostGate(min(float(cfg.get("scheduler", "per_host_rps", default=1.0)),
                                 float(policy.get("fetch", "per_host_rps_max", default=1.0))), sleep, now, shared)
        self._client = httpx.AsyncClient(
            transport=StopFileTransport(PinnedTransport(inner, self._pinned), *self.stop_files), follow_redirects=False, trust_env=False, verify=True,
            timeout=httpx.Timeout(30.0, connect=10.0), headers={"User-Agent": cfg.user_agent, "Accept-Encoding": "gzip"},
            # A jar that accepts no domain: a Set-Cookie is neither kept nor sent back, to that site or any other.
            cookies=CookieJar(DefaultCookiePolicy(allowed_domains=[])),
        )

    async def aclose(self) -> None:
        if self.gate.shared is not None:
            self.gate.shared.save_unsaved()
        await self._client.aclose()

    @property
    def stopped(self) -> bool:
        return any(p.exists() for p in self.stop_files)

    # -- public ---------------------------------------------------------------------------------
    def bytes_today(self) -> float:
        """Bytes fetched in the last 24 h: the ledger, plus the looks, which are counted from the fetch log."""
        now = self.now()
        return ledger_sum(self.conn, "bytes", now - 86400) + self.looks.bytes_since(now - 86400, now)

    def log_look(self, src_name: str, url: str | None, started: float, error: str, detail: str | None = None) -> None:
        """The look's one fetch-log line, when it ended without ``_record`` writing it: refused inside the fetcher, stopped
        by its time limit or failed. It counts like any look, in the rate limit and (bytes received so far) the budget."""
        if not self.look or self.look_logged:
            return
        self.look_logged = True
        self.fetch_log.write({"ts": now_iso(started), "source": src_name, "url": url, "status": None, "bytes": self.received,
                              "changed": False, "duration_ms": int(max(0.0, self.now() - started) * 1000),
                              "conditional": False, "boosted": False, "error": error,
                              **({"detail": detail} if detail else {}), "look": True})

    def _held_refusal(self, host: str) -> Refusal:
        held = self.gate.held(host)
        if math.isinf(held):
            shared = self.gate.shared
            return Refusal("waits_unreadable", f"{host} is not asked: the stored Retry-After waits can't be read ({shared.error}). "
                                          + unreadable_remedy(str(shared.path)))
        return Refusal("retry_after", f"{host} asked to wait (Retry-After) until {now_iso(self.now() + held)}; "
                                      f"it is not asked before then")

    def refuse(self, plan: FetchPlan, src_name: str, r: Refusal) -> Fetched:
        self.policy_log.write({"event": "refused_fetch", "source": src_name, "url": plan.log_url or plan.url,
                               "code": r.code, "reason": r.reason, **({"look": True} if self.look else {})})
        if HUB.on and not r.code.startswith("robots"):  # a robots refusal was shown as the robots step already
            HUB.emit("request", source=src_name, url=plan.log_url or plan.url, verdict="refused", reason=r.reason, code=r.code)
        return Fetched(plan=plan, status=None, error=f"refused:{r.code}", fetched_at=self.now())

    def _log_robots_exception(self, src_name: str, host: str, status: int) -> None:
        """Once per source and host per process: the reviewed exception is visible in policy.jsonl."""
        key = (src_name, host, status)
        if key in self._robots_exceptions:
            return
        self._robots_exceptions.add(key)
        self.policy_log.write({"event": "robots_reviewed_exception", "source": src_name, "host": host, "status": status,
                               "reason": f"robots.txt answers {status}; the source's trust block records this status as reviewed"})

    async def fetch(self, plan: FetchPlan, src: SourceConfig, spec: AdapterSpec, *, health: str = "ok",
                    boosted: bool = False, review_due_at: float | None = None,
                    extra_hosts: Iterable[str] = (), unconditional: bool = False) -> Fetched:
        # ``unconditional``: send no If-None-Match / If-Modified-Since, so a page comes back even when it is unchanged
        # (the admission probe needs a body to check; a 304 has none).
        now = self.now()
        if self.stopped:  # first, before any lookup or check: nothing is asked of anyone while the file exists
            if HUB.on:
                HUB.emit("request", source=src.name, url=plan.log_url or plan.url, verdict="refused",
                         reason="all fetching is stopped (`ninshubur resume` starts it again)", code=STOPPED)
            return Fetched(plan=plan, status=None, error=STOPPED, fetched_at=now)
        refusal = self.policy.allow_fetch(plan.url, spec_hosts=spec.hosts, method=plan.method, allowed_methods=spec.methods,
                                          source_health=health, review_due_at=review_due_at, now=now, extra_hosts=extra_hosts)
        if refusal:
            return self.refuse(plan, src.name, refusal)
        if plan.body is not None and plan.method == "GET":
            return self.refuse(plan, src.name, Refusal("body_on_get", "GET requests carry no body"))
        if spec.needs_key_env is None and any(k.lower() in ("authorization", "x-api-key", "cookie") for k, _ in plan.headers):
            return self.refuse(plan, src.name, Refusal("credential_header", "credentials only for licensed APIs (H5)"))
        if asked_path(plan.url) is None:
            return self.refuse(plan, src.name, Refusal("url_unparseable", f"no request can be made of {plan.url[:120]}"))
        host = host_of(plan.url)
        if self.daily_bytes and self.bytes_today() >= self.daily_bytes:
            return self.refuse(plan, src.name, Refusal("byte_budget", "daily byte budget exhausted"))
        paused = self.gate.paused(host)
        if paused > 0:
            return self.refuse(plan, src.name, Refusal("circuit_open", f"{host} paused for {int(paused)}s after repeated errors"))
        if self.gate.held(host) > RETRY_AFTER_WAIT_MAX_S:  # before robots.txt: that is a request to the host too
            return self.refuse(plan, src.name, self._held_refusal(host))
        if self.refuse_private:
            bad = self._private_address(host)
            if bad:
                return self.refuse(plan, src.name, Refusal("private_address", f"{host} resolves to {bad}"))

        crawl_delay: float | None = None
        honour_robots = bool(self.policy.get("fetch", "robots", "honour", default=True))
        if honour_robots:
            try:
                refusal, crawl_delay = await self._robots_refusal(host, plan.url, spec, src, followed=bool(plan.derived_from))
            except NoTurn as e:  # robots.txt was not asked, and nothing is remembered about it
                return self.refuse(plan, src.name, Refusal("no_turn", str(e)))
            except HostHeld as e:
                return self.refuse(plan, src.name, self._held_refusal(e.host))
            if refusal and self.gate.held(host) > RETRY_AFTER_WAIT_MAX_S:  # robots.txt itself asked us to come back later
                refusal = self._held_refusal(host)
            if refusal:
                return self.refuse(plan, src.name, refusal)

        max_bytes = min(plan.max_bytes, self.hard_cap)
        state = None if self.look else self.conn.execute(
            "SELECT url, etag, last_modified, content_hash FROM fetch_state WHERE key=?", (plan.key,)).fetchone()
        headers = dict(plan.headers)
        conditional = False
        # A key can come to stand for another address (event_sites keys a page by its link's rank): that one has no validators.
        if state and plan.method == "GET" and not unconditional and state["url"] in ("", plan.log_url or plan.url):
            if etag := validator(state["etag"]):
                headers["If-None-Match"] = etag
                conditional = True
            if last_modified := validator(state["last_modified"]):
                headers["If-Modified-Since"] = last_modified
                conditional = True

        url, method, content = plan.url, plan.method, plan.body
        hops = 0
        cookie_asked = False  # whether any redirect of this chain set one
        expected = plan.expected_content_type or src.expected_content_type or spec.expected_content_type
        t0 = self.now()
        result = Fetched(plan=plan, status=None, fetched_at=now, final_url=url)
        shown = plan.log_url or url  # what events show: never a licensed API's person id
        followed: tuple[str, int] | None = None  # a redirect just followed: its line is written when the next request goes out
        while True:
            if HUB.on:
                HUB.emit("request", source=src.name, url=shown, verdict="sent", method=method, conditional=conditional,
                         hop=hops)
            t_req = self.now()
            t_sent = t_req
            try:
                async with self.gate.slot(host, spec.min_delay_s, crawl_delay):
                    if HUB.on:  # the screen splits the time: the polite pause before sending, then the server's part
                        t_sent = self.now()
                    if followed:
                        self._log_request("redirect", src.name, *followed)
                        followed = None
                    resp, body, raw_bytes, err = await self._request(method, url, headers, content, max_bytes,
                                                                     expected=expected, into=result)
                    # kept before the turn is given up, so a run that waits for it reads the wait first
                    if resp is not None and resp.status_code in (429, 503):
                        self.gate.note_retry_after(host, retry_after_s(resp.headers.get("retry-after"), self.now()))
            except NoTurn as e:
                if not hops:
                    return self.refuse(plan, src.name, Refusal("no_turn", str(e)))
                result.error, result.error_detail = "refused:no_turn", str(e)  # a redirect target; the first request went
                break
            except HostHeld as e:  # told to wait while this request queued, or a redirect to a host that had asked
                result.error = self.refuse(plan, src.name, self._held_refusal(e.host)).error
                break
            # network/TLS errors; InvalidURL is no HTTPError: httpx raises it for a Location it can parse but not
            # build a request from (mailto:, an app link), UnicodeError for a host that is no name (xn--), and a header must never end the caller's run
            except (httpx.HTTPError, httpx.InvalidURL, UnicodeError, OSError) as e:
                result.error = type(e).__name__
                result.error_detail = root_cause(e)
                if HUB.on:
                    HUB.emit("response", source=src.name, url=shown, ms=int((self.now() - t_req) * 1000), verdict="error",
                             reason=result.error_detail, pause_ms=_ms(t_sent - t_req))
                if isinstance(e, FetchStopped):  # stopped between the check above and the request: not the host's fault
                    result.error = STOPPED
                    break
                if isinstance(e, httpx.ConnectError) and "certificate" in str(e).lower():
                    result.findings.append(detectors.Finding("integrity", "cert_error", str(e)[:80]))
                self.gate.note_error(host)
                break
            if HUB.on:
                t_end = self.now()
                HUB.emit("response", source=src.name, url=shown, status=resp.status_code if resp is not None else None,
                         nbytes=len(body), ms=int((t_end - t_req) * 1000),
                         verdict="redirect" if resp is not None and resp.status_code in REDIRECT_CODES else "ok",
                         **_timing(resp, t_req, t_sent, t_end))
            if err:
                result.findings.append(err)
                result.status = resp.status_code if resp is not None else None
                if HUB.on:
                    HUB.emit("transport_check", source=src.name, url=shown, status=result.status, verdict="flagged",
                             reason=f"{err.code}: {err.detail}"[:200], codes=[err.code])
                break
            result.status = resp.status_code
            result.headers = {k.lower(): v for k, v in resp.headers.items()}
            if resp.status_code in REDIRECT_CODES:
                hops += 1
                cookie_asked = cookie_asked or "set-cookie" in resp.headers
                loc = resp.headers.get("location", "")
                target = redirect_target(url, loc)
                if target is None:  # an address nothing can read: this page fails; it says nothing about the source
                    self.policy_log.write({"event": "refused_fetch", "source": src.name, "url": loc[:300],
                                           "code": "url_unparseable", "reason": "redirect to a URL the rules refuse",
                                           **({"look": True} if self.look else {})})
                    result.error = "refused:url_unparseable"
                    break
                bad_url = check_url(target)
                if bad_url in MALFORMED_URL_CODES and hops <= self.max_hops and same_site(host_of(target), host):
                    # The site's own page points at a malformed URL on its own host (a Location with raw '<' and '>' from
                    # its own bug): a refused request, as robots.txt refuses one, not an integrity finding that would
                    # quarantine the source as if it had sent us off its host. A downgrade to http, a userinfo part, an
                    # IP literal and the like still are integrity findings below.
                    self.policy_log.write({"event": "refused_fetch", "source": src.name, "url": target[:300],
                                           "code": bad_url, "reason": "redirect to a URL the rules refuse",
                                           **({"look": True} if self.look else {})})
                    result.error = f"refused:{bad_url}"
                    break
                if (cookie_asked and self.max_hops and hops > self.max_hops and not bad_url
                        and same_site(host_of(target), host)):
                    # No cookie is kept, so a site that redirects until its cookie comes back never ends: a page that
                    # can't be read, not an integrity finding that would quarantine the source. The answer that sets the
                    # cookie need not be the last one of the chain.
                    self.policy_log.write({"event": "refused_fetch", "source": src.name, "url": target[:300],
                                           "code": "needs_cookie",
                                           "reason": "redirects past the limit after setting a cookie, and none is sent back",
                                           **({"look": True} if self.look else {})})
                    result.error = "refused:needs_cookie"
                    break
                if bad_url or not same_site(host_of(target), host):
                    result.findings.append(detectors.Finding("integrity", "off_host_redirect", host_of(target) or loc[:60]))
                    break
                if hops > self.max_hops:  # still on the site
                    if not self.long_chain_is_a_failure:  # `order try` and the explorer read the finding and its Location
                        result.findings.append(detectors.Finding("integrity", "off_host_redirect", host_of(target)))
                        break
                    self.policy_log.write({"event": "refused_fetch", "source": src.name, "url": target[:300],
                                           "code": "redirect_limit", "reason": f"more than {self.max_hops} redirects on the site",
                                           **({"look": True} if self.look else {})})
                    result.error = "refused:redirect_limit"
                    break
                if resp.status_code == 303 and method != "GET":  # "see other": a GET, and nothing is posted twice (RFC 9110 15.4.4)
                    method, content = "GET", None
                    headers = {k: v for k, v in headers.items() if not k.lower().startswith("content-")}
                    if method not in {m.upper() for m in spec.methods}:
                        result.error = self.refuse(plan, src.name, Refusal("method_not_allowed", "a 303 asks for a GET, which this adapter "
                                                                                                 "may not send")).error
                        break
                if host_of(target) != host:  # www. <-> apex twin: re-check the gate for the twin, then continue there
                    twin = host_of(target)
                    r2 = self.policy.allow_fetch(target, spec_hosts=set(spec.hosts) | {twin}, method=method, allowed_methods=spec.methods,
                                                 source_health=health, review_due_at=review_due_at, now=now, extra_hosts=extra_hosts)
                    if r2 or self.policy.host_denied(twin) or (self.refuse_private and self._private_address(twin)):
                        result.findings.append(detectors.Finding("integrity", "off_host_redirect", twin))
                        break
                    host = twin
                if honour_robots:  # every target is asked, not only the first URL: a redirect can't lead past a Disallow
                    try:
                        rr, crawl_delay = await self._robots_refusal(host, target, spec, src,  # a twin's own robots.txt governs it
                                                                     followed=bool(plan.derived_from))
                    except NoTurn as e:
                        result.error, result.error_detail = "refused:no_turn", str(e)
                        break
                    except HostHeld as e:
                        rr = self._held_refusal(e.host)
                    if rr:
                        self.policy_log.write({"event": "refused_fetch", "source": src.name, "url": target,
                                               "code": rr.code, "reason": rr.reason, **({"look": True} if self.look else {})})
                        result.error = f"refused:{rr.code}"
                        break
                followed = (shown, resp.status_code)
                url = target
                shown = plan.log_url or url
                result.final_url = url
                continue
            if resp.status_code >= 500:
                self.gate.note_error(host)
            result.body = body
            ratio = (len(body) / raw_bytes) if raw_bytes else None
            ct = resp.headers.get("content-type")
            utf8_ok = True
            if resp.status_code == 200:
                try:
                    body.decode("utf-8")
                except UnicodeDecodeError as e:  # a feed that says it is Latin-1 is read by its XML parser as that
                    # a body that only stops in the middle of its last character was cut off: the parser says so (cutpage)
                    cut = e.reason == "unexpected end of data" and e.end == len(body)
                    utf8_ok = cut or spec.name == "feed" and declares_latin1(body)
                transport = detectors.check_transport(
                    request_host=host, final_host=host_of(str(resp.url)) or host, content_type=ct,
                    expected_content_type=expected, size=len(body), max_bytes=max_bytes,
                    decompression_ratio=ratio, decompression_ratio_max=self.ratio_max, utf8_ok=utf8_ok)
                byte_findings = detectors.check_bytes(body)
                result.findings.extend(transport)
                result.findings.extend(byte_findings)
                if HUB.on:
                    for step, found in (("transport_check", transport), ("byte_check", byte_findings)):
                        HUB.emit(step, source=src.name, url=shown, status=200, nbytes=len(body),
                                 verdict="flagged" if found else "pass",
                                 reason="; ".join(f"{f.code}: {f.detail}" if f.detail else f.code for f in found)[:300] or None,
                                 codes=list(detectors.codes(found)))
                    if not result.findings:  # only a page that passed both checks is shown, and only while someone watches
                        HUB.page(source=src.name, url=shown, body=body, content_type=ct)
            break

        result.duration_ms = int((self.now() - t0) * 1000)
        self._record(result, src, spec.name, state, conditional, boosted)
        return result

    def _lookup(self, host: str) -> tuple[list[str], str | None]:
        """One DNS answer per host per 10 minutes, shared by the gate's check and the connection: (addresses, first
        non-public address or None). A failed lookup is not remembered, so the check runs again once DNS is back."""
        now = self.now()
        hit = self._addr_cache.get(host)
        if hit and hit[0] > now - 600:
            return hit[1], hit[2]
        try:
            addrs = list(self.resolve(host))
        except OSError:
            addrs = []
        bad = next((a for a in addrs if not is_public_address(a)), None)
        if addrs:
            self._addr_cache[host] = (now, addrs, bad)
        return addrs, bad

    def addresses(self, host: str) -> frozenset[str]:
        """The addresses a request to ``host`` would go to; none when it does not resolve or resolves to a non-public one."""
        addrs, bad = self._lookup(host)
        return frozenset(() if bad else addrs)

    def _private_address(self, host: str) -> str | None:
        """Return the first non-public address ``host`` resolves to, or None."""
        return self._lookup(host)[1]

    def _pinned(self, host: str) -> list[str]:
        """The addresses a connection to ``host`` may use: exactly those the check saw, IPv4 first."""
        addrs, bad = self._lookup(host)
        if not addrs:
            raise NameNotResolved(f"{host} did not resolve")
        if bad and self.refuse_private:
            self.policy_log.write({"event": "address_refused", "host": host, "address": bad,
                                   "reason": "resolved to a non-public address at connect time"})
            raise AddressRefused(f"{host} resolves to {bad}")
        return sorted(addrs, key=lambda a: ":" in a)

    # -- internals ------------------------------------------------------------------------------
    async def _request(self, method: str, url: str, headers: dict, body: bytes | None, max_bytes: int, *,
                       expected: str | None = None, truncate: bool = False, into: Fetched | None = None):
        """Stream the response under the cap and the deadline. Returns (response, body, raw_bytes, finding|None).
        With ``expected`` (``a/b|c/d``), a 200 whose Content-Type doesn't match is refused before its body is read.
        With ``truncate``, a body over the cap is cut at the cap instead of refused (robots.txt: parse the first 500 KiB).
        ``into.wire`` counts the body's bytes as they arrive, so an answer given up half way is still charged."""
        try:
            async with asyncio.timeout(self.deadline_s) as cm:
                return await self._stream(method, url, headers, body, max_bytes, expected, truncate, into)
        except TimeoutError:
            if not cm.expired():
                raise
            raise DeadlineExceeded(f"no complete answer within {self.deadline_s:g} s") from None

    async def _stream(self, method: str, url: str, headers: dict, body: bytes | None, max_bytes: int,
                      expected: str | None = None, truncate: bool = False, into: Fetched | None = None):
        req = self._client.build_request(method, url, headers=headers, content=body)
        resp = await self._client.send(req, stream=True)
        # Now: a body that breaks off would lose the wait. On a redirect it is the wait before the next hop (RFC 9110 10.2.3).
        if (resp.status_code in (429, 503) or resp.status_code in REDIRECT_CODES) and resp.headers.get("retry-after"):
            self.gate.note_retry_after(host_of(url), retry_after_s(resp.headers["retry-after"], self.now()))
        if HUB.on:  # the headers are in, the body not yet: the screen shows waiting and receiving apart
            resp.extensions[HEADERS_AT] = self.now()
        chunks: list[bytes] = []
        total = 0
        stop = False
        finding: detectors.Finding | None = None
        try:
            if resp.status_code in REDIRECT_CODES or resp.status_code == 304:
                return resp, b"", 0, None
            ct = resp.headers.get("content-type")
            if resp.status_code == 200 and expected and not detectors.content_type_matches(ct, expected):
                return resp, b"", 0, detectors.Finding("integrity", "content_type_mismatch", str(ct)[:60])
            declared = resp.headers.get("content-length")
            if declared and declared.isdigit() and int(declared) > max_bytes and not truncate:
                return resp, b"", 0, detectors.Finding("integrity", "body_too_large", declared)
            try:
                decoder = BoundedDecoder(resp.headers.get("content-encoding"))
            except ValueError as e:
                return resp, b"", 0, detectors.Finding("integrity", "unsupported_encoding", str(e))
            try:
                async for raw_chunk in resp.aiter_raw():
                    self.received += len(raw_chunk)
                    if into is not None:
                        into.wire += len(raw_chunk)
                    for chunk in decoder.steps(raw_chunk):
                        raw = resp.num_bytes_downloaded
                        seen_total = total + len(chunk)
                        if raw and seen_total / max(raw, 1) > self.ratio_max and seen_total > 65536:
                            finding = detectors.Finding("integrity", "decompression_bomb", f"{seen_total / raw:.0f}x")
                            break
                        if seen_total > max_bytes and truncate:
                            chunks.append(chunk[:max_bytes - total])
                            total = max_bytes
                            stop = True
                            break
                        total = seen_total
                        if total > max_bytes:
                            finding = detectors.Finding("integrity", "body_too_large", f">{max_bytes}")
                            break
                        chunks.append(chunk)
                    if finding or stop:
                        break
                else:
                    if not decoder.complete():
                        finding = detectors.Finding("integrity", "bad_encoding", "gzip body cut short")
            except zlib.error as e:
                finding = detectors.Finding("integrity", "bad_encoding", str(e)[:60])
        finally:
            await resp.aclose()
        return resp, b"".join(chunks), resp.num_bytes_downloaded, finding

    async def _robots_refusal(self, host: str, url: str, spec: AdapterSpec, src: SourceConfig, *,
                              followed: bool = False) -> tuple[Refusal | None, float | None]:
        """robots.txt's verdict on one URL: (the refusal, or None to go ahead; the host's crawl delay). ``followed`` says
        the URL is a link found on a fetched page, not one the adapter planned itself."""
        refusal, crawl_delay, excepted = await self._robots_verdict(host, url, spec, src, followed=followed)
        if refusal is None and crawl_delay is not None and crawl_delay > CRAWL_DELAY_MAX_S:
            # Waiting it out would hold this host's slot, and the run, for that long (Alex, 18 Dec 2026: refuse instead).
            refusal, excepted = Refusal(
                "robots_crawl_delay", f"robots.txt on {host} asks for a Crawl-delay of {crawl_delay:g} s, more than the "
                f"{CRAWL_DELAY_MAX_S:g} s Ninshubur waits between two requests; asked again when its robots.txt is next "
                f"read, at most a day from its last read"), None
        if HUB.on:
            # A request let through by a reviewed exception says so in the live view: never a plain "allowed".
            passed = "; ".join(x for x in (excepted, f"crawl delay {crawl_delay:g} s" if crawl_delay else None) if x)
            HUB.emit("robots", source=src.name, url=f"https://{host}{urlsplit(url).path}",
                     verdict="refused" if refusal else "allowed",
                     reason=refusal.reason if refusal else (passed or None),
                     **({"code": refusal.code} if refusal else {}))
        return refusal, crawl_delay

    async def _robots_verdict(self, host: str, url: str, spec: AdapterSpec, src: SourceConfig, *,
                              followed: bool = False) -> tuple[Refusal | None, float | None, str | None]:
        """(the refusal, or None to go ahead; the host's crawl delay; when a reviewed exception let the URL through, the
        sentence that says which one, else None)."""
        allowed, crawl_delay, robots_status = await self._robots_allow(host, url, spec, src.name)
        if (not allowed and robots_status in (401, 403) and robots_status == src.robots_reviewed_status
                and host in spec.hosts):  # fixed adapter hosts only: never a host handed over at run time
            # A person read this host's terms and recorded the exact answer its robots.txt gives (an API
            # host behind a login wall answers every unknown path, robots.txt included, with 401).
            self._log_robots_exception(src.name, host, robots_status)
            return None, crawl_delay, (f"robots.txt answers {robots_status}; let through by the reviewed exception in "
                                       f"the trust block of source {src.name}")
        if allowed:
            return None, crawl_delay, None
        if RobotsCache.unreachable(robots_status):
            return Refusal("robots_unreachable", f"robots.txt on {host} could not be read "
                                                 f"({robots_status or 'network error'}); asked again in 10 min"), crawl_delay, None
        if robots_status in (401, 403) and host in spec.hosts:
            return Refusal(
                "robots_disallow", f"robots.txt on {host} answers {robots_status}, read as the whole host off limits; "
                f"if you have read the host's terms, record `robots_reviewed_status: {robots_status}` in the trust "
                f"block of source {src.name}"), crawl_delay, None
        path = (asked_path(url) or "").split("?", 1)[0]  # the path that would be asked, not a detour the link was written with
        why = f"robots.txt on {host} disallows {path}"
        if not followed and self.path_exception_possible(host, robots_status, spec):  # never for a link found on a page
            # The site's robots.txt (a real 200 answer) disallows this path for every crawler, and names no rule for
            # Ninshubur: the one case a person's reviewed exception can cover. Condition 5 (review not overdue, health ok)
            # was checked by ``fetch`` before any robots.txt was asked.
            prefix = reviewed_prefix(urlsplit(url).path, src.robots_reviewed_paths)  # as written: dots are covered by nothing
            if prefix:
                self._log_robots_path_exception(src, host, prefix)
                return None, crawl_delay, (f"robots.txt disallows {path} for every crawler; let through by the reviewed "
                                           f"exception for {prefix} (terms: {src.robots_reviewed_terms_url})")
            why += (f"; if you have read the site's terms and they invite programs to use this path, record "
                    f"`robots_reviewed_paths` (the path prefix) and `robots_reviewed_terms_url` in the trust block of "
                    f"source {src.name}")
        return Refusal("robots_disallow", why), crawl_delay, None

    def path_exception_possible(self, host: str, robots_status: int | None, spec: AdapterSpec) -> bool:
        """The conditions of guardrail G3's reviewed exception that do not depend on the source's own fields: a fixed
        host of an adapter that reads it (never a host handed over at run time, and never an explorer reach), robots.txt
        answered 200, and no group in it names Ninshubur (a site that names the crawler means it). Fails closed: a robots.txt
        that is gone from the cache or cannot be parsed counts as naming us."""
        if (robots_status != 200 or host not in spec.hosts or spec.dynamic_hosts or spec.name.startswith("explorer")):
            return False
        rec = self.robots.cached(host)
        return bool(rec) and rec["status"] == 200 and not RobotsCache.names_token(rec["body"], ROBOTS_TOKEN)

    def _log_robots_path_exception(self, src: SourceConfig, host: str, prefix: str) -> None:
        """Every request the reviewed path exception lets through writes one line to policy.jsonl."""
        self.policy_log.write({"event": "robots_reviewed_path_exception", "source": src.name, "host": host, "prefix": prefix,
                               "terms_url": src.robots_reviewed_terms_url,
                               "reason": "robots.txt disallows this path for every crawler; the source's trust block records "
                                         "it as reviewed against the site's terms", **({"look": True} if self.look else {})})

    async def _robots_allow(self, host: str, url: str, spec: AdapterSpec,
                            source: str) -> tuple[bool, float | None, int | None]:
        rec = self.robots.cached(host)
        if rec is None:
            body, status = await self._read_robots(host, spec, source)
            _, delay = RobotsCache.evaluate(body, status, url)
            self.robots.store(host, body, status, delay)
            rec = {"body": body, "status": status, "crawl_delay": delay}
        allowed, delay = RobotsCache.evaluate(rec["body"], rec["status"], url)
        return allowed, delay, rec["status"]

    async def _read_robots(self, host: str, spec: AdapterSpec, source: str) -> tuple[str, int | None]:
        """Fetch robots.txt the way RFC 9309 asks, on the safe side wherever it leaves a choice. Returns (body, status);
        status None means unreachable, which disallows the whole host for ten minutes.

        - Redirects: followed up to five hops (2.3.1.2) within the same site (the host or its www twin). A redirect to
          another site is not followed, because this fetcher contacts allowlisted hosts only; it and a sixth hop both
          leave robots.txt unreachable (the RFC would allow everything after five hops).
        - A cookie gate (redirects until a cookie comes back) is such a sixth hop: no cookie is kept, the rules are never
          seen, so the host is left alone.
        - Size: the first 500 KiB are parsed, cut at the last full line (2.5); more is never read.
        - Another 2xx answer than 200 is a file too, and its rules are followed. A 202 without any (a waiting page) and a 206
          (a part of the file, though all was asked for) are unreachable; 204 and 205 have no body, so no rules.
        - A bomb, a corrupt or unrequested encoding, or a deadline overrun: unreachable, never "no rules"."""
        url = f"https://{host}/robots.txt"
        cookie_asked = False
        for _ in range(ROBOTS_MAX_HOPS + 1):
            try:
                async with self.gate.slot(host_of(url), spec.min_delay_s, None):
                    resp, raw, _, finding = await self._request("GET", url, {}, None, ROBOTS_CAP, truncate=True)
            except (httpx.HTTPError, httpx.InvalidURL, UnicodeError, OSError) as e:
                if not isinstance(e, FetchStopped):  # stopped: nothing was sent
                    self._log_request("robots", source, url, None, type(e).__name__)
                return "", None
            self._log_request("robots", source, url, resp.status_code)
            if resp.status_code in (429, 503) and resp.headers.get("retry-after"):
                self.gate.note_retry_after(host, retry_after_s(resp.headers["retry-after"], self.now()))
            if resp.status_code in REDIRECT_CODES:
                target = redirect_target(url, resp.headers.get("location", ""))
                thost = host_of(target) if target else ""
                if target is None or check_url(target) or not same_site(thost, host) or self.policy.host_denied(thost):
                    self.policy_log.write({"event": "robots_redirect_refused", "host": host, "target_host": thost or "?",
                                           "reason": "robots.txt redirects to another site; read as unreachable"})
                    return "", None
                cookie_asked = cookie_asked or "set-cookie" in resp.headers
                url = target
                continue
            if resp.status_code == 206:
                return "", None
            if resp.status_code != 200 and resp.status_code not in OTHER_ANSWERS:
                return "", resp.status_code
            if finding is not None:
                return "", None
            # UTF-16 and UTF-32 read as UTF-8 would hold no rule at all, and no rules means everything may be asked. By the
            # byte order mark; without one, the NUL bytes are dropped, which leaves the plain letters of the rules.
            codec = ("utf-32" if raw.startswith((b"\xff\xfe\x00\x00", b"\x00\x00\xfe\xff"))
                     else "utf-16" if raw.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8")
            if codec != "utf-8" and b"\0" not in raw:  # a mark set before plain letters: the letters are the rules
                codec = "utf-8"
            text = raw.decode(codec, errors="replace").replace("\0", "").lstrip("\ufffd")
            if len(raw) >= ROBOTS_CAP:
                cut = max(text.rfind("\n"), text.rfind("\r"))  # a file may end its lines with CR alone
                if cut < 0:  # 500 KiB with no line break: no full rule to read, and "" would mean "no rules"
                    return "", None
                text = text[:cut + 1]
            if resp.status_code != 200:
                if resp.status_code != 203 and not robots_groups(text, slips=True):  # 203: the file, passed on by a proxy
                    return "", None
                text = text or "\n"  # "" is what an older version stored for a file it did not read (``RobotsCache.cached``)
            return text, resp.status_code
        self.policy_log.write({"event": "robots_redirect_refused", "host": host, "target_host": host_of(url),
                               "reason": f"more than {ROBOTS_MAX_HOPS} redirects"
                                         f"{' after setting a cookie, and none is sent back' if cookie_asked else ''}"
                                         f"; read as unreachable"})
        return "", None

    def _log_request(self, kind: str, source: str, url: str, status: int | None, error: str | None = None) -> None:
        """One line in ``logs/requests.jsonl`` for a request that has no line of its own in ``logs/fetch.jsonl``: a
        robots.txt read, or a redirect that was followed. ``fetch.jsonl`` stays one line per page fetch."""
        self.request_log.write({"ts": now_iso(self.now()), "kind": kind, "source": source, "url": url, "status": status,
                                **({"error": error} if error else {}), **({"look": True} if self.look else {})})

    def _record(self, r: Fetched, src: SourceConfig, adapter: str, state, conditional: bool, boosted: bool) -> None:
        plan = r.plan
        if self.look:  # one fetch-log line and nothing else: no fetch_state, no ledger, no fetches row
            self.fetch_log.write({"ts": now_iso(r.fetched_at), "source": src.name, "url": plan.log_url or plan.url,
                                  "status": r.status, "bytes": r.wire, "changed": False, "duration_ms": r.duration_ms,
                                  "conditional": False, "boosted": False,
                                  "error": r.error or (",".join(detectors.codes(r.findings)) if r.findings else None),
                                  **({"detail": r.error_detail} if r.error_detail else {}), "look": True})
            self.look_logged = True
            return
        changed = False
        if r.status == 200 and not r.findings and r.error is None:
            # For an HTML adapter, compare what its reader takes from the page (``pageview``), not the bytes. A row from
            # before holds the hash of the bytes, so it is compared with those once: nothing is read again for the upgrade.
            raw = hashlib.sha256(r.body).hexdigest()
            view = view_of(adapter, r.body)
            digest = raw if view is None else "view:" + hashlib.sha256(view).hexdigest()
            changed = not state or state["content_hash"] not in (digest, raw)
            self.conn.execute(
                """INSERT INTO fetch_state(key, url, etag, last_modified, content_hash, last_fetched_at, last_changed_at, size)
                   VALUES (?,?,?,?,?,?,?,?)
                   ON CONFLICT(key) DO UPDATE SET url=excluded.url, etag=excluded.etag, last_modified=excluded.last_modified,
                     content_hash=excluded.content_hash, last_fetched_at=excluded.last_fetched_at,
                     read_by=CASE WHEN ? THEN NULL ELSE fetch_state.read_by END,
                     last_changed_at=CASE WHEN ? THEN excluded.last_changed_at ELSE fetch_state.last_changed_at END,
                     size=excluded.size""",
                (plan.key, plan.log_url or plan.url, validator(r.headers.get("etag")), validator(r.headers.get("last-modified")), digest,
                 r.fetched_at, r.fetched_at, len(r.body), changed, changed))
        elif r.status == 304 and state:
            self.conn.execute("UPDATE fetch_state SET last_fetched_at=? WHERE key=?", (r.fetched_at, plan.key))
        r.changed = changed
        nbytes = r.wire  # what was downloaded, not what it unpacked to
        if nbytes:
            ledger_add(self.conn, "bytes", nbytes, src.name, r.fetched_at)
        error = r.error or (",".join(detectors.codes(r.findings)) if r.findings else None)
        self.conn.execute(
            "INSERT INTO fetches(ts, source, url, status, bytes, changed, duration_ms, conditional, boosted, error) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (r.fetched_at, src.name, plan.log_url or plan.url, r.status, nbytes, int(changed), r.duration_ms, int(conditional),
             int(boosted), error))
        self.fetch_log.write({"source": src.name, "url": plan.log_url or plan.url, "status": r.status, "bytes": nbytes,
                              "changed": changed, "duration_ms": r.duration_ms, "conditional": conditional,
                              "boosted": boosted, "error": error,
                              **({"detail": r.error_detail} if r.error_detail else {})})
