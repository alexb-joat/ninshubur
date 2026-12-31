# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""Results as a feed: one Atom file (RFC 4287) and one JSON-lines file for each profile's suggestions and each order's
records, under ``<home>/feeds``. Files only: nothing is served or sent.

An entry's id is made from what the store itself calls the thing (a suggestion's fingerprint, a record's uid), so it stays
across runs, upgrades and reading a page again. Its date of change moves only when something the entry shows changes; what
was shown last is kept as a hash in the table ``feed_entries``. A file is rewritten only when its bytes would differ.

What is not in a file: held, dismissed, done, expired and redacted suggestions, records a detector flagged, rows the
order's words leave out, anything that names someone on the forgotten list, and the digest's lists of people. A reader that
already took an entry keeps its own copy: a file cannot take it back.

Every word comes from a stranger's page: control, format and other unseen characters are taken out, the XML writer
escapes the rest, content is plain text and only a web address becomes a link.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import sys
import unicodedata
import uuid
import xml.etree.ElementTree as ET
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit, urlunsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from . import money, orders
from .db import one, rows, uj
from .erase import Forgotten
from .explorer.handoff import _same_link
from .logs import write_private

VERSION = 1
MAX_ENTRIES = 100
TITLE_CHARS, VALUE_CHARS, LIST_ITEMS, URL_CHARS = 300, 500, 20, 2000
#: The fields of one JSON line, in this order (docs/USAGE.md, 5). Adding one keeps ``version``; changing or removing one raises it.
FIELDS = ("version", "id", "type", "feed", "kind", "title", "source", "link", "due", "published", "first_seen", "updated",
          "fields")
_NS = uuid.uuid5(uuid.NAMESPACE_URL, "https://github.com/alexb-joat/ninshubur#feed")
#: Characters that draw nothing and are in none of the categories below: joiners and fillers, and the blank braille cell.
_BLANK = frozenset("͏ᅟᅠ឴឵᠋᠌᠍᠏ㅤﾠ⠀")


