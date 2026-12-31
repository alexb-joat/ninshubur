# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""``ninshubur order changes ID``: what changed in an order's records, as "was X, now Y" with the link and two dates.

Only reads: the old values are the ones ``ingest`` already keeps in ``item_changes`` (so ``forget`` removes them with their record),
and how the last read of a page went is the explorer's own frontier row. Only a declared field is compared, so what moves elsewhere on
a page is no change. A page that was refused or failed, or that answered without one record of the order, is "could not read", never
"not found": that is said only when the same page was read later and gave the order other records, or gave the record without the value.
"""
from __future__ import annotations

import sqlite3
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import detectors, money, orderwords
from .db import connect_readonly, rows, uj
from .explorer import store
from .items import item_uid
from .orders import Order, record_lines
from .results import _moment

HIDDEN = "(left out: a detector flags this text)"
CUT = 100  # characters of a value that a terminal line shows
ONE_RUN_S = 600.0  # values stored this close together come from one run, so their order says nothing about time
# frontier outcomes of a read that went through (``not_modified`` is what a re-read of an unchanged page would say)
READ_FINE = ("ok", "not_modified")


def _empty(v: Any) -> bool:
    return v is None or v == "" or v == []


def _same(a: Any, b: Any, kind: str) -> bool:
    if a == b or _empty(a) and _empty(b):
        return True
    if isinstance(a, list) and isinstance(b, list):  # a list in another order says the same
        return sorted(map(repr, a)) == sorted(map(repr, b))
    return kind == "money" and money.same(a, b) is not None


def _day(ts: float) -> str:
    return datetime.fromtimestamp(ts, UTC).strftime("%Y-%m-%d")


def _zone(attrs: dict, name: str) -> Any:
    """The offset the page wrote a time in, kept beside the values (``results._moment`` says what each means)."""
    zones = attrs.get("zones")
    return zones.get(name, 0) if isinstance(zones, dict) else 0


def _text(v: Any, kind: str, zone: Any = 0) -> str | None:
    """A stored value as one line, None when there is none. An old value was not judged with its record's last read, so
    it is looked at again before it is shown."""
    if _empty(v):
        return None
    if kind in ("date", "datetime"):
        v = _moment(v, zone)
    s = " | ".join(map(str, v)) if isinstance(v, list) else str(money.text(v))
    return HIDDEN if detectors.scan_text(s) else " ".join(s.split())


def _states(history: list[dict], attrs: dict) -> list[tuple[float | None, dict]]:
    """The record's ``fields``, ``page``, ``read_on`` and ``zones`` as they were: first before any change, then after each time it was
    stored. ``history`` is its ``item_changes`` rows of those four, in the order they were written."""
    stores: list[list[dict]] = []
    for h in history:  # one store writes its rows together, by field name
        if not stores or h["at"] != stores[-1][-1]["at"] or h["field"] <= stores[-1][-1]["field"]:
            stores.append([])
        stores[-1].append(h)
    state = {k: attrs.get(k) for k in ("fields", "page", "read_on", "zones")}
    for store_rows in reversed(stores):
        state = {**state, **{h["field"]: uj(h["old"]) for h in store_rows}}
    out = [(None, state)]
    for store_rows in stores:
        state = {**state, **{h["field"]: uj(h["new"]) for h in store_rows}}
        out.append((store_rows[0]["at"], state))
    return out


def _runs(states: list[tuple[float | None, dict]], name: str, kind: str, first: float) -> list[tuple[float, list]]:
    """The values a field took, grouped by run: ``(time, [(value, the page that gave it, its zone), ...])``. A store that left
    the value alone adds nothing; if it wrote the same moment in another zone, the value takes that zone."""
    out: list[tuple[float, list]] = []
    before: Any = None
    for at, state in states:
        value = (state.get("fields") or {}).get(name)
        source = (state.get("read_on") or {}).get(name) or state.get("page")
        if at is None:
            out.append((first, [(value, source, _zone(state, name))]))
        elif not _same(before, value, kind):
            if at - out[-1][0] > ONE_RUN_S:
                out.append((at, []))
            out[-1][1].append((value, source, _zone(state, name)))
        else:
            v, s, _ = out[-1][1][-1]
            out[-1][1][-1] = (v, s, _zone(state, name))
        before = value
    return out


def _latest(runs: list[tuple[float, list]], kind: str) -> tuple | None:
    """``(at, first_seen, was, now, pages)`` of the last run whose values differ from the run before; ``was`` and ``now`` are
    lists of ``(value, page, zone)``. None when the field never changed."""
    def covers(a: list, b: list) -> bool:
        return all(any(_same(v, w, kind) for w, *_ in b) for v, *_ in a)
    for (first, was), (at, now) in reversed(list(zip(runs, runs[1:], strict=False))):
        if not (covers(was, now) and covers(now, was)):
            return at, first, was, now
    return None


def _pages(home: Path, urls: Iterable[str]) -> dict[str, dict]:
    """The explorer's row of each of ``urls``, from a read-only open; none when the explorer never ran here."""
    try:
        conn = connect_readonly(path=home / "explorer" / store.DB_NAME)
    except (FileNotFoundError, sqlite3.Error):
        return {}
    try:
        out = {}
        for url in set(urls):
            for r in rows(conn, "SELECT * FROM explorer_frontier WHERE url=?", (url,)):
                out[url] = r
        return out
    finally:
        conn.close()


