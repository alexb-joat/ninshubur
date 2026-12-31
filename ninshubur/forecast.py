# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""The forecast of an order (docs/design/orders/SPEC.md section 6): what it would read and find in a day, from stored data.

* **Pages a day** is the smallest of four limits: the order's own quota; its share of the byte budget divided by the median size of
  the pages the explorer read on the order's sites (on all its pages where those sites have none); the explorer's capacity (20
  pages a run times the runs it made a calendar day, from the heartbeat, sleep included, refused runs left out); and what the
  order's sites give in that many runs, with the other running orders beside it. That last one is played through with the
  explorer's own planner and trial ladder (``planned_pages``) over the pages that wait now, the running orders taking turns for the
  places of a run; on a site they share, an older order's pages may come before this one's. It is the first day's number; ``later`` is the
  same with every open site admitted.
  A limit with no data behind it is left out of the minimum and says so. Runs counted over less than a day, mostly refused, or
  not measured at all make the number "a guess"; so does another running order on one of its sites (what each finds there is not
  known), and an order that has only search words.
* **Records a day** is pages a day times the order's measured yield, with a Wilson 95% interval from ``stats.wilson``. The yield is
  counted over the pages the explorer read for this order in the window the hand-off keeps: how many of them gave at least one record
  (the interval is on that share), and how many records a page that gave any gave. Under ``MIN_PAGES`` pages it is "no history"
  and the line says that the first 20 pages measure it.

Reads only: the explorer's database and the hand-off files are opened read-only, and nothing is created.
"""
from __future__ import annotations

import math
import sqlite3
import statistics
from collections import Counter
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import NamedTuple

from . import control, heartbeat, orders
from .db import connect_readonly
from .explorer import killswitch, psl, yields
from .explorer.frontier import Frontier, Limits, ensure_schema, stage_day_cap
from .explorer.handoff import KEEP_DAYS
from .explorer.store import DB_NAME
from .orders import Order
from .policy import Policy, host_of
from .score import DEFAULT_DAILY_BYTES, MIN_N, PAGES_PER_RUN
from .stats import wilson

MIN_PAGES = MIN_N                       # fewer pages than this measure nothing (the same 20 as the scoreboard's intervals)
DAY = 86400.0
RUNS_PER_DAY_MAX = DAY / heartbeat.EXPLORER_PERIOD_S
WINDOW_DAYS = 7                         # how far back the runs a day are counted
MIN_BEATS = MIN_N                       # with fewer beats than this in those days, every beat still kept is counted
MIN_AWAKE_S = 3 * 3600.0                # less awake time than this says nothing about runs a day
STOPPED = "fetching is stopped (the STOP file is there): nothing is read until it is resumed"
SHARED = "counts on pages always waiting on its sites; pages no order asked for share the same runs and bytes and can lower it"
SAME_SITE = "another order reads the same site, and who goes first depends on the links each finds"


@dataclass
class Limit:
    """One of the four limits on pages a day. ``pages`` is None when there is no data to compute it."""
    name: str                           # quota | budget | capacity | sites
    pages: int | None
    basis: str                          # one plain line: where the number comes from, or that there is none


@dataclass
class Forecast:
    order: str
    limits: list[Limit]
    pages_per_day: int                  # the smallest limit that has a number
    limited_by: str                     # the name of that limit
    pages_read: int                     # pages the explorer read for this order in the window
    pages_with_records: int
    records: int                        # record lines for this order in the hand-off files the explorer keeps
    yield_share: dict | None            # {"share", "lo", "hi"} of pages that gave records; None under MIN_PAGES
    per_productive_page: float | None   # records on a page that gave any
    records_per_day: dict | None        # {"value", "lo", "hi"}; None: no history
    notes: list[str] = field(default_factory=list)
    guess: str = ""                     # why pages a day is a guess; empty when it is not one
    stopped: bool = False               # a STOP file is there now
    later: int | None = None            # pages a day once its open sites are admitted, where that is more than now

    def as_json(self) -> dict:
        said = ([STOPPED] if self.stopped else []) + ([f"pages a day is a guess: {self.guess}"] if self.guess else [])
        return {"order": self.order, "pages_per_day": self.pages_per_day, "pages_per_day_later": self.later,
                "limited_by": self.limited_by,
                "limits": [{"name": x.name, "pages": x.pages, "basis": x.basis} for x in self.limits],
                "history": {"pages": self.pages_read, "pages_with_records": self.pages_with_records, "records": self.records,
                            "min_pages": MIN_PAGES},
                "yield_share": self.yield_share, "records_per_productive_page": self.per_productive_page,
                "records_per_day": self.records_per_day, "notes": [*said, SHARED, *self.notes]}


def sites_of(order: Order) -> list[str]:
    """The explorer's site (registrable domain) of each host or URL the order names, without repeats."""
    out: list[str] = []
    for s in order.where["sites"]:
        host = host_of(s if "://" in s else f"https://{s}/")
        site = psl.registrable(host) if host else ""
        if site and site not in out:
            out.append(site)
    return out


