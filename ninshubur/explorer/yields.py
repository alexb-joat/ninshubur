# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""What the explorer's pages bring: how many records nobody had seen before, for the pages read.

A conference site often shows its own event on every page, so "this page holds a record" says little. Here a record counts
once, the first time its key (site, type, name, start, url: ``handoff.record_id``) is seen. The keys are kept in the
explorer's own database (``explorer_records``), which outlives the 14 handoff files; the first open fills it from those files.

An event that had already ended when it was found (a site's page about its 2018 edition) is a category of its own, ``over``: it
is kept here, but it is not a new record, so it earns its site no further reading. The cycle hands no lapsed record to main
(``looks.lapsed``); a closed job or a cancelled event counts as ``over`` too."""
from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from collections.abc import Collection, Iterable
from dataclasses import dataclass
from pathlib import Path

from ..db import connect_readonly, one, rows
from ..items import item_uid
from ..schemas import parse_when
from .handoff import FILE_NAME, MAX_FILE, MAX_TIME, out_dir

DAY = 86400
# ``handed``: the record was handed to main. One seen before its site was in trial is known but not handed yet.
# ``over``: an event that had ended before ``found_at`` (``is_over``).
BY_SITE = "CREATE INDEX IF NOT EXISTS explorer_records_site ON explorer_records(site)"  # for ``Frontier.choose_links``
SCHEMA = ["""CREATE TABLE IF NOT EXISTS explorer_records (
    id TEXT PRIMARY KEY, site TEXT NOT NULL, page TEXT NOT NULL, found_at REAL NOT NULL, handed INTEGER NOT NULL DEFAULT 0,
    over INTEGER NOT NULL DEFAULT 0)""",
          "CREATE INDEX IF NOT EXISTS explorer_records_page ON explorer_records(page)", BY_SITE]


@dataclass(frozen=True)
class Seen:
    """The first sighting of a record."""
    id: str
    site: str
    page: str
    at: float
    over: bool = False


def is_over(r: dict, at: float) -> bool:
    """Whether record ``r`` is an event whose last date is a day or more before ``at``. One without a date that reads is not
    judged, and a job never is: its ``start`` is the day it was posted."""
    if r.get("type") != "event":
        return False
    last = max((t for t in (parse_when(r.get("start")), parse_when(r.get("end"))) if t is not None), default=at)
    return last < at - DAY


def from_files(home: Path) -> list[Seen]:
    """The first sighting of every record in the handoff files (the last 14 are kept), oldest first. Lines that do not read are
    skipped: this is a count, the reader in ``handoff.py`` is what checks lines."""
    d, first = out_dir(home), {}
    if not d.is_dir():
        return []
    for p in sorted(p for p in d.iterdir() if FILE_NAME.match(p.name) and p.is_file() and not p.is_symlink()):
        with open(p, "rb") as f:
            for raw in f.read(MAX_FILE).splitlines():
                try:
                    r = json.loads(raw)
                    at = float(r["found_at"])
                    if not 0 <= at < MAX_TIME:  # NaN and Infinity are valid to json.loads and no day can be named for them
                        continue
                    s = Seen(str(r["id"]), str(r["site"]), str(r["page"]), at, is_over(r, at))
                except (ValueError, KeyError, TypeError, OverflowError, RecursionError):
                    continue
                first.setdefault(s.id, s)
    return list(first.values())


def _has_table(conn: sqlite3.Connection) -> bool:
    return one(conn, "SELECT 1 AS x FROM sqlite_master WHERE type='table' AND name='explorer_records'") is not None


def _has_over(conn: sqlite3.Connection) -> bool:
    return one(conn, "SELECT 1 AS x FROM pragma_table_info('explorer_records') WHERE name='over'") is not None


def ensure(conn: sqlite3.Connection, home: Path) -> None:
    """Make the table and fill it from the handoff files, both or neither; nothing to do when it is there. A table from before
    22 Dec 2026 gets its ``over`` column, filled from the dates main keeps."""
    if _has_table(conn):
        if not _has_over(conn):
            _add_over(conn, home)
        conn.execute(BY_SITE)  # a table from before 25 Dec 2026 has none
        return
    seen = from_files(home)
    conn.execute("BEGIN IMMEDIATE")
    try:
        for stmt in SCHEMA:
            conn.execute(stmt)
        conn.executemany("INSERT OR IGNORE INTO explorer_records(id, site, page, found_at, handed, over) VALUES (?,?,?,?,1,?)",
                         [(s.id, s.site, s.page, s.at, int(s.over)) for s in seen])
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise


def _add_over(conn: sqlite3.Connection, home: Path) -> None:
    """Both the column and its values, or neither: main that can't be read raises, and the next open tries again."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        if not _has_over(conn):  # another process may have added it while this one waited for the lock
            over = _over_in_main(home, [(r["id"], r["found_at"]) for r in rows(conn, "SELECT id, found_at FROM explorer_records")])
            conn.execute("ALTER TABLE explorer_records ADD COLUMN over INTEGER NOT NULL DEFAULT 0")
            conn.executemany("UPDATE explorer_records SET over=1 WHERE id=?", [(i,) for i in over])
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise


def order_key(order_id: str, required: Collection[str], fields: dict, site: str) -> str:
    """An order's record as this module counts it: its required fields (all of them when none is required) name it."""
    names = sorted(required or fields)
    key = json.dumps([order_id, site, [[n, fields.get(n)] for n in names]], ensure_ascii=False, default=str)
    return hashlib.sha256(key.encode()).hexdigest()[:24]


def remember(conn: sqlite3.Connection, site: str, page: str, ids: Iterable[str], at: float, over: Collection[str] = ()) -> int:
    """Keep the keys of a page's records; returns how many are new: never seen, and not in ``over`` (events already over)."""
    n = 0
    for i in ids:
        added = conn.execute("INSERT OR IGNORE INTO explorer_records(id, site, page, found_at, over) VALUES (?,?,?,?,?)",
                             (i, site, page, at, int(i in over))).rowcount
        n += added if i not in over else 0
    return n


def is_handed(conn: sqlite3.Connection, record_id: str) -> bool:
    r = one(conn, "SELECT handed FROM explorer_records WHERE id=?", (record_id,))
    return bool(r and r["handed"])


def mark_handed(conn: sqlite3.Connection, ids: Iterable[str]) -> None:
    conn.executemany("UPDATE explorer_records SET handed=1 WHERE id=?", [(i,) for i in ids])


@dataclass(frozen=True)
class Day:
    day: str      # UTC, as the explorer's own day caps
    pages: int    # pages that were read (answered 200)
    new: int      # records seen for the first time that day, events already over left out
    barren: int   # of the pages, those on a site that never gave a record
    over: int = 0  # events seen for the first time that day that had already ended


def _utc(at: float) -> str:
    return time.strftime("%Y-%m-%d", time.gmtime(at))


def _over_in_main(home: Path, found: list[tuple[str, float]]) -> set[str]:
    """The ids of the events that had already ended when found, of (record id, found at), by the last date main keeps: for
    records kept before ``over`` was. One main does not have, or has without a date, is not judged; no main database, none is."""
    try:
        main = connect_readonly(home)
    except FileNotFoundError:
        return set()
    try:
        ends = {r["uid"]: r["at"] for r in rows(main, """
            SELECT i.uid, MAX(MAX(d.at, COALESCE(d.end_at, d.at))) AS at FROM items i JOIN item_dates d ON d.item_id = i.id
            WHERE i.source = 'explorer' AND d.kind = 'event_start' GROUP BY i.uid""")}
    finally:
        main.close()
    return {i for i, at in found if ends.get(item_uid("explorer", i), at) < at - DAY}


def report(conn: sqlite3.Connection, home: Path, now: float, days: int) -> list[Day]:
    """The last ``days`` UTC days, today included, oldest first. Only reads."""
    names = [_utc(now - DAY * i) for i in range(days - 1, -1, -1)]
    new, over = dict.fromkeys(names, 0), dict.fromkeys(names, 0)
    # a database no run has opened since the table was added is counted from the files, one from before the column by main's dates
    if not _has_table(conn):
        found = [(s.at, s.over) for s in from_files(home)]
    elif _has_over(conn):
        found = [(r["found_at"], bool(r["over"])) for r in rows(conn, "SELECT found_at, over FROM explorer_records")]
    else:
        kept = [(r["id"], r["found_at"]) for r in rows(conn, "SELECT id, found_at FROM explorer_records")]
        past = _over_in_main(home, kept)
        found = [(at, i in past) for i, at in kept]
    for at, is_past in found:
        if _utc(at) in new:
            (over if is_past else new)[_utc(at)] += 1
    got = {r["day"]: r for r in rows(conn, """
        SELECT date(f.fetched_at, 'unixepoch') AS day, COUNT(*) AS pages, SUM(COALESCE(s.useful_total, 0) = 0) AS barren
        FROM explorer_frontier f LEFT JOIN explorer_sites s ON s.site = f.site
        WHERE f.status = 'fetched' GROUP BY 1""")}
    return [Day(d, got[d]["pages"] if d in got else 0, new[d], got[d]["barren"] if d in got else 0, over[d]) for d in names]