def changes(conn: sqlite3.Connection, order: Order, home: Path, since: float | None = None) -> dict:
    """``{"order", "changes", "unsure", "gone", "unread", "left_out"}``. ``changes`` has one entry per field that changed (its
    latest change, at or after ``since``), ``unsure`` the differences that may be no change in time, ``gone`` the records their page no longer had at
    its last read,
    ``unread`` the pages whose
    last read told nothing. Records a detector flagged are only counted."""
    found = rows(conn, """SELECT id, uid, title, attrs, first_seen_at, fetched_at, tainted FROM items
                          WHERE source='explorer' AND kind='discovery' AND json_extract(attrs, '$.order')=?
                          ORDER BY first_seen_at, id""", (order.id,))
    clean = [(it, uj(it["attrs"])) for it in found if not it["tainted"]]

    def shown(a: dict) -> dict:  # as the order's table shows them: a date as a day, a time in the page's zone
        return {n: _moment(v, _zone(a, n)) if order.fields.get(n, {}).get("type") in ("date", "datetime") else v
                for n, v in (a.get("fields") or {}).items()}

    items = [(it, a) for it, a in clean if not orderwords.found(order.leave_out, shown(a))]
    out: dict = {"order": order.id, "changes": [], "unsure": [], "gone": [], "unread": [], "left_out": len(found) - len(clean),
                 "left_out_by_words": len(clean) - len(items), "records": len(items)}
    pages = _pages(home, (a.get("page") for _, a in items))
    waiting = {item_uid("explorer", r["id"]): r["found_at"] for r in record_lines(home, order.id)
               if isinstance(r.get("id"), str) and isinstance(r.get("found_at"), (int, float))}
    gave: dict[str, float] = {}  # page -> the latest read of it that main holds a record from
    for it, a in items:
        gave[a.get("page")] = max(gave.get(a.get("page"), 0), it["fetched_at"] or 0)
    unread: dict[str, dict] = {}
    for it, a in items:
        page, seen = a.get("page"), it["fetched_at"] or 0
        history = rows(conn, """SELECT at, field, old, new FROM item_changes WHERE item_id=?
                                AND field IN ('fields', 'page', 'read_on', 'zones') ORDER BY id""", (it["id"],))
        states = _states(history, a)
        for name, spec in order.fields.items():
            kind = spec["type"]
            last = _latest(_runs(states, name, kind, it["first_seen_at"]), kind)
            if last is None or since is not None and last[0] < since:
                continue
            at, first, was, now = last
            links = sorted({str(source) for _, source, _ in was + now})
            several = [v for v, *_ in was], [v for v, *_ in now]
            if any(not _same(side[0], v, kind) for side in several for v in side):
                why = "records with these required fields gave more than one value"
            elif len(links) > 1:
                why = "two pages say different things"
            else:
                out["changes"].append({"title": it["title"], "field": name, "was": _text(was[-1][0], kind, was[-1][2]),
                                       "now": _text(now[-1][0], kind, now[-1][2]), "link": links[0], "first_seen": _day(first),
                                       "changed_on": _day(at)})
                continue
            out["unsure"].append({"title": it["title"], "field": name, "why": why, "links": links})
        f = pages.get(page)
        if not f or not f["fetched_at"] or f["fetched_at"] <= seen:
            continue  # the page was not read since it last gave this record
        if waiting.get(it["uid"], 0) >= f["fetched_at"]:
            continue  # it did give the record, which main has not taken in yet
        fine = f["outcome"] == "not_modified" or f["status"] == "fetched" and f["outcome"] in READ_FINE
        # an unchanged page (304) hands nothing over: with ``look_again`` it is a good read since the last one that gave
        if fine and (f["outcome"] == "not_modified" or "gave_at" in f and not f.get("misses") and (f["gave_at"] or 0) < f["fetched_at"]):
            continue
        if fine and gave.get(page, 0) >= f["fetched_at"]:
            out["gone"].append({"title": it["title"], "link": page, "last_seen": _day(seen), "read_on": _day(f["fetched_at"])})
            continue
        why = "the page answered but gave no record of this order" if fine else str(f["outcome"] or f["status"])
        unread[page] = {"link": page, "why": why, "tried_on": _day(f["fetched_at"])}
    out["unread"] = list(unread.values())
    return out


