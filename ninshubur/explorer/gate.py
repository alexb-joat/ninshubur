# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""The explorer's fetch gate: the shared hardened ``Fetcher`` (DNS pinned to the checked address, 443 only, total
deadline, streamed byte cap, bounded gzip steps, MIME check before the body, robots.txt with every fail-open shut,
per-host pacing and breaker) bound to the explorer's own database, logs and caps, plus what only the explorer needs:

- a ``STOP`` file (``~/.ninshubur/explorer/STOP``) checked before *every* request the fetcher sends, robots.txt and
  redirect hops included, so the kill switch works whatever else is running;
- the frontier's verdict before anything is asked for, and its bookkeeping after;
- a redirect to another site is never followed: its target is offered to the frontier like any other link.

Network calls: only ``GET https://<host>/...`` for URLs the frontier queued, ``/robots.txt`` on those hosts, and one
random-path probe per site (``probe_soft404``). Nothing is parsed here and no body is stored; bytes go back to the
caller, which hands them to the bwrap parser (``sandbox.py``, ``cycle.py``).
"""
from __future__ import annotations

import asyncio
import secrets
import sqlite3
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urljoin, urlsplit

import httpx

from ..adapters.base import AdapterSpec, FetchPlan
from ..config import Config, SourceConfig
from ..fetch import Fetched, Fetcher, resolve_host, retry_after_s
from ..policy import Policy, host_of, is_ip_literal
from . import psl, traps, tripwire
from .frontier import SSRF_CODES, Frontier
from .store import explorer_home

SOURCE = SourceConfig(name="explorer", adapter="explorer", trust={"tier": 3})


class Stopped(httpx.TransportError):
    """The explorer's STOP file exists: no request is sent."""


class StopTransport(httpx.AsyncBaseTransport):
    """Refuses every request while the STOP file exists. It sits under the pinning transport, so it is asked right
    before each connection, not once per run."""

    def __init__(self, inner: httpx.AsyncBaseTransport, stop_path: Path):
        self.inner = inner
        self.stop_path = stop_path

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if self.stop_path.exists():
            raise Stopped(f"{self.stop_path} exists: the explorer is stopped (`ninshubur explore resume` starts it again)", request=request)
        return await self.inner.handle_async_request(request)

    async def aclose(self) -> None:
        await self.inner.aclose()


def network_transport() -> httpx.AsyncBaseTransport:
    """The transport under the explorer's fetcher when none is given: TLS verified, no proxy from the environment, no retries and no
    kept-alive connection. One place for it, so a try (``ordertry.py``) asks the network the way the explorer does."""
    return httpx.AsyncHTTPTransport(verify=True, trust_env=False, retries=0, limits=httpx.Limits(max_keepalive_connections=0))


@dataclass
class Outcome:
    url: str
    status: int | None
    code: str          # "ok", a refusal code, an error name, or a finding code
    body: bytes = b""
    bytes: int = 0
    stopped_site: str | None = None
    offered: list[str] = field(default_factory=list)  # redirect targets handed to the frontier
    content_type: str = ""
    final_url: str = ""
    addrs: tuple[str, ...] = ()  # what the host resolved to when the fetcher pinned it (the ladder's network check)
    retry_after: float = 0.0  # seconds a busy answer asked for


THROTTLED = (429, 503)


def redirect_counts(target: str, code: str) -> bool:
    """Whether a refused redirect target stops its site and counts toward the tripwire. One that names a denied
    address does, and so does one on a port the explorer never asks for (SSH, Redis, an admin port). A target of
    another scheme (``ftp:``, an app link) is no place on a network unless its host is an IP address or
    localhost: it is refused and logged, and its site goes on."""
    if code != "url_scheme":
        return code in SSRF_CODES
    try:
        host = (urlsplit(target).hostname or "").lower()
    except ValueError:
        return False
    return bool(host) and (host == "localhost" or host.endswith(".localhost") or is_ip_literal(host)
                           or not host.rsplit(".", 1)[-1][:1].isalpha())  # 2130706433, 127.1: addresses in disguise


def _error_code(f) -> str:
    """The code for a fetch that failed. A certificate error arrives as a ConnectError with a finding beside it: the
    finding is the cause, and the ladder stops a site for it, so it is the code."""
    if any(x.code == "cert_error" for x in f.findings):
        return "cert_error"
    return "address_refused" if f.error == "AddressRefused" else f.error.removeprefix("refused:")


