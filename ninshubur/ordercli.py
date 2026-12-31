# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""``ninshubur order``: the lifecycle of an order from the command line (docs/design/orders/SPEC.md section 3).

``new``, ``edit``, ``pause``, ``resume`` and ``undo`` change the order's file; ``apply`` also queues its sites; ``preview``, ``show``,
``list`` and ``log`` only read. Every change goes through ``orders.apply`` or ``orders.undo``: the old file is kept, one line goes to
``logs/orders.jsonl`` and ``undo`` puts it back. Every verb takes ``--json`` and prints the same facts as the text.

The commands are bare (they do not load the config, the profiles or the main database), so they work when those are broken; they read
the policy file for what the gate would say about a site.
"""
from __future__ import annotations

import argparse
import contextlib
import json
import sqlite3
import sys
import time
from datetime import datetime
from pathlib import Path

from . import forecast, orders, ordersites
from .db import connect_readonly
from .explorer import store
from .explorer.frontier import Frontier
from .explorer.reach import orders as reach_orders
from .home import data_home
from .orders import Order, OrderError, Outcome
from .policy import Policy, PolicyError
from .schemas import SchemaError, order_schema, validate_schema

CANNOT = (
    "never writes sources, config.yaml or policy.yaml, and never lifts a cap or a floor: its pages and bytes are a share inside the "
    "explorer's own limits",
    "naming a site admits nothing: a site starts on the trial ladder's first rung and the gate can still refuse it",
    "fetches nothing by itself: pages are read only when the explorer's timer runs or you run it",
    "keeps only the fields it declares, stored held at Tier 3, and no person field",
)


def _now() -> float:
    return time.time()


def _plural(n: int, word: str) -> str:
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


def _say(args, payload: dict, text: list[str]) -> None:
    print(json.dumps(payload, ensure_ascii=False) if args.json else "\n".join(text))


def _fail(args, message: str, *, code: int = 2, extra: dict | None = None) -> int:
    if args.json:
        print(json.dumps({"ok": False, "error": message, **(extra or {})}, ensure_ascii=False))
    else:
        print(f"order: {message}", file=sys.stderr)
    return code


def _load(home: Path, order_id: str) -> Order:
    return orders.load(home, order_id)


def _iso(ts: float | None) -> str | None:
    return None if ts is None else datetime.fromtimestamp(ts).astimezone().strftime("%Y-%m-%d %H:%M")


def _write_failed(args, out: Outcome) -> int:
    if out.error:
        return _fail(args, out.error, code=1)
    return _fail(args, "; ".join(out.refusals) or "nothing was written", code=out.code or 2)


def _written(args, out: Outcome, verb: str, order: Order, *, extra: dict | None = None, lines: list[str] | None = None) -> int:
    rec = out.record or {}
    payload = {"ok": True, "verb": verb, "order": order.id, "state": order.state, "file": out.path.name if out.path else None,
               "change": rec.get("id"), "written": bool(out.record), **(extra or {})}
    text = [f"{verb}: {order.id} is {order.state}" + (f" (change #{rec['id']}; `ninshubur order undo` puts the file back)"
                                                     if rec else " (nothing to write: the file already holds this)"), *(lines or [])]
    _say(args, payload, text)
    return 0


# -- new, edit -------------------------------------------------------------------------------------------------------
def cmd_new(args, _app) -> int:
    home = data_home()
    try:
        if orders.path_for(home, args.id).exists():
            raise OrderError(f"{args.id}.yaml exists; change it with `ninshubur order edit {args.id} KEY=VALUE`")
        order = (orders.copy_of(_load(home, args.source), args.id) if args.source
                 else orders.skeleton(args.id, title=args.title, question=args.question))
    except OrderError as e:
        return _fail(args, str(e))
    out = orders.apply(order, home=home, expect="", now=_now(), note="new")
    if out.refusals or out.error:
        return _write_failed(args, out)
    return _written(args, out, "new", order, lines=[
        f"  next: `ninshubur order edit {order.id} where.sites=host.example` then `ninshubur order preview {order.id}`"])


def cmd_edit(args, _app) -> int:
    home = data_home()
    try:
        order, before = orders.load_with_sha(home, args.id)
        new = orders.edited(order, args.assign)
    except OrderError as e:
        return _fail(args, str(e))
    if order.state == "running" and not args.yes:
        shown = orders.preview(new, home=home)
        text = ["edit: this order is running, so nothing is written without --yes; the change would be:", shown.diff or "(no change)"]
        _say(args, {"ok": False, "verb": "edit", "order": order.id, "written": False, "needs": "--yes", "diff": shown.diff}, text)
        return 2
    out = orders.apply(new, home=home, expect=before, now=_now(), note="edit")
    if out.refusals or out.error:
        return _write_failed(args, out)
    extra, lines = _needs_apply(new, home)
    return _written(args, out, "edit", new, extra={"diff": out.diff, **extra}, lines=[*([out.diff.rstrip()] if out.diff else []), *lines])


# -- preview, apply --------------------------------------------------------------------------------------------------
def _schema_check(order: Order) -> dict:
    try:
        schema = order_schema(order.fields)
        validate_schema(f"order.{order.id}.v1", schema)
    except (SchemaError, KeyError, ValueError) as e:
        return {"ok": False, "id": f"order.{order.id}.v1", "error": str(e)}
    return {"ok": True, "id": f"order.{order.id}.v1", "fields": schema["fields"], "required": schema["required"]}


def _policy(home: Path) -> Policy:
    return Policy.load(home)


def _facts(order: Order, home: Path, now: float) -> dict:
    """Everything preview shows: the schema, the forecast, the exact writes. Reads only."""
    plan = reach_orders.plan(order, home, _policy(home), now)
    running = [o for o in orders.load_running(home) if o.id != order.id]
    fc = forecast.forecast(order, home, now, others=running)
    schema = _schema_check(order)
    target = orders.with_state(order, "running")
    shown = orders.preview(target, home=home)
    files = 0 if shown.nothing else 1
    writes = (f"{_plural(files, 'file')}, {_plural(1 if schema['ok'] else 0, 'schema')}, "
              f"{_plural(len(plan.queued), 'URL')} queued on {_plural(len(plan.sites), 'site')}")
    words, conditions = _words_facts(order, home), _keep_facts(order, home, now)
    return {"order": order.id, "state": order.state, "writes": writes, **({"leave_out": words} if words else {}),
            **({"keep": conditions} if conditions else {}),
            **({"shared_labels": shared} if (shared := orders.who_gets_what(order)) else {}),
            "counts": {"files": files, "schemas": 1 if schema["ok"] else 0, "urls": len(plan.queued), "sites": len(plan.sites)},
            "file": str(shown.path.name) if shown.path else None, "diff": shown.diff, "refusals": shown.refusals,
            "schema": schema, "urls": [{"url": o.url, "site": o.site, "queued": o.queued, "code": o.code} for o in plan.offers],
            "search": list(order.where["search"]), "forecast": fc.as_json(), "forecast_lines": forecast.lines(fc),
            "cannot": list(CANNOT)}


def _words_facts(order: Order, home: Path) -> dict | None:
    """What the order's ``leave_out`` does to the records stored now; None for an order without it. A database that can't be read is no row."""
    if not order.leave_out:
        return None
    from . import orderwords
    from .db import connect_readonly
    from .results import order_words
    of, said = 0, orderwords.split(order.leave_out, [])[1]
    with contextlib.suppress(FileNotFoundError, sqlite3.Error):
        conn = connect_readonly(home)
        try:
            of, said = order_words(conn, order)
        finally:
            conn.close()
    n = len(said["rows"])
    return {"rows": n, "of": of, "words": said["words"],
            "line": f"leaves out of the table: {n} of the {_plural(of, 'row')} stored now ({orderwords.counts(said['words'])})"}


def _keep_facts(order: Order, home: Path, now: float) -> dict | None:
    """What the order's conditions (``keep``) do to the records stored now; None for an order without any. As ``_words_facts``."""
    if not order.keep:
        return None
    from . import orderkeep
    from .db import connect_readonly
    from .results import order_keep
    of, said = 0, orderkeep.split(order.keep, [], order.fields, orderkeep.Today.at(now))[1]
    with contextlib.suppress(FileNotFoundError, sqlite3.Error):
        conn = connect_readonly(home)
        try:
            of, said = order_keep(conn, order, now)
        finally:
            conn.close()
    n, unclear = len(said["rows"]), orderkeep.unclear_counts(said["conditions"])
    return {"rows": n, "of": of, "conditions": said["conditions"],
            "line": f"conditions leave out of the table: {n} of the {_plural(of, 'row')} stored now ({orderkeep.counts(said['conditions'])})"
                    + (f"; unclear, so they stay: {unclear}" if unclear else "")}