def _cut(value: str, other: str) -> str:
    """A long value as the part around the first character it differs from ``other`` in; ``--json`` has it whole."""
    if len(value) <= CUT:
        return value
    same = next((i for i, (a, b) in enumerate(zip(value, other, strict=False)) if a != b), min(len(value), len(other)))
    start = max(0, min(same - CUT // 3, len(value) - CUT))
    return ("…" if start else "") + value[start:start + CUT] + ("…" if start + CUT < len(value) else "")


def lines(report: dict) -> list[str]:
    """The report for a terminal."""
    out: list[str] = []
    for c in report["changes"]:
        was, now = _cut(c["was"] or "", c["now"] or ""), _cut(c["now"] or "", c["was"] or "")
        if c["now"] is None:
            told = f"not found any more (was {was}"
            told += f"; first seen {c['first_seen']}, gone on {c['changed_on']})"
        else:
            told = f"was {was or 'not given'}, now {now} (first seen {c['first_seen']}, changed on {c['changed_on']})"
        out += [f"{c['title']}  {c['link']}", f"  {c['field']}: {told}"]
    for u in report["unsure"]:
        out += [f"{u['title']}  {' '.join(u['links'])}", f"  {u['field']}: not compared, {u['why']}"]
    for g in report["gone"]:
        out += [f"{g['title']}  {g['link']}",
                f"  not found any more: the page was read on {g['read_on']} without it (last seen {g['last_seen']})"]
    for u in report["unread"]:
        out.append(f"could not read {u['link']} on {u['tried_on']}: {u['why']} (nothing is known to have changed)")
    if not out:
        out = [f"order {report['order']}: {'no change' if report['records'] else 'no records yet'}"]
    if report.get("left_out_by_words"):
        out.append(f"{report['left_out_by_words']} left out by the order's words")
    if report["left_out"]:
        out.append(f"{report['left_out']} left out because a detector flagged them")
    return out


def cmd_order_changes(args, app) -> int:
    """``ninshubur order changes ID [--since DAYS] [--json]``."""
    import json
    import sys

    from .orders import OrderError, load
    try:
        order = load(app.home, args.id)
    except OrderError as e:
        print(f"order changes: {e}", file=sys.stderr)
        return 2
    since = None if args.since is None else app.now() - args.since * 86400
    empty = {"order": order.id, "changes": [], "unsure": [], "gone": [], "unread": [], "left_out": 0, "left_out_by_words": 0, "records": 0}
    try:
        conn = connect_readonly(app.home)
    except (FileNotFoundError, sqlite3.Error):
        report = empty
    else:
        try:
            report = changes(conn, order, app.home, since)
        finally:
            conn.close()
    if args.json:
        print(json.dumps(report, ensure_ascii=True))
    else:
        print("\n".join(lines(report)))
    return 0