def _open(home: Path):
    try:
        return connect_readonly(path=home / "explorer" / DB_NAME)
    except Exception:  # noqa: BLE001 — no database, or one this build cannot read: no history
        return None


def _rows(conn, sql: str, params: tuple = ()) -> list[tuple]:
    if conn is None:
        return []
    try:
        return [tuple(r) for r in conn.execute(sql, params).fetchall()]
    except Exception:  # noqa: BLE001 — a table that is not there yet is no history
        return []


def _daily_bytes(home: Path) -> int:
    try:
        return int(Policy.load(home).get("explorer", "daily_bytes", default=DEFAULT_DAILY_BYTES))
    except Exception:  # noqa: BLE001 — a policy this build cannot read must not stop a forecast; the shipped default stands
        return DEFAULT_DAILY_BYTES


def page_sizes(conn, sites: list[str]) -> tuple[list[int], str]:
    """The sizes of the explorer's fetched pages: those of ``sites`` when they have any, else every page. The words say which."""
    if sites:
        marks = ",".join("?" * len(sites))
        got = [r[0] for r in _rows(conn, f"SELECT f.bytes FROM fetches f JOIN explorer_frontier q ON q.url = f.url "  # noqa: S608 — '?' lists only
                                         f"WHERE q.status='fetched' AND q.site IN ({marks}) AND f.bytes > 0", tuple(sites))]
        if got:
            return got, "this order's sites"
    got = [r[0] for r in _rows(conn, "SELECT f.bytes FROM fetches f JOIN explorer_frontier q ON q.url = f.url "
                                     "WHERE q.status='fetched' AND f.bytes > 0")]
    return got, "all explorer pages (the order's sites have none yet)"


class Runs(NamedTuple):
    """How often the explorer runs, and what that rests on."""
    per_day: float | None               # runs a calendar day that could read; None with too little awake time to say
    beats: int                          # those runs
    span_s: float                       # the time they were counted over
    refused: dict[str, int]             # the runs that could not read, by the beat's ``why``


def runs_per_day(home: Path, now: float) -> Runs:
    """Explorer runs a calendar day over the last ``WINDOW_DAYS`` days (the hours the machine slept count, as the order's
    ``pages_per_day`` is per calendar day), or over all the days kept when those hold under ``MIN_BEATS`` beats. A run that read
    nothing and says why (a STOP file, no sandbox, offline) could not have read more, so it is left out. ``per_day`` is None with
    less than three hours of awake time. Days before the first beat of all are not counted: there was no heartbeat to lose."""
    beats = heartbeat.read(home, now - heartbeat.KEEP_DAYS * DAY, now)
    mine = [b for b in beats if b["who"] == "explorer"]
    if not mine:
        return Runs(None, 0, 0.0, {})
    a = mine[0]["at"] - heartbeat.EXPLORER_PERIOD_S
    week = [b for b in mine if b["at"] >= now - WINDOW_DAYS * DAY]
    if len(week) >= MIN_BEATS:
        mine, a = week, max(a, now - WINDOW_DAYS * DAY)
    refused = Counter(str(b["why"]) for b in mine if not b.get("worked") and b.get("why"))
    n, span = len(mine) - refused.total(), now - a
    awake = heartbeat.awake_s(heartbeat.excused([b for b in beats if b["at"] >= a - DAY], now), a, now)
    return Runs(None if awake < MIN_AWAKE_S else min(RUNS_PER_DAY_MAX, n * DAY / span), n, span, dict(refused))