def cmd_preview(args, _app) -> int:
    home, now = data_home(), _now()
    try:
        order = _load(home, args.id)
        facts = _facts(order, home, now)
    except (OrderError, PolicyError) as e:
        return _fail(args, str(e))
    text = [f"order {order.id} ({order.state}): {order.title}", "", f"writes: {facts['writes']}", f"  file: orders/{facts['file']}"
            + (" (already as this)" if not facts["counts"]["files"] else " -> running"),
            f"  schema: {facts['schema']['id']}" + ("" if facts["schema"]["ok"] else f" REFUSED: {facts['schema']['error']}")]
    for u in facts["urls"]:
        text.append(f"  url: {u['url']}  " + ("queued" if u["queued"] else f"not queued ({u['code']})"))
    if order.where["search"]:
        text.append(f"  search terms: {len(order.where['search'])}, asked by `explore reach` inside its per-run limit (no URL queued now)")
    text += [f"  one label, two fields: {line}" for line in facts.get("shared_labels", ())]
    if "leave_out" in facts:
        text.append(f"  {facts['leave_out']['line']}")
    if "keep" in facts:
        text.append(f"  {facts['keep']['line']}")
    text += ["", *facts["forecast_lines"], "", "what an order cannot do:", *[f"  - {x}" for x in CANNOT]]
    if facts["refusals"]:
        text += ["", *[f"refused: {x}" for x in facts["refusals"]]]
    _say(args, {"ok": not facts["refusals"] and facts["schema"]["ok"], "verb": "preview", **facts}, text)
    return 0 if not facts["refusals"] and facts["schema"]["ok"] else 2


