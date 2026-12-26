# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""``ninshubur look SOURCE [--stream]``: fetch one source now, to watch it on the Crawler screen.

A look is one fetch of the source's first planned URL through the same ``Fetcher`` the daemon uses (every policy gate,
robots.txt honoured, every transport and byte detector), then the adapter's ``parse``, ``schemas.project`` and the content
detectors. It never ingests: no item, no suggestion, no ``fetch_state``, no ledger, no robots cache entry; the database
is opened read-only. It writes one line in ``logs/fetch.jsonl`` marked ``"look": true`` (and one in ``logs/requests.jsonl`` for
each robots.txt read or redirect). The first is how a look
is counted: against the day's byte budget, and against its own limit of one look per source per 10 minutes.

No conditional request is sent, so there is always a page to show. With ``--stream`` every step is printed as a JSON line,
the same events the daemon's live socket carries, page text included; without it, one plain line per step.

A source is refused, as a step, when it is not admitted (not in config.yaml), paused, quarantined or otherwise not
fetchable, past its trust review, looked at in the last 10 minutes, or when robots.txt or any policy gate says no. A
refusal exits 2; a fetch that fails or is flagged exits 1.
"""
from __future__ import annotations

import asyncio
import sqlite3
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from . import admission, control
from .adapters.base import get_adapter, source_hosts
from .db import connect_readonly, migrate, one, uj
from .erase import Forgotten
from .fetch import STOPPED, Fetcher, LookLedger
from .live import HUB, current_source, encode
from .policy import host_of

LOOK_EVERY_S = 600


@dataclass
class Preflight:
    """What a look at one source would do, or why it is refused. The web page's preview shows the same."""
    source: str
    refusal: str | None = None
    code: str | None = None
    url: str | None = None
    host: str | None = None
    last_look: float | None = None
    next_allowed: float | None = None
    health: str = "ok"


def open_db(home: Path) -> sqlite3.Connection:
    """The database, read-only (a write through it raises). With no database yet, an empty one in memory."""
    try:
        return connect_readonly(home)
    except FileNotFoundError:
        conn = sqlite3.connect(":memory:", isolation_level=None)
        conn.row_factory = sqlite3.Row
        migrate(conn)
        return conn


