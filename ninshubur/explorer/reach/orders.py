# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""Reach for orders: the URLs and search terms a running order brings, and the one way they go in.

An order names where to look; it admits nothing. Its sites go to the frontier as candidates through ``Frontier.offer``, the same
door reach candidates and links use (``explore queue``), so the gate's checks (URL form, denied hosts, traps, a site already
stopped) and the trial ladder apply as they do for any URL: a site the explorer has not seen starts on the ladder's first rung,
one page a day until its first clean page, and is never admitted by an order. The frontier row carries the order's id.

``plan`` says what ``queue`` would do and writes nothing: it asks a copy of the explorer's database in memory, so no file is
created or changed.
"""
from __future__ import annotations

import re
import sqlite3
import tempfile
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from ... import money
from ...db import connect_readonly
from ...orders import Order
from ...policy import Policy
from ...schemas import ORDER_LIMITS, parse_when, written_day
from .. import store
from ..frontier import Frontier, Limits, Offer

KIND = "order"
MAX_REASON = 200


def urls_of(order: Order) -> list[str]:
    """The URL the order names for each of its sites: a URL as written, a host as its front page over https. No repeats."""
    out: list[str] = []
    for s in order.where["sites"]:
        u = s if "://" in s else f"https://{s}/"
        if u not in out:
            out.append(u)
    return out


@dataclass
class Plan:
    """What offering the order's URLs gives, one verdict each (the frontier's, with its code when a URL is not queued)."""
    offers: list[Offer] = field(default_factory=list)

    @property
    def queued(self) -> list[Offer]:
        return [o for o in self.offers if o.queued]

    @property
    def sites(self) -> list[str]:
        return sorted({o.site for o in self.queued})

    @property
    def not_queued(self) -> list[Offer]:
        return [o for o in self.offers if not o.queued]


def _readonly_copy(home: Path) -> sqlite3.Connection:
    """The explorer's database as it is now, in memory (empty when there is none). The file is opened read-only and not created."""
    mem = sqlite3.connect(":memory:")
    mem.row_factory = sqlite3.Row
    try:
        src = connect_readonly(path=home / "explorer" / store.DB_NAME)
    except (FileNotFoundError, OSError, sqlite3.Error):
        return mem
    try:
        src.backup(mem)
    except sqlite3.Error:
        pass
    finally:
        src.close()
    return mem


def plan(order: Order, home: Path, policy: Policy, now: float) -> Plan:
    """What ``queue`` would do for ``order`` now, by asking a dry-run frontier on a copy of the explorer's database in memory."""
    mem = _readonly_copy(home)
    try:
        with tempfile.TemporaryDirectory(prefix="ninshubur-plan-") as scratch:  # the frontier's log folder; nothing is logged in a dry run
            fr = Frontier(mem, policy, Path(scratch), now=lambda: now, limits=Limits.from_policy(policy))
            seen: set[str] = set()
            out = Plan()
            for u in urls_of(order):
                o = fr.offer(u, order_id=order.id, dry_run=True)
                if o.url in seen:
                    continue
                seen.add(o.url)
                out.offers.append(o)
            return out
    finally:
        mem.close()


def queue(order: Order, conn: sqlite3.Connection, fr: Frontier, now: float) -> Plan:
    """Put the order's URLs in the frontier: each is recorded as a candidate of kind ``order`` (with the order's id) and offered to
    the frontier with that candidate's id, the way ``explore queue`` offers a reach candidate. The frontier's checks decide each
    one; a URL it already holds, or on a site it has stopped, is not queued again and says why. Returns the verdict of each."""
    urls = urls_of(order)
    if not urls:
        return Plan()
    store.add_candidates(conn, [store.Candidate(url=u, kind=KIND, via=f"order:{order.id}", reason=f"named by order {order.id}"[:MAX_REASON],
                                                order_id=order.id) for u in urls], now)
    marks = ",".join("?" * len(urls))
    ids = {r["url"]: r["id"] for r in conn.execute(f"SELECT id, url FROM explorer_candidates WHERE url IN ({marks})", urls)}  # noqa: S608 — '?' list only
    out = Plan()
    seen: set[str] = set()
    for u in urls:
        cid = ids.get(u)
        o = fr.offer(u, candidate_id=cid, found_from=f"candidate #{cid}" if cid else f"order {order.id}", order_id=order.id)
        if o.url not in seen:
            seen.add(o.url)
            out.offers.append(o)
    return out