def cmd_apply(args, _app) -> int:
    home, now = data_home(), _now()
    try:
        order, before = orders.load_with_sha(home, args.id)
    except OrderError as e:
        return _fail(args, str(e))
    if order.state == "stopped":
        return _fail(args, f"{order.id} was stopped by a stop code and waits for Alex; it is not started again from here")
    if not args.yes:
        return _fail(args, f"apply writes the order's file and queues its sites; see `ninshubur order preview {order.id}`, then add --yes")
    check = _schema_check(order)
    if not check["ok"]:
        return _fail(args, f"the order's schema is refused: {check['error']}")
    running = orders.with_state(order, "running")
    out = orders.apply(running, home=home, expect=before, now=now, note=args.note or "apply")
    if out.refusals or out.error:
        return _write_failed(args, out)
    try:
        q = _queue(running, home, now)
    except (PolicyError, OSError, sqlite3.Error) as e:
        return _fail(args, f"{order.id} is running and its file is written, but its sites could not be queued ({type(e).__name__}); "
                           f"`ninshubur order apply {order.id} --yes` tries again", code=1)
    tally: dict[str, int] = {}
    for o in q.not_queued:
        tally[o.code or "?"] = tally.get(o.code or "?", 0) + 1
    shown = [f"  queued {_plural(len(q.queued), 'URL')} on {_plural(len(q.sites), 'site')}"
             + (f"; not queued: {', '.join(f'{k} {v}' for k, v in sorted(tally.items()))}" if tally else "")]
    shown += ["  the first run is the explorer's next timer run; a site it has not seen starts on the trial ladder's first rung"]
    return _written(args, out, "apply", running, lines=shown,
                    extra={"queued": {"urls": len(q.queued), "sites": len(q.sites), "not_queued": tally}})


