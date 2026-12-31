# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""``ninshubur explore ...``: the explorer's commands. Each lane adds its subcommands in its own section below."""
from __future__ import annotations

import argparse
import asyncio
import functools
import sqlite3
import sys
import time
from collections.abc import Callable

from .. import clockwatch
from ..db import one, rows
from ..pace import pace_path, unreadable_remedy, waits_problem
from . import looks, store


def cmd_candidates(args, app) -> int:
    conn = store.connect(app.home)
    try:
        where, params = ("WHERE status=?", [args.status]) if args.status else ("", [])
        if args.kind:
            where += (" AND " if where else "WHERE ") + "kind=?"
            params.append(args.kind)
        total = rows(conn, f"SELECT kind, status, COUNT(*) AS n FROM explorer_candidates {where} GROUP BY kind, status "  # noqa: S608 — fragments are code constants and '?' lists; values go as parameters
                           "ORDER BY kind, status", params)
        if not total:
            print("no candidates yet")
            return 0
        for r in total:
            print(f"{r['kind']:<12} {r['status']:<12} {r['n']}")
        if args.limit:
            print()
            for r in rows(conn, f"SELECT id, url, kind, via, count FROM explorer_candidates {where} "  # noqa: S608 — fragments are code constants and '?' lists; values go as parameters
                                "ORDER BY count DESC, id LIMIT ?", [*params, args.limit]):
                print(f"#{r['id']:<6} x{r['count']:<4} {r['kind']:<12} {r['url'][:100]}  (via {r['via']})")
        return 0
    finally:
        conn.close()


# -- frontier and gate (lane E1) ----------------------------------------------------------------------------------
def _frontier(app):
    from .frontier import Frontier
    conn = store.connect(app.home)
    return conn, Frontier(conn, app.policy, app.home, now=app.now)


def cmd_offer(args, app) -> int:
    conn, fr = _frontier(app)
    try:
        bad = 0
        for url in args.urls:
            o = fr.offer(url, dry_run=args.dry_run)
            bad += not o.queued
            verdict = ("would queue" if args.dry_run else "queued") if o.queued else f"refused: {o.code}"
            print(f"{verdict:<32} {o.url[:100]}  (site {o.site or '-'})")
        return 1 if bad and len(args.urls) == bad else 0
    finally:
        conn.close()


def cmd_queue(args, app) -> int:
    """Offer reach candidates (not boards: those are probed as sources) that the frontier hasn't seen."""
    conn, fr = _frontier(app)
    try:
        todo = rows(conn, """SELECT c.id, c.url, c.order_id FROM explorer_candidates c
                             WHERE c.status='candidate' AND c.kind != 'board'
                               AND NOT EXISTS (SELECT 1 FROM explorer_frontier f WHERE f.candidate_id = c.id)
                             ORDER BY c.count DESC, c.id LIMIT ?""", (args.limit,))
        tally: dict[str, int] = {}
        for c in todo:
            o = fr.offer(c["url"], candidate_id=c["id"], found_from=f"candidate #{c['id']}", dry_run=args.dry_run,
                         order_id=c["order_id"])  # a candidate found for an order is read for it (null for every other)
            key = "queued" if o.queued else o.code or "?"
            tally[key] = tally.get(key, 0) + 1
        verb = "would be" if args.dry_run else "were"
        print(f"{len(todo)} candidates {verb} offered: " + (", ".join(f"{k} {v}" for k, v in sorted(tally.items())) or "none"))
        return 0
    finally:
        conn.close()


def cmd_frontier(args, app) -> int:
    conn, fr = _frontier(app)
    try:
        by = rows(conn, "SELECT status, COUNT(*) AS n FROM explorer_frontier GROUP BY status ORDER BY status")
        sites = rows(conn, "SELECT status, COUNT(*) AS n FROM explorer_sites GROUP BY status ORDER BY status")
        print("urls:  " + (", ".join(f"{r['status']} {r['n']}" for r in by) or "none"))
        print("sites: " + (", ".join(f"{r['status']} {r['n']}" for r in sites) or "none"))
        stopped = rows(conn, "SELECT site, status_reason FROM explorer_sites WHERE status != 'open' "
                             "ORDER BY status_at DESC LIMIT ?", (args.limit,))
        for r in stopped:
            print(f"  stopped {r['site']}: {r['status_reason']}")
        lim = fr.limits
        print(f"caps: {lim.hosts_per_site} hosts and {lim.pages_per_site_day} pages a day per site, "
              f"{lim.pages_per_shape} URLs per shape, {lim.max_body_bytes:,} bytes a page, {lim.daily_bytes:,} bytes a day")
        return 0
    finally:
        conn.close()


MAX_YIELD_DAYS = 3650  # one printed row a day: ten years


