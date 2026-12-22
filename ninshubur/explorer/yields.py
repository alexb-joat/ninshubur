# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""What the explorer's pages bring: how many records nobody had seen before, for the pages read.

A conference site often shows its own event on every page, so "this page holds a record" says little. Here a record counts
once, the first time its key (site, type, name, start, url: ``handoff.record_id``) is seen. The keys are kept in the
explorer's own database (``explorer_records``), which outlives the 14 handoff files; the first open fills it from those files."""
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
from .handoff import FILE_NAME, MAX_FILE, out_dir

DAY = 86400
# ``handed``: the record was handed to main. One seen before its site was in trial is known but not handed yet.
SCHEMA = ["""CREATE TABLE IF NOT EXISTS explorer_records (
    id TEXT PRIMARY KEY, site TEXT NOT NULL, page TEXT NOT NULL, found_at REAL NOT NULL, handed INTEGER NOT NULL DEFAULT 0)""",
          "CREATE INDEX IF NOT EXISTS explorer_records_page ON explorer_records(page)"]


@dataclass(frozen=True)
class Seen:
    """The first sighting of a record."""
    id: str
    site: str
    page: str
    at: float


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
                    s = Seen(str(r["id"]), str(r["site"]), str(r["page"]), float(r["found_at"]))
                except (ValueError, KeyError, TypeError, OverflowError, RecursionError):
                    continue
                first.setdefault(s.id, s)
    return list(first.values())


def _has_table(conn: sqlite3.Connection) -> bool:
    return one(conn, "SELECT 1 AS x FROM sqlite_master WHERE type='table' AND name='explorer_records'") is not None


def ensure(conn: sqlite3.Connection, home: Path) -> None:
    """Make the table and fill it from the handoff files, both or neither; nothing to do when it is there."""
    if _has_table(conn):
        return
    seen = from_files(home)
    conn.execute("BEGIN IMMEDIATE")
    try:
        for stmt in SCHEMA:
            conn.execute(stmt)
        conn.executemany("INSERT OR IGNORE INTO explorer_records(id, site, page, found_at, handed) VALUES (?,?,?,?,1)",
                         [(s.id, s.site, s.page, s.at) for s in seen])
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise


def order_key(order_id: str, required: Collection[str], fields: dict, site: str) -> str:
    """An order's record as this module counts it: its required fields (all of them when none is required) name it."""
    names = sorted(required or fields)
    key = json.dumps([order_id, site, [[n, fields.get(n)] for n in names]], ensure_ascii=False, default=str)
    return hashlib.sha256(key.encode()).hexdigest()[:24]


def remember(conn: sqlite3.Connection, site: str, page: str, ids: Iterable[str], at: float) -> int:
    """Keep the keys of a page's records; returns how many had never been seen."""
    n = 0
    for i in ids:
        n += conn.execute("INSERT OR IGNORE INTO explorer_records(id, site, page, found_at) VALUES (?,?,?,?)",
                          (i, site, page, at)).rowcount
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
    new: int      # records seen for the first time that day
    barren: int   # of the pages, those on a site that never gave a record
    over: int = 0  # of the new records, events that main's date says had ended before they were found


def _utc(at: float) -> str:
    return time.strftime("%Y-%m-%d", time.gmtime(at))


def _over(home: Path, found: list[tuple[str, float]]) -> list[float]:
    """When the events that had already ended were found, of (record id, found at): the last date main keeps for the event is
    a day or more before that. A record main does not have, or has without a date, is not judged; no main database, none is."""
    try:
        main = connect_readonly(home)
    except (FileNotFoundError, sqlite3.Error):
        return []
    try:
        ends = {r["uid"]: r["at"] for r in rows(main, """
            SELECT i.uid, MAX(COALESCE(d.end_at, d.at)) AS at FROM items i JOIN item_dates d ON d.item_id = i.id
            WHERE i.source = 'explorer' AND d.kind = 'event_start' GROUP BY i.uid""")}
    except sqlite3.Error:
        return []
    finally:
        main.close()
    return [at for i, at in found if ends.get(item_uid("explorer", i), at) < at - DAY]


def report(conn: sqlite3.Connection, home: Path, now: float, days: int) -> list[Day]:
    """The last ``days`` UTC days, today included, oldest first. Only reads."""
    names = [_utc(now - DAY * i) for i in range(days - 1, -1, -1)]
    new, over = dict.fromkeys(names, 0), dict.fromkeys(names, 0)
    # a database no run has opened since the table was added is counted from the files
    found = [(r["id"], r["found_at"]) for r in rows(conn, "SELECT id, found_at FROM explorer_records")] if _has_table(conn) else [
        (s.id, s.at) for s in from_files(home)]
    for at in (at for _, at in found if _utc(at) in new):
        new[_utc(at)] += 1
    for at in (at for at in _over(home, found) if _utc(at) in over):
        over[_utc(at)] += 1
    got = {r["day"]: r for r in rows(conn, """
        SELECT date(f.fetched_at, 'unixepoch') AS day, COUNT(*) AS pages, SUM(COALESCE(s.useful_total, 0) = 0) AS barren
        FROM explorer_frontier f LEFT JOIN explorer_sites s ON s.site = f.site
        WHERE f.status = 'fetched' GROUP BY 1""")}
    return [Day(d, got[d]["pages"] if d in got else 0, new[d], got[d]["barren"] if d in got else 0, over[d]) for d in names]