def _queue(order: Order, home: Path, now: float) -> reach_orders.Plan:
    """Offer the order's sites to the frontier (``reach_orders.queue``): the gate and the ladder decide, as for any URL."""
    conn = store.connect(home)
    try:
        return reach_orders.queue(order, conn, Frontier(conn, _policy(home), home, now=lambda: now), now)
    finally:
        conn.close()


def _needs_apply(order: Order, home: Path) -> tuple[dict, list[str]]:
    """What a running order names that isn't queued: only ``apply`` queues (rule G42), so edit, resume and undo say it. Writes nothing."""
    if order.state != "running" or not order.where["sites"]:
        return {}, []
    again = f"`ninshubur order apply {order.id} --yes`"
    try:
        db = home / "explorer" / store.DB_NAME
        if db.exists():  # ``plan`` takes a database it can't read for an empty one, and would call every site not queued
            with contextlib.closing(connect_readonly(path=db)) as conn:
                conn.execute("SELECT 1 FROM explorer_frontier LIMIT 1").fetchone()
        urls = [o.url for o in reach_orders.plan(order, home, _policy(home), _now()).queued]
    except (PolicyError, OSError, sqlite3.Error) as e:
        return {"queue_unchecked": type(e).__name__}, [f"  could not check whether its sites are queued ({type(e).__name__}); {again} queues any that are not"]
    if not urls:
        return {}, []
    shown = ", ".join(urls[:5]) + (f" and {len(urls) - 5} more" if len(urls) > 5 else "")
    return {"needs_apply": urls}, [f"  not queued yet, and won't be read until you run {again}: {shown}"]


# -- pause, resume ---------------------------------------------------------------------------------------------------
def _move(args, *, to: str, verb: str, allowed: tuple[str, ...]) -> int:
    home = data_home()
    try:
        order, before = orders.load_with_sha(home, args.id)
    except OrderError as e:
        return _fail(args, str(e))
    if order.state not in allowed:
        return _fail(args, f"{order.id} is {order.state}; {verb} works on a {' or '.join(allowed)} order")
    new = orders.with_state(order, to)
    out = orders.apply(new, home=home, expect=before, now=_now(), note=verb)
    if out.refusals or out.error:
        return _write_failed(args, out)
    extra, lines = _needs_apply(new, home)
    return _written(args, out, verb, new, extra=extra, lines=lines)


def cmd_pause(args, _app) -> int:
    return _move(args, to="paused", verb="pause", allowed=("running",))


def cmd_resume(args, _app) -> int:
    home = data_home()
    try:
        state = _load(home, args.id).state
    except OrderError as e:
        return _fail(args, str(e))
    if state == "draft":
        return _fail(args, f"{args.id} is a draft: `ninshubur order apply {args.id} --yes` starts it")
    if state == "stopped":
        return _fail(args, f"{args.id} was stopped by a stop code and waits for Alex")
    if state == "running":
        return _fail(args, f"{args.id} is already running")
    return _move(args, to="running", verb="resume", allowed=("paused", "done"))