class ExplorerGate:
    def __init__(self, conn: sqlite3.Connection, policy: Policy, cfg: Config, home: Path, *,
                 transport: httpx.AsyncBaseTransport | None = None,
                 resolve: Callable[[str], list[str]] | None = None,
                 sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
                 now: Callable[[], float] = time.time):
        self.home = explorer_home(home)
        self.app_home = home
        self.tripped: str | None = None  # set when this gate's attempts wrote the STOP file
        self.probe_error = ""  # why the last soft-404 probe got no answer ("robots_disallow", "ConnectTimeout", ...)
        self.stop_path = self.home / "STOP"
        self.frontier = Frontier(conn, policy, home, now=now)
        lim = self.frontier.limits
        self._resolve = resolve or resolve_host
        self.resolved: dict[str, tuple[str, ...]] = {}
        inner = transport or network_transport()
        # Logs go to explorer/logs/, the ledger and robots cache to explorer.db: nothing here touches the main crawler's.
        self.fetcher = Fetcher(conn, policy, cfg, self.home, transport=StopTransport(inner, self.stop_path),
                               sleep=sleep, now=now, resolve=self._remember, stop_file=home / "STOP")
        self.fetcher.gate.addresses = self.fetcher.addresses
        self.frontier.held_hosts = self.fetcher.gate.held_hosts  # their queued URLs take no place in a batch
        self.fetcher.daily_bytes = min(self.fetcher.daily_bytes or lim.daily_bytes, lim.daily_bytes)
        self.max_bytes = min(lim.max_body_bytes, self.fetcher.hard_cap)
        self.expected = "|".join(lim.content_types)
        self.spec = AdapterSpec(name="explorer", kind="discovery", hosts=frozenset(), schema="", expected_content_type=self.expected,
                                base_interval_s=86400, max_interval_s=86400 * 7, default_tier=3,
                                legal_basis="public_business_info", min_delay_s=lim.min_delay_s, dynamic_hosts=True)

    def _remember(self, host: str) -> list[str]:
        addrs = list(self._resolve(host))
        self.resolved[host] = tuple(addrs)
        return addrs

    @property
    def stopped(self) -> bool:
        """The explorer's own STOP file, or the global one that stops all fetching."""
        return self.stop_path.exists() or self.fetcher.stopped

    async def aclose(self) -> None:
        await self.fetcher.aclose()

    def addresses(self, host: str) -> frozenset[str]:
        """The addresses ``host`` would be asked at, or none when it should be asked on its own: it doesn't resolve, resolves to an
        address that may not be asked, or is denied. The answer is kept, so the fetcher's own check makes no second lookup."""
        if self.fetcher.policy.host_denied(host):
            return frozenset()
        try:
            return self.fetcher.addresses(host)
        except Exception:  # noqa: BLE001 — asked on its own it breaks again, in its turn, where it ends that URL only
            return frozenset()

    def pages_left(self) -> int:
        """How many pages fit in what is left of today's bytes if each is as large as a page may be, with as much again for its
        probe and robots.txt."""
        return int((self.fetcher.daily_bytes - self.fetcher.bytes_today()) // (2 * self.max_bytes))

    async def ask(self, url: str, *, unless_changed: bool = False) -> Fetched:
        """The request of ``fetch`` alone, robots.txt and the wait before it included: nothing is recorded or queued for it."""
        plan = FetchPlan(url=url, key=f"explore:{url}", max_bytes=self.max_bytes, expected_content_type=self.expected,
                         purpose="explore")
        return await self.fetcher.fetch(plan, SOURCE, self.spec, extra_hosts=(host_of(url),), unconditional=not unless_changed)

    async def fetch(self, url: str, *, record: bool = True, unless_changed: bool = False, got: Fetched | None = None) -> Outcome:
        """Fetch one URL the frontier queued and record what came back. With ``record=False`` the caller records it
        (``Frontier.record``) once the parser has said whether the page was useful. ``got`` is the answer when it was asked
        for already (``ask``). ``unless_changed`` lets the site answer 304 when the page is as it was at the last read (code
        ``unchanged``, no body); without it the page always comes back in full."""
        if self.stopped:  # asked here too, so a stopped run doesn't count toward any host's error breaker
            return Outcome(url=url, status=None, code="stopped")
        host = host_of(url)
        f = got or await self.ask(url, **({"unless_changed": True} if unless_changed else {}))
        out = Outcome(url=url, status=f.status, code="ok", bytes=len(f.body), content_type=f.headers.get("content-type", ""),
                      final_url=f.final_url or url, addrs=self.resolved.get(host, ()))
        if f.headers.get("retry-after"):
            out.retry_after = retry_after_s(f.headers["retry-after"], self.frontier.now())
        if f.error:
            out.code = _error_code(f)
            if f.error in ("Stopped", "stopped") or self.stopped:
                out.code = "stopped"
                return out  # left queued: nothing was asked, the next run picks it up
            if out.code == "no_turn":
                return out  # as for stopped: another run has the site, or the shared files can't be used
            if out.code in ("retry_after", "waits_unreadable"):
                return out  # left queued as well: the host said when to come back, or what it said can't be read
        elif f.findings:
            out.code = ",".join(x.code for x in f.findings)
            if any(x.code == "off_host_redirect" for x in f.findings) and f.headers.get("location"):
                target = urljoin(f.final_url or url, f.headers["location"])
                # One hop on from the page that redirects, never back to 1: a chain of redirects can't walk
                # further from a candidate than links can. Logged, not counted: _attempt below counts it once.
                # The order and candidate go with it, as with a link: the order's pages a day and its pause hold the target too.
                o = self.frontier.offer(target, depth=self.frontier.depth(url) + 1, found_from=url, via="redirect_target",
                                        **self.frontier.read_for(url))
                out.offered.append(target)
                out.code = "redirect_offered" if o.queued else f"redirect_refused:{o.code}"
                if redirect_counts(target, o.code):
                    self._attempt(url, o.code, "redirect", f"redirects to {target[:200]}")
        elif f.status == 200:
            out.body = f.body
        elif f.status == 304 and unless_changed:
            out.code = "unchanged"
        else:
            out.code = f"http_{f.status}"
        if out.code in SSRF_CODES:
            self._attempt(url, out.code, "connect", f.error_detail or "")
        if record:
            out.stopped_site = self.frontier.record(url, status=f.status, body=out.body, outcome=out.code,
                                                  retry_after=out.retry_after)
        return out

    def _attempt(self, url: str, code: str, via: str, detail: str) -> None:
        """A request that would have reached a denied address: log it, stop its site, count it (``tripwire.py``)."""
        site = psl.registrable(host_of(url) or "")
        self.frontier.log.write({"event": "ssrf_attempt", "url": url[:300], "site": site, "code": code, "via": via,
                                 "at": round(self.frontier.now(), 3), "detail": detail[:200]})
        if site:
            self.frontier.stop_site(site, f"ssrf_{via}: {code}")
        self.tripped = tripwire.check(self.app_home, self.frontier.limits, now=self.frontier.now()) or self.tripped

    async def ask_probe(self, host: str) -> Fetched:
        """The request of ``probe_soft404`` alone: nothing is recorded for it."""
        url = f"https://{host}/ninshubur-probe-{secrets.token_hex(8)}"
        plan = FetchPlan(url=url, key=f"explore-probe:{host}", max_bytes=65_536, expected_content_type=self.expected,
                         purpose="soft-404 probe")
        return await self.fetcher.fetch(plan, SOURCE, self.spec, extra_hosts=(host,))

    @staticmethod
    def probe_passed(f: Fetched) -> bool:
        """The random path was answered like a missing page, so the site's page may be asked for (``probe_soft404`` is False)."""
        return not (f.error == "Stopped" or f.status is None or f.status in THROTTLED
                    or traps.soft404(f.status, f.headers.get("location", "")))

    async def probe_soft404(self, host: str, got: Fetched | None = None) -> bool | None:
        """Ask for a random path nobody links to; 200 (or a redirect to the front page) stops the site. None when
        nothing answered (stopped, refused, network error, or a 429/503 asking to come back later): the site stays
        unprobed and ``probe_error`` says why. ``got`` is the answer when it was asked for already (``ask_probe``)."""
        f = got or await self.ask_probe(host)
        self.probe_error = ""
        if f.error and f.error != "Stopped":
            code = self.probe_error = _error_code(f)
            if code in SSRF_CODES:
                self._attempt(f.plan.url, code, "connect", f.error_detail or "")
        if f.error == "Stopped" or self.stopped or f.status is None:
            return None
        if f.status in THROTTLED:
            # "Come back later" says nothing about the random path, and the fetcher now holds the host for the
            # Retry-After it was given: the page is not asked for in this run.
            self.probe_error = f"http_{f.status}"
            return None
        return self.frontier.note_soft404(psl.registrable(host), f.status, f.headers.get("location", ""))

    async def step(self, n: int) -> list[Outcome]:
        """Fetch up to ``n`` queued URLs, one per site, in order. Stops early when the STOP file appears. An order's URLs are left
        out: only ``explore run`` reads them, within the order's pages a day, and hands its records off (G42)."""
        out: list[Outcome] = []
        for row in self.frontier.next_batch(n, skip_orders=self.frontier.queued_orders()):
            if self.stopped:
                break
            out.append(await self.fetch(row["url"]))
        return out