# -- the explorer's run --------------------------------------------------------------------------------------------
def day_start(now: float) -> float:
    return now - now % 86400.0


def pages_left(conn: sqlite3.Connection, order: Order, now: float) -> int:
    """Pages the order may still read today: its ``pages_per_day`` less the URLs the explorer asked for since 00:00 UTC (any outcome
    counts, a request that failed was a request)."""
    used = conn.execute("SELECT COUNT(*) FROM explorer_frontier WHERE order_id=? AND fetched_at>=?", (order.id, day_start(now))).fetchone()[0]
    return max(0, order.much["pages_per_day"] - used)


_THOUSANDS = r"[1-9][0-9]{0,2}(?:,[0-9]{3})+"   # a comma before every group of exactly three digits, and none missing
_INT = re.compile(rf"-?(?:0|[1-9][0-9]*|{_THOUSANDS})")
_FLOAT = re.compile(r"-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?")   # no comma: `1,649` is 1.649 on some pages
_BOOLS = {"true": True, "false": False}
_SCHEMA_ORG = re.compile(r"https?://schema\.org/([A-Za-z0-9]+)")
_NOT_TYPED = object()


def _typed(kind: str, value):
    """``value`` (a string a page gave) read as an ``int``, ``float`` or ``bool``, or ``_NOT_TYPED``. Strict, nothing guessed: digits
    with an optional minus sign and, for a float, one decimal point with digits after it. An int may have a comma before every group of
    exactly three digits (``91,450``, ``1,234,567``; not ``91,45`` or ``1,23,456``); a float has none, because ``1,649`` is 1.649 on some
    pages. No plus sign, leading zero, other separator, exponent, space, currency sign, ``nan`` or ``inf``. ``true`` or ``false`` in any
    case; and a number no larger than the hand-off line takes (2**53 for an int, 1e18 for a float). Known risk: an int field filled from a
    page that writes 1.649 as ``1,649`` is read 1,000 times too high."""
    if not isinstance(value, str):
        return _NOT_TYPED
    if kind == "bool":
        return _BOOLS.get(value.lower(), _NOT_TYPED)
    if not (_INT if kind == "int" else _FLOAT).fullmatch(value) or len(value) > 25:
        return _NOT_TYPED
    value = value.replace(",", "")
    n = int(value) if kind == "int" else float(value)
    return n if abs(n) <= (2 ** 53 if kind == "int" else 1e18) else _NOT_TYPED


def _dated(kind: str, value: str):
    """A ``date`` as the day the page wrote (``schemas.written_day``), a ``datetime`` as the page wrote it when main can read it, else
    its day when it gives no time; or ``_NOT_TYPED``."""
    day = written_day(value)
    if day is None:
        return _NOT_TYPED
    if kind == "date":
        return day
    return value if parse_when(value) is not None else day if ":" not in value else _NOT_TYPED


def _member(value: str, values: list[str]):
    """An ``enum`` value the order lists, or ``_NOT_TYPED``. schema.org writes the members of its own lists as addresses
    (``https://schema.org/UsedCondition``): one of those is read by its name."""
    if value in values:
        return value
    m = _SCHEMA_ORG.fullmatch(value)
    return m[1] if m and m[1] in values else _NOT_TYPED


def _why_not(spec: dict, value) -> str:
    """Why a value was left out of its field, in words."""
    kind = spec["type"]
    if kind != "list_str" and isinstance(value, list):
        return ("the page gives several values and this field holds one" if len(value) > 1
                else "the page gives a list and this field holds one value")
    if kind in ("date", "datetime"):
        return "not a full date (a day, a month by name or in ISO order, a year)"
    if kind == "enum":
        return "not one of this field's values"
    if kind == "str":
        return f"longer than this field takes ({spec.get('max', ORDER_LIMITS['str_default'])} characters)"
    if kind == "list_str":
        return (f"more than this field takes ({spec.get('max_items', ORDER_LIMITS['list_default'])} items of "
                f"{spec.get('max', ORDER_LIMITS['item_default'])} characters)")
    if kind in ("url", "host"):
        return "not an address the URL rules take"
    if kind == "money":
        return money.read(value)[1]
    hint = "; a field of type money reads an amount with its currency" if kind in ("int", "float") and money.read(value)[0] else ""
    return f"not a plain {kind}{hint}"