# -- list, show, log, undo -------------------------------------------------------------------------------------------------
def _row(order: Order, home: Path, now: float) -> dict:
    u = forecast.usage(order, home, now)
    f = forecast.history(order, home, now)
    per100 = None
    if f.yield_share is not None:
        each = f.per_productive_page if f.per_productive_page is not None else 1.0   # as the forecast: one a page where none gave any yet
        per100 = {k: 100 * f.yield_share[s_] * each for k, s_ in (("value", "share"), ("lo", "lo"), ("hi", "hi"))}
    return {"id": order.id, "state": order.state, "title": order.title, "pages_today": u.pages_today,
            "pages_quota": order.much["pages_per_day"], "records": u.records, "records_today": u.records_today,
            "last_record": u.last_record, "history_pages": f.pages_read, "records_per_100_pages": per100,
            "stop": order.much.get("stop"), **_shown(order, home, now)}


def _shown(order: Order, home: Path, now: float) -> dict:
    """How many of the order's stored rows are in its table, and how many its words and its conditions left out; {} when they left out none.
    ``records`` and the stop rule look at neither, and they count something else: the hand-off files of the last 14 days."""
    words, conditions = _words_facts(order, home), _keep_facts(order, home, now)
    gone = {key: x["rows"] for key, x in (("left_out_by_words", words), ("left_out_by_keep", conditions)) if x and x["rows"]}
    return {"in_table": (words or conditions)["of"] - sum(gone.values()), **gone} if gone else {}


def _shown_text(r: dict) -> str:
    n, by_words, by_keep = r["in_table"], r.get("left_out_by_words", 0), r.get("left_out_by_keep", 0)
    said = [f"{by_words} left out by the order's words"] if by_words else []
    said += [f"{by_keep} left out by the order's conditions"] if by_keep else []
    return f"{_plural(n + by_words + by_keep, 'stored row')}: {', '.join([f'{n} in the table', *said])}"


def _yield_text(r: dict) -> str:
    y = r["records_per_100_pages"]
    if y is None:
        return f"no history ({r['history_pages']} pages; the first {forecast.MIN_PAGES} measure it)"
    return f"{y['value']:.1f} per 100 pages (95% {y['lo']:.1f} to {y['hi']:.1f}, n={r['history_pages']})"


def cmd_list(args, _app) -> int:
    home, now = data_home(), _now()
    done = orders.finish_met(home, now)
    good, bad = orders.load_all(home)
    rows = [_row(o, home, now) for o in sorted(good, key=lambda o: o.id)]
    said = {r["id"]: f"; {_shown_text(r)}" if "in_table" in r else "" for r in rows}
    text = [f"{r['state']:<8} {r['id']:<24} records {r['records']} ({r['records_today']} today){said[r['id']]}  pages {r['pages_today']}/{r['pages_quota']}  "
            f"yield {_yield_text(r)}  last {_iso(r['last_record']) or '-'}  {r['title'][:50]}" for r in rows]
    text += [f"refused   {name}: {why}" for name, why in sorted(bad.items())]
    text += [f"set {o.id} done ({why}{said.get(o.id, '')})" + ("" if out.code == 0 else f", but the file could not be written: {out.error or out.refusals}")
             for o, why, out in done]
    _say(args, {"orders": rows, "refused": bad,
                "set_done": [{"order": o.id, "why": why, "written": out.code == 0} for o, why, out in done]},
         text or ["no orders yet: `ninshubur order new ID` makes one"])
    return 0


def cmd_show(args, _app) -> int:
    """One order: its numbers as ``list`` has them, then what each site gave and why one gave nothing (``ordersites``). Reads only."""
    home, now = data_home(), _now()
    try:
        order = _load(home, args.id)
    except OrderError as e:
        return _fail(args, str(e))
    row, got = _row(order, home, now), ordersites.sites(home, order)
    text = [f"order {order.id} ({order.state}): {order.title}",
            f"records {row['records']} ({row['records_today']} today), pages {row['pages_today']}/{row['pages_quota']} today, yield {_yield_text(row)}",
            *([_shown_text(row)] if "in_table" in row else []), "", *ordersites.lines(got)]
    _say(args, {**row, **got}, text)
    return 0


