# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""The forecast of an order (docs/design/orders/SPEC.md section 6): what it would read and find in a day, from stored data.

* **Pages a day** is the smallest of four limits: the order's own quota; its share of the byte budget divided by the median size of
  the pages the explorer read on the order's sites (on all its pages where those sites have none); the explorer's capacity left
  after the other running orders (20 pages a run times the runs it made a calendar day, from the heartbeat, sleep included); and
  what the order's sites give on their rungs of the trial ladder (``frontier.stage_day_cap``: a new site starts at one a day).
  A limit with no data behind it is left out of the minimum and says so.
* **Records a day** is pages a day times the order's measured yield, with a Wilson 95% interval from ``stats.wilson``. The yield is
  counted over the pages the explorer read for this order in the window the hand-off keeps: how many of them gave at least one record
  (the interval is on that share), and how many records a page that gave any gave. Under ``MIN_PAGES`` pages it is "no history"
  and the line says that the first 20 pages measure it.

Reads only: the explorer's database and the hand-off files are opened read-only, and nothing is created.
"""
from __future__ import annotations

import statistics
from dataclasses import dataclass, field
from pathlib import Path

from . import heartbeat, orders
from .db import connect_readonly
from .explorer import psl
from .explorer.frontier import Limits, stage_day_cap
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
MIN_AWAKE_S = 3 * 3600.0                # less awake time than this says nothing about runs a day


@dataclass
class Limit:
    """One of the three limits on pages a day. ``pages`` is None when there is no data to compute it."""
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

    def as_json(self) -> dict:
        return {"order": self.order, "pages_per_day": self.pages_per_day, "limited_by": self.limited_by,
                "limits": [{"name": x.name, "pages": x.pages, "basis": x.basis} for x in self.limits],
                "history": {"pages": self.pages_read, "pages_with_records": self.pages_with_records, "records": self.records,
                            "min_pages": MIN_PAGES},
                "yield_share": self.yield_share, "records_per_productive_page": self.per_productive_page,
                "records_per_day": self.records_per_day, "notes": list(self.notes)}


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


def runs_per_day(home: Path, now: float) -> tuple[float | None, int]:
    """Explorer runs a calendar day over the last ``WINDOW_DAYS`` days (the hours the machine slept count, as the order's
    ``pages_per_day`` is per calendar day), and how many beats it rests on. None with less than three hours of awake time in the
    window. Counted from the first beat, so days before the heartbeat are not lost."""
    beats = heartbeat.read(home, now - (WINDOW_DAYS + heartbeat.KEEP_DAYS) * DAY, now)
    mine = [b for b in beats if b["who"] == "explorer" and b["at"] >= now - WINDOW_DAYS * DAY]
    if not mine:
        return None, 0
    a = min(b["at"] for b in mine) - heartbeat.EXPLORER_PERIOD_S
    awake = heartbeat.awake_s(heartbeat.excused([b for b in beats if b["at"] >= a - DAY], now), a, now)
    if awake < MIN_AWAKE_S:
        return None, len(mine)
    return min(RUNS_PER_DAY_MAX, len(mine) * DAY / max(now - a, awake)), len(mine)


def site_rungs(conn, sites: list[str]) -> dict[str, str]:
    """Each of the order's sites with its rung on the explorer's trial ladder: ``stopped`` for a site that is not open, else its
    stage (``candidate`` for one the explorer has not seen yet, as it starts there). Empty with no explorer database."""
    if conn is None:
        return {}
    seen = {r[0]: (r[1], r[2]) for s in sites for r in _rows(conn, "SELECT site, stage, status FROM explorer_sites WHERE site=?", (s,))}
    return {s: ("stopped" if seen[s][1] != "open" else seen[s][0]) if s in seen else "candidate" for s in sites}


def sites_limit(rungs: dict[str, str]) -> tuple[int, str]:
    """Pages a day the order's sites can give on their rungs (``frontier.stage_day_cap``; a stopped site gives none), and the
    words that say how."""
    lim = Limits()
    caps = {s: 0 if r == "stopped" else stage_day_cap(r, lim) for s, r in rungs.items()}
    by: dict[tuple[str, int], int] = {}
    for s, r in rungs.items():
        by[(r, caps[s])] = by.get((r, caps[s]), 0) + 1
    words = ", ".join(f"{n} {r} at {c} a day" for (r, c), n in sorted(by.items(), key=lambda kv: -kv[0][1]))
    return sum(caps.values()), words


def _order_pages(conn, order_id: str, since: float) -> set[str]:
    return {r[0] for r in _rows(conn, "SELECT url FROM explorer_frontier WHERE order_id=? AND status='fetched' AND fetched_at>=?",
                                (order_id, since))}


def _record_pages(home: Path, order_id: str) -> list[str]:
    """The ``page`` of every record line of this order in the hand-off files still kept (one entry per record)."""
    return [r["page"] for r in orders.record_lines(home, order_id) if isinstance(r.get("page"), str)]


def forecast(order: Order, home: Path, now: float, *, others: list[Order] | None = None) -> Forecast:
    """The forecast of ``order``. ``others`` are the orders already running besides it (default: none); each takes its quota of
    the explorer's capacity first."""
    conn = _open(home)
    try:
        sizes, from_where = page_sizes(conn, sites_of(order))
        since = now - KEEP_DAYS * DAY
        read = _order_pages(conn, order.id, since)
        rungs = site_rungs(conn, sites_of(order))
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

    runs, nbeats = runs_per_day(home, now)
    taken = sum(o.much["pages_per_day"] for o in (others or []) if o.id != order.id)
    if runs is None:
        limits.append(Limit("capacity", None, "no history: under three hours of awake time in the heartbeats, so no runs a day to count"))
    else:
        cap = int(PAGES_PER_RUN * runs)
        limits.append(Limit("capacity", max(0, cap - taken),
                            f"{PAGES_PER_RUN} pages a run × {runs:.1f} runs a day (from {nbeats} explorer beats in "
                            f"{WINDOW_DAYS} days) = {cap}, less {taken} for the other running orders"))
    if rungs:
        pages, words = sites_limit(rungs)
        limits.append(Limit("sites", pages, f"the trial ladder: {words}"))
    known = [x for x in limits if x.pages is not None]
    low = min(known, key=lambda x: x.pages)

    record_pages = _record_pages(home, order.id)
    n = len(read)
    with_records = len(read & set(record_pages))
    kept_records = sum(1 for p in record_pages if p in read)
    share = per_page = per_day = None
    if n >= MIN_PAGES:
        lo, hi = wilson(with_records, n)
        share = {"share": with_records / n, "lo": lo, "hi": hi}
        per_page = (kept_records / with_records) if with_records else None
        each = per_page if per_page is not None else 1.0   # no page gave a record yet: the interval counts one a page, the least a hit gives
        per_day = {"value": low.pages * share["share"] * each, "lo": low.pages * lo * each, "hi": low.pages * hi * each}
        if per_page is None:
            notes.append("no page gave a record yet, so the upper end counts one record on each page that does")
    else:
        notes.append(f"no history: {n} pages read for this order, the first {MIN_PAGES} pages measure it")
    return Forecast(order.id, limits, low.pages, low.name, n, with_records, len(record_pages), share, per_page, per_day, notes)


def lines(f: Forecast) -> list[str]:
    """The forecast as plain lines, for ``order preview`` and the apply sheet."""
    out = [f"pages a day: {f.pages_per_day} (limited by {f.limited_by})"]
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
        pages = (_rows(conn, "SELECT COUNT(*) FROM explorer_frontier WHERE order_id=? AND fetched_at>=?",   # as the quota counts them
                       (order.id, day)) or [(0,)])[0][0]
    finally:
        if conn is not None:
            conn.close()
    recs = orders.record_lines(home, order.id)
    timed = [r for r in recs if isinstance(r.get("found_at"), (int, float))]
    return Usage(pages, orders.different(recs), orders.different([r for r in timed if r["found_at"] >= day]),
                 max((float(r["found_at"]) for r in timed), default=None))


__all__ = ["Forecast", "Limit", "MIN_PAGES", "Usage", "forecast", "lines", "page_sizes", "runs_per_day", "site_rungs", "sites_of", "usage"]