def cmd_yield(args, app) -> int:
    """New records for the pages read, day by day. Opens the explorer's database read-only."""
    from ..db import connect_readonly
    from . import yields
    if not 1 <= args.days <= MAX_YIELD_DAYS:
        print(f"explore yield: --days takes 1 to {MAX_YIELD_DAYS}", file=sys.stderr)
        return 2
    try:
        conn = connect_readonly(path=app.home / "explorer" / store.DB_NAME)
    except FileNotFoundError:
        print("the explorer has read nothing yet")
        return 0
    try:
        if not one(conn, "SELECT 1 AS x FROM sqlite_master WHERE name='explorer_frontier'"):
            print("the explorer has read nothing yet")
            return 0
        days = yields.report(conn, app.home, app.now(), args.days)
    finally:
        conn.close()

    def line(name: str, pages: int, new: int, over: int, barren: int) -> str:
        per, share = (f"{100 * new / pages:.1f}", f"{100 * barren / pages:.0f}%") if pages else ("-", "-")
        return f"{name:<12}{pages:>7}{new:>7}{over:>7}{per:>10}{share:>10}"
    print(f"{'day (UTC)':<12}{'pages':>7}{'new':>7}{'over':>7}{'per 100':>10}{'barren':>10}")
    for d in days:
        print(line(d.day, d.pages, d.new, d.over, d.barren))
    print(line("total", *(sum(getattr(d, k) for d in days) for k in ("pages", "new", "over", "barren"))))
    print("new: records seen for the first time; over: events seen for the first time that had already ended, not in new; barren: "
          "share of the pages on sites that never gave a record")
    return 0


def cmd_step(args, app) -> int:
    from .gate import ExplorerGate
    conn = store.connect(app.home)
    gate = ExplorerGate(conn, app.policy, app.cfg, app.home, now=app.now)
    try:
        if gate.stopped:
            print(_stopped_line(app), file=sys.stderr)
            return 2
        if args.dry_run:
            batch = gate.frontier.next_batch(args.limit, skip_orders=gate.frontier.queued_orders())  # as step(): no order's URLs
            for r in batch:
                print(f"would fetch {r['url'][:110]}")
            print(f"{len(batch)} requests planned; nothing was sent")
            return 0
        outs = asyncio.run(gate.step(args.limit))
        for o in outs:
            extra = f"; site stopped: {o.stopped_site}" if o.stopped_site else ""
            print(f"{o.code:<24} {o.status or '-':<4} {o.bytes:>9,} B  {o.url[:90]}{extra}")
        print(f"{len(outs)} fetched (bodies are not kept until the parser lands, session E2)")
        return 0
    finally:
        asyncio.run(gate.aclose())
        conn.close()


def cmd_reach(args, app) -> int:
    from .reach.run import Ctx, reach
    profiles = app.profiles
    if args.profile:
        if args.profile not in profiles:
            print(f"explore reach: no profile {args.profile!r} in profiles.yaml; have: {', '.join(sorted(profiles))}",
                  file=sys.stderr)
            return 2
        profiles = {args.profile: profiles[args.profile]}
    from .. import orders as order_files
    ctx = Ctx(home=app.home, policy=app.policy, cfg=app.cfg, profiles=profiles, now=app.now, dry_run=args.dry_run,
              max_queries=args.max_queries, max_probes=args.max_probes,
              orders=tuple(order_files.running_unmet(app.home, app.now())))
    try:
        rep = reach(ctx, only=args.only)
    except FileNotFoundError as e:
        print(f"explore reach: {e}", file=sys.stderr)
        return 2
    if args.dry_run:
        print("dry run: no request made, nothing written")
        for adapter, what in rep.planned:
            print(f"  {adapter:<9} {what}")
    for kind, a in rep.added.items():
        print(f"{kind:<12} new {a.new}, seen again {a.seen_again}, refused {a.refused}")
    if rep.probes:
        print("board probes: " + ", ".join(f"{k} {v}" for k, v in sorted(rep.probes.items())))
    for n in rep.notes:
        print(n)
    if rep.yaml:
        print("\nconfig.yaml is not changed; to read these boards, add:")
        print("\n".join(rep.yaml))
    if not args.dry_run:
        print(f"requests: {rep.requests}")
    return 0


# -- sandbox, ladder, handoff, kill switch (lane E2) ----------------------------------------------------------------
def _online(app):
    """The cycle's network check: whether a fixed host of an enabled source resolves and has a route, which is what
    the daemon asks before its own fetches (nothing is sent). None, so no check, when no source has a fixed host."""
    from ..adapters.base import get_adapter
    from ..fetch import reachable
    hosts = sorted({h for s in app.cfg.sources.values() if s.enabled for h in get_adapter(s.adapter).spec.hosts})
    return (lambda: any(reachable(h) for h in hosts)) if hosts else None


# A laptop's timer fires the missed run as the machine wakes, before Wi-Fi is back: 10 of 115 runs over 11 to 18 Dec 2026 ended
# "offline" with the daemon fetching again 5 to 99 s after the halt. Two minutes covers all ten; `--network-wait` changes it.
NETWORK_WAIT_S = 120.0
NETWORK_ASK_EVERY_S = 10.0
_sleep = time.sleep
_clock = time.monotonic


def wait_for_network(online: Callable[[], bool] | None, *, wait_s: float, every_s: float,
                     sleep: Callable[[float], None], clock: Callable[[], float]) -> float | None:
    """Wait until this machine has a network, asking ``online`` (the cycle's own check: nothing is sent) every ``every_s``
    for at most ``wait_s``. Returns the seconds waited (0 when it was online at once, or there is no check or no wait);
    None when it was still offline at the end, so the cycle finds that out itself and ends as it always did."""
    if online is None or wait_s <= 0 or online():
        return 0.0
    start = clock()
    while (left := wait_s - (clock() - start)) > 0:
        sleep(min(every_s, left))
        if online():
            return clock() - start
    return None


