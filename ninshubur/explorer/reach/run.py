# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""One reach run: gather candidates from the chosen adapters into the explorer database, or (dry run) list what
would be asked without a single request."""
from __future__ import annotations

import asyncio
import sqlite3
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ...config import Config
from ...control import read_stop
from ...fetch import STOPPED
from ...policy import Policy
from ...profiles import Profile
from .. import store
from ..store import Added
from . import boards, logged, search
from .net import explorer_fetcher, reach_source

ADAPTERS = ("logged", "hn", "github", "mastodon", "boards")
DEFAULT_MAX_QUERIES = 4  # per search API per run
DEFAULT_MAX_PROBES = 10  # board tokens per run


@dataclass
class ReachReport:
    added: dict[str, Added] = field(default_factory=dict)  # candidate kind -> counts
    planned: list[tuple[str, str]] = field(default_factory=list)  # (adapter, what would be asked)
    notes: list[str] = field(default_factory=list)
    requests: int = 0
    probes: dict[str, int] = field(default_factory=dict)  # board status -> count
    yaml: list[str] = field(default_factory=list)  # config lines to add by hand (never written here)


@dataclass
class Ctx:
    home: Path
    policy: Policy
    cfg: Config
    profiles: dict[str, Profile]
    now: Callable[[], float]
    dry_run: bool
    max_queries: int = DEFAULT_MAX_QUERIES
    max_probes: int = DEFAULT_MAX_PROBES
    orders: tuple = ()   # the running orders (orders.Order): their search terms are asked with the profiles', inside the same per-run cap
    transport: Any = None
    resolve: Any = None
    sleep: Any = None


def _sent(f) -> int:
    """1 when the request went out (whatever came back), 0 when the fetcher refused it before connecting."""
    return 0 if f.error == STOPPED or (f.error or "").startswith("refused:") else 1


# Refusals that hold back a request which was never about this board or term: it keeps its turn.
NOT_ASKED = ("refused:byte_budget", "refused:circuit_open")


def _note_stop(ctx: Ctx, report: ReachReport) -> None:
    note = ("all fetching is stopped (`ninshubur resume` starts it again); nothing more was asked" if read_stop(ctx.home) else
            "the explorer is stopped (`ninshubur explore resume` starts it again); nothing more was asked")
    if note not in report.notes:
        report.notes.append(note)


def _merge(report: ReachReport, kind: str, a: Added) -> None:
    cur = report.added.setdefault(kind, Added())
    cur.new, cur.seen_again, cur.refused = cur.new + a.new, cur.seen_again + a.seen_again, cur.refused + a.refused


def run_logged(ctx: Ctx, conn: sqlite3.Connection | None, report: ReachReport) -> None:
    main = logged.open_main_readonly(ctx.home)
    try:
        cands = logged.logged_links(main)
    finally:
        main.close()
    if ctx.dry_run:
        report.planned.append(("logged", f"logged hosts in the main database: {len(cands)} (no request)"))
        return
    _merge(report, "logged_link", store.add_candidates(conn, cands, ctx.now()))


async def run_boards(ctx: Ctx, conn: sqlite3.Connection | None, report: ReachReport) -> None:
    main = logged.open_main_readonly(ctx.home)
    try:
        found = boards.find_tokens(main, boards.known_tokens(ctx.cfg, ctx.profiles))
    finally:
        main.close()
    done: set[str] = set()
    if conn is not None:
        done = {r["url"] for r in conn.execute("SELECT url FROM explorer_candidates WHERE kind='board' AND status!='candidate'")}
    todo = [t for t in found if boards.api_url(t.platform, t.token) not in done]
    if conn is not None:  # never tried first, then longest ago: a board that never answers takes its turn like the others
        tried = {r["url"]: r["status_at"] or 0.0 for r in
                 conn.execute("SELECT url, status_at FROM explorer_candidates WHERE kind='board' AND status='candidate'")}
        todo.sort(key=lambda t: tried.get(boards.api_url(t.platform, t.token), 0.0))
    queue = todo[:max(0, ctx.max_probes)]
    if len(todo) > len(queue):
        report.notes.append(f"boards: {len(todo) - len(queue)} more token(s) wait for the next run (--max-probes)")
    if ctx.dry_run:
        report.planned += [("boards", f"GET {boards.api_url(t.platform, t.token)}  [seen in {t.seen} link(s)]")
                           for t in queue]
        return
    trials: list[tuple[boards.Token, str]] = []
    fetcher = explorer_fetcher(conn, ctx.policy, ctx.cfg, ctx.home, transport=ctx.transport, resolve=ctx.resolve,
                               now=ctx.now, sleep=ctx.sleep) if queue else None
    try:
        for t in queue:
            url = boards.api_url(t.platform, t.token)
            _merge(report, "board", store.add_candidates(conn, [store.Candidate(
                url=url, kind="board", via=f"board-probe:{t.platform}",
                reason=f"{t.platform} token seen in {t.seen} link(s), e.g. {t.example}")], ctx.now()))
            spec = boards.SPECS[t.platform]
            f = await fetcher.fetch(boards.probe_plan(t), boards.probe_source(ctx.cfg, t.platform), spec)
            report.requests += _sent(f)
            if f.error == STOPPED:
                _note_stop(ctx, report)
                break
            status, why = boards.judge(t.platform, f, ctx.now())
            cid = conn.execute("SELECT id FROM explorer_candidates WHERE url=?", (url,)).fetchone()["id"]
            if status is None:
                if f.error not in NOT_ASKED:
                    store.set_status(conn, cid, "candidate", why, ctx.now())  # when it was last tried
                report.notes.append(f"boards: {t.platform}/{t.token} left for the next run ({why})")
                continue
            store.set_status(conn, cid, status, why, ctx.now())
            report.probes[status] = report.probes.get(status, 0) + 1
            if status == "trial":
                trials.append((t, why))
    finally:
        if fetcher is not None:
            await fetcher.aclose()
    report.yaml = boards.yaml_preview(ctx.cfg, trials, time.strftime("%Y-%m-%d", time.gmtime(ctx.now())))


async def run_search(ctx: Ctx, conn: sqlite3.Connection | None, report: ReachReport, api: str) -> None:
    queries = search.plan_queries(ctx.profiles, api, cap=ctx.max_queries, conn=conn,
                                  order_terms_by_id=[(o.id, o.where["search"]) for o in ctx.orders])
    if not queries:
        report.notes.append(f"{api}: no usable topic or keyword in the profiles (profiles.yaml: topics, keywords) or the running orders")
        return
    if ctx.dry_run:
        report.planned += [(api, f"GET {q.plan.url}  [{q.profile}]") for q in queries]
        return
    spec = search.SPECS[api]
    src = reach_source(spec)
    fetcher = explorer_fetcher(conn, ctx.policy, ctx.cfg, ctx.home, transport=ctx.transport, resolve=ctx.resolve,
                               now=ctx.now, sleep=ctx.sleep)
    try:
        for q in queries:
            f = await fetcher.fetch(q.plan, src, spec)
            report.requests += _sent(f)
            if f.error == STOPPED:
                _note_stop(ctx, report)
                break
            if f.status == 304:
                _merge(report, api, Added())
                continue
            if not f.ok:
                if f.error not in NOT_ASKED:  # its turn is taken: the next run asks the terms that waited longer
                    search.note_asked(conn, q.plan, ctx.now())
                why = f.error or ",".join(x.code for x in f.findings) or f"HTTP {f.status}"
                report.notes.append(f"{api}: {q.plan.url} gave no answer to use ({why}); see explorer/logs/fetch.jsonl")
                continue
            cands, tainted = search.parse(api, q, f, ctx.now())
            if tainted:
                report.notes.append(f"{api}: {tainted} rows skipped as tainted for {q.term!r}")
            _merge(report, api, store.add_candidates(conn, cands, ctx.now()))
    finally:
        await fetcher.aclose()


def _readonly_explorer(home: Path) -> sqlite3.Connection | None:
    """A dry run still plans in rotation order when the explorer has run before, without opening it for writing."""
    path = home / "explorer" / store.DB_NAME
    if not path.exists():
        return None
    conn = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=30)
    conn.row_factory = sqlite3.Row
    return conn


async def _reach(ctx: Ctx, only: str | None, report: ReachReport) -> None:
    conn = _readonly_explorer(ctx.home) if ctx.dry_run else store.connect(ctx.home)
    try:
        if only in (None, "logged"):
            run_logged(ctx, conn, report)
        for api in ("hn", "github", "mastodon"):
            if only in (None, api):
                await run_search(ctx, conn, report, api)
        if only in (None, "boards"):
            await run_boards(ctx, conn, report)
    finally:
        if conn is not None:
            conn.close()


def reach(ctx: Ctx, only: str | None = None) -> ReachReport:
    """A dry run opens nothing for writing: no explorer database is created and no request is made."""
    if only is not None and only not in ADAPTERS:
        raise ValueError(f"unknown reach adapter {only!r}; one of {', '.join(ADAPTERS)}")
    report = ReachReport()
    asyncio.run(_reach(ctx, only, report))
    return report