def _minutes(s: float) -> str:
    """A wait, rounded up: 9 min 10 s is "10 min"."""
    m = max(1, int(s // 60 + (1 if s % 60 else 0)))
    return f"{m} min"


def _ago(s: float) -> str:
    """Time passed, rounded down: 40 s is "under a minute"."""
    return "under a minute" if s < 60 else f"{int(s // 60)} min"


def first_live(plans, state):
    """The first plan whose address is not gone (``schedule.gone_addresses``, G43), or None: a look never asks an address the
    crawler has stopped asking."""
    from .schedule import Addresses, gone_addresses
    gone = {g["address"] for g in gone_addresses(state)[1]}
    return next((p for p in plans if Addresses.key(p) not in gone), None)


def preflight(home: Path, cfg, conn: sqlite3.Connection, name: str, now: float, looks: LookLedger | None = None) -> Preflight:
    """Every check a look makes before it asks the network, in the order a person would want to hear them."""
    pf = Preflight(source=name)
    gone_line = None
    looks = looks or LookLedger(Path(home) / "logs" / "fetch.jsonl")
    pf.last_look = looks.last(name, now)
    if pf.last_look is not None:
        pf.next_allowed = pf.last_look + LOOK_EVERY_S

    def refuse(code: str, reason: str) -> Preflight:
        pf.code, pf.refusal = code, reason
        return pf

    if control.stop_path(home).exists():
        return refuse(STOPPED, "all fetching is stopped (`ninshubur resume` starts it again)")
    src = cfg.sources.get(name)
    if src is None:
        return refuse("not_admitted", f"{name!r} is not an admitted source: `ninshubur sources list` shows them, "
                                      "`ninshubur sources add` admits one")
    adapter = get_adapter(src.adapter)
    spec = adapter.spec
    row = one(conn, "SELECT enabled, health, health_reason, state FROM sources WHERE name=?", (name,))
    state = uj(row["state"]) if row else {}
    if not spec.dynamic_hosts and not spec.needs:
        plans = adapter.plan(src, state, now)
        first = first_live(plans, state)
        if first is not None:
            pf.url = first.log_url or first.url
            pf.host = host_of(first.url)
        elif plans:  # every address it plans is gone (G43): a look is no exception
            from .schedule import gone_text
            gone_line = gone_text(state)
    else:
        return refuse("not_lookable", f"{name} ({spec.name}) fetches hosts taken from other sources' data; "
                                      "`ninshubur lookup EVENT` crawls one event's pages now")
    if not src.enabled or (row is not None and not row["enabled"]):
        return refuse("paused", f"{name} is paused: `ninshubur sources enable {name}` resumes it")
    if row is not None:
        pf.health = row["health"]
        if row["health"] not in ("ok", "suspect"):
            return refuse(row["health"], f"{name} is {row['health']} ({row['health_reason'] or 'no reason recorded'}); "
                                         f"`ninshubur sources review {name}` shows why")
    if gone_line:
        return refuse("address_gone", f"{name}: {gone_line}; `ninshubur sources review {name} --clear` asks again")
    due = src.review_due_at()
    if due is not None and due <= now:
        return refuse("review_overdue", f"{name}'s trust review is overdue: renew reviewed_at in its trust block")
    if admission.current(conn, src) is None:
        return refuse("no_admission", admission.refusal(name))
    if pf.next_allowed is not None and pf.next_allowed > now:
        return refuse("rate_limit", f"{name} was looked at {_ago(now - pf.last_look)} ago; one look per source per "
                                    f"{LOOK_EVERY_S // 60} min, the next in {_minutes(pf.next_allowed - now)}")
    if pf.url is None:
        return refuse("no_plans", f"{name}'s adapter planned no fetch (check its params in config.yaml)")
    return pf


def _refused(name: str, pf: Preflight) -> int:
    if HUB.on:
        HUB.emit("request", source=name, url=pf.url, verdict="refused", reason=pf.refusal, code=pf.code)
        HUB.emit("done", source=name, verdict="refused", reason=pf.refusal, look=True)
    return 2


async def look(home: Path, policy, cfg, conn: sqlite3.Connection, name: str, *, now: Callable[[], float],
               transport=None, resolve=None, sleep=asyncio.sleep) -> int:
    """One look. Returns the exit code: 0 a page was fetched and parsed, 1 the fetch failed or was flagged, 2 refused."""
    token = current_source.set(name)
    try:
        return await _look(home, policy, cfg, conn, name, now=now, transport=transport, resolve=resolve, sleep=sleep)
    finally:
        current_source.reset(token)


async def _look(home, policy, cfg, conn, name, *, now, transport, resolve, sleep) -> int:
    t = now()
    fetcher = Fetcher(conn, policy, cfg, home, transport=transport, resolve=resolve, now=now, sleep=sleep, look=True)
    pf: Preflight | None = None
    error, detail = "error", None
    try:
        pf = preflight(home, cfg, conn, name, t, fetcher.looks)
        if pf.refusal:
            return _refused(name, pf)
        src = cfg.sources[name]
        adapter = get_adapter(src.adapter)
        row = one(conn, "SELECT state FROM sources WHERE name=?", (name,))
        state = uj(row["state"]) if row else {}
        plan = first_live(adapter.plan(src, state, t), state)
        if plan is None:  # the preflight let it through; the state moved since
            pf.code, pf.refusal = "address_gone", f"{name}: every address it plans is gone"
            return _refused(name, pf)
        f = await fetcher.fetch(plan, src, adapter.spec, health=pf.health, review_due_at=src.review_due_at(),
                                extra_hosts=source_hosts(adapter, src))
        error = f.error or "error"
    except BaseException as e:
        cancelled = isinstance(e, (asyncio.CancelledError, KeyboardInterrupt))
        error = "cancelled" if cancelled else "error"
        detail = "stopped before it finished (a time limit or Ctrl-C)" if cancelled else type(e).__name__
        raise
    finally:
        # A look past its preflight leaves exactly one line in logs/fetch.jsonl, however it ends: the rate limit and the
        # byte budget count that line. ``_record`` wrote it when the fetch ran to the end; this writes it otherwise.
        if pf is not None and not pf.refusal:
            fetcher.log_look(name, pf.url, t, error, detail)
        await fetcher.aclose()
    shown = plan.log_url or plan.url
    if f.error == STOPPED or (f.error or "").startswith("refused:"):
        if HUB.on:
            HUB.emit("done", source=name, url=shown, verdict="refused", reason=f.error, look=True)
        return 2
    if f.error or f.findings or f.status != 200:
        if HUB.on:
            why = f.error_detail or f.error or ", ".join(x.code for x in f.findings) or f"HTTP {f.status}"
            HUB.emit("done", source=name, url=shown, status=f.status, verdict="failed", reason=why, look=True)
        return 1
    parsed = adapter.parse(src, f, t)
    counts = {"kept": 0, "held": 0, "dropped": 0}
    if HUB.on:
        from .schedule import emit_parse
        emit_parse(name, plan, parsed)
        forgotten = Forgotten(conn)
        for it in parsed.items:
            verdict, why = _verdict(it, pf.health, forgotten)
            counts[verdict] += 1
            HUB.emit("item", source=name, verdict=verdict, reason=why, title=it.title[:200], uid=it.uid, look=True)
        counts["dropped"] += len(parsed.dropped_rows)
        for _url, codes, _excerpt in parsed.dropped_rows:
            HUB.emit("item", source=name, verdict="dropped", reason="high taint: " + ", ".join(codes), look=True)
        HUB.emit("suggestion", source=name, verdict="skipped",
                 reason="a look stores nothing, so it suggests nothing; the daemon's next run of this source does", look=True)
        HUB.emit("done", source=name, url=shown, status=200, nbytes=len(f.body), ms=f.duration_ms, verdict="ok",
                 reason=f"{len(parsed.items):,} items: {counts['kept']:,} would be kept, {counts['held']:,} held, "
                        f"{counts['dropped']:,} dropped; nothing stored", look=True, **counts)
    return 0


def _verdict(it, health: str, forgotten: Forgotten) -> tuple[str, str | None]:
    """What ingest would do with one item, decided without writing anything (ingest.Ingestor.ingest is the real one)."""
    if it.taint_severity == "high":
        return "dropped", "high taint: " + ", ".join(it.taint_codes)
    try:
        if forgotten.blocks(it):
            return "dropped", "forgotten: never collected again"
    except sqlite3.Error:
        pass
    if it.taint_severity == "medium":
        return "held", "medium taint: " + ", ".join(it.taint_codes)
    if health == "suspect":
        return "held", "source is suspect: new items wait for review"
    return "kept", None


# --- the command ---------------------------------------------------------------------------------
PLAIN_SKIP = {"field", "page"}


def _plain(ev: dict) -> None:
    """One line per step for a person at a terminal (the field events and the page text are left to the screen)."""
    if ev["step"] in PLAIN_SKIP:
        return
    bits = [f"{ev['step']:<15}", f"{ev.get('verdict') or '':<8}"]
    if ev.get("status") is not None:
        bits.append(str(ev["status"]))
    if ev.get("bytes") is not None:
        bits.append(f"{ev['bytes']} B")
    if ev.get("ms") is not None:
        bits.append(f"{ev['ms']} ms")
    if ev["step"] in ("robots", "request", "response") and ev.get("url"):
        bits.append(ev["url"])
    if ev["step"] == "parse":
        bits.append(f"{ev.get('items', 0)} items, {ev.get('dropped_rows', 0)} rows dropped, "
                    f"{ev.get('violations', 0)}/{ev.get('checked', 0)} field checks failed")
    if ev["step"] == "item" and ev.get("title"):
        bits.append(ev["title"][:80])
    if ev.get("reason"):
        bits.append(f"- {ev['reason']}")
    print(" ".join(bits).rstrip(), flush=True)


def _stream(ev: dict) -> None:
    sys.stdout.write(encode(ev).decode("ascii"))
    sys.stdout.flush()


def cmd_look(args, app) -> int:
    transport = resolve = None
    if args.replay:
        from .replay import replay_resolver, replay_transport
        transport, resolve = replay_transport(Path(args.replay)), replay_resolver
    conn = open_db(app.home)
    sid = HUB.subscribe(_stream if args.stream else _plain, page=bool(args.stream))
    try:
        return asyncio.run(look(app.home, app.policy, app.cfg, conn, args.source, now=app.now, transport=transport,
                                resolve=resolve))
    finally:
        HUB.unsubscribe(sid)
        conn.close()


def add_command(sub) -> None:
    lk = sub.add_parser("look", help="fetch one source now and show every step (nothing stored; once per source per 10 min)",
                        description="One fetch of one admitted source through every policy gate and detector, parsed but "
                                    "never stored. Writes one line to logs/fetch.jsonl, marked look (robots.txt and redirect requests go "
                                    "to logs/requests.jsonl), and books its request in "
                                    "the shared clock (explorer/pace.db) like every fetch.")
    lk.add_argument("source", help="a source name from config.yaml (`ninshubur sources list`)")
    lk.add_argument("--stream", action="store_true", help="print every step as a JSON line, page text included")
    lk.add_argument("--replay", metavar="DIR", help="serve samples from DIR instead of the network")
    lk.set_defaults(fn=cmd_look, main_db=False)