def run_exit(rep) -> int:
    """`explore run`'s exit code: 2 when the cycle was halted by one of the explorer's own stops (STOP file,
    sandbox), except for a machine that is offline or whose clock jumped (a suspend), and a spent byte budget: waiting
    is no failure, and the timer's unit would otherwise show failed after every wake and every hour over budget.
    1 when a page raised an unexpected exception (a bug of ours, so the timer's unit shows failed), including the halt
    after three of them. 0 otherwise."""
    from .cycle import CLOCK_JUMP, NO_BUDGET, OFFLINE, TOO_MANY_ERRORS
    if getattr(rep, "stopped_for_alex", None) and not rep.errors:  # the run whose halt wrote the STOP file always shows failed:
        return 2  # later ticks are skipped, not failed (the unit's ConditionPathExists), so this run is the only signal
    if rep.halted and rep.halted not in (OFFLINE, CLOCK_JUMP, NO_BUDGET, TOO_MANY_ERRORS):
        return 2
    return 1 if rep.errors else 0


def error_line(rep, log) -> str:
    """The line `explore run` ends with when pages raised: how many, and where their type and step are logged."""
    n = rep.errors
    return (f"explore run: {n} of {len(rep.lines)} {'page' if len(rep.lines) == 1 else 'pages'} failed with an "
            f"unexpected error, a bug in the explorer rather than the {'site' if n == 1 else 'sites'}; "
            f"{'it was' if n == 1 else 'they were'} taken off the queue, and the exception type and step are in "
            f"{log} (event cycle_error)")


def _say_stopped(reason: str | None) -> None:
    """When a halt was the one that wrote the STOP file (stopcodes.note_halt), say so where the timer's log shows it."""
    if reason:
        print(f"explore run: the explorer is stopped for Alex: {reason}; `ninshubur explore resume` starts it again",
              file=sys.stderr)


def run_line(x) -> str:
    """One page of `explore run`. A stop reason names its own detectors; a page with lesser taint, which stops
    nothing but offers no links, gets them here."""
    moved = f" ({x.moved})" if x.moved else ""
    stop = (f"; site stopped: {x.stopped}" if x.stopped else
            f"; failed in {x.error_step}, a bug in the explorer: taken off the queue" if x.error_step else
            f"; taint: {', '.join(x.taint_codes)}" if x.taint_codes else "")
    from .extract import MAX_RECORDS

    more = f"; {x.left_out:,} more records left out (at most {MAX_RECORDS} a page)" if x.left_out else ""
    stop += f"; {looks.SAID[x.code]}" if x.code in looks.SAID else ""
    return (f"{x.said or x.code:<24} {x.status or '-':<4} {x.bytes:>9,} B  {x.stage}{moved}  links {x.links_queued}/{x.links_offered}"
            f"  records {x.records}  {x.url[:80]}{stop}{more}")


def _sandbox(app):
    from .frontier import Limits
    from .sandbox import Sandbox, limits_from
    return Sandbox(limits_from(Limits.from_policy(app.policy)))


def cmd_check(args, app) -> int:
    """Prove the parser sandbox's fences against a control (a plain child process running the same probe)."""
    from pathlib import Path

    from .sandbox import SandboxError
    sb = _sandbox(app)
    why = sb.unavailable()
    if why:
        print(f"explore check: {why}; the explorer won't parse (or fetch) until it can", file=sys.stderr)
        return 2
    home = Path.home()
    paths = [app.home, home / ".ssh", home]
    try:
        r = sb.self_test(paths)
    except SandboxError as e:
        print(f"explore check: the sandbox didn't run: {e}", file=sys.stderr)
        return 2
    show = lambda p: "~" + str(p)[len(str(home)):] if str(p).startswith(str(home)) else str(p)  # noqa: E731
    print(f"sandbox: {sb.bwrap}, python {sb.python}")
    if r.get("prefix"):  # an interpreter outside /usr (uv, pyenv): its own folder is bound read-only, nothing beside it
        print(f"interpreter: {show(r['prefix'])} (its own folder, bound read-only)")
    print(f"{'':<22} {'inside the sandbox':<28} plain child (control)")
    for p in paths:
        print(f"{show(p):<22} {r['inside']['paths'][str(p)]:<28} {r['control'].get('paths', {}).get(str(p), '?')}")
    print(f"{'127.0.0.1 listener':<22} {r['inside']['loopback']:<28} {r['control'].get('loopback', '?')}")
    print(f"{'route out':<22} {r['inside']['internet']:<28} {r['control'].get('internet', '?')}")
    print(f"{'environment':<22} {', '.join(r['inside']['env']) or 'empty':<28} {len(r['control'].get('env', []))} variables")
    if not r["control_ok"]:
        print("verdict: inconclusive: the control couldn't reach the listener, so the probe proves nothing")
        return 1
    only = "interpreter only" in r["inside"]["paths"].values()
    home_word = "nothing of home but the interpreter's own folder" if only else "no home"
    print("verdict: " + (f"fenced: {home_word}, no network, no secrets inside" if r["fenced"]
                         else "NOT fenced; don't run the explorer"))
    return 0 if r["fenced"] else 1