def plain(value: Any, limit: int = VALUE_CHARS) -> str:
    """One line of visible text: no control, format, private, unassigned or blank characters, whitespace collapsed."""
    out = []
    for ch in str(value):
        cat = unicodedata.category(ch)
        if ch.isspace() or cat in ("Zl", "Zp"):
            out.append(" ")
        elif cat[0] != "C" and ch not in _BLANK and not ("︀" <= ch <= "️" or "\U000e0100" <= ch <= "\U000e01ef"):
            out.append(ch)
    text = " ".join("".join(out).split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def safe_link(url: Any) -> str | None:
    """``url`` as an ASCII http or https address, or None: no other scheme, no user name or password in it."""
    if not isinstance(url, str) or not url or len(url) > URL_CHARS:
        return None
    try:
        u = urlsplit(url.strip())
        if u.scheme.lower() not in ("http", "https") or "@" in u.netloc or not u.hostname:
            return None
        _ = u.port   # one that is no number raises
        host = u.netloc if u.netloc.isascii() else u.netloc.encode("idna").decode("ascii")
        if any(c.isspace() or c in "<>\"'\\`{}|^%" or not c.isprintable() for c in host):
            return None
        keep = "!#$%&()*+,/:;=?@[]-._~'"
        return urlunsplit((u.scheme.lower(), host, quote(u.path, safe=keep), quote(u.query, safe=keep), quote(u.fragment, safe=keep)))
    except (ValueError, UnicodeError):
        return None


def _value(v: Any) -> Any:
    """A record's value for a feed: text, a list of texts or None."""
    if v is None:
        return None
    if isinstance(v, list):
        return [plain(x) for x in v[:LIST_ITEMS]]
    return plain(money.text(v) if isinstance(v, dict) else v)


def _rfc3339(ts: float) -> str:
    return datetime.fromtimestamp(ts, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _day(ts: float | None, tz: ZoneInfo) -> str | None:
    """A day the source gave, as the digest says it (``export.stored_day``)."""
    from .export import stored_day
    return stored_day(ts, tz) or None if ts is not None else None


def _entry(key: str, kind: str, title: Any, source: Any, link: Any, first_seen: float, *, due: str | None = None,
           published: str | None = None, fields: dict | None = None) -> dict:
    link = safe_link(link)
    return {"id": entry_id(key), "kind": kind, "title": plain(title, TITLE_CHARS) or link or "(no title)",
            "source": plain(source, TITLE_CHARS), "link": link, "due": due, "published": published, "seen": first_seen,
            "fields": fields or {}}


def entry_id(key: str) -> str:
    return f"urn:uuid:{uuid.uuid5(_NS, key)}"


# -- what forget takes out ------------------------------------------------------------------------------
# A row of ``feed_entries`` stays when its entry leaves, but not when forget removes it: the id is made from the thing's
# key, so whoever guesses the key could confirm that the entry was there.
def keys_of(conn: sqlite3.Connection, item_ids: list[int], suggestion_ids: list[int]) -> set[str]:
    """The entry ids of these records and suggestions. Ask before they are deleted or redacted."""
    out = set()
    for i in item_ids:
        out |= {entry_id(f"record:{r['uid']}") for r in rows(conn, "SELECT uid FROM items WHERE id=?", (i,))}
    for i in suggestion_ids:
        out |= {entry_id(f"suggestion:{r['fingerprint']}") for r in rows(conn, "SELECT fingerprint FROM suggestions WHERE id=?", (i,))}
    return out


def named_keys(conn: sqlite3.Connection, forgotten: Forgotten) -> set[str]:
    """The entry ids of the order records left in the store that name someone on the forgotten list."""
    out = set()
    for r in rows(conn, "SELECT uid, title, url, attrs FROM items WHERE source='explorer' AND kind='discovery'"):
        a = uj(r["attrs"], {})
        said = [r["title"], r["url"], a.get("site"), a.get("page"), *(a.get("fields") or {}).values()]
        if forgotten.names_in(*(str(v) for v in said if v is not None), joined=True):
            out.add(entry_id(f"record:{r['uid']}"))
    return out


def drop_rows(conn: sqlite3.Connection, ids: set[str]) -> None:
    conn.executemany("DELETE FROM feed_entries WHERE id=?", [(i,) for i in ids])


# -- what goes in ---------------------------------------------------------------------------------------
def suggestion_entries(conn: sqlite3.Connection, profile: str, tz: ZoneInfo) -> list[dict]:
    """The profile's live suggestions (new or accepted, not held). Of several occasions of one thing only the newest
    counts, so one that was dismissed does not leave an older one in its place."""
    from .export import calendar_day
    newest: dict[tuple, dict] = {}
    for r in rows(conn, "SELECT * FROM suggestions WHERE profile=? AND status<>'redacted' ORDER BY id", (profile,)):
        newest[r["kind"], r["entity_keys"]] = r
    out = []
    for r in newest.values():
        if r["status"] not in ("new", "accepted") or r["held_reason"]:
            continue
        evidence = uj(r["evidence"], [])
        ev = evidence[0] if evidence else {}
        ids = [i for i in uj(r["item_ids"], []) if isinstance(i, int)]
        published = one(conn, f"SELECT MAX(published_at) AS at FROM items WHERE id IN ({','.join('?' * len(ids))})",  # noqa: S608 — fragments are code constants and '?' lists; values go as parameters
                        ids)["at"] if ids else None
        out.append(_entry(f"suggestion:{r['fingerprint']}", r["kind"], r["title"], ev.get("source", ""), ev.get("url"), r["created_at"],
                          due=calendar_day(r["deadline"]) or None if r["deadline"] else None, published=_day(published, tz)))
    return out


def order_entries(conn: sqlite3.Connection, order, now: float, tz: ZoneInfo) -> list[dict]:
    """The rows of the order's table, one entry for each thing. The store knows a record by its required values, so a new
    value of one is a new row beside the old: two rows of one name from one page are taken for one thing when the older was
    not read again once the newer appeared. It keeps the older one's id and shows the newer one. Not when the two have other
    addresses of their own, and not when a date of the older was over by then: a past occasion followed by the next one of
    the same name is two things. A list's row joined into its page's row hands its id and first day on."""
    from .results import order_table
    table = order_table(conn, order, now)
    shown = {r["id"]: r for r in table["rows"]}
    every = {**shown, **{r["id"]: r for r in table.get("left_out_by_words", {}).get("rows", [])}}
    stored = {r["id"]: r for r in rows(conn, """SELECT id, uid, title, attrs, published_at, first_seen_at, last_seen_at FROM items
                                                WHERE source='explorer' AND kind='discovery' AND json_extract(attrs, '$.order')=?""",
                                       (order.id,))}
    dated = [n for n, s in order.fields.items() if s.get("type") in ("date", "datetime")]
    paths = (order.how.get("structured") or {}).get("map") or {}
    every_url = [n for n, s in order.fields.items() if s.get("type") == "url"]  # the thing's own address: what the map reads from url, else all
    links = [n for n in every_url if paths.get(n) == "url"] or every_url

    def address(it: dict) -> list:
        return [_same_link(every[it["id"]]["fields"].get(n)) for n in links]
    things: dict[tuple, list[list[dict]]] = {}   # (page, title) -> chains of one thing, oldest row first
    for it in sorted((stored[i] for i in every if i in stored), key=lambda it: (it["first_seen_at"], it["id"])):
        chains = things.setdefault((uj(it["attrs"]).get("page"), it["title"] or it["uid"]), [])
        since = _rfc3339(it["first_seen_at"])[:10]
        before = [c for c in chains if it["first_seen_at"] - c[-1]["last_seen_at"] > SAME_READING_S and address(c[-1]) == address(it)
                  and not any(str(every[c[-1]["id"]]["fields"].get(n) or since)[:10] < since for n in dated)]
        if len(before) == 1:
            before[0].append(it)
        else:
            chains.append([it])
    out = []
    for chain in (c for group in things.values() for c in group):
        head = chain[-1]
        if head["id"] not in shown:
            continue
        row = shown[head["id"]]
        fields = {n: _value(v) for n, v in row["fields"].items()}
        url = next((safe_link(row["fields"].get(n)) for n, s in order.fields.items()
                    if s.get("type") == "url" and safe_link(row["fields"].get(n))), None)
        first = min([chain[0], *(stored[i] for i in row.get("joined", []) if i in stored)], key=lambda r: (r["first_seen_at"], r["id"]))
        out.append(_entry(f"record:{first['uid']}", order.id, head["title"] or next((v for v in fields.values() if v), ""),
                          row["source"], url or uj(head["attrs"]).get("page"), first["first_seen_at"],
                          published=_day(head["published_at"], tz), fields=fields))
    return out


#: Two rows first and last seen closer than this may come from one reading of a page, so they stay two things.
SAME_READING_S = 600.0


# -- the files ------------------------------------------------------------------------------------------
def _content(e: dict) -> str:
    lines = [f"Source: {e['source']}"]
    if e["link"]:
        lines.append(f"Link: {e['link']}")
    if e["due"]:
        lines.append(f"Due: {e['due']}")
    lines.append(f"Published by the source: {e['published']}" if e["published"] else "The source gives no publication date.")
    lines.append(f"First seen by Ninshubur: {_rfc3339(e['seen'])[:10]}")
    for name, v in e["fields"].items():
        if v is not None:
            lines.append(f"{plain(name)}: {' | '.join(v) if isinstance(v, list) else v}")
    return "\n".join(lines)


def _xml(name: str, title: str, feed_id: str, updated: float, entries: list[dict]) -> str:
    feed = ET.Element("feed", xmlns="http://www.w3.org/2005/Atom")

    def add(parent: ET.Element, tag: str, text: str | None = None, **attrs: str) -> ET.Element:
        e = ET.SubElement(parent, tag, attrs)
        e.text = text
        return e
    add(feed, "id", feed_id)
    add(feed, "title", title)
    add(feed, "updated", _rfc3339(updated))
    add(add(feed, "author"), "name", "Ninshubur")
    add(feed, "link", rel="self", type="application/atom+xml", href=quote(f"{name}.atom"))
    for x in entries:
        e = add(feed, "entry")
        add(e, "id", x["id"])
        add(e, "title", x["title"])
        add(e, "updated", _rfc3339(x["updated"]))
        add(e, "published", _rfc3339(x["seen"]))
        if x["link"]:
            add(e, "link", rel="alternate", href=x["link"])
        add(e, "content", _content(x), type="text")
    ET.indent(feed)
    return '<?xml version="1.0" encoding="utf-8"?>\n' + ET.tostring(feed, encoding="unicode") + "\n"


def _line(e: dict, name: str, kind: str) -> str:
    d = {"version": VERSION, "type": kind, "feed": name, "first_seen": _rfc3339(e["seen"]), **e, "updated": _rfc3339(e["updated"])}
    return json.dumps({k: d[k] for k in FIELDS}, ensure_ascii=True) + "\n"


def _stamp(conn: sqlite3.Connection, feed: str, key: str, value: Any, first: float, now: float) -> float:
    """When what ``key`` shows last changed: ``first`` for one not seen before, ``now`` when it differs from last time."""
    digest = hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()
    old = one(conn, "SELECT hash, updated FROM feed_entries WHERE feed=? AND id=?", (feed, key))
    if old and old["hash"] == digest:
        return old["updated"]
    updated = now if old else first
    conn.execute("INSERT OR REPLACE INTO feed_entries(feed, id, hash, updated) VALUES (?,?,?,?)", (feed, key, digest, updated))
    return updated


def _named(forgotten: Forgotten, entries: list[dict]) -> set[str]:
    """The ids of the entries no feed hands out, because they mention someone on the forgotten list."""
    return {e["id"] for e in entries if forgotten.names_in(e["title"], e["source"], e["link"] or "", _content(e), joined=True)}


def handed(conn: sqlite3.Connection, home: Path, profiles: list[str], *, now: float, tz: ZoneInfo) -> dict[str, list[dict]]:
    """Feed name -> the entries it would hand out now: the feeds of ``export feed``, and those of profiles gone since whose
    files are still there. Reads only."""
    there = {p.stem[len("results-"):] for p in (Path(home) / "feeds").glob("results-*.*") if p.suffix in (".atom", ".jsonl")}
    feeds = {f"results-{p}": suggestion_entries(conn, p, tz) for p in sorted({*profiles, *there})}
    feeds |= {f"order-{o.id}": order_entries(conn, o, now, tz) for o in orders.load_all(home)[0]}
    forgotten = Forgotten(conn)
    out = {}
    for name, entries in feeds.items():
        gone = _named(forgotten, entries)
        out[name] = [e for e in entries if e["id"] not in gone]
    return out


def _write(conn: sqlite3.Connection, home: Path, name: str, title: str, kind: str, entries: list[dict], now: float) -> tuple[Path, Path]:
    forgotten = Forgotten(conn)
    named = _named(forgotten, entries)
    drop_rows(conn, named)
    entries = [e for e in entries if e["id"] not in named]
    for e in entries:
        e["updated"] = _stamp(conn, name, e["id"], [e[k] for k in ("title", "source", "link", "due", "published", "fields")],
                              e["seen"], now)
    held = {r["id"] for r in rows(conn, "SELECT id FROM feed_entries WHERE feed=? AND id<>''", (name,))}
    # one that left keeps its row with no hash, so it is dated anew when it comes back: its date of change never goes back
    conn.executemany("UPDATE feed_entries SET hash='' WHERE feed=? AND id=?", [(name, i) for i in held - {e["id"] for e in entries}])
    entries = sorted(entries, key=lambda e: (-e["updated"], -e["seen"], e["id"]))[:MAX_ENTRIES]
    updated = _stamp(conn, name, "", [[e["id"], e["updated"]] for e in entries], now, now)
    # an id of this data folder's own, so that two folders' feeds stay two in one reader
    conn.execute("INSERT OR IGNORE INTO meta(key, value) VALUES ('feed_uuid', ?)", (str(uuid.uuid4()),))
    own = uuid.UUID(one(conn, "SELECT value FROM meta WHERE key='feed_uuid'")["value"])
    conn.commit()
    texts = (_xml(name, title, f"urn:uuid:{uuid.uuid5(own, name)}", updated, entries), "".join(_line(e, name, kind) for e in entries))
    paths = (Path(home) / "feeds" / f"{name}.atom", Path(home) / "feeds" / f"{name}.jsonl")
    for path, text in zip(paths, texts, strict=True):
        if not path.is_file() or path.read_bytes() != text.encode("utf-8"):
            write_private(path, text, newline="")
    return paths


def write_profile(conn: sqlite3.Connection, home: Path, profile: str, *, now: float, tz: ZoneInfo) -> tuple[Path, Path]:
    return _write(conn, home, f"results-{profile}", f"Ninshubur: {plain(profile)}", "suggestion",
                  suggestion_entries(conn, profile, tz), now)


def write_order(conn: sqlite3.Connection, home: Path, order_id: str, *, now: float, tz: ZoneInfo) -> tuple[Path, Path]:
    """Raises ``orders.OrderError`` for an order that can't be read."""
    order = orders.load(home, order_id)
    return _write(conn, home, f"order-{order.id}", f"Ninshubur: {plain(order.title)}", "order_record",
                  order_entries(conn, order, now, tz), now)


def zone(cfg) -> ZoneInfo:
    """The configured time zone, UTC when it can't be found."""
    try:
        return ZoneInfo(str(cfg.get("timezone", default="UTC")))
    except (ZoneInfoNotFoundError, ValueError):
        return ZoneInfo("UTC")


class FeedSink:
    """Keeps the feeds that are there up to date: after a run, a decision and ``forget``. It makes none by itself; ``export
    feed`` does that."""
    name = "feed"

    def __init__(self, conn: sqlite3.Connection, home: Path, tz: ZoneInfo, now):
        self.conn, self.home, self.tz, self.now = conn, Path(home), tz, now

    def write_all(self) -> None:
        there = {p.stem for suffix in ("atom", "jsonl") for p in (self.home / "feeds").glob(f"*.{suffix}")}
        for name in sorted(there):
            try:
                self._rewrite(name)
            except OSError as e:   # one feed that can't be written stops neither a run nor the others
                print(f"feed {name} not written ({e.strerror or e}): it may still show what you removed; put that right, then "
                      "`ninshubur export feed`", file=sys.stderr)

    def _rewrite(self, name: str) -> None:
        if name.startswith("results-"):
            write_profile(self.conn, self.home, name[len("results-"):], now=self.now(), tz=self.tz)
        elif name.startswith("order-"):
            order_id = name[len("order-"):]
            try:
                write_order(self.conn, self.home, order_id, now=self.now(), tz=self.tz)
            except orders.OrderError:   # the order is gone or broken: nothing of it stays behind in the feed
                _write(self.conn, self.home, name, f"Ninshubur: {plain(order_id)}", "order_record", [], self.now())

    def push(self, suggestion: dict, event: str) -> None:
        self.write_all()