def _span_text(s: float) -> str:
    n, unit = (s / DAY, "day") if s >= DAY else (s / 3600, "hour")
    shown = f"{n:.1f}".removesuffix(".0")
    return f"{shown} {unit}{'' if shown == '1' else 's'}"


def site_rungs(conn, sites: list[str]) -> dict[str, str]:
    """Each of the order's sites with its rung on the explorer's trial ladder: ``stopped`` for a site that is not open, else its
    stage (``candidate`` for one the explorer has not seen yet, as it starts there). Empty with no explorer database."""
    if conn is None:
        return {}
    seen = {r[0]: (r[1], r[2]) for s in sites for r in _rows(conn, "SELECT site, stage, status FROM explorer_sites WHERE site=?", (s,))}
    return {s: ("stopped" if seen[s][1] != "open" else seen[s][0]) if s in seen else "candidate" for s in sites}


def _limits(home: Path) -> Limits:
    """The explorer's limits as its planner has them, from the policy files; the built-in ones when those cannot be read."""
    try:
        return Limits.from_policy(Policy.load(home))
    except Exception:  # noqa: BLE001 — as ``_daily_bytes``: a policy this build cannot read must not stop a forecast
        return Limits()


class _NoLog:
    def write(self, rec: dict) -> None:
        """The ladder's log lines of invented pages go nowhere."""


class _Plan:
    """The explorer's planner over pages in memory: the frontier's own ``next_batch`` and ``record``, without the folder a
    ``Frontier`` makes. ``record`` counts every page as useful, so with ``no_yield_pages`` at 1 or more it stops no site."""
    next_batch, record, _site = Frontier.next_batch, Frontier.record, Frontier._site
    queued_orders, _count_read = Frontier.queued_orders, Frontier._count_read
    held_hosts = staticmethod(tuple)  # a forecast sends nothing, so no host is held

    def __init__(self, conn: sqlite3.Connection, limits: Limits, now: float):
        self.conn, self.limits, self.now, self.log = conn, replace(limits, no_yield_pages=max(1, limits.no_yield_pages)), lambda: now, _NoLog()


SITE_COLS = "site, stage, status, pages_total, clean_fetches, trial_started, last_clean"


@dataclass
class Waiting:
    """What the planner would find: the sites' rows (``SITE_COLS``), and the pages queued for each (site, order), oldest first."""
    sites: list[tuple]
    pages: dict[tuple[str, str | None], list[tuple[float, str]]]


def waiting(conn, order: Order, others: list[Order], named: dict[str, list[str]], now: float) -> Waiting:
    """The queue as it is, one read for all orders, with the pages that are still to come behind it. ``order`` always has pages
    waiting; another order has those queued, and more only on a site where it has read none yet. The pages to come stand in the
    order in which the orders were started. At most a day's runs of pages for each site and order."""
    most = math.ceil(RUNS_PER_DAY_MAX)
    sites = list(dict.fromkeys(s for ss in named.values() for s in ss))
    marks = ",".join("?" * len(sites))
    known = _rows(conn, f"SELECT {SITE_COLS} FROM explorer_sites WHERE site IN ({marks})", tuple(sites))  # noqa: S608 — '?' lists only
    have = {r[0] for r in known}
    out = Waiting(known + [(s, "candidate", "open", 0, 0, None, None) for s in sites if s not in have], {})
    for site, oid, at, url in _rows(conn, f"""SELECT site, order_id, added_at, url FROM (
                SELECT site, order_id, added_at, url, ROW_NUMBER() OVER (PARTITION BY site, order_id ORDER BY added_at, url) AS k
                FROM explorer_frontier WHERE status='queued' AND site IN ({marks})) WHERE k <= ? ORDER BY added_at, url""",  # noqa: S608
                                    (*sites, most)):
        if oid is None or oid in named:         # a paused order's pages are not planned
            out.pages.setdefault((site, oid), []).append((at, url))
    started: dict[str, float] = {}
    read: set[tuple[str, str]] = set()
    for oid, site, at, got in _rows(conn, "SELECT order_id, site, MIN(added_at), MAX(status<>'queued') FROM explorer_frontier "
                                          "WHERE order_id IS NOT NULL GROUP BY order_id, site"):
        started[oid] = min(at, started.get(oid, at))
        if got:
            read.add((site, oid))
    for i, o in enumerate(sorted([*others, order], key=lambda o: (started.get(o.id, now), o.id == order.id))):
        for s in named[o.id]:
            mine = out.pages.setdefault((s, o.id), [])
            if o.id != order.id and (s, o.id) in read:
                continue
            if not mine and (s, o.id) not in read:
                mine.append((now + i / 1000, f"first/{i}/{s}"))              # the page the order names, queued when it starts
            mine += [(now + 10 * (i + 1) + k / 1000, f"more/{i}/{s}/{k}") for k in range(most - len(mine))]
    return out