def _may_read(app, conn, frontier) -> bool:
    """Whether a run now has a URL it may read, by the cycle's own rules (``order_batch``): not a site that had its pages for the
    day, not the URLs of an order that is paused, finished or out of pages today. Orders that cannot be read: any queued URL."""
    from .cycle import order_batch
    from .reach import orders as reach_orders
    try:
        live = reach_orders.running(app.home, conn, app.now())
    except (OSError, ValueError, sqlite3.Error):
        return conn.execute("SELECT 1 FROM explorer_frontier WHERE status='queued' LIMIT 1").fetchone() is not None
    return next(order_batch(frontier, 1, live.reads, dict(live.left)), None) is not None


def cmd_run(args, app) -> int:
    """One cycle: probe, fetch, parse in the sandbox, follow links, move sites on the trial ladder."""
    from .. import heartbeat, stopcodes
    from . import due
    from .cycle import order_batch, run_cycle
    from .gate import ExplorerGate
    began = app.now()
    conn = store.connect(app.home)
    gate = ExplorerGate(conn, app.policy, app.cfg, app.home, now=app.now)
    waiting = _may_read(app, conn, gate.frontier)
    held = ""  # why work waits that this run may not read: the last tries failed, or an order's file is refused
    if not waiting:
        failure = due.last_failure(app.home, began)
        held = (failure if due.held_back(app.home, conn, began, failure) else
                due.ORDER_REFUSED if due.of_refused_orders(app.home, conn) else "")

    def beat(code: int, why: str = "", *, worked: bool = False, online: bool | None = None) -> int:
        """The heartbeat of this run (not of a dry run), then the exit code."""
        if not args.dry_run:
            heartbeat.explorer_beat(app.home, now=app.now(), due=bool(waiting or held or worked), worked=worked, why=why, online=online,
                                    began=began, boot=heartbeat.boot_time(app.now()))
        return code
    try:
        if gate.stopped:
            print(_stopped_line(app), file=sys.stderr)
            return beat(2, "stop_file")
        from . import tripwire
        why = tripwire.check(app.home, gate.frontier.limits, now=app.now())
        if why:
            print(why + "; `ninshubur explore status` shows the count, `explore resume` starts again", file=sys.stderr)
            return beat(2, "tripwire")
        used, quota = store.disk_use(app.home), gate.frontier.limits.disk_quota_bytes
        if used > quota:
            print(f"explore run: the explorer folder holds {used:,} bytes, over disk_quota_bytes {quota:,} in policy.yaml; "
                  "nothing is fetched (old handoff files are pruned to 14; look at explorer/logs)", file=sys.stderr)
            if not args.dry_run:  # a safety row: the first refusal writes the STOP file; a dry run counts nothing
                _say_stopped(stopcodes.note_halt(app.home, "disk_quota", app.now()))
            return beat(2, "disk_quota")
        sb = _sandbox(app)
        why = sb.unavailable()
        if why:
            print(f"explore run: {why}; nothing is fetched without the parser sandbox", file=sys.stderr)
            if not args.dry_run:  # the run counts toward the cap of runs in a row (stopcodes); a dry run counts nothing
                _say_stopped(stopcodes.note_halt(app.home, "sandbox_unavailable", app.now()))
            return beat(2, "sandbox")
        from .reach import orders as reach_orders
        if args.dry_run:
            live = reach_orders.running(app.home, conn, app.now())  # planned as the run reads: running orders, their pages left
            batch = list(order_batch(gate.frontier, args.limit, live.reads, dict(live.left)))
            for r in batch:
                probe = " (+ soft-404 probe)" if r["stage"] == "candidate" else ""
                print(f"would fetch {r['url'][:100]}{probe}")
            print(f"{len(batch)} pages planned; nothing was sent")
            return 0
        from .handoff import Writer, out_dir
        writer = Writer(app.home, gate.frontier.log, now=app.now)
        online = _online(app)
        wait_s = NETWORK_WAIT_S if args.network_wait is None else args.network_wait
        waited = wait_for_network(online, wait_s=wait_s, every_s=NETWORK_ASK_EVERY_S, sleep=_sleep, clock=_clock)
        if waited:
            gate.frontier.log.write({"event": "online", "waited_s": round(waited)})
            print(f"explore run: this machine had no network at the start; it came back after {round(waited)} s")
        live = reach_orders.running(app.home, conn, app.now())  # the running orders whose stop rule is not met; their rows only
        rep = asyncio.run(run_cycle(gate, sb, args.limit, on_records=live.on_records(writer), online=online, orders=live.reads,
                                    only_listed_orders=True, order_pages_left=live.left,
                                    sites_at_once=gate.frontier.limits.sites_at_once))
        for x in rep.lines:
            print(run_line(x))
        clock, _ = clockwatch.look(conn, app.now(), heartbeat.EXPLORER_PERIOD_S, clockwatch.machine())
        for said in reach_orders.settle(app.home, app.now(), gate.frontier.log, age_now=min(clock.known, app.now())):
            print(said)
        print(f"{len(rep.lines)} pages, {rep.probes} probes, {len(rep.records)} records"
              + (f"; halted: {rep.halted}" if rep.halted else ""))
        _say_stopped(rep.stopped_for_alex)
        if rep.records or writer.failed:
            print(f"handoff: {writer.written} written to {out_dir(app.home)}, {writer.refused} not written"
                  + (f" ({writer.failed})" if writer.failed else
                     " (" + ", ".join(f"{k} {v}" for k, v in sorted(writer.reasons.items())) + ")" if writer.reasons else ""))
        if rep.errors:
            print(error_line(rep, gate.frontier.log.path), file=sys.stderr)
        waits = gate.fetcher.gate.shared.path
        unreadable = waits_problem(waits)
        if unreadable:  # nothing could be sent: an hourly unit must not read as a success
            print(f"explore run: the stored Retry-After waits can't be read ({unreadable}). {unreadable_remedy(str(waits))}",
                  file=sys.stderr)
        offline = heartbeat.halt_code(rep.halted) == "offline"
        worked, why = due.run_result(rep.lines)
        return beat(run_exit(rep) or (1 if unreadable else 0), heartbeat.halt_code(rep.halted) or ("cycle_error" if rep.errors else why or held),
                    worked=worked, online=False if offline else None)
    finally:
        asyncio.run(gate.aclose())
        conn.close()


