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
import time
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import detectors, money
from .db import connect_readonly, rows, uj
from .explorer import store
from .items import item_uid
from .orders import Order, record_lines
from .results import _moment

HIDDEN = "(left out: a detector flags this text)"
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


def _text(v: Any, kind: str) -> str | None:
    """A stored value as one line, None when there is none. An old value was not judged with its record's last read, so
    it is looked at again before it is shown."""
    if _empty(v):
        return None
    if kind in ("date", "datetime"):
        v = _moment(v)
    s = " | ".join(map(str, v)) if isinstance(v, list) else str(money.text(v))
    return HIDDEN if detectors.scan_text(s) else " ".join(s.split())


def _pages(home: Path, urls: Iterable[str]) -> dict[str, dict]:
    """The explorer's row of each of ``urls``, from a read-only open; none when the explorer never ran here."""
    try:
        conn = connect_readonly(path=home / "explorer" / store.DB_NAME)
    except (FileNotFoundError, sqlite3.Error):
        return {}
    try:
        out = {}
        for url in set(urls):
            out.update({url: r for r in rows(conn, "SELECT status, outcome, fetched_at FROM explorer_frontier WHERE url=?", (url,))})
        return out
    finally:
        conn.close()


def changes(conn: sqlite3.Connection, order: Order, home: Path, since: float | None = None) -> dict:
    """``{"order", "changes", "gone", "unread", "left_out"}``. ``changes`` has one entry per field that changed (its latest
    change, at or after ``since``), ``gone`` the records the last read of their page no longer had, ``unread`` the pages whose
    last read told nothing. Records a detector flagged are only counted."""
    found = rows(conn, """SELECT id, uid, title, attrs, first_seen_at, fetched_at, tainted FROM items
                          WHERE source='explorer' AND kind='discovery' AND json_extract(attrs, '$.order')=?
                          ORDER BY first_seen_at, id""", (order.id,))
    items = [(it, uj(it["attrs"])) for it in found if not it["tainted"]]
    out: dict = {"order": order.id, "changes": [], "gone": [], "unread": [], "left_out": len(found) - len(items)}
    pages = _pages(home, (a.get("page") for _, a in items))
    waiting = {item_uid("explorer", r["id"]): r["found_at"] for r in record_lines(home, order.id)
               if isinstance(r.get("id"), str) and isinstance(r.get("found_at"), (int, float))}
    gave: dict[str, float] = {}  # page -> the latest read of it that main holds a record from
    for it, a in items:
        gave[a.get("page")] = max(gave.get(a.get("page"), 0), it["fetched_at"] or 0)
    unread: dict[str, dict] = {}
    for it, a in items:
        page, seen = a.get("page"), it["fetched_at"] or 0
        history = rows(conn, "SELECT at, old, new FROM item_changes WHERE item_id=? AND field='fields' ORDER BY at, id", (it["id"],))
        for name, spec in order.fields.items():
            last, before = None, it["first_seen_at"]
            for h in history:
                was, now = (uj(h["old"]) or {}).get(name), (uj(h["new"]) or {}).get(name)
                if not _same(was, now, spec["type"]):
                    last, before = (h["at"], before, was, now), h["at"]
            if last is None or since is not None and last[0] < since:
                continue
            at, first, was, now = last
            out["changes"].append({"title": it["title"], "field": name, "was": _text(was, spec["type"]), "now": _text(now, spec["type"]),
                                   "link": (a.get("read_on") or {}).get(name) or page, "first_seen": _day(first), "changed_on": _day(at)})
        f = pages.get(page)
        if not f or not f["fetched_at"] or f["fetched_at"] <= seen:
            continue  # the page was not read since it last gave this record
        if waiting.get(it["uid"], 0) >= f["fetched_at"]:
            continue  # it did give the record, which main has not taken in yet
        fine = f["outcome"] == "not_modified" or f["status"] == "fetched" and f["outcome"] in READ_FINE
        if fine and f["outcome"] == "not_modified":
            continue
        if fine and gave.get(page, 0) >= f["fetched_at"]:
            out["gone"].append({"title": it["title"], "link": page, "last_seen": _day(seen), "read_on": _day(f["fetched_at"])})
            continue
        why = "the page answered but gave no record of this order" if fine else str(f["outcome"] or f["status"])
        unread[page] = {"link": page, "why": why, "tried_on": _day(f["fetched_at"])}
    out["unread"] = list(unread.values())
    return out


def lines(report: dict) -> list[str]:
    """The report for a terminal."""
    out: list[str] = []
    for c in report["changes"]:
        if c["now"] is None:
            told = f"not found any more (was {c['was']}"
            told += f"; first seen {c['first_seen']}, gone on {c['changed_on']})"
        else:
            told = f"was {c['was'] or 'not given'}, now {c['now']} (first seen {c['first_seen']}, changed on {c['changed_on']})"
        out += [f"{c['title']}  {c['link']}", f"  {c['field']}: {told}"]
    for g in report["gone"]:
        out += [f"{g['title']}  {g['link']}",
                f"  not found any more: the page was read on {g['read_on']} without it (last seen {g['last_seen']})"]
    for u in report["unread"]:
        out.append(f"could not read {u['link']} on {u['tried_on']}: {u['why']} (nothing is known to have changed)")
    if not out:
        out = [f"order {report['order']}: no change"]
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
    empty = {"order": order.id, "changes": [], "gone": [], "unread": [], "left_out": 0}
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
