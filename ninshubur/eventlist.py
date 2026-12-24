# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""Which stored event each entry of a conference list is, so that a conference that moves stays one record.

A list (one confs.tech file: a year and a topic) gives a name, a date and a city, and no id. An entry is the stored event with
its name, day and city. A new entry is a stored event that moved when the list has the new date *instead of* the old one: the
same name, the same city or address, no longer listed at its old date, and not over yet. A new date in another calendar year
counts as a move only within ``MOVE_MAX``; beyond that it is the next edition. Wherever two events could be meant, nothing
is merged. A stored event keeps its uid when it moves: its pages, its suggestions and what was decided on them hang on that."""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime

from .db import j, rows, uj
from .items import Item, item_uid

DAY = 86400.0
MOVE_MAX = 183 * DAY
LATE = 7 * DAY  # a list is read at least weekly, so a move may be seen this long after the old date


@dataclass
class Stored:
    id: int
    uid: str
    name: str
    city: str
    url: str
    start: float
    end: float
    lists: list[str]  # the lists it stood in when each was last read; empty: it has left them all


def _plain(s: object) -> str:
    return " ".join(str(s or "").casefold().split())


def _address(url: str | None) -> str:
    return (url or "").rstrip("/").casefold()


def _year(ts: float) -> int:
    return datetime.fromtimestamp(ts, UTC).year


def _start(it: Item) -> float:
    return next(d.at for d in it.dates if d.kind == "event_start")


def _stored(conn: sqlite3.Connection, source: str) -> list[Stored]:
    out = []
    for r in rows(conn, "SELECT i.id, i.uid, i.title, i.url, i.attrs, d.at, d.end_at FROM items i JOIN item_dates d ON d.item_id=i.id "
                        "AND d.kind='event_start' WHERE i.source=? AND i.kind='event' ORDER BY i.id", (source,)):
        a = uj(r["attrs"])
        lists = a.get("lists")
        if lists is None:  # stored by a version that kept the topic only
            lists = [f"{_year(r['at'])}/{a['topic']}"] if a.get("topic") else []
        out.append(Stored(r["id"], r["uid"], _plain(r["title"]), _plain(a.get("city")), _address(r["url"]), r["at"],
                          r["end_at"] or r["at"], list(lists)))
    return out


def _may_be(old: Stored, it: Item, listed_in: str, now: float) -> int:
    """2: this list had ``old`` and now has ``it`` instead; 1: ``old`` has left every list it stood in; 0: another event."""
    start, city = _start(it), _plain(it.attrs.get("city"))
    if not (city and city == old.city) and not (it.url and _address(it.url) == old.url):
        return 0
    if start != old.start:
        if old.end + DAY + LATE < now:
            return 0  # it took place
        if _year(start) != _year(old.start) and abs(start - old.start) > MOVE_MAX:
            return 0
    return 2 if listed_in in old.lists else 0 if old.lists else 1


def settle(conn: sqlite3.Connection, source: str, items: list[Item], listed_in: str, now: float, *, moves: bool) -> list[Stored]:
    """Give each entry of the list ``listed_in`` the uid of the event it is, and return the stored events this list had and
    has no more. ``moves=False`` (the answer had a fault) still finds the events that are where they were."""
    stored = _stored(conn, source)
    uids = {r["uid"] for r in rows(conn, "SELECT uid FROM items WHERE source=?", (source,))}
    found: dict[int, Stored] = {}  # position in items -> the stored event
    claimed: set[int] = set()

    def claim(n: int, old: Stored) -> None:
        found[n] = old
        claimed.add(old.id)

    key = [(_plain(it.title), _start(it), _plain(it.attrs.get("city"))) for it in items]
    at_home = {(o.name, o.start, o.city): o for o in reversed(stored)}
    for n, k in enumerate(key):
        if k in at_home:
            claim(n, at_home[k])
    for n, (name, start, city) in enumerate(key):  # the city was added, or is not given any more
        if n not in found:
            old = next((o for o in stored if o.id not in claimed and (o.name, o.start) == (name, start) and not (city and o.city)), None)
            if old:
                claim(n, old)
    if moves:
        guesses: dict[int, Stored] = {}
        for n, it in enumerate(items):
            if n in found or it.taint_severity == "high":
                continue
            rated = [(o, _may_be(o, it, listed_in, now)) for o in stored if o.id not in claimed and o.name == key[n][0]]
            best = [o for o, how in rated if how == max(h for _, h in rated) and how]
            if len(best) == 1:
                guesses[n] = best[0]
        wanted = [o.id for o in guesses.values()]
        for n, old in guesses.items():
            if wanted.count(old.id) == 1:
                claim(n, old)
                if old.start != key[n][1]:
                    _note_move(conn, old, items[n], now)
    given: dict[tuple[str, float, str], str] = {}
    for n, it in enumerate(items):
        if n in found:
            it.uid = found[n].uid
        elif key[n] in given:
            it.uid = given[key[n]]
        else:  # the uid of name and day alone may be another event's: the same day in another city, or one that moved away
            for more in (f"{it.attrs.get('city')}", f"{it.attrs.get('city')}|{it.url}"):
                if it.uid not in uids:
                    break
                it.uid = item_uid(source, f"{it.title}|{int(_start(it))}|{more}")
            uids.add(it.uid)
            given[key[n]] = it.uid
        it.attrs["lists"] = sorted({listed_in, *(found[n].lists if n in found else ())})
    return [o for o in stored if o.id not in claimed and listed_in in o.lists]


def _note_move(conn: sqlite3.Connection, old: Stored, it: Item, now: float) -> None:
    """Keep the dates a move replaces in ``item_changes``."""
    was = {r["kind"]: [r["at"], r["end_at"]] for r in rows(conn, "SELECT kind, at, end_at FROM item_dates WHERE item_id=?", (old.id,))}
    conn.execute("INSERT INTO item_changes(item_id, at, field, old, new) VALUES (?,?,?,?,?)",
                 (old.id, now, "dates", j(was), j({d.kind: [d.at, d.end] for d in it.dates})))


def leave(conn: sqlite3.Connection, gone: list[Stored], listed_in: str, now: float) -> None:
    """A complete reading of ``listed_in`` came without these events. One that stands in no list any more is dated
    (``items.gone_at``), like a job that left its board; it is not known to be cancelled."""
    for o in gone:
        left = [x for x in o.lists if x != listed_in]
        conn.execute("UPDATE items SET attrs=json_set(attrs, '$.lists', json(?)), gone_at=? WHERE id=?",
                     (j(left), None if left else now, o.id))