def planned_pages(order: Order, others: list[Order], queue: Waiting, lim: Limits, runs: float, now: float, *, admitted: bool = False) -> int:
    """Pages of ``order`` that the explorer's planner (``cycle.order_batch``) hands out in a day of ``runs`` runs over ``queue``, each
    page a clean one that moves its site on the trial ladder; with ``admitted``, every open site is admitted from the start.
    ``order``'s own quota is not counted (it is a limit of its own). A part of a run counts as that part of the days having one
    run more."""
    from .explorer.cycle import order_batch
    from .explorer.ladder import Ladder
    whole = math.ceil(runs)
    conn = sqlite3.connect(":memory:", isolation_level=None)
    add = "INSERT INTO explorer_frontier(url, site, host, shape, depth, added_at, order_id) VALUES (?,?,?,'/',0,?,?)"
    try:
        conn.row_factory = sqlite3.Row
        ensure_schema(conn)
        for stmt in yields.SCHEMA:
            conn.execute(stmt)
        with conn:
            conn.execute("BEGIN")
            conn.executemany(f"INSERT INTO explorer_sites({SITE_COLS}, first_seen) VALUES (?,?,?,?,?,?,?,0)",  # noqa: S608 — the column names are a constant; values go as parameters
                             queue.sites)
            if admitted:
                conn.execute("UPDATE explorer_sites SET stage='admitted', last_clean=NULL")
            # only the oldest page of each site and order is in the table, the next one follows when it is read: the planner takes
            # one page a site, so it sees no difference, and the table stays small
            rest = {k: iter(v) for k, v in queue.pages.items()}
            conn.executemany(add, [(p[1], s, s, p[0], oid) for (s, oid), it in rest.items() if (p := next(it, None))])
        plan = _Plan(conn, lim, now)
        ladder = Ladder(plan)
        left = {o.id: o.much["pages_per_day"] for o in others}
        got = [0]
        for _ in range(whole):
            batch = list(order_batch(plan, PAGES_PER_RUN, None, left))
            for row in batch:
                plan.record(row["url"], status=200, useful=True)
                ladder.after_fetch(row["site"], row["url"], code="ok", clean=True, taint=None)
                if p := next(rest[(row["site"], row["order_id"])], None):
                    conn.execute(add, (p[1], row["site"], row["site"], p[0], row["order_id"]))
            got.append(got[-1] + sum(row["order_id"] == order.id for row in batch))
    finally:
        conn.close()
    low = got[math.floor(runs)]
    return int(low + (runs - math.floor(runs)) * (got[whole] - low) + 1e-9)


def sites_words(rungs: dict[str, str], lim: Limits) -> str:
    """The sites by their rung on the trial ladder, and the pages a day each rung allows (``frontier.stage_day_cap``)."""
    by = Counter((r, 0 if r == "stopped" else stage_day_cap(r, lim)) for r in rungs.values())
    return ", ".join(f"{n} {r} at {c} a day" for (r, c), n in sorted(by.items(), key=lambda kv: -kv[0][1]))


def _order_pages(conn, order_id: str, since: float) -> set[str]:
    return {r[0] for r in _rows(conn, "SELECT url FROM explorer_frontier WHERE order_id=? AND status='fetched' AND fetched_at>=?",
                                (order_id, since))}


