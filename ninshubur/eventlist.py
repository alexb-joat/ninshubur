# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""Which stored event each entry of a conference list is, so that a conference that moves stays one record.

A list (one confs.tech file: a year and a topic) gives a name, a date and a city, and no id. An entry is the stored event with
its name, day and city. A new entry is a stored event that moved when the list has the new date *instead of* the old one: the
same name, the same city or address, no longer listed at its old date, not over yet, and at most ``MOVE_MAX`` away; beyond
that it is another edition. Wherever two events could be meant, nothing is merged. Each list's own last word on an event is
kept (``attrs.lists``), so a list that only repeats an old date doesn't move the event back while another gives the new one.
A stored event keeps its uid when it moves, because its crawled pages hang on that."""
from __future__ import annotations

import sqlite3
from collections.abc import Collection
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
    lists: dict[str, str | None]  # what each list that has it said last (:func:`_said`); None: that list came back empty


@dataclass
class Settled:
    gone: list[Stored]  # what the list had and has no more
    stale: set[int]  # ``id()`` of the entries that repeat a date or city the event has left: nothing new to store


def _plain(s: object) -> str:
    return " ".join(str(s or "").casefold().split())


def _address(url: str | None) -> str:
    return (url or "").rstrip("/").casefold()


def _said(start: float, city: str) -> str:
    return f"{datetime.fromtimestamp(start, UTC).date().isoformat()} {city}".rstrip()


def _start(it: Item) -> float:
    return next(d.at for d in it.dates if d.kind == "event_start")


def _stored(conn: sqlite3.Connection, source: str) -> list[Stored]:
    out = []
    for r in rows(conn, "SELECT i.id, i.uid, i.title, i.url, i.attrs, d.at, d.end_at FROM items i JOIN item_dates d ON d.item_id=i.id "
                        "AND d.kind='event_start' WHERE i.source=? AND i.kind='event' ORDER BY i.id", (source,)):
        a = uj(r["attrs"])
        lists, city = a.get("lists"), _plain(a.get("city"))
        if not isinstance(lists, dict):  # stored by a version that kept the topic of the list read last, and no other
            lists = {f"{datetime.fromtimestamp(r['at'], UTC).year}/{a['topic']}": _said(r["at"], city)} if a.get("topic") else {}
        out.append(Stored(r["id"], r["uid"], _plain(r["title"]), city, _address(r["url"]), r["at"], r["end_at"] or r["at"], lists))
    return out


def _same_place(old: Stored, it: Item) -> bool:
    city = _plain(it.attrs.get("city"))
    return bool(city and city == old.city) or bool(it.url and _address(it.url) == old.url)


def _may_be(old: Stored, it: Item, listed_in: str, now: float) -> int:
    """2: this list had ``old`` and now has ``it`` instead; 1: no list has ``old`` any more; 0: another event."""
    if not _same_place(old, it):
        return 0
    if _start(it) != old.start and (old.end + DAY + LATE < now or abs(_start(it) - old.start) > MOVE_MAX):
        return 0  # it took place, or this is another edition
    return 2 if listed_in in old.lists else 0 if any(old.lists.values()) else 1


def settle(conn: sqlite3.Connection, source: str, items: list[Item], listed_in: str, now: float, *,
           unread: Collection[str] | None = ()) -> Settled:
    """Give each entry of the list ``listed_in`` the uid of the event it is. ``unread``: the names in rows that could not be
    read. An event of such a name may still be listed at its old date, so none of them moves; None: nothing moves."""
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
    stale: set[int] = set()
    for n, it in enumerate(items):  # a list that says again what it said before another one had the event moved
        if n not in found:
            said = _said(*key[n][1:])
            again = [o for o in stored if o.id not in claimed and o.name == key[n][0] and o.lists.get(listed_in) == said]
            if again:
                old = next((o for o in again if _same_place(o, it)), again[0])
                claim(n, old)
                if any(k != listed_in and v == _said(old.start, old.city) for k, v in old.lists.items()):
                    stale.add(id(it))
                elif old.start != key[n][1]:  # no list gives the later date any more: this one decides
                    _note_move(conn, old, it, now)
    if unread is not None:
        kept = {_plain(name) for name in unread} | {key[n][0] for n, it in enumerate(items) if it.taint_severity == "high"}
        guesses: dict[int, Stored] = {}
        for n, it in enumerate(items):
            if n in found or key[n][0] in kept:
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
        it.attrs["lists"] = {**(found[n].lists if n in found else {}), listed_in: _said(*key[n][1:])}
    return Settled([o for o in stored if o.id not in claimed and listed_in in o.lists], stale)


def _note_move(conn: sqlite3.Connection, old: Stored, it: Item, now: float) -> None:
    """Keep the dates a move replaces in ``item_changes``."""
    was = {r["kind"]: [r["at"], r["end_at"]] for r in rows(conn, "SELECT kind, at, end_at FROM item_dates WHERE item_id=?", (old.id,))}
    conn.execute("INSERT INTO item_changes(item_id, at, field, old, new) VALUES (?,?,?,?,?)",
                 (old.id, now, "dates", j(was), j({d.kind: [d.at, d.end] for d in it.dates})))


def leave(conn: sqlite3.Connection, gone: list[Stored], listed_in: str, now: float, *, empty: bool) -> None:
    """A complete reading of ``listed_in`` came without these events. One that stands in no list any more is dated
    (``items.gone_at``), like a job that left its board; it is not known to be cancelled. An ``empty`` list may be a fault of
    the site and dates nothing, but an event only it had can then be found again in another list, at its new date."""
    for o in gone:
        left = {k: v for k, v in o.lists.items() if k != listed_in} | ({listed_in: None} if empty else {})
        conn.execute("UPDATE items SET attrs=json_set(attrs, '$.lists', json(?)), gone_at=? WHERE id=?",
                     (j(left), None if left else now, o.id))
        if not empty and _said(o.start, o.city) not in left.values():
            # Its date came from this list alone. The others may have been read before it went, and an unchanged file is not read
            # again: mark them as unread, and their next regular visit reads them (``fetch_state.read_by``; the adapter's keys).
            for k in left:
                conn.execute("UPDATE fetch_state SET read_by=NULL WHERE key=?", ("confs_tech:" + k.replace("/", ":"),))
