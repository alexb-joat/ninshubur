# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""The explorer's frontier: which URLs may be asked for, in what order, and when a site is stopped.

``offer`` is the only way in, for candidates, links and redirect targets alike (the CaMeL rule: text from a page
never picks an action, it can only propose a URL to this gate). A URL is refused when it fails the shared URL check,
names a denied host, or has a trap's shape; otherwise it is queued under its *site* (registrable domain), whose
budgets are counted here: hosts per site (wildcard-subdomain traps), URLs per shape (calendars, pagination runs),
pages per day. ``record`` is told what each fetch brought back; a site whose recent pages that yielded nothing are
near-duplicates (generated mazes, tarpits), that answers 200 for any path (soft-404), that is a parked lander, or that brings
no new record for ``no_yield_pages`` pages is stopped, and none of its URLs is fetched again.

Every refusal and every stop goes to ``explorer/logs/explorer.jsonl``. Refusals of addresses or URL forms that only
make sense as an attack on this machine (IP literals, ports, userinfo, private addresses) are logged as
``ssrf_attempt`` with ``via`` (``link``, ``candidate``, ``redirect``); only attempts to *reach* one (redirects,
connect-time refusals) count toward the tripwire (``tripwire.py``).
"""
from __future__ import annotations

import json
import re
import sqlite3
import time
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

from ..db import one, rows, write_lock
from ..logs import JsonlLog
from ..policy import Policy, check_url, host_of
from . import psl, traps, yields
from .store import MAX_ORDER_ID, add_columns, encodable, explorer_home

SCHEMA = [
    """CREATE TABLE IF NOT EXISTS explorer_sites (
        site TEXT PRIMARY KEY, hosts TEXT NOT NULL DEFAULT '[]', first_seen REAL NOT NULL,
        pages_total INTEGER NOT NULL DEFAULT 0, day TEXT, pages_day INTEGER NOT NULL DEFAULT 0,
        useful_total INTEGER NOT NULL DEFAULT 0, since_useful INTEGER NOT NULL DEFAULT 0,
        recent TEXT NOT NULL DEFAULT '[]', soft404 INTEGER, parked TEXT, probe_misses INTEGER NOT NULL DEFAULT 0,
        status TEXT NOT NULL DEFAULT 'open', status_reason TEXT, status_at REAL,
        stage TEXT NOT NULL DEFAULT 'candidate', stage_at REAL, trial_started REAL,
        clean_fetches INTEGER NOT NULL DEFAULT 0, last_clean REAL, fingerprint TEXT, nets TEXT NOT NULL DEFAULT '[]')""",
    """CREATE TABLE IF NOT EXISTS explorer_frontier (
        url TEXT PRIMARY KEY, site TEXT NOT NULL, host TEXT NOT NULL, shape TEXT NOT NULL, depth INTEGER NOT NULL,
        found_from TEXT, candidate_id INTEGER, added_at REAL NOT NULL, status TEXT NOT NULL DEFAULT 'queued',
        fetched_at REAL, outcome TEXT, order_id TEXT)""",
    "CREATE INDEX IF NOT EXISTS explorer_frontier_queue ON explorer_frontier(status, site, added_at)",
    """CREATE TABLE IF NOT EXISTS explorer_shapes (site TEXT NOT NULL, shape TEXT NOT NULL, n INTEGER NOT NULL,
        PRIMARY KEY(site, shape))""",
]

# Columns added after E1 (the ladder's, then the probe count); an older database gets them on first open.
SITE_COLUMNS = {"stage": "TEXT NOT NULL DEFAULT 'candidate'", "stage_at": "REAL", "trial_started": "REAL",
                "clean_fetches": "INTEGER NOT NULL DEFAULT 0", "last_clean": "REAL", "fingerprint": "TEXT",
                "nets": "TEXT NOT NULL DEFAULT '[]'", "probe_misses": "INTEGER NOT NULL DEFAULT 0",
                "resumes": "INTEGER NOT NULL DEFAULT 0"}  # resumes: how often stopcodes.resume_sites reopened the site
# The order a queued URL was offered for (null: none, as every row made before orders existed). The frontier holds the id
# only; what an order is lives in orders.py, which this module does not import.
# The rest is for reading an order's page again (``much.look_again``, ``due_again``): when it last gave the order records, how many
# second reads in a row gave none, how often it was read earlier on the day of ``fetched_at`` (each is a page of the order's day), and
# what its records were read with (``cycle.OrderRead.mark``; null when an unchanged page has to come back in full).
FRONTIER_COLUMNS = {"order_id": "TEXT", "gave_at": "REAL", "misses": "INTEGER NOT NULL DEFAULT 0",
                    "earlier_today": "INTEGER NOT NULL DEFAULT 0", "read_as": "TEXT",
                    "ended": "TEXT",  # the address its records came from, after redirects
                    # From when the page may be read again because its records are not safely in the hand-off file (``owe``): set with the
                    # read itself, taken away once they are written, so a run killed in between leaves it. Null: nothing is owed.
                    "owed": "REAL"}
MAX_MISSES = 3   # second reads in a row without a record, after which the page is not read again
# A second read the site was too busy for, or did not answer, is no miss: the page waits this many days at most, one day longer
# after each such read in a row.
MAX_WAIT_DAYS = 7
PAGE_S = 600.0   # one page's work, from its answer to its records' hand-off, takes less than this


# Refusal codes that name an attempt to reach this machine or its network rather than a public page.
SSRF_CODES = frozenset({"url_ip_literal", "url_port", "url_numeric_host", "url_userinfo", "url_single_label",
                        "url_scheme", "private_address", "address_refused"})
RECENT_WINDOW = 10
# A queued URL whose server was busy (429 or 5xx) says so in ``outcome``: ``busy http_429 try 1 after <epoch>``.
NOT_WAITING = ("(f.outcome IS NULL OR f.outcome NOT LIKE 'busy %' "
               "OR CAST(substr(f.outcome, instr(f.outcome, ' after ') + 7) AS INTEGER) <= ?)")
_TRY = re.compile(r"busy \S+ try (\d+) ")
# The loss a high detector finding left on a row (``cycle.TAINT_LOST``): carried on until the page is read again.
_LOST = re.compile(r"taint_high lost=.*")


def _carry(was: str, said: str) -> str:
    """``said`` with the loss ``was`` carried: the page was not read again, so its records are still missing."""
    kept = _LOST.search(was)
    return f"{said} | {kept[0]}" if kept and not said.startswith("taint_high ") else said


_READ = frozenset({"ok", "no_structured_data", "recipe_no_match", "how_too_large"})


@dataclass(frozen=True)
class Limits:
    max_url_len: int = 512
    max_depth: int = 6
    max_query_params: int = 4
    hosts_per_site: int = 4
    pages_per_site_day: int = 20
    pages_per_shape: int = 8
    max_body_bytes: int = 1_000_000
    daily_bytes: int = 50_000_000
    min_delay_s: float = 5.0
    near_duplicate_hamming: int = 3
    near_duplicate_share: float = 0.6
    no_yield_pages: int = 30
    year_min: int = 1995
    years_ahead: int = 2
    content_types: tuple[str, ...] = ("text/html", "application/json")
    max_hops: int = 2               # links followed from a candidate page, then from those pages; no further
    yield_hops: int = 1             # one hop more from a page that brought a new record, on its own site
    links_per_page: int = 20
    trial_pages_per_day: int = 5
    trial_days: int = 7
    trial_clean_fetches: int = 20
    trial_min_clean: int = 3
    admitted_stale_days: int = 30
    content_shift_bits: int = 24
    parser_memory_mb: int = 1024
    parser_cpu_s: int = 10
    parser_timeout_s: float = 20.0
    tripwire_ssrf: int = 3
    tripwire_window_s: int = 86400
    probe_tries: int = 3
    disk_quota_bytes: int = 500_000_000
    sites_at_once: int = 1          # of a cycle, asked at the same time; every site's own pace is as with 1

    @classmethod
    def from_policy(cls, policy: Policy) -> Limits:
        block = policy.get("explorer", default={}) or {}
        kw = {}
        for name, default in cls.__dataclass_fields__.items():  # noqa: B007
            if name in block:
                d = getattr(cls, name)
                kw[name] = tuple(block[name]) if isinstance(d, tuple) else type(d)(block[name])
        return cls(**kw)


@dataclass(frozen=True)
class Offer:
    queued: bool
    code: str | None = None  # why not, when not queued
    url: str = ""            # the canonical form that was (or would have been) queued
    site: str = ""


def ensure_schema(conn: sqlite3.Connection) -> None:
    with conn:
        for stmt in SCHEMA:
            conn.execute(stmt)
    add_columns(conn, "explorer_sites", SITE_COLUMNS)
    had = {r[1] for r in conn.execute("PRAGMA table_info(explorer_frontier)")}
    add_columns(conn, "explorer_frontier", FRONTIER_COLUMNS)
    if "gave_at" not in had:  # an order's page read well before the column existed is taken to have given records
        with conn:
            # at random over the past week, and due_again waits for gave_at too: thousands of old pages are not all due at once
            conn.execute("""UPDATE explorer_frontier SET gave_at=? - abs(random() % 604800)
                            WHERE order_id IS NOT NULL AND status='fetched' AND outcome='ok'""", (time.time(),))


def to_https(url: str) -> str:
    """Links on the open web are often written http://; the explorer only ever asks over https (and the fetcher
    refuses anything else), so the https form is what gets offered. A site without TLS simply fails to connect."""
    try:
        p = urlsplit(url)
        port = p.port
    except ValueError:
        return url  # check_url names what is wrong with it
    if p.scheme.lower() == "http":
        netloc = p.netloc if port not in (80,) else p.netloc.rsplit(":", 1)[0]
        return urlunsplit(("https", netloc, p.path, p.query, p.fragment))
    return url


def stage_day_cap(stage: str, lim: Limits) -> int:
    """Pages a day for a site on this rung of the trial ladder: one until its first clean page, then the trial cap, then the
    admitted cap. The forecast reads the same numbers."""
    return lim.pages_per_site_day if stage == "admitted" else lim.trial_pages_per_day if stage == "trial" else 1


class Frontier:
    def __init__(self, conn: sqlite3.Connection, policy: Policy, home: Path, *, now: Callable[[], float] = time.time,
                 limits: Limits | None = None):
        ensure_schema(conn)
        yields.ensure(conn, home)
        self.conn = conn
        self.policy = policy
        self.home = home
        self.now = now
        self.held_hosts: Callable[[], Collection[str]] = tuple  # set by the gate: hosts whose Retry-After has not passed
        self.limits = limits or Limits.from_policy(policy)
        self.log = JsonlLog(explorer_home(home) / "logs" / "explorer.jsonl")

    # -- in -------------------------------------------------------------------------------------------------------
    def offer(self, url: str, *, depth: int = 0, found_from: str | None = None, candidate_id: int | None = None,
              via: str | None = None, dry_run: bool = False, order_id: str | None = None) -> Offer:
        """Queue ``url`` or say why not. With ``dry_run`` the verdict is the same but nothing is written or logged.
        ``order_id`` names the order the URL is read for (stored with the row, nothing else changes); a link found on a
        page of an order's row carries its order on, a candidate or a search result starts it."""
        if order_id is not None and not (isinstance(order_id, str) and 0 < len(order_id) <= MAX_ORDER_ID):
            raise ValueError(f"an order id is a string of 1 to {MAX_ORDER_ID} characters")
        refuse = (lambda u, site, code, detail="": Offer(False, code, str(u), site)) if dry_run else (  # noqa: E731
            lambda u, site, code, detail="": self._refuse(u, site, code, found_from, detail, via))
        url = to_https(url.strip()) if isinstance(url, str) else url
        if isinstance(url, str) and not encodable(url):
            return refuse(url.encode("utf-8", "replace").decode(), "", "url_unparseable")
        code = check_url(url)
        if code:
            return refuse(url, "", code)
        url = traps.canonical(url)
        host = host_of(url)
        if self.policy.host_denied(host):
            return refuse(url, "", "host_denied")
        site = psl.registrable(host)
        if one(self.conn, "SELECT 1 AS x FROM explorer_frontier WHERE url=?", (url,)):
            return Offer(False, "already_known", url, site)
        lim = self.limits
        if depth > lim.max_hops and not self._extra_hop(depth, site, found_from):  # asked here as well as by the callers: a redirect is a hop like any link
            return refuse(url, site, "max_hops", f"{depth} hops from a candidate")
        year_max = time.gmtime(self.now()).tm_year + lim.years_ahead
        code = traps.url_trap(url, max_len=lim.max_url_len, max_depth=lim.max_depth, max_query_params=lim.max_query_params,
                              year_min=lim.year_min, year_max=year_max)
        if code:
            return refuse(url, site, code)
        kind = traps.file_type(url)  # an image, a table or a PDF comes back as content_type_mismatch, a lost request
        if kind and not any(c.split(";")[0].strip().lower() in (kind, kind.split("/")[0] + "/*") for c in lim.content_types):
            return refuse(url, site, "not_a_page", kind)
        s = one(self.conn, "SELECT status, hosts FROM explorer_sites WHERE site=?", (site,)) or {"status": "open", "hosts": "[]"}
        if s["status"] != "open":
            return Offer(False, f"site_{s['status']}", url, site)
        hosts = json.loads(s["hosts"])
        if host not in hosts and len(hosts) >= lim.hosts_per_site:
            return refuse(url, site, "trap_subdomains", f"{len(hosts)} hosts already")
        shp = traps.shape(url)
        n = one(self.conn, "SELECT n FROM explorer_shapes WHERE site=? AND shape=?", (site, shp))
        if n and n["n"] >= lim.pages_per_shape:
            return refuse(url, site, "trap_shape", shp[:120])
        if dry_run:
            return Offer(True, None, url, site)
        now = self.now()
        with self.conn:
            self.conn.execute("INSERT OR IGNORE INTO explorer_sites(site, first_seen) VALUES (?,?)", (site, now))
            self.conn.execute("""INSERT INTO explorer_frontier(url, site, host, shape, depth, found_from, candidate_id, added_at,
                                                               order_id) VALUES (?,?,?,?,?,?,?,?,?)""",
                              (url, site, host, shp, depth, found_from, candidate_id, now, order_id))
            self.conn.execute("""INSERT INTO explorer_shapes(site, shape, n) VALUES (?,?,1)
                                 ON CONFLICT(site, shape) DO UPDATE SET n=n+1""", (site, shp))
            if host not in hosts:
                self.conn.execute("UPDATE explorer_sites SET hosts=? WHERE site=?", (json.dumps(hosts + [host]), site))
        return Offer(True, None, url, site)

    def _extra_hop(self, depth: int, site: str, found_from: str | None) -> bool:
        """Whether a URL past ``max_hops`` may still be queued: at most ``yield_hops`` further, on the site of the page it was
        found on, when that page brought a new record (asked of ``explorer_records``, not of the caller). The extra hops stay
        below ``max_hops`` itself, so a policy that lowers ``max_hops`` to 1 or 0 gets none."""
        lim = self.limits
        return (depth <= lim.max_hops + min(lim.yield_hops, lim.max_hops - 1) and found_from is not None
                and psl.registrable(host_of(found_from) or "") == site
                and one(self.conn, "SELECT 1 AS x FROM explorer_records WHERE page=? AND site=? AND over=0", (found_from, site)) is not None)

    def choose_links(self, links: list[str], site: str, *, depth: int, n: int, found_from: str | None = None) -> list[str]:
        """The ``n`` links of a page of ``site`` to offer. Links the frontier would queue come before those it would refuse or
        already knows, so a menu seen before takes no place; then the site's own before other sites'; and of its own, those with
        the shape of a page that brought a new record there. In page order within each. Links past the hop limit are left out."""
        # A record's site is its page's: asked of both, or every record of every site is read once for each page.
        good = {r["shape"] for r in rows(self.conn, """SELECT DISTINCT f.shape FROM explorer_records r
                                                       JOIN explorer_frontier f ON f.url = r.page AND f.site = r.site
                                                       WHERE r.site=? AND r.over=0""", (site,))}

        def rank(link: str) -> int:
            o = self.offer(link, depth=depth, found_from=found_from, dry_run=True)
            if not o.queued:
                return 4 if o.code == "max_hops" else 3
            return 2 if o.site != site else 0 if traps.shape(o.url) in good else 1
        ranked = sorted(((rank(x), i, x) for i, x in enumerate(links)))
        return [x for r, _, x in ranked if r < 4][:n]

    def _site(self, site: str) -> dict:
        self.conn.execute("INSERT OR IGNORE INTO explorer_sites(site, first_seen) VALUES (?,?)", (site, self.now()))
        return one(self.conn, "SELECT * FROM explorer_sites WHERE site=?", (site,)) or {}

    def _refuse(self, url: str, site: str, code: str, found_from: str | None, detail: str = "",
                via: str | None = None) -> Offer:
        event = "ssrf_attempt" if code in SSRF_CODES else "frontier_refused"
        self.log.write({"event": event, "url": str(url)[:300], "site": site, "code": code, "at": round(self.now(), 3),
                        "via": via or ("link" if found_from else "candidate"),
                        **({"found_from": found_from[:300]} if found_from else {}), **({"detail": detail} if detail else {})})
        return Offer(False, code, str(url), site)

    # -- out ------------------------------------------------------------------------------------------------------
    def day_cap(self, stage: str) -> int:
        """Pages a day for a site on this rung of the trial ladder (``stage_day_cap``)."""
        return stage_day_cap(stage, self.limits)

    def next_batch(self, n: int, *, skip_orders: Collection[str] = (), per_order: bool = False,
                   also: Collection[str] = ()) -> list[dict]:
        """Up to ``n`` queued URLs, at most one per site, from open sites with day budget left (the budget depends on the
        site's rung, ``day_cap``). Sites whose last ``RECENT_WINDOW`` pages brought new records go first, the most such pages
        first; then sites never read; then sites that were read and brought nothing lately. A URL read for an order never
        waits behind the second group. Oldest first within each. URLs queued for an order in ``skip_orders`` are left out before the
        one-per-site choice, so a paused order's URL never holds up the others of its site. ``per_order`` gives one per site
        and order instead, for ``cycle.order_batch`` to choose among. A page read already whose records were not handed off (``owed``)
        is taken like a queued one, before its site's other URLs; its row says ``again`` when it gave records before. So are the pages
        in ``also``, URLs that were read already."""
        today = time.strftime("%Y-%m-%d", time.gmtime(self.now()))
        lim = self.limits
        skip = sorted(skip_orders)
        held = set(self.held_hosts())  # one row per site, so at most this many rows of the answer are on a held host
        left_out = f"AND (f.order_id IS NULL OR f.order_id NOT IN ({','.join('?' * len(skip))}))" if skip else ""
        batch = rows(self.conn, f"""
            WITH last_pages AS (
              SELECT url, site, ROW_NUMBER() OVER (PARTITION BY site ORDER BY fetched_at DESC, url) AS nth
              FROM explorer_frontier WHERE status='fetched'),
            good AS (
              SELECT p.site, COUNT(DISTINCT p.url) AS n FROM last_pages p JOIN explorer_records r ON r.page = p.url AND r.over=0
              WHERE p.nth <= ? GROUP BY p.site)
            SELECT * FROM (
              SELECT f.*, s.stage, (f.status='fetched' AND f.gave_at IS NOT NULL) AS again, COALESCE(g.n, 0) AS good_pages,
                     CASE WHEN g.n > 0 THEN 0 WHEN s.pages_total = 0 OR f.order_id IS NOT NULL THEN 1 ELSE 2 END AS turn,
                     ROW_NUMBER() OVER (PARTITION BY f.site{', f.order_id' if per_order else ''}  -- a page that was busy goes behind its site's other links
                                        ORDER BY COALESCE(f.outcome LIKE 'busy %', 0), f.status='queued', f.added_at, f.url) AS k
              FROM explorer_frontier f JOIN explorer_sites s ON s.site = f.site
                LEFT JOIN good g ON g.site = f.site
              WHERE (f.status='queued' OR f.status='fetched' AND (f.owed<=?
                       OR f.url IN (SELECT value FROM json_each(?)))) AND s.status='open' AND {NOT_WAITING} {left_out}
                AND (s.day IS NOT ? OR s.pages_day < CASE s.stage WHEN 'admitted' THEN ? WHEN 'trial' THEN ? ELSE 1 END))
            WHERE k = 1 ORDER BY turn, good_pages DESC, added_at, url LIMIT ?""",  # noqa: S608 — the fragment is a constant and '?' marks; values go as parameters
                    (RECENT_WINDOW, self.now(), json.dumps(list(also)), self.now(), *skip, today,
                     lim.pages_per_site_day, lim.trial_pages_per_day, max(n, 0) + len(held)))
        return [r for r in batch if host_of(r["url"]) not in held][:max(n, 0)]

    def due_again(self, waits: Mapping[str, float], n: int, *, skip_sites: Collection[str] = ()) -> list[dict]:
        """Up to ``n`` pages to read again, for the orders in ``waits`` (order id -> seconds between two reads of a page): pages that
        gave the order records and were last read that long ago, on an open site with day budget left, one per site and none of
        ``skip_sites``, the longest unread first. Each row says ``again``. A page whose last ``MAX_MISSES`` second reads gave nothing
        is not among them, nor is one that owes its records (``next_batch`` has it when its time comes)."""
        now, lim = self.now(), self.limits
        today = time.strftime("%Y-%m-%d", time.gmtime(now))
        found: list[dict] = []
        for oid, wait in waits.items():
            found += rows(self.conn, f"""
                SELECT f.*, s.stage, 1 AS again FROM explorer_frontier f JOIN explorer_sites s ON s.site = f.site
                WHERE f.order_id=? AND f.status='fetched' AND f.gave_at IS NOT NULL AND f.owed IS NULL AND f.misses<? AND f.fetched_at<=? AND f.gave_at<=?
                  AND s.status='open' AND {NOT_WAITING}
                  AND (s.day IS NOT ? OR s.pages_day < CASE s.stage WHEN 'admitted' THEN ? WHEN 'trial' THEN ? ELSE 1 END)""",  # noqa: S608 — a constant fragment
                          (oid, MAX_MISSES, now - wait, now - wait, now, today, lim.pages_per_site_day, lim.trial_pages_per_day))
        taken, out = set(skip_sites), []
        for row in sorted(found, key=lambda r: (r["fetched_at"], r["url"])):
            if len(out) < n and row["site"] not in taken:
                taken.add(row["site"])
                out.append(row)
        return out

    def _count_read(self, url: str, now: float) -> None:
        """Move ``url``'s last read to ``now``, keeping count of the reads it had earlier that day."""
        self.conn.execute("""UPDATE explorer_frontier SET earlier_today=CASE WHEN fetched_at>=? THEN earlier_today+1 ELSE 0 END,
                             fetched_at=? WHERE url=?""", (now - now % 86400.0, now, url))

    def missed(self, url: str, outcome: str) -> None:
        """A second read of ``url`` that brought no page to record (no answer, a bug): one miss; what the page gave before stays."""
        with self.conn:
            self._count_read(url, self.now())
            was = (one(self.conn, "SELECT outcome FROM explorer_frontier WHERE url=?", (url,)) or {}).get("outcome") or ""
            self.conn.execute("UPDATE explorer_frontier SET misses=misses+1, owed=NULL, outcome=? WHERE url=?", (_carry(was, outcome[:120]), url))

    def unanswered(self, url: str, what: str, *, retry_after: float = 0.0) -> None:
        """A second read of ``url`` that the site was busy for or did not answer. It says nothing about the page, so it is no miss
        and never ends the reading again: the page is asked on a later day (UTC), not before ``retry_after``, and less often the
        longer it goes on (``MAX_WAIT_DAYS``). Records it owes are waited for as many tries, no longer."""
        now = self.now()
        with write_lock(self.conn):
            was = (one(self.conn, "SELECT outcome FROM explorer_frontier WHERE url=?", (url,)) or {}).get("outcome") or ""
            seen = _TRY.match(was)
            tries = int(seen[1]) + 1 if seen else 1
            later = now - now % 86400 + 86400 * min(tries, MAX_WAIT_DAYS)
            self._count_read(url, now)
            self.conn.execute("UPDATE explorer_frontier SET outcome=?, owed=CASE WHEN ? THEN owed END WHERE url=?",
                              (_carry(was, f"busy {what} try {tries} after {int(max(later, now + min(retry_after, 3e8)))}"),
                               tries < MAX_WAIT_DAYS, url))

    def unchanged(self, url: str, mark: str) -> None:
        """A second read answered 304: a page of the site's day and the order's, a good read, and nothing else changes."""
        now = self.now()
        today = time.strftime("%Y-%m-%d", time.gmtime(now))
        with self.conn:
            self._count_read(url, now)
            self.conn.execute("UPDATE explorer_frontier SET misses=0, outcome='ok', read_as=? WHERE url=?", (mark, url))
            self.conn.execute("""UPDATE explorer_sites SET pages_total=pages_total+1, probe_misses=0,
                                   pages_day=CASE WHEN day IS ? THEN pages_day+1 ELSE 1 END, day=?
                                 WHERE site=(SELECT site FROM explorer_frontier WHERE url=?)""", (today, today, url))

    def gave(self, url: str, mark: str | None, ended: str) -> None:
        """``url``'s records, read at ``ended``, were handed to its order: it is due again later, ``mark`` says what they
        were read with, and it owes nothing."""
        with self.conn:
            self.conn.execute("UPDATE explorer_frontier SET gave_at=?, misses=0, read_as=?, ended=?, owed=NULL WHERE url=?",
                              (self.now(), mark, ended, url))

    def handed_in_pause(self, order_id: str, pauses: Collection[tuple[float, float]]) -> list[str]:
        """The order's pages whose records were handed off while it was paused (``orders.pauses``) and that were not read since. Main
        takes no line found after a pause, and whether it had to refuse these is not known here. The pause's times are whole seconds,
        cut: a page of the second it began in counts too, and so does one of the second it ended in. A read and its hand-off are never
        ``PAGE_S`` apart; without that, a ``gave_at`` that is a guess (``ensure_schema``) would bring old pages back."""
        if not pauses:
            return []
        return [r["url"] for r in rows(self.conn, """SELECT url, gave_at, fetched_at FROM explorer_frontier
                                                     WHERE order_id=? AND status='fetched' AND gave_at IS NOT NULL""", (order_id,))
                if any(start <= r["gave_at"] < r["fetched_at"] + PAGE_S and r["fetched_at"] < end + 1 for start, end in pauses)]

    def owe(self, url: str, since: float) -> None:
        """``url``'s records are not safely in the hand-off file: ``next_batch`` gives the page again from ``since`` on, inside the
        limits of its site and its order, and it is read in full."""
        with self.conn:
            self.conn.execute("UPDATE explorer_frontier SET owed=?, read_as=NULL WHERE url=?", (since, url))

    def owes_nothing(self, url: str) -> None:
        """``url``'s records are written, or there are none to write."""
        with self.conn:
            self.conn.execute("UPDATE explorer_frontier SET owed=NULL WHERE url=?", (url,))

    def forget_read_as(self, url: str) -> None:
        """Before a page is asked for again: whatever happens before its records are handed off, it comes back in full next time."""
        with self.conn:
            self.conn.execute("UPDATE explorer_frontier SET read_as=NULL WHERE url=?", (url,))

    def queued_orders(self) -> set[str]:
        """The ids of the orders that have URLs queued, or pages to read again for records they owe."""
        return {r[0] for r in self.conn.execute(
            "SELECT DISTINCT order_id FROM explorer_frontier WHERE order_id IS NOT NULL AND (status='queued' OR owed IS NOT NULL)")}

    def depth(self, url: str) -> int:
        """How many hops from a candidate ``url`` was found at (0 for a URL the frontier doesn't hold)."""
        r = one(self.conn, "SELECT depth FROM explorer_frontier WHERE url=?", (url,))
        return int(r["depth"]) if r else 0

    def read_for(self, url: str) -> dict:
        """The order and the candidate ``url`` is read for, as ``offer`` takes them (empty for a URL the frontier doesn't hold)."""
        return one(self.conn, "SELECT order_id, candidate_id FROM explorer_frontier WHERE url=?", (url,)) or {}

    def record(self, url: str, *, status: int | None, body: bytes = b"", outcome: str = "",
               useful: bool | None = None, fingerprint: int | None = None, new: bool | None = None,
               retry_after: float = 0.0, again: bool = False, owes: bool = False) -> str | None:
        """Note what a fetch of ``url`` brought back. Returns the reason the site was stopped, if it was.
        ``fingerprint`` is the body's simhash when the caller has it already (the cycle hashes a page once).

        ``useful`` comes from the parser (session E2); until something says a page was useful it counts as not
        useful. ``new`` says whether any of the page's records had never been seen, events already over left out
        (without it, ``useful`` stands for it): a site stops after ``no_yield_pages`` pages in a row with nothing new, also when each of them repeats the
        site's own event.

        The near-duplicate window holds only pages that yielded nothing: a useful page leaves it as it was. The rule
        is for sites that spend pages on near-identical pages with nothing in them (a generated maze, a tarpit); a
        page that yields is already bounded by ``pages_per_shape``, ``max_hops`` and ``pages_per_site_day``.

        ``again``: a second read of a page that gave records. It counts as a miss until ``gave`` says otherwise, and the row stays
        ``fetched``. It is no new page of the site, so one with nothing new counts neither toward ``no_yield_pages`` nor in the
        near-duplicate window (a page is always much like itself). The same goes for a page read again because it owed its records.

        ``owes``: the page has records that are still to be handed off. Said in the same write as the read, so whatever happens before
        ``gave`` or ``owes_nothing``, the page is read again."""
        f = one(self.conn, "SELECT site, outcome, owed FROM explorer_frontier WHERE url=?", (url,))
        if not f:
            raise KeyError(f"{url} is not in the frontier; offer() it first")
        site, now = f["site"], self.now()
        today = time.strftime("%Y-%m-%d", time.gmtime(now))
        s = self._site(site)
        recent = json.loads(s["recent"])
        seen_before = again or f["owed"] is not None
        stop: str | None = None
        parked = None
        if status == 200 and body:
            fp = fingerprint if fingerprint is not None else traps.simhash(body)
            parked = traps.parked(body)
            dup = None
            if not useful and not seen_before:
                recent = (recent + [format(fp, "016x")])[-RECENT_WINDOW:]
                dup = self._dup_stop(recent)
            stop = dup or (f"parked: {parked}" if parked else None)
        since = 0 if (useful if new is None else new) else s["since_useful"] + (0 if seen_before else 1)
        if not stop and since >= self.limits.no_yield_pages:
            stop = f"no_yield: nothing new in {since} pages"
        state, said = "fetched" if status == 200 else "failed", (outcome or str(status))[:120]
        if status is not None and (status == 429 or 500 <= status < 600):  # busy: asked again on a later day, not dropped
            seen = _TRY.match(f["outcome"] or "")
            tries = int(seen[1]) + 1 if seen else 1
            if not again and tries < self.limits.probe_tries:
                wait = min(retry_after, 3e8)  # a header can name any number; this is years
                state, said = "queued", f"busy http_{status} try {tries} after {int(max(now - now % 86400 + 86400, now + wait))}"
        kept = _LOST.search(f["outcome"] or "")
        if kept and not (status == 200 and said in _READ) and not said.startswith("taint_high "):
            said = f"{said} | {kept[0]}"  # the page was not read again, so its records are still missing
        with write_lock(self.conn):
            if again and status is not None and (status == 429 or 500 <= status < 600):
                self.unanswered(url, f"http_{status}", retry_after=retry_after)
            elif again:
                self._count_read(url, now)
                self.conn.execute("UPDATE explorer_frontier SET misses=misses+1, outcome=?, owed=? WHERE url=?",
                                  (said, now if owes else None, url))
            else:
                self._count_read(url, now)
                self.conn.execute("""UPDATE explorer_frontier SET status=?, outcome=?, owed=CASE WHEN ? THEN owed ELSE ? END
                                     WHERE url=?""", (state, said, state == "queued", now if owes else None, url))
            self.conn.execute("""UPDATE explorer_sites SET pages_total=pages_total+1,
                                   pages_day=CASE WHEN day IS ? THEN pages_day+1 ELSE 1 END, day=?,
                                   useful_total=useful_total+?, since_useful=?, recent=?, parked=COALESCE(?, parked),
                                   probe_misses=CASE WHEN ? THEN 0 ELSE probe_misses END
                                 WHERE site=?""",
                              (today, today, 1 if useful else 0, since, json.dumps(recent), parked, status is not None, site))
        if stop:
            self.stop_site(site, stop)
        return stop

    def _dup_stop(self, recent: list[str]) -> str | None:
        """``recent`` holds the fingerprints of the site's last pages that yielded nothing."""
        if len(recent) < RECENT_WINDOW:
            return None
        hs = [int(h, 16) for h in recent]
        near = sum(1 for i, h in enumerate(hs) if any(traps.hamming(h, o) <= self.limits.near_duplicate_hamming
                                                      for j, o in enumerate(hs) if j != i))
        share = near / len(hs)
        if share > self.limits.near_duplicate_share:
            return f"near_duplicates: {near} of the last {len(hs)} pages"
        return None

    def count_page(self, site: str) -> None:
        """Count a page ``site`` answered that is not recorded (the cycle halted before its turn) toward today's pages."""
        today = time.strftime("%Y-%m-%d", time.gmtime(self.now()))
        with self.conn:
            self.conn.execute("""UPDATE explorer_sites SET pages_total=pages_total+1,
                                   pages_day=CASE WHEN day IS ? THEN pages_day+1 ELSE 1 END, day=? WHERE site=?""",
                              (today, today, site))

    def note_soft404(self, site: str, status: int | None, location: str = "") -> bool:
        """Record the random-path probe for ``site``; a soft-404 site is stopped."""
        soft = traps.soft404(status, location)
        self._site(site)
        with self.conn:
            self.conn.execute("UPDATE explorer_sites SET soft404=? WHERE site=?", (int(soft), site))
        if soft:
            self.stop_site(site, f"soft_404: a random path answered {status}")
        return soft

    def note_probe_miss(self, site: str, why: str = "") -> str | None:
        """The random-path probe for ``site`` got no answer: the site is down, or its robots.txt refuses the path.

        The try uses up the site's page for today, so the next batch goes on to other sites instead of asking this
        one again every run, and after ``probe_tries`` tries without an answer the site is stopped (``record`` ends
        the count when a request is answered). Returns the stop reason, if it was; ``stopcodes.resume_sites`` may
        reopen the site later, when the cause was the network's."""
        today = time.strftime("%Y-%m-%d", time.gmtime(self.now()))
        n = int(self._site(site)["probe_misses"]) + 1
        with self.conn:
            self.conn.execute("""UPDATE explorer_sites SET probe_misses=?,
                                   pages_day=CASE WHEN day IS ? THEN pages_day+1 ELSE 1 END, day=? WHERE site=?""",
                              (n, today, today, site))
        self.log.write({"event": "probe_no_answer", "site": site, "why": why[:120], "tries": n})
        if n < self.limits.probe_tries:
            return None
        reason = f"probe_no_answer: {n} probes without an answer (last: {why[:80] or 'nothing came back'})"
        self.stop_site(site, reason)
        return reason

    def stop_site(self, site: str, reason: str) -> None:
        """Stop ``site`` (created if it has no row yet, so a stop is never lost) and drop its queued URLs."""
        with self.conn:
            self.conn.execute("INSERT OR IGNORE INTO explorer_sites(site, first_seen) VALUES (?,?)", (site, self.now()))
            self.conn.execute("UPDATE explorer_sites SET status='stopped', status_reason=?, status_at=? WHERE site=?",
                              (reason[:200], self.now(), site))
            self.conn.execute("""UPDATE explorer_frontier SET status='dropped',
                                   outcome=CASE WHEN outcome LIKE 'busy %' OR outcome LIKE '%taint_high lost=%'
                                                THEN ? || ' | ' || outcome ELSE ? END
                                 WHERE site=? AND status='queued'""",
                              (f"site stopped: {reason}"[:70], f"site stopped: {reason}"[:120], site))
        self.log.write({"event": "site_stopped", "site": site, "reason": reason[:200]})