def read_fields(order: Order, fields: dict) -> tuple[dict, dict[str, str]]:
    """The record's fields as the order declares them, and for each field left out why, in words.

    An ``int``, ``float`` or ``bool`` is read strictly from its string (``"49.90"`` is 49.9, ``"True"`` is True), a ``money`` value from
    a text that is one amount and its currency (``money.read``), a ``date`` is the day as written (``_dated``), an ``enum`` value is one
    the order lists (``_member``). A value that does not read cleanly is left out of the record, never guessed or rounded, so a required
    field it was fails the writer's check and the record is refused with its reason. A list for a field of any type that holds one value
    is left out the same way, and none of its values is picked; a list of one too, because the parser has already taken out the entries
    it could not use, so one left does not say the page gave one. A
    ``list_str`` field keeps its list, and one text for it is a list of that one text (schema.org writes a property with one value
    without a list). A value the writer's check would refuse in an optional field (a text or a list over the field's size) is left out
    whole, not cut, so it does not take the rest of its record with it; in a required field it stays and the record is refused.
    Everything else is as it came. The hand-off reader still coerces nothing (G57): this is the explorer's reading, before its writer."""
    from ..handoff import _order_field
    out, left = {}, {}
    for name, raw in fields.items():
        spec = order.fields.get(name)
        value, kind = raw, spec["type"] if spec else None
        if kind is not None and kind != "list_str" and isinstance(raw, list):
            value = _NOT_TYPED
        elif kind in ("int", "float", "bool"):
            value = _typed(kind, raw)
        elif kind == "money":
            value = money.read(raw)[0] or _NOT_TYPED
        elif kind in ("date", "datetime") and isinstance(raw, str):
            value = _dated(kind, raw)
        elif kind == "enum" and isinstance(raw, str):
            value = _member(raw, spec["values"])
        elif kind == "list_str" and isinstance(raw, str):
            value = [raw]
        if value is _NOT_TYPED or spec and not spec.get("required") and _order_field(value, spec):
            left[name] = _why_not(spec, raw)
        else:
            out[name] = value
    return out, left


def typed_fields(order: Order, fields: dict) -> dict:
    """The fields of ``read_fields`` without the reasons."""
    return read_fields(order, fields)[0]


def _missing(order: Order, fields: dict) -> list[str]:
    """The required fields a record lacks (absent or blank), as the writer's check counts them."""
    return [n for n in order.required if fields.get(n) is None or isinstance(fields[n], str) and not fields[n].strip()]


def one_page_records(order: Order, records: list[dict], site: str) -> list[dict]:
    """The records of one page with each record told twice made one: a page often gives the same thing as JSON-LD and as microdata, or in
    a list and beside it, each with other fields. Two are the same when their id is (``handoff.order_record_id``) and no field they
    both have differs; the one record then has the fields of both. A price that one gives with a sign and the other with a code that
    sign may stand for (``£1,400.00`` and ``1400 GBP``) does not differ, and the code is kept (``money.same``). When a field differs
    they stay apart, as nothing says which is right."""
    from ..handoff import order_record_id
    out: list[dict] = []
    at: dict[str, int] = {}
    for fields in records:
        rid = "" if not order.required or _missing(order, fields) else order_record_id(order, fields, site)
        k = at.get(rid) if rid else None
        both = {n: v for n, v in fields.items() if k is not None and n in out[k] and n not in order.required}
        if k is not None and all(out[k][n] == v or money.same(out[k][n], v) for n, v in both.items()):
            out[k] = {**fields, **out[k], **{n: price for n, v in both.items() if (price := money.same(out[k][n], v))}}
            continue
        if rid:
            at[rid] = len(out)
        out.append(fields)
    return out