def cmd_log(args, _app) -> int:
    recs = orders.read_audit(data_home())
    shown = recs[-args.last:] if args.last else recs
    text = [f"#{r.get('id')} {r.get('ts')} {r.get('event')} {r.get('order') or ''} {r.get('state') or ''} {r.get('note') or ''}".rstrip()
            for r in shown]
    _say(args, {"log": shown}, text or ["no order change is logged yet"])
    return 0


def cmd_undo(args, _app) -> int:
    home = data_home()
    out = orders.undo(args.id, home=home, write=not args.dry_run, now=_now())
    if out.refusals or out.error:
        return _write_failed(args, out)
    payload = {"ok": True, "verb": "undo", "undoes": out.target, "file": out.path.name if out.path else None, "written": bool(out.record),
               "change": (out.record or {}).get("id"), "diff": out.diff}
    lines: list[str] = []
    if out.record and out.path and out.path.exists():
        with contextlib.suppress(OrderError):
            extra, lines = _needs_apply(_load(home, out.path.stem), home)
            payload |= extra
    head = (f"undo: change #{out.target} is put back (change #{payload['change']})" if out.record
            else f"undo: would put back change #{out.target}; nothing is written (--dry-run)")
    _say(args, payload, [head, *([out.diff.rstrip()] if out.diff else []), *lines])
    return 0


# -- the parser ------------------------------------------------------------------------------------------------------
def add_commands(sub: argparse._SubParsersAction) -> argparse._SubParsersAction:
    """Add the ``order`` group; returns its verbs so another module can add a verb beside these (``ordertry.add_verbs``)."""
    o = sub.add_parser("order", help="orders: what to collect, where to look, how to read it, how much to spend",
                       description="An order is one file (docs/design/orders/SPEC.md). new, edit, apply, pause, resume and undo "
                                   "change it, each with a backup and one audit line; preview, show, list and log only read. "
                                   "Every verb takes --json.")
    v = o.add_subparsers(dest="order_cmd", required=True)

    def verb(name: str, fn, help_: str, *, id_: bool = True) -> argparse.ArgumentParser:
        p = v.add_parser(name, help=help_)
        if id_:
            p.add_argument("id", help="the order's id")
        p.add_argument("--json", action="store_true", help="the result as JSON")
        p.set_defaults(fn=fn, bare=True)
        return p

    p = verb("new", cmd_new, "write a draft order (nothing is queued)")
    p.add_argument("--from", dest="source", metavar="ORDER", help="copy another order's fields, sites and limits as the draft")
    p.add_argument("--title")
    p.add_argument("--question")
    p = verb("edit", cmd_edit, "change a draft or a running order: KEY=VALUE, such as much.pages_per_day=30")
    p.add_argument("assign", nargs="+", metavar="KEY=VALUE")
    p.add_argument("--yes", action="store_true", help="a running order is changed only with this (without it, the change is shown)")
    verb("preview", cmd_preview, "schema check, forecast and the exact writes; writes nothing")
    p = verb("apply", cmd_apply, "register the schema, queue the order's sites, start it")
    p.add_argument("--yes", action="store_true", help="needed: apply writes")
    p.add_argument("--note", help="why (kept in the audit line, 200 characters)")
    verb("pause", cmd_pause, "skip the order's URLs until it is resumed (they stay queued)")
    verb("resume", cmd_resume, "run a paused or finished order again (a finished one counts its stop rule from now)")
    verb("list", cmd_list, "every order: state, records, pages today, yield with its interval", id_=False)
    verb("show", cmd_show, "one order: what each site gave, and why one gave no rows")
    p = verb("log", cmd_log, "the order changes that were logged", id_=False)
    p.add_argument("--last", type=int, default=20, metavar="N", help="the last N lines (default 20; 0 for all)")
    p = verb("undo", cmd_undo, "put back the file the latest change replaced (or the change AUDIT_ID)", id_=False)
    p.add_argument("id", nargs="?", type=int, metavar="AUDIT_ID")
    p.add_argument("--dry-run", action="store_true", help="show what would be put back; write nothing")
    return v
