# SPDX-License-Identifier: AGPL-3.0-or-later
# Part of Ninshubur; additional terms under section 7 of the licence are in NOTICE.
"""Which admitted source may ask for a sample source's pages.

``gold build`` fixes no host, tier or legal basis of its own. A page may be asked for only when the live config holds a
source of the page adapter for that host (``adapters/gold_pages.py``) that a person admitted with `ninshubur sources add`
or `sources test`: its trust block is complete (row G21, checked when the config loads), it has a current admission record
(G20, G47), it is enabled, its health is one the fetcher accepts and its review is not overdue (G22). Its real health and
review date go to the fetcher with every request, so ``Policy.allow_fetch`` judges them again at the gate.

With no such source nothing is sent for that sample source, and the refusal says which `sources add` line to run.
"""
from __future__ import annotations

import time
from dataclasses import dataclass

from .. import admission
from ..adapters.base import AdapterSpec, get_adapter
from ..adapters.gold_pages import ADAPTER, HOSTS
from ..config import SourceConfig
from ..db import one
from ..policy import SOURCE_HEALTH_FETCHABLE


@dataclass(frozen=True)
class PageSource:
    src: SourceConfig
    spec: AdapterSpec
    health: str
    review_due_at: float | None


@dataclass(frozen=True)
class Refused:
    code: str
    message: str


def add_line(source: str) -> str:
    """The `sources add` a person runs for this sample source. The owner, terms and licence are theirs to fill in."""
    host = HOSTS[source]
    return (f"ninshubur sources add gold-{source} --adapter {ADAPTER[source]} --tier 3 --owner OWNER --owner-url URL "
            f"--terms-url URL --licence LICENCE --rate-limit TEXT --reviewed-by YOU "
            f"--param probe_url=https://{host}/ADDRESS-OF-ONE-REAL-PAGE")


def _one(app, src: SourceConfig, now: float) -> PageSource | Refused:
    row = one(app.conn, "SELECT enabled, health, health_reason FROM sources WHERE name=?", (src.name,))
    if not src.enabled or (row is not None and not row["enabled"]):
        return Refused("paused", f"source {src.name} is paused: `ninshubur sources enable {src.name}` resumes it")
    health = row["health"] if row is not None else "ok"
    if health not in SOURCE_HEALTH_FETCHABLE:
        return Refused(health, f"source {src.name} is {health} ({(row['health_reason'] if row else None) or 'no reason recorded'}): "
                               f"`ninshubur sources review {src.name}` shows why")
    due = src.review_due_at()
    if due is not None and due <= now:
        return Refused("review_overdue", f"source {src.name}: its trust review is overdue; renew it and run "
                                         f"`ninshubur sources test {src.name}`")
    if admission.current(app.conn, src) is None:
        return Refused("no_admission", admission.refusal(src.name))
    return PageSource(src, get_adapter(src.adapter).spec, health, due)


def find(app, source: str, now: float | None = None) -> PageSource | Refused:
    """The admitted source that may ask for ``source``'s pages, or why none may. Reads the config and the database only."""
    now = time.time() if now is None else now
    if source not in ADAPTER:
        return Refused("no_adapter", f"no page adapter is declared for source {source!r} (adapters/gold_pages.py): left alone")
    mine = [s for s in app.cfg.sources.values() if s.adapter == ADAPTER[source]]
    if not mine:
        return Refused("no_source", f"no admitted source reads pages from {HOSTS[source]}, so nothing was asked of it. "
                                    f"Admit one (owner, terms and licence are yours to record):\n  {add_line(source)}")
    first: Refused | None = None
    for s in sorted(mine, key=lambda x: x.name):
        r = _one(app, s, now)
        if isinstance(r, PageSource):
            return r
        first = first or r
    return first or Refused("no_source", f"no admitted source reads pages from {HOSTS[source]}")