def cmd_sites(args, app) -> int:
    """The trial ladder: how many sites on each rung, and the sites themselves."""
    from .frontier import Frontier
    from .ladder import Ladder
    conn = store.connect(app.home)
    try:
        fr = Frontier(conn, app.policy, app.home, now=app.now)
        c = Ladder(fr).counts()
        print("sites: " + ", ".join(f"{k} {v}" for k, v in c.items()))
        lim = fr.limits
        print(f"rungs: 1 page a day until a clean page, {lim.trial_pages_per_day} in trial, {lim.pages_per_site_day} admitted; "
              f"admitted after {lim.trial_clean_fetches} clean pages, or {lim.trial_days} days and {lim.trial_min_clean}")
        where = "WHERE status='open' AND stage=?" if args.stage and args.stage != "stopped" else (
            "WHERE status!='open'" if args.stage == "stopped" else "")
        params = [args.stage] if where.endswith("?") else []
        for r in rows(conn, f"SELECT * FROM explorer_sites {where} ORDER BY COALESCE(stage_at, first_seen) DESC LIMIT ?",  # noqa: S608 — fragments are code constants and '?' lists; values go as parameters
                      [*params, args.limit]):
            state = r["stage"] if r["status"] == "open" else f"stopped ({r['status_reason']})"
            age = f", trial {(app.now() - r['trial_started']) / 86400:.1f} d" if r["trial_started"] and r["stage"] == "trial" else ""
            print(f"  {r['site'][:40]:<40} {state[:70]:<12} clean {r['clean_fetches']}, pages {r['pages_total']}{age}")
        return 0
    finally:
        conn.close()


REOPEN_CODES = ("hidden_unicode", "active_html", "prompt_injection")
REOPEN_NOTE = "the next page is scanned under the new rules; a high finding stops the site again"
_WHY_PASSES = {
    "hidden_unicode": "a lone zero-width space, byte order mark or word joiner is removed without a finding "
                      "(four in a row, other hidden characters and tag characters outside the three flags still stop it)",
    "active_html": "in visible text or attribute texts it is medium now (no stop); in a title, description or record it still stops",
    "prompt_injection": "in visible text or attribute texts it is medium now (no stop); in a title, description or record it still stops",
}
# A near_duplicates stop on a site whose pages yielded records at least half the time: the window it was counted on held
# pages that yielded, which the rule no longer counts (``Frontier.record``).
NEAR_DUP_WHY = "stopped while its pages yielded records; the window now skips pages that yield"
NEAR_DUP_NOTE = "its window starts empty; ten near-identical pages that yield nothing stop the site again"


def reopenable(conn) -> list[dict]:
    """The stopped sites the new rules might pass: ``site``, ``stop`` (``taint`` or ``near_duplicates``), ``codes``,
    ``reason``, ``useful``, ``pages``. A taint stop is one when every code in its recorded reason is in ``REOPEN_CODES``
    (a code outside it, a reason cut off or one naming no code is not); a near_duplicates stop is one when at least half
    the site's pages yielded records."""
    import re
    found = []
    for r in rows(conn, "SELECT site, status_reason, status_at, useful_total, pages_total FROM explorer_sites "
                        "WHERE status='stopped' ORDER BY site"):
        reason = r["status_reason"] or ""
        row = {"site": r["site"], "reason": reason, "at": r["status_at"], "useful": r["useful_total"], "pages": r["pages_total"]}
        m = re.match(r"taint: high-severity content \(([a-z0-9_, ]+)\) on ", reason)
        codes = [c for c in (m.group(1).split(", ") if m else []) if c]
        if codes and all(c in REOPEN_CODES for c in codes):
            found.append({**row, "stop": "taint", "codes": codes})
        elif reason.startswith("near_duplicates:") and r["pages_total"] and 2 * r["useful_total"] >= r["pages_total"]:
            found.append({**row, "stop": "near_duplicates", "codes": ["near_duplicates"]})
    return found


