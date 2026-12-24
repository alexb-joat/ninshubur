# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""Whether work waits for the explorer although no URL may be read now: what a standstill leaves behind.

A try that nobody answered uses up its site's page for the day, so the runs after it find no URL they may read. They are not idle:
the work still waits, and nothing has shown since that the explorer can reach anything. The same holds for the URLs of an order
whose file is refused. ``explore run`` (its heartbeat) and ``health`` ask here, so both say the same."""
from __future__ import annotations

import sqlite3
from pathlib import Path

from .. import heartbeat

NO_ANSWER = "no_answer"
SERVER_ERROR = "server_error"
ORDER_REFUSED = "order_refused"
FAILED = frozenset({NO_ANSWER, SERVER_ERROR, "cycle_error", "too_many_errors"})  # a run that asked, and got no page it could use
ANSWERED = frozenset({"soft_404", "robots_disallow"})  # lines without a status for which a server did answer


def run_result(lines) -> tuple[bool, str]:
    """Whether a run worked, by its report lines, and the code for why not: it worked when a server answered at least one of its
    requests with something else than its own failure (5xx) and no error of ours came after. No lines: ``(False, "")``."""
    if any(not x.error_step and (x.code in ANSWERED or x.status is not None and x.status < 500) for x in lines):
        return True, ""
    if not lines:
        return False, ""
    if any(x.error_step for x in lines):
        return False, "cycle_error"
    return False, SERVER_ERROR if any(x.status is not None for x in lines) else NO_ANSWER


def last_failure(home: Path, now: float) -> str:
    """The code of the last run that asked for a page, when it got none ("" when it got one, or none ran). Runs that asked nothing
    (offline, a STOP file, nothing they may read) say nothing about it and are passed over. "" also when a run worked earlier on
    this UTC day: the explorer can reach the network, and the site that is silent now was asked after the others were done."""
    failure, today = "", heartbeat.utc_day(now)
    for b in _runs(home, now):
        if b.get("worked"):
            return "" if heartbeat.utc_day(b["at"]) == today else failure
        if not failure and b.get("why") in FAILED:
            failure = b["why"]
    return failure


def _runs(home: Path, now: float) -> list[dict]:
    """The explorer's runs that had something due and were not offline, newest first."""
    beats = heartbeat.read(home, now - heartbeat.KEEP_DAYS * 86400, now, ("explorer",))
    return [b for b in reversed(beats) if b.get("due") and b.get("online") is not False]


def _network_is_suspect(home: Path, conn: sqlite3.Connection, now: float) -> bool:
    """Whether the sites that gave no answer since the last run that worked point at this machine rather than at themselves: two or
    more did, or no other site ever answered. One silent site beside others that answered is that site's trouble."""
    last = next((b["at"] for b in _runs(home, now) if b.get("worked")), 0.0)
    silent = {site for site, status, day, misses, at, reason in conn.execute(
        "SELECT site, status, day, probe_misses, status_at, status_reason FROM explorer_sites")
        if (misses and (day or "") >= heartbeat.utc_day(last) if status == "open" else
            (at or 0) > last and str(reason or "").startswith("probe_no_answer"))}
    return len(silent) > 1 or not any(site not in silent for (site,) in conn.execute(
        "SELECT site FROM explorer_sites WHERE pages_total > 0 OR soft404 IS NOT NULL"))


def refused_orders(home: Path) -> set[str]:
    """The ids of the orders whose file is there and does not load."""
    from .. import orders
    return {name.removesuffix(".yaml") for name in orders.load_all(Path(home))[1]}


def of_refused_orders(home: Path, conn: sqlite3.Connection) -> list[float]:
    """When each queued URL of an order with a refused file was queued."""
    bad = refused_orders(home)
    return [float(at) for oid, at in conn.execute(
        """SELECT f.order_id, f.added_at FROM explorer_frontier f LEFT JOIN explorer_sites s ON s.site = f.site
           WHERE f.status='queued' AND f.order_id IS NOT NULL AND COALESCE(s.status, 'open')='open'""") if oid in bad] if bad else []


def held_back(home: Path, conn: sqlite3.Connection, now: float, failure: str) -> list[float]:
    """When each URL was queued that only failed tries keep from being read (``failure``: ``last_failure``): on a site whose page for
    today such a try used up, or on one stopped for it that will be asked again, when more than that one site was silent
    (``_network_is_suspect``). Not those of an order that is not running."""
    if not failure:
        return []
    from .. import stopcodes
    from .reach import orders as reach_orders
    today = heartbeat.utc_day(now)
    found = [(oid, at) for oid, at, misses in conn.execute(
        """SELECT f.order_id, f.added_at, s.probe_misses FROM explorer_frontier f JOIN explorer_sites s ON s.site = f.site
           WHERE f.status='queued' AND s.status='open' AND s.day=?""", (today,)) if misses or failure != NO_ANSWER]
    for oid, at, reason in [] if not _network_is_suspect(home, conn, now) else conn.execute(
            """SELECT f.order_id, f.added_at, s.status_reason FROM explorer_frontier f JOIN explorer_sites s ON s.site = f.site
               WHERE f.status='dropped' AND f.outcome LIKE 'site stopped: probe_no_answer%' AND s.status='stopped'"""):
        if stopcodes.classify(reason or "").code == "probe_no_answer" and stopcodes.cause_of(reason) in stopcodes.ENV_CAUSES:
            found.append((oid, at))
    if any(oid is not None for oid, _ in found):
        left = reach_orders.running(home, conn, now).left
        found = [(oid, at) for oid, at in found if oid is None or left.get(oid, 0) > 0]
    return [float(at) for _, at in found]
