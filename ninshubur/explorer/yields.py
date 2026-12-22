# SPDX-License-Identifier: FSL-1.1-ALv2
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""What the explorer's pages bring: how many records nobody had seen before, for the pages read.

A conference site often shows its own event on every page, so "this page holds a record" says little. Here a record counts
once, the first time its key (site, type, name, start, url: ``handoff.record_id``) is seen."""
from __future__ import annotations

import json
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path

from ..db import rows
from .handoff import FILE_NAME, MAX_FILE, out_dir

DAY = 86400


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


@dataclass(frozen=True)
class Day:
    day: str      # UTC, as the explorer's own day caps
    pages: int    # pages that were read (answered 200)
    new: int      # records seen for the first time that day
    barren: int   # of the pages, those on a site that never gave a record


def _utc(at: float) -> str:
    return time.strftime("%Y-%m-%d", time.gmtime(at))


def report(conn: sqlite3.Connection, home: Path, now: float, days: int) -> list[Day]:
    """The last ``days`` UTC days, today included, oldest first. Only reads."""
    names = [_utc(now - DAY * i) for i in range(days - 1, -1, -1)]
    new = dict.fromkeys(names, 0)
    for s in from_files(home):
        if _utc(s.at) in new:
            new[_utc(s.at)] += 1
    got = {r["day"]: r for r in rows(conn, """
        SELECT date(f.fetched_at, 'unixepoch') AS day, COUNT(*) AS pages, SUM(COALESCE(s.useful_total, 0) = 0) AS barren
        FROM explorer_frontier f LEFT JOIN explorer_sites s ON s.site = f.site
        WHERE f.status = 'fetched' GROUP BY 1""")}
    return [Day(d, got[d]["pages"] if d in got else 0, new[d], got[d]["barren"] if d in got else 0) for d in names]