def cmd_reopen(args, app) -> int:
    """List the sites the new taint and near-duplicate rules might pass (writes nothing), or reopen one on a person's word."""
    conn, fr = _frontier(app)
    try:
        found = reopenable(conn)
        if args.list or not args.site:
            if not found:
                print("no stopped site is waiting for a reopen (a site is listed when it stopped for taint and every code "
                      f"was one of {', '.join(REOPEN_CODES)}, or stopped as near_duplicates while at least half its pages "
                      "yielded records)")
                return 0
            print(f"{len(found)} stopped site{'s' if len(found) != 1 else ''} the new rules might pass "
                  "(a stop records only its codes and counts, so the next pages decide); nothing is reopened by this list:")
            for f in found:
                if f["stop"] == "near_duplicates":
                    print(f"  {f['site']}  (old code: near_duplicates; {f['useful']} of {f['pages']} pages yielded records)")
                    print(f"      near_duplicates: {NEAR_DUP_WHY}")
                    print(f"      {NEAR_DUP_NOTE}; reopen it with `ninshubur explore reopen {f['site']}`")
                    continue
                print(f"  {f['site']}  (old codes: {', '.join(f['codes'])})")
                for c in f["codes"]:
                    print(f"      {c}: {_WHY_PASSES[c]}")
                print(f"      {REOPEN_NOTE}; reopen it with `ninshubur explore reopen {f['site']}`")
            return 0
        site = args.site.strip().lower()
        hit = next((f for f in found if f["site"] == site), None)
        if hit is None:
            r = one(conn, "SELECT status, status_reason FROM explorer_sites WHERE site=?", (site,))
            why = ("it is not a site the explorer knows" if not r else "it is not stopped" if r["status"] != "stopped" else
                   f"it stopped for another reason ({(r['status_reason'] or '')[:120]}); only a stop for taint with codes in "
                   f"{', '.join(REOPEN_CODES)}, or a near_duplicates stop on a site whose pages yielded records at least "
                   "half the time, can be reopened here")
            print(f"explore reopen: {site} is not reopened: {why}. `ninshubur explore reopen --list` shows the sites that can be.",
                  file=sys.stderr)
            return 2
        from ..stopcodes import requeue_site
        now = app.now()
        resumes = int((one(conn, "SELECT resumes FROM explorer_sites WHERE site=?", (site,)) or {}).get("resumes") or 0)
        queued = requeue_site(fr, site, hit["stop"], resumes, now)
        if hit["stop"] == "near_duplicates":  # the stored window was filled under the old rule, with pages that yielded
            with conn:
                conn.execute("UPDATE explorer_sites SET recent='[]' WHERE site=?", (site,))
        fr.log.write({"event": "site_reopened", "site": site, "old_reason": hit["reason"], "old_codes": hit["codes"],
                      "queued": queued, "by": "alex", "at": round(now, 3)})
        stage = (one(conn, "SELECT stage FROM explorer_sites WHERE site=?", (site,)) or {}).get("stage", "candidate")
        note = NEAR_DUP_NOTE if hit["stop"] == "near_duplicates" else REOPEN_NOTE
        print(f"reopened {site} at its rung ({stage}); {queued} URL{'s' if queued != 1 else ''} queued again. {note}.")
        return 0
    finally:
        conn.close()


def _stopped_line(app) -> str:
    from .. import control
    from .killswitch import read_stop
    note = read_stop(app.home)
    if note is None and control.read_stop(app.home):  # the global STOP file, not the explorer's own
        return control.stopped_line(app.home, app.local)
    note = note or {}
    when = f" at {app.local(note['at'])}" if isinstance(note.get("at"), (int, float)) else ""
    return (f"the explorer is stopped (by {note.get('by', '?')}{when}: {note.get('reason', '')}); "
            "`ninshubur explore resume` starts it again")


def cmd_stop(args, app) -> int:
    from .killswitch import read_stop, stop
    was = read_stop(app.home)
    note = stop(app.home, args.reason, by="alex", now=app.now())
    if was:
        print(_stopped_line(app) + " (already stopped; the first note is kept)")
    else:
        print(f"stopped: {note['reason']}. A running cycle halts at its next request; nothing starts until "
              "`ninshubur explore resume`.")
    print("second layer, if the service is installed: systemctl --user stop ninshubur-explorer.timer ninshubur-explorer.service")
    return 0


def cmd_resume(args, app) -> int:
    from .killswitch import read_stop, resume
    note = read_stop(app.home)
    if note is None:
        print("the explorer isn't stopped; nothing to do")
        return 0
    if args.dry_run:
        print(_stopped_line(app).replace("starts it again", "would start it again"))
        return 0
    resume(app.home, now=app.now())
    print(f"resumed; it was stopped by {note['by']}: {note['reason']}")
    return 0


