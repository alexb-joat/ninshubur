# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""The part of ``forget person`` that covers orders: their rows, the older values of those rows, the explorer's hand-off
lines and the order sheets and item lists under ``feeds/`` in the data folder.

A row where a field IS the person (the rule the command deletes a person record by) is deleted. Where the name only stands
inside a longer text ("Recital by ..."), the name is replaced with ``[removed]`` and the row stays. A value that is only
close to the name (another surname joined on, "Jr", a middle name) is left as it is and listed.

A name of one word ("Paris") is a city or a month as often as a person, so for it nothing here is changed: the rows that hold
exactly that word are only listed."""
from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import re
import sqlite3
import tempfile
import unicodedata
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .db import j, rows, uj
from .items import item_uid
from .person_forms import differ, likeness, without_address

REMOVED = "[removed]"
_SHEET = ["row", "look here"]
_ITEMS = ["source", "kind", "title", "url"]
_NOT_A_NAME = re.compile(r"[;|/&:!?()\[\]\d]")
_PARTICLES = frozenset("van von de da del der den la le di du bin al ibn".split())


class Person:
    """Whether a value is the person, only mentions them, or is somebody else."""

    def __init__(self, query: str, names: list[str]):
        from .erase import person_norm
        self.norm, self.query = person_norm, query
        self.names = sorted({query, *names})
        self.full = {w for n in self.names if (w := person_norm(n))}
        self.bare = {w for n in self.names if (w := person_norm(without_address(n)))}
        # a mention needs two words: one word alone ("Paris") is in too many texts that are about somebody else
        # each as one character per accented letter and as letter and accent: a row may store either, whichever was typed
        longer = sorted({unicodedata.normalize(form, n.strip()) for n in self.names if " " in person_norm(n)
                         for form in ("NFC", "NFD")} | {n.strip() for n in self.names if " " in person_norm(n)}, key=len, reverse=True)
        self.rx = re.compile(r"(?<!\w)(?<!\w[-'’])(?:" + "|".join(map(re.escape, longer)) + r")(?![-'’]?\w)"
                             r"(?![\u0300-\u036f])"     # one more accent mark after the last letter: another name
                             r"(?!,?\s+(?:jr|snr|sr|ii|iii|iv)\b)", re.I) if longer else None

    def is_them(self, value: str) -> bool:
        if self.norm(value) in self.full:
            return True
        bare = self.norm(without_address(value))
        return bool(bare) and bare in self.bare and not differ(self.query, value)

    def close(self, value: str) -> bool:
        """Written like a name, and like theirs, but not theirs: may be another person."""
        words = value.split()
        return (not self.is_them(value) and 0 < len(words) <= 5 and not _NOT_A_NAME.search(value)
                and all(w[:1].isupper() or w.casefold() in _PARTICLES for w in words) and likeness(self.query, value))

    def scrub(self, value: str) -> str:
        if self.is_them(value):
            return REMOVED
        if self.rx is None or self.close(value):
            return value
        return self.rx.sub(REMOVED, value)

    def scrub_all(self, value: Any) -> Any:
        if isinstance(value, str):
            return self.scrub(value)
        if isinstance(value, list):
            return [self.scrub_all(v) for v in value]
        if isinstance(value, dict):
            return {k: self.scrub_all(v) for k, v in value.items()}
        return value

    def names_in(self, value: Any) -> bool:
        return self.scrub_all(value) != value

    def one_word(self) -> bool:
        return not any(" " in w for w in self.full)

    def matched(self, fields: dict, title: str) -> list[tuple[str, str]]:
        """What in a row holds the name: the fields, and the title."""
        found = [(str(k), str(v)) for k, v in fields.items() if self.scrub_all(v) != v]
        if self.scrub(title) != title:
            found.append(("title", title))
        return found

    def about(self, fields: dict) -> bool:
        """A field is the person (a list: all of it), so the row is a record about them."""
        for v in fields.values():
            many = v if isinstance(v, list) else [v]
            if many and all(isinstance(x, str) and self.is_them(x) for x in many):
                return True
        return False


@dataclass
class OrderPlan:
    drop: dict[int, str] = field(default_factory=dict)          # item id -> order id
    edit: dict[int, tuple] = field(default_factory=dict)        # item id -> (order id, title, attrs)
    changes: list[int] = field(default_factory=list)            # item_changes ids
    dropped_uids: set[str] = field(default_factory=set)
    dropped_addresses: set[tuple[str, str]] = field(default_factory=set)   # (title, url) as an item list shows them
    close: set[str] = field(default_factory=set)
    files: dict[Path, tuple] = field(default_factory=dict)      # path -> (size read, new text, ends of lines, lines touched)
    unread: list[str] = field(default_factory=list)             # files that could not be checked
    per_order: dict[str, Counter] = field(default_factory=dict)
    one_word: bool = False                                      # list only: nothing of orders is changed
    shown: list[tuple] = field(default_factory=list)            # (order id, what happens, title, [(field, value)])

    def count(self, order: str, what: str) -> None:
        self.per_order.setdefault(order, Counter())[what] += 1


def plan(conn: sqlite3.Connection, person: Person, home: Path | None) -> OrderPlan:
    """What there is to do. Reads only."""
    p = OrderPlan(one_word=person.one_word())
    orders: dict[int, str] = {}
    for it in rows(conn, "SELECT id, uid, title, url, attrs FROM items WHERE source='explorer' AND kind='discovery' ORDER BY id"):
        attrs = uj(it["attrs"], {})
        order = str(attrs.get("order") or "?")
        orders[it["id"]] = order
        fields = attrs.get("fields") if isinstance(attrs.get("fields"), dict) else {}
        p.close |= {v for v in fields.values() if isinstance(v, str) and person.close(v)}
        matched = person.matched(fields, it["title"])
        if matched and p.one_word:
            p.shown.append((order, "left", it["title"], matched))
            continue
        if person.about(fields) or person.is_them(it["title"]):
            p.shown.append((order, "delete", it["title"], matched))
            p.drop[it["id"]] = order
            p.dropped_uids.add(it["uid"])
            p.dropped_addresses.add((it["title"], it["url"] or ""))
            p.count(order, "deleted")
        elif (new := person.scrub_all(fields)) != fields or person.scrub(it["title"]) != it["title"]:
            p.shown.append((order, "replace the name", it["title"], matched))
            p.edit[it["id"]] = (order, person.scrub(it["title"]), {**attrs, "fields": new} if fields else attrs)
            p.count(order, "edited")
    titles = {r["id"]: r["title"] for r in rows(conn, "SELECT id, title FROM items WHERE source='explorer'")}
    for c in rows(conn, "SELECT id, item_id, old, new FROM item_changes ORDER BY id"):
        if (order := orders.get(c["item_id"])) is None:
            continue
        if c["item_id"] in p.drop:      # every older value of a deleted row goes with it
            p.changes.append(c["id"])
            continue
        if named := [str(v) for v in (c["old"], c["new"]) if v is not None and person.names_in(uj(v, v))]:
            p.shown.append((order, "left" if p.one_word else "remove an older value of", titles[c["item_id"]],
                            [("older value", str(uj(v, v))) for v in named]))
            if p.one_word:
                continue
            p.changes.append(c["id"])
            p.count(order, "older")
    if home is not None and not p.one_word:
        _plan_lines(p, person, Path(home))
        _plan_tables(p, person, Path(home))
    return p


def _read(p: OrderPlan, path: Path) -> bytes | None:
    try:
        if path.is_symlink() or not path.is_file():
            raise OSError("not a regular file")
        return path.read_bytes()
    except OSError:
        p.unread.append(str(path))
        return None


def _plan_lines(p: OrderPlan, person: Person, home: Path) -> None:
    folder = home / "explorer" / "out"
    for path in sorted(folder.glob("*.jsonl")) if folder.is_dir() else []:
        if (raw := _read(p, path)) is None:
            continue
        out, ends, touched, at, new_at = [], {0: 0}, 0, 0, 0
        for line in raw.splitlines(keepends=True):
            try:
                r = json.loads(line)
            except (ValueError, RecursionError):
                r = None
            new = line
            if isinstance(r, dict) and isinstance(r.get("fields"), dict):
                if person.about(r["fields"]) or item_uid("explorer", str(r.get("id"))) in p.dropped_uids:
                    new = b""
                elif (fields := person.scrub_all(r["fields"])) != r["fields"]:
                    new = (json.dumps({**r, "fields": fields}, ensure_ascii=False) + "\n").encode()
            touched += new != line
            out.append(new)
            at, new_at = at + len(line), new_at + len(new)
            ends[at] = new_at
        if touched:
            p.files[path] = (len(raw), b"".join(out), ends, touched)


def _plan_tables(p: OrderPlan, person: Person, home: Path) -> None:
    folder = home / "feeds"
    for path in sorted(folder.rglob("*.csv")) if folder.is_dir() else []:
        if (raw := _read(p, path)) is None:
            continue
        try:
            table = list(csv.reader(io.StringIO(raw.decode("utf-8-sig"), newline="")))
        except (UnicodeDecodeError, csv.Error):
            p.unread.append(str(path))
            continue
        head = [c.strip() for c in table[0]] if table else []
        sheet = head[:2] == _SHEET
        if not sheet and head[:4] != _ITEMS:
            continue
        out, touched = [table[0]], 0
        for line in table[1:]:
            if not sheet and line[:2] != ["explorer", "discovery"]:
                out.append(line)
                continue
            if sheet:
                gone = any(person.is_them(c) for c in line[2:])
            else:
                gone = len(line) > 3 and (person.is_them(line[2]) or (line[2], line[3]) in p.dropped_addresses)
            new = None if gone else [person.scrub(c) for c in line]
            touched += new != line
            if new is not None:
                out.append(new)
        if touched:
            buf = io.StringIO()
            csv.writer(buf, lineterminator="\r\n").writerows(out)
            text = ("﻿" if raw.startswith(b"\xef\xbb\xbf") else "") + buf.getvalue()
            p.files[path] = (len(raw), text.encode("utf-8"), None, touched)


def apply_rows(conn: sqlite3.Connection, p: OrderPlan) -> dict[str, int]:
    """The database part. The caller holds the transaction."""
    for i in p.changes:
        conn.execute("DELETE FROM item_changes WHERE id=?", (i,))
    for i in p.drop:
        for table in ("item_dates", "item_changes", "item_entities", "embeddings", "signals"):
            conn.execute(f"DELETE FROM {table} WHERE item_id=?", (i,))  # noqa: S608 — table names are constants
        conn.execute("DELETE FROM items WHERE id=?", (i,))
    for i, (_, title, attrs) in p.edit.items():
        text = j(attrs)
        conn.execute("UPDATE items SET title=?, attrs=?, attrs_hash=? WHERE id=?",
                     (title, text, hashlib.sha256(text.encode()).hexdigest()[:16], i))
    return {"order_rows": len(p.drop), "order_edits": len(p.edit), "order_changes": len(p.changes)}


def apply_files(conn: sqlite3.Connection, p: OrderPlan) -> dict[str, int]:
    """Rewrite the hand-off files and tables, after the database part is committed. A file that grew since it was read, or
    can't be written, goes on ``p.unread``."""
    done = 0
    for path, (size, data, ends, touched) in p.files.items():
        tmp = None
        try:
            fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".forget-", suffix=".tmp")
            with os.fdopen(fd, "wb") as f:
                f.write(data)
            if path.stat().st_size != size:
                raise OSError("changed while forget ran")
            os.replace(tmp, path)
        except OSError:
            p.unread.append(str(path))
            if tmp:
                Path(tmp).unlink(missing_ok=True)
            continue
        done += touched
        if ends is not None:
            _move_offset(conn, path, data, ends)
    return {"order_file_lines": done}


def _move_offset(conn: sqlite3.Connection, path: Path, data: bytes, ends: dict[int, int]) -> None:
    """Main remembers how far it has read each hand-off file: keep that at the same line."""
    from .explorer.handoff import MAX_LINE, first_line_print
    if not rows(conn, "SELECT 1 FROM sqlite_master WHERE name='explorer_inbox'"):
        return
    for r in rows(conn, "SELECT offset FROM explorer_inbox WHERE file=?", (path.name,)):
        conn.execute("UPDATE explorer_inbox SET offset=?, head=? WHERE file=?",
                     (ends.get(int(r["offset"]), 0), first_line_print(data[:MAX_LINE + 1]), path.name))
    if conn.in_transaction:
        conn.commit()