def _record_pages(home: Path, order_id: str) -> list[str]:
    """The ``page`` of every record line of this order in the hand-off files still kept (one entry per record)."""
    return [r["page"] for r in orders.record_lines(home, order_id) if isinstance(r.get("page"), str)]


class History(NamedTuple):
    """An order's measured yield: the fields of ``Forecast`` that need no plan."""
    pages_read: int
    pages_with_records: int
    records: int
    yield_share: dict | None
    per_productive_page: float | None


def _history(conn, order: Order, home: Path, now: float) -> History:
    read = _order_pages(conn, order.id, now - KEEP_DAYS * DAY)
    record_pages = _record_pages(home, order.id)
    n, with_records = len(read), len(read & set(record_pages))
    if n < MIN_PAGES:
        return History(n, with_records, len(record_pages), None, None)
    lo, hi = wilson(with_records, n)
    kept = sum(1 for p in record_pages if p in read)
    return History(n, with_records, len(record_pages), {"share": with_records / n, "lo": lo, "hi": hi},
                   kept / with_records if with_records else None)


def history(order: Order, home: Path, now: float) -> History:
    """The order's measured yield alone, for a list of orders: nothing is planned."""
    conn = _open(home)
    try:
        return _history(conn, order, home, now)
    finally:
        if conn is not None:
            conn.close()