def cmd_status(args, app) -> int:
    """One screen: stopped or not, the sandbox, today's pages and bytes, the ladder, the handoff."""
    from ..db import ledger_sum
    from .frontier import Frontier
    from .handoff import out_dir
    from .killswitch import read_stop
    from .ladder import Ladder
    conn = store.connect(app.home)
    try:
        fr = Frontier(conn, app.policy, app.home, now=app.now)
        from .. import control
        note = read_stop(app.home) or control.read_stop(app.home)
        print("state:    " + (_stopped_line(app) if note else "not stopped (no STOP file)"))
        waits = pace_path(app.home)
        unreadable = waits_problem(waits)
        if unreadable:
            print(f"waits:    the stored Retry-After waits can't be read ({unreadable}). {unreadable_remedy(str(waits))}")
        why = _sandbox(app).unavailable()
        print("sandbox:  " + (f"unavailable: {why}" if why else "bwrap present (`explore check` proves the fences)"))
        used = ledger_sum(conn, "bytes", app.now() - 86400)  # the same rolling window the fetcher's budget uses
        print(f"bytes:    {used:,.0f} of {fr.limits.daily_bytes:,} in the last 24 h")
        from . import tripwire
        tc = tripwire.count(app.home, now=app.now(), window_s=fr.limits.tripwire_window_s)
        print("tripwire: " + (tc.error or f"{tc.n} of {fr.limits.tripwire_ssrf} attempts to reach denied addresses "
                                          f"since {app.local(tc.since)}"))
        if (read_stop(app.home) or {}).get("by") == "tripwire":
            for line in _tripped_lines(app, fr.limits):
                print(line)
        print(f"disk:     {store.disk_use(app.home):,} of {fr.limits.disk_quota_bytes:,} bytes in {app.home / 'explorer'}")
        print("ladder:   " + ", ".join(f"{k} {v}" for k, v in Ladder(fr).counts().items()))
        d = out_dir(app.home)
        files = sorted(d.glob("*.jsonl")) if d.is_dir() else []
        lines = sum(f.read_bytes().count(b"\n") for f in files[-1:])
        print(f"handoff:  {len(files)} files in {d}" + (f"; {lines} lines in {files[-1].name}" if files else ""))
        return 0
    finally:
        conn.close()


def _plain(s) -> str:
    """Logged text (crawled sites and URLs) made safe for a terminal: control characters become spaces."""
    return "".join(ch if ch >= " " and ch != "\x7f" else " " for ch in str(s))


def _tripped_lines(app, limits) -> list[str]:
    """The attempts behind the tripwire's stop, one line each, oldest first (``tripwire.tripped_by``)."""
    from . import tripwire
    t = tripwire.tripped_by(app.home, limit=limits.tripwire_ssrf, window_s=limits.tripwire_window_s)
    if t.error:
        return [f"tripped:  the attempts that stopped it can't be listed ({_plain(t.error)})"]
    if not t.attempts:
        return ["tripped:  the attempts that stopped it are " + (t.missing or "not in the log")]
    n = len(t.attempts)
    head = f"tripped:  {'this attempt' if n == 1 else f'these {n} attempts'} stopped it, oldest first"
    lines = [head + (f" (any older ones are {t.missing})" if t.missing else "") + ":"]
    rows = [(app.local(a["at"]), _plain(a["site"]), "by " + _plain(a["via"]), _plain(a["url"])) for a in t.attempts]
    w = [max(len(r[i]) for r in rows) for i in (1, 2)]
    lines += [f"          {at}  {site:<{w[0]}}  {via:<{w[1]}}  {url}".rstrip() for at, site, via, url in rows]
    return lines


def cmd_inbox(args, app) -> int:
    """Main Ninshubur's side of the handoff: read the explorer's files now (the daemon does it every tick)."""
    from .handoff import read_inbox
    rep = read_inbox(app.conn, app.policy, app.cfg, app.home, now=app.now, dry_run=args.dry_run)
    if not rep.enabled:
        print("explorer inbox: off (config.yaml explorer.read_inbox: false); nothing read")
        return 0
    verb = "would be stored" if args.dry_run else "stored"
    left_out = rep.bad + rep.dropped_taint + rep.copies + rep.forgotten
    print(f"{rep.lines} lines from {rep.files} files: {rep.stored + rep.updated if not args.dry_run else rep.lines - left_out} "
          f"{verb} (held, Tier 3; {rep.tainted} tainted), {rep.dropped_taint} dropped for taint, {rep.bad} refused"
          + (" (" + ", ".join(f"{k} {v}" for k, v in sorted(rep.reasons.items())) + ")" if rep.reasons else "")
          + (f", {rep.copies} already stored from another page" if rep.copies else "")
          + (f", {rep.forgotten} of a company you had forgotten, not stored" if rep.forgotten else ""))
    for f in rep.skipped_files:
        print(f"  skipped {f}")
    return 0


def _linux_only(fn):
    """Off Linux no explore command touches the explorer's folder: it says why and exits 2."""
    @functools.wraps(fn)
    def gated(args, app) -> int:
        from . import linux_only
        why = linux_only()
        if why:
            print(f"explore {args.xcmd}: {why}; nothing of the explorer's was read or written. The rest of Ninshubur runs here.",
                  file=sys.stderr)
            return 2
        return fn(args, app)
    return gated