@dataclass
class Running:
    """The running orders for one explorer cycle: what the cycle needs to read their pages, how many pages each may still read
    today, and the order of each id (to check its records at hand-off)."""
    by_id: dict[str, Order] = field(default_factory=dict)
    reads: dict = field(default_factory=dict)       # order id -> cycle.OrderRead
    left: dict[str, int] = field(default_factory=dict)

    def on_records(self, writer):
        """The cycle's ``on_records``: records of an order go to ``writer.order_record`` (checked there against the order, and
        against the line cap), every other record to ``writer.write`` as before. Answers False when one of those others was
        not written (a full disk, a file at its cap)."""
        def hand_off(recs: list[dict]) -> bool:
            plain = [r for r in recs if "order" not in r]
            before = writer.written
            if plain:
                writer.write(plain)
            all_written = writer.written - before == len(plain)
            pages: dict[tuple[str, str], list[dict]] = {}
            for r in recs:
                if "order" in r:
                    pages.setdefault((r["order"], r["page"]), []).append(r)
            for (oid, page), rows in pages.items():
                self._hand_off_page(writer, oid, page, rows)
            return all_written
        return hand_off

    def _hand_off_page(self, writer, oid: str, page: str, rows: list[dict]) -> None:
        """One page's records of one order to the writer. What was refused or left out, and why, goes to the explorer's log as one
        ``order_page`` line of counts and field names (never the page's text), which the order's trace shows."""
        o = self.by_id.get(oid)
        if o is None:
            writer.refused += len(rows)
            writer.reasons["unknown_or_not_running_order"] = writer.reasons.get("unknown_or_not_running_order", 0) + len(rows)
            return
        refused: Counter[str] = Counter()
        left: Counter[str] = Counter()
        good: list[dict] = []
        for r in rows:
            fields, why = read_fields(o, r["fields"])
            left.update(f"{n}: {w}" for n, w in why.items())
            if not fields:  # every value was left out by read_fields: an empty record says nothing, so none is written
                writer.refused += 1
                writer.reasons["no_field_read"] = writer.reasons.get("no_field_read", 0) + 1
                refused["no field of it could be read"] += 1
                continue
            good.append(fields)
        first = rows[0]   # site, stage and taint are the page's, the same on each of its records
        for fields in one_page_records(o, good, first["site"]):
            before = dict(writer.reasons)
            if writer.order_record(o, fields, site=first["site"], page=page, stage=first["stage"], taint=first["taint"]):
                continue
            if gone := _missing(o, fields):
                refused[f"no usable {' or '.join(gone)}, which the order requires"] += 1
            else:
                refused[next((k for k, n in writer.reasons.items() if n > before.get(k, 0)), "not written")] += 1
        if refused or left:
            writer.log.write({"event": "order_page", "url": page[:300], "order": oid, "refused": dict(refused), "left_out": dict(left),
                              "at": round(writer.now(), 3)})


def running(home: Path, conn: sqlite3.Connection, now: float) -> Running:
    """The orders the explorer may read pages for now: running, with the stop rule not met. Their ``how`` blocks, pages left today."""
    from ... import orders as order_files
    from ..cycle import OrderRead
    live = order_files.running_unmet(home, now)
    return Running({o.id: o for o in live}, {o.id: OrderRead.of(o) for o in live}, {o.id: pages_left(conn, o, now) for o in live})


def settle(home: Path, now: float, log, *, age_now: float | None = None) -> list[str]:
    """After a cycle: set ``done`` on the orders whose stop rule is now met (``orders.finish_met``), and log each in the explorer's log.
    The explorer's own service may write only its own folder, so the write can fail there: the log then says so, the order stays
    running in its file, the next cycle leaves it out all the same, and the next ``ninshubur order`` command writes it. Its days are
    judged by ``age_now`` (``clockwatch``: the time that is believed), so a wrong clock ends no order."""
    from ... import orders as order_files
    said: list[str] = []
    for o, why, out in order_files.finish_met(home, now, age_now=age_now):
        log.write({"event": "order_done", "order": o.id, "why": why, "written": out.code == 0})
        said.append(f"order {o.id} reached its stop rule ({why})"
                    + ("" if out.code == 0 else "; the file is set done by the next `ninshubur order` command"))
    return said
