"""Reach for orders: the URLs and search terms a running order brings, and the one way they go in.

An order names where to look; it admits nothing. Its sites go to the frontier as candidates through ``Frontier.offer``, the same
door reach candidates and links use (``explore queue``), so the gate's checks (URL form, denied hosts, traps, a site already
stopped) and the trial ladder apply as they do for any URL: a site the explorer has not seen starts on the ladder's first rung,
one page a day until its first clean page, and is never admitted by an order. The frontier row carries the order's id.

``plan`` says what ``queue`` would do and writes nothing: it asks a copy of the explorer's database in memory, so no file is
created or changed.
"""
from __future__ import annotations

import sqlite3
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from ...db import connect_readonly
from ...orders import Order
from ...policy import Policy
from .. import store
from ..frontier import Frontier, Limits, Offer

KIND = "order"
MAX_REASON = 200


def urls_of(order: Order) -> list[str]:
    """The URL the order names for each of its sites: a URL as written, a host as its front page over https. No repeats."""
    out: list[str] = []
    for s in order.where["sites"]:
        u = s if "://" in s else f"https://{s}/"
        if u not in out:
            out.append(u)
    return out


@dataclass
class Plan:
    """What offering the order's URLs gives, one verdict each (the frontier's, with its code when a URL is not queued)."""
    offers: list[Offer] = field(default_factory=list)

    @property
    def queued(self) -> list[Offer]:
        return [o for o in self.offers if o.queued]

    @property
    def sites(self) -> list[str]:
        return sorted({o.site for o in self.queued})

    @property
    def not_queued(self) -> list[Offer]:
        return [o for o in self.offers if not o.queued]


def _readonly_copy(home: Path) -> sqlite3.Connection:
    """The explorer's database as it is now, in memory (empty when there is none). The file is opened read-only and not created."""
    mem = sqlite3.connect(":memory:")
    mem.row_factory = sqlite3.Row
    try:
        src = connect_readonly(path=home / "explorer" / store.DB_NAME)
    except (FileNotFoundError, OSError, sqlite3.Error):
        return mem
    try:
        src.backup(mem)
    except sqlite3.Error:
        pass
    finally:
        src.close()
    return mem


def plan(order: Order, home: Path, policy: Policy, now: float) -> Plan:
    """What ``queue`` would do for ``order`` now, by asking a dry-run frontier on a copy of the explorer's database in memory."""
    mem = _readonly_copy(home)
    try:
        with tempfile.TemporaryDirectory(prefix="ninshubur-plan-") as scratch:  # the frontier's log folder; nothing is logged in a dry run
            fr = Frontier(mem, policy, Path(scratch), now=lambda: now, limits=Limits.from_policy(policy))
            seen: set[str] = set()
            out = Plan()
            for u in urls_of(order):
                o = fr.offer(u, order_id=order.id, dry_run=True)
                if o.url in seen:
                    continue
                seen.add(o.url)
                out.offers.append(o)
            return out
    finally:
        mem.close()


def queue(order: Order, conn: sqlite3.Connection, fr: Frontier, now: float) -> Plan:
    """Put the order's URLs in the frontier: each is recorded as a candidate of kind ``order`` (with the order's id) and offered to
    the frontier with that candidate's id, the way ``explore queue`` offers a reach candidate. The frontier's checks decide each
    one; a URL it already holds, or on a site it has stopped, is not queued again and says why. Returns the verdict of each."""
    urls = urls_of(order)
    if not urls:
        return Plan()
    store.add_candidates(conn, [store.Candidate(url=u, kind=KIND, via=f"order:{order.id}", reason=f"named by order {order.id}"[:MAX_REASON],
                                                order_id=order.id) for u in urls], now)
    marks = ",".join("?" * len(urls))
    ids = {r["url"]: r["id"] for r in conn.execute(f"SELECT id, url FROM explorer_candidates WHERE url IN ({marks})", urls)}  # noqa: S608 — '?' list only
    out = Plan()
    seen: set[str] = set()
    for u in urls:
        cid = ids.get(u)
        o = fr.offer(u, candidate_id=cid, found_from=f"candidate #{cid}" if cid else f"order {order.id}", order_id=order.id)
        if o.url not in seen:
            seen.add(o.url)
            out.offers.append(o)
    return out