def forecast(order: Order, home: Path, now: float, *, others: list[Order] | None = None) -> Forecast:
    """The forecast of ``order``. ``others`` are the orders already running besides it (default: none); the planner
    is played through with their pages too."""
    others = [o for o in (others or []) if o.id != order.id]
    named = {o.id: sites_of(o) for o in [*others, order]}
    mine = named[order.id]
    conn = _open(home)
    try:
        sizes, from_where = page_sizes(conn, mine)
        got = _history(conn, order, home, now)
        queue = waiting(conn, order, others, named, now) if mine else None
    finally:
        if conn is not None:
            conn.close()
    notes: list[str] = []
    quota = order.much["pages_per_day"]
    limits = [Limit("quota", quota, f"the order's own pages_per_day: {quota}")]

    budget = int(_daily_bytes(home) * order.much["budget_share"])
    if sizes:
        med = statistics.median(sizes)
        limits.append(Limit("budget", int(budget // med), f"{budget:,} bytes ({order.much['budget_share']:g} of the daily budget) "
                                                         f"÷ {med:,.0f} bytes, the median of {len(sizes)} pages on {from_where}"))
    else:
        limits.append(Limit("budget", None, "no history: the explorer has read no page yet, so there is no page size to divide by"))

    runs = runs_per_day(home, now)
    whys = ", ".join(f"{why} {n}" for why, n in sorted(runs.refused.items()))
    refused = f"; runs refused or failed, left out: {whys}" if whys else ""
    guess = ""
    if runs.per_day is None:
        guess = "no runs a day measured yet"
        limits.append(Limit("capacity", None, "no history: under three hours awake and online in the heartbeats, so no runs a day to count"
                                              + refused))
    else:
        if runs.span_s < DAY:
            guess = f"runs a day are counted over {_span_text(runs.span_s)} only"
        elif sum(runs.refused.values()) > runs.beats:
            guess = f"most runs in these days were refused or failed ({whys})"
        limits.append(Limit("capacity", int(PAGES_PER_RUN * runs.per_day),
                            f"{PAGES_PER_RUN} pages a run × {runs.per_day:.1f} runs a day (from {runs.beats} explorer runs in "
                            f"{_span_text(runs.span_s)}{refused}), for all orders together"))
    later = None
    if queue is not None:
        lim = _limits(home)
        a_day = RUNS_PER_DAY_MAX if runs.per_day is None else runs.per_day
        most = ", the most there can be" if runs.per_day is None else ""
        rungs = {r[0]: r[1] if r[2] == "open" else "stopped" for r in queue.sites if r[0] in mine}
        pages = planned_pages(order, others, queue, lim, a_day, now)
        if set(rungs.values()) - {"admitted", "stopped"}:
            later = planned_pages(order, others, queue, lim, a_day, now, admitted=True)
        beside = f"; {len(others)} other running order{'s' if len(others) > 1 else ''} counted, older pages first" if others else ""
        limits.append(Limit("sites", pages, f"the trial ladder: {sites_words(rungs, lim)}; one page a site in each of {a_day:.1f} runs "
                                            f"a day{most}{beside}"))
        if any(rungs[s] != "stopped" for o in others for s in named[o.id] if s in rungs):
            guess = SAME_SITE + (f"; {guess}" if guess else "")
    elif order.where["search"]:
        guess = "its sites are not known until its search has found them" + (f"; {guess}" if guess else "")
    known = [x for x in limits if x.pages is not None]
    low = min(known, key=lambda x: x.pages)
    if later is not None:
        later = min([later, *(x.pages for x in known if x.name != "sites")])

    n, with_records, records, share, per_page = got
    per_day = None
    if share is not None:
        lo, hi = share["lo"], share["hi"]
        each = per_page if per_page is not None else 1.0   # no page gave a record yet: the interval counts one a page, the least a hit gives
        per_day = {"value": low.pages * share["share"] * each, "lo": low.pages * lo * each, "hi": low.pages * hi * each}
        if per_page is None:
            notes.append("no page gave a record yet, so the upper end counts one record on each page that does")
    else:
        notes.append(f"no history: {n} pages read for this order, the first {MIN_PAGES} pages measure it")
    return Forecast(order.id, limits, low.pages, low.name, n, with_records, records, share, per_page, per_day, notes,
                    guess, control.read_stop(home) is not None or killswitch.read_stop(home) is not None,
                    later if later is not None and later > low.pages else None)


def lines(f: Forecast) -> list[str]:
    """The forecast as plain lines, for ``order preview`` and the apply sheet."""
    grows = f" at first, up to {f.later} once its sites are admitted" if f.later is not None else ""
    out = [f"pages a day: {f.pages_per_day}{grows} (limited by {f.limited_by})" + (f", a guess: {f.guess}" if f.guess else "")]
    if f.stopped:
        out.append(STOPPED)
    out.append(SHARED)
    out += [f"  {x.name:<8} {'-' if x.pages is None else x.pages:>6}  {x.basis}" for x in f.limits]
    if f.records_per_day is None:
        out.append(f"records a day: no history ({f.pages_read} pages read for this order; the first {MIN_PAGES} pages measure it)")
    else:
        r = f.records_per_day
        each = f"{f.per_productive_page:.1f} records on each" if f.per_productive_page is not None else "none gave one yet"
        out.append(f"records a day: {r['value']:.1f} (95% interval {r['lo']:.1f} to {r['hi']:.1f}) from {f.pages_with_records} of "
                   f"{f.pages_read} pages that gave records, {each}")
        out += [f"  note: {x}" for x in f.notes]
    return out


@dataclass
class Usage:
    """What an order has used and found so far, from stored data."""
    pages_today: int
    records: int                  # different records in the hand-off files the explorer still keeps
    records_today: int
    last_record: float | None

    def as_json(self) -> dict:
        return {"pages_today": self.pages_today, "records": self.records, "records_today": self.records_today,
                "last_record": self.last_record}


def usage(order: Order, home: Path, now: float) -> Usage:
    """Pages the explorer read for the order since 00:00 UTC, and its different records (all kept, today's, the latest ``found_at``)."""
    day = now - now % DAY
    conn = _open(home)
    try:
        count = "SELECT COUNT(*){} FROM explorer_frontier WHERE order_id=? AND fetched_at>=?"   # as the quota counts them
        pages = (_rows(conn, count.format(" + COALESCE(SUM(earlier_today), 0)"), (order.id, day))
                 or _rows(conn, count.format(""), (order.id, day)) or [(0,)])[0][0]   # the second: a database from before the column
    finally:
        if conn is not None:
            conn.close()
    recs = orders.record_lines(home, order.id)
    timed = [r for r in recs if isinstance(r.get("found_at"), (int, float))]
    return Usage(pages, orders.different(recs, order), orders.different([r for r in timed if r["found_at"] >= day], order),
                 max((float(r["found_at"]) for r in timed), default=None))


__all__ = ["Forecast", "History", "Limit", "MIN_PAGES", "Runs", "Usage", "forecast", "history", "lines", "page_sizes", "planned_pages", "runs_per_day",
           "site_rungs", "sites_of", "usage", "waiting"]