def add_commands(sub: argparse._SubParsersAction) -> None:
    x = sub.add_parser("explore", help="the explorer: open-web discovery with its own database and fences")
    xs = x.add_subparsers(dest="xcmd", required=True)
    c = xs.add_parser("candidates", help="what the reach adapters have proposed, by kind and status")
    c.add_argument("--status", choices=store.STATUSES)
    c.add_argument("--kind", choices=store.KINDS)
    c.add_argument("--limit", type=int, default=20, help="rows to list after the counts (0: counts only; default 20)")
    c.set_defaults(fn=cmd_candidates)
    # -- reach (lane D) ---------------------------------------------------------------------------
    from .reach.run import ADAPTERS
    r = xs.add_parser("reach", help="turn logged links, profile topics and job-board tokens into candidates")
    r.add_argument("--only", choices=ADAPTERS, help="run one reach adapter (default: all)")
    r.add_argument("--profile", help="use only this profile's topics and keywords (default: every profile)")
    r.add_argument("--max-queries", type=int, default=4, help="queries per search API per run (default 4)")
    r.add_argument("--max-probes", type=int, default=10, help="job-board tokens probed per run, one request each (default 10)")
    r.add_argument("--dry-run", action="store_true", help="list what would be asked; no request, nothing written")
    r.set_defaults(fn=cmd_reach)
    # -- frontier and gate (lane E1) --------------------------------------------------------------
    o = xs.add_parser("offer", help="offer URLs to the frontier: queued, or the reason it refuses them")
    o.add_argument("urls", nargs="+", metavar="URL")
    o.add_argument("--dry-run", action="store_true", help="show the verdict; write and log nothing")
    o.set_defaults(fn=cmd_offer)
    q = xs.add_parser("queue", help="offer reach candidates the frontier hasn't seen yet (board tokens excepted)")
    q.add_argument("--limit", type=int, default=200, help="candidates to offer (default 200)")
    q.add_argument("--dry-run", action="store_true", help="count the verdicts; write and log nothing")
    q.set_defaults(fn=cmd_queue)
    f = xs.add_parser("frontier", help="queued, fetched and refused URLs; stopped sites and why; the caps in force")
    f.add_argument("--limit", type=int, default=20, help="stopped sites to list (default 20)")
    f.set_defaults(fn=cmd_frontier)
    y = xs.add_parser("yield", help="new records per 100 pages read, by day, and the share of pages on sites that never gave one")
    y.add_argument("--days", type=int, default=7, help="days to show, today included (default 7)")
    y.set_defaults(fn=cmd_yield, main_db=False)
    st = xs.add_parser("step", help="fetch up to --limit queued URLs, one per site (needs network; see --dry-run)")
    st.add_argument("--limit", type=int, default=5, help="requests at most (default 5)")
    st.add_argument("--dry-run", action="store_true", help="list the requests it would send; send none")
    st.set_defaults(fn=cmd_step)
    # -- sandbox, ladder, handoff, kill switch (lane E2) ------------------------------------------
    ck = xs.add_parser("check", help="prove the parser sandbox has no home, network or secrets (with a control)")
    ck.set_defaults(fn=cmd_check, main_db=False)
    rn = xs.add_parser("run", help="one cycle: probe, fetch, parse in the sandbox, follow links, move sites on the ladder")
    rn.add_argument("--limit", type=int, default=20, help="pages at most, one per site (default 20)")
    rn.add_argument("--network-wait", type=float, default=None, metavar="SECONDS",
                    help="when this machine is offline at the start, wait up to this long for the network before the cycle "
                         f"(default {NETWORK_WAIT_S:g}; 0: do not wait; nothing is sent while waiting)")
    rn.add_argument("--dry-run", action="store_true", help="list the pages it would fetch; send nothing")
    rn.set_defaults(fn=cmd_run, main_db=False)
    si = xs.add_parser("sites", help="the trial ladder: sites per rung, and each site's rung, clean pages and trial age")
    si.add_argument("--stage", choices=("candidate", "probed", "trial", "admitted", "stopped"))
    si.add_argument("--limit", type=int, default=20, help="sites to list (default 20)")
    si.set_defaults(fn=cmd_sites)
    ro = xs.add_parser("reopen", help="list the sites stopped for taint that the new rules might pass (--list), or reopen one")
    ro.add_argument("site", nargs="?", help="the site to reopen (a site on the --list); without it, the list is shown")
    ro.add_argument("--list", action="store_true", help="list those sites with their old codes; write nothing")
    ro.set_defaults(fn=cmd_reopen, main_db=False)
    ib = xs.add_parser("inbox", help="main Ninshubur reads the explorer's handoff files now (held, Tier 3)")
    ib.add_argument("--dry-run", action="store_true", help="check and count the lines; store nothing")
    ib.set_defaults(fn=cmd_inbox)
    sp = xs.add_parser("stop", help="the kill switch: write the STOP file; the explorer halts at its next request")
    sp.add_argument("--reason", default="stopped by hand", help="kept in the STOP file and the log")
    sp.set_defaults(fn=cmd_stop, main_db=False)
    rs = xs.add_parser("resume", help="remove the STOP file (shows why it was stopped)")
    rs.add_argument("--dry-run", action="store_true", help="show the STOP note; remove nothing")
    rs.set_defaults(fn=cmd_resume, main_db=False)
    ss = xs.add_parser("status", help="stopped or running, the sandbox, today's bytes, the ladder, the handoff")
    ss.set_defaults(fn=cmd_status, main_db=False)
    for sub_parser in xs.choices.values():  # one gate for all of them: the explorer is Linux only
        sub_parser.set_defaults(fn=_linux_only(sub_parser.get_default("fn")))
