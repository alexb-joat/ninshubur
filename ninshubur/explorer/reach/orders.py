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
from dataclasses import dataclass, field, replace
from functools import partial
from pathlib import Path

from ... import money
from ... import orders as order_files
from ...db import connect_readonly
from ...orders import Order
from ...policy import Policy
from ...schemas import _MONTH_WORDS, _WEEKDAYS, ORDER_LIMITS, parse_when, written_day
from .. import amounts, days, store, values, yesno
from ..extract import says_its_numbers
from ..frontier import Frontier, Limits, Offer
from ..shown import _gives_a_street, reaches_a_person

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
    counts, a request that failed was a request; a page read twice that day counts twice)."""
    used = conn.execute("SELECT COUNT(*) + COALESCE(SUM(earlier_today), 0) FROM explorer_frontier WHERE order_id=? AND fetched_at>=?",
                        (order.id, day_start(now))).fetchone()[0]
    return max(0, order.much["pages_per_day"] - used)


_THOUSANDS = r"[1-9][0-9]{0,2}(?:,[0-9]{3})+"   # a comma before every group of exactly three digits, and none missing
_INT = re.compile(rf"-?(?:0|[1-9][0-9]*|{_THOUSANDS})")
_FLOAT = re.compile(r"-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?")   # no comma: `1,649` is 1.649 on some pages
_BOOLS = {"true": True, "false": False}
_SCHEMA_ORG = re.compile(r"https?://schema\.org/([A-Za-z0-9]+)")
_NOT_TYPED = object()
MAX_DATE_WORDS = 60
# Every word a text kept beside an empty date may have. The list is closed, so no name, address or sentence gets in with it.
_ABOUT_TIME = frozenset("""
    rolling ongoing open opens closed closes closing continuous continuously always anytime permanent permanently year years yearly annual
    annually month months monthly week weeks weekly day days daily season seasons seasonal seasonally spring summer autumn fall winter early
    mid late end start round rounds until till filled further notice deadline deadlines date dates time times basis none unknown varies
    flexible tbc tba tbd confirmed announced decided soon now currently immediately twice once first last quarter quarterly
    laufend fortlaufend ganzjährig offen permanente continu année ouvert abierto abierta año continua
    """.split()) | {m for m in _MONTH_WORDS if m != "may"} | set(_WEEKDAYS)
_BETWEEN = frozenset("a all and any at be been before by each every for from has have in is no not of on or per the this to further may "
                     "toute toutes en l todo el la le".split())
_A_DAY = re.compile(r"\b\d{1,2}([/.-])\d{1,2}\1(?:19|20)\d\d\b|\b\d+ may\b|\bmay \d", re.I)   # "may" alone is also a verb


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


def _labels(order: Order, name: str) -> tuple[str, ...]:
    """The labels an order says a field stands beside on a page."""
    return tuple(((order.how.get("structured") or {}).get("labels") or {}).get(name, ()))


def _day_in(order: Order, name: str, text: str) -> tuple[str | None, str]:
    """The one day a text with an hour, a weekday or a remark gives a ``date`` field (``days.day``), else None and why."""
    return (None, "") if reaches_a_person(text) else days.day(name, text, _labels(order, name))


def _number(order: Order, name: str, kind: str, text) -> tuple[int | float | None, str]:
    """The one number a text with a unit or a remark gives the field (``values.number``), else None and why. A text that is for reaching a
    person, or a street with its number, is none."""
    if not isinstance(text, str) or reaches_a_person(text) or _gives_a_street(text, ""):
        return None, ""
    return values.number(kind, name, text, _labels(order, name))


def _answer(order: Order, name: str, text: str) -> tuple[bool | None, str]:
    """The yes or no a text says for the field (``yesno.read``), with the order's own words for it, else None and why."""
    spec = order.fields[name]
    return yesno.read(name, _labels(order, name), text, spec.get("means_yes", ()), spec.get("means_no", ()))


def _dated(kind: str, value: str):
    """A ``date`` as the day the page wrote (``schemas.written_day``), a ``datetime`` as the page wrote it when main can read it, else
    its day when it gives no time; or ``_NOT_TYPED``."""
    day = written_day(value)
    if day is None:
        return _NOT_TYPED
    if kind == "date":
        return day
    return value if parse_when(value) is not None else day if ":" not in value else _NOT_TYPED


def words_about_time(value: str) -> str:
    """The text as the page writes it when each of its words is about time ("Rolling", "Open all year", "15 January") and each number is
    a day, a month or a year; else "". It is kept whole or not at all, so "Rolling, ask" and a name after it leaves nothing."""
    text = " ".join(value.split())
    if len(text) > MAX_DATE_WORDS or re.search(r"[^\w\s,.;:/()'’–-]|_", text):
        return ""
    said = re.findall(r"[^\W\d_]+|\d+", re.sub(r"(?<=\d)(?:st|nd|rd|th)\b", "", text.casefold()))
    numbers = [w for w in said if w.isdecimal()]
    if any(not (len(n) <= 2 and 1 <= int(n) <= 31 or re.fullmatch(r"(?:19|20)\d\d", n)) for n in numbers):
        return ""
    if any(w not in _ABOUT_TIME and w not in _BETWEEN for w in said if not w.isdecimal()):
        return ""
    return text if _ABOUT_TIME & set(said) or _A_DAY.search(text) else ""


def _member(value: str, values: list[str]):
    """An ``enum`` value the order lists, small and capital letters alike when only one of its values fits ("Sold" for ``sold``), or
    ``_NOT_TYPED``. schema.org writes the members of its own lists as addresses
    (``https://schema.org/UsedCondition``): one of those is read by its name."""
    if value in values:
        return value
    alike = [v for v in values if v.casefold() == value.strip().casefold()]
    if len(alike) == 1:
        return alike[0]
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

    An ``int``, ``float`` or ``bool`` is read strictly from its string (``"49.90"`` is 49.9, ``"True"`` is True), a number also from a text
    that has one, with a unit or a remark (``values.number``), and a bool from a text that says yes or no by a leading word or by its
    meaning (``yesno.read``),
    a ``money`` value from a text that is one amount and its currency (``money.read``), or that with a remark that leaves it what it was
    (``amounts.amount``), a ``date`` is the day as written (``_dated``), also in a text that names one day (``days.day``), an ``enum`` value
    is one the order lists (``_member``). A value that does not read cleanly is left out of the record, never guessed, so a required field
    it was fails the writer's check and the record is refused with its reason. A list for a field of any type that holds one value is left
    out the same way, and none of its values is picked; a list of one too, because the parser has already taken out the entries it could not
    use, so one left does not say the page gave one. A ``list_str`` field keeps its list, and one text for it is a list of that one text
    (schema.org writes a property with one value without a list). A value the writer's check would refuse in an optional field (a text or a
    list over the field's size) is left out whole, not cut, so it does not take the rest of its record with it; in a required field it stays
    and the record is refused.
    Words about time in a date field ("Rolling") go to the order's own field for them, when it has one that is empty
    (``Order.words_beside``); the date stays left out. Everything else is as it came. The hand-off reader still coerces nothing (G57):
    this is the explorer's reading, before its writer."""
    from ..handoff import _order_field
    out, left = {}, {}
    for name, raw in fields.items():
        spec = order.fields.get(name)
        value, kind, why = raw, spec["type"] if spec else None, ""
        if kind is not None and kind != "list_str" and isinstance(raw, list):
            value = _NOT_TYPED
        elif kind in ("int", "float", "bool"):
            if kind == "int" and isinstance(raw, str) and values.doubted(raw) != raw and not says_its_numbers(order.how, order.fields):
                raw = values.doubted(raw)   # nobody looked at the page's own way to write numbers
            value = _typed(kind, raw)
            if value is _NOT_TYPED and isinstance(raw, str):
                read, why = _answer(order, name, raw) if kind == "bool" else _number(order, name, kind, raw)
                value = _NOT_TYPED if read is None else read
        elif kind == "money":
            value = money.read(raw)[0]
            if value is None and isinstance(raw, str) and not reaches_a_person(raw):
                value = amounts.amount(name, raw, _labels(order, name))
            value = value or _NOT_TYPED
        elif kind in ("date", "datetime") and isinstance(raw, str):
            value = _dated(kind, raw)
            if value is _NOT_TYPED and kind == "date":
                found, why = _day_in(order, name, raw)
                value = found or _NOT_TYPED
        elif kind == "enum" and isinstance(raw, str):
            value = _member(raw, spec["values"])
        elif kind == "list_str" and isinstance(raw, str):
            value = [raw]
        if value is _NOT_TYPED or spec and not spec.get("required") and _order_field(value, spec):
            left[name] = _why_not(spec, raw) + (f" ({why})" if why else "")
        else:
            out[name] = value
    for name in left:
        beside, raw = order.words_beside(name), fields[name]
        if beside and not fields.get(beside) and isinstance(raw, str) and (text := words_about_time(raw)):
            if not _order_field(text, order.fields[beside]):
                out[beside] = text
    return out, left


def typed_fields(order: Order, fields: dict) -> dict:
    """The fields of ``read_fields`` without the reasons."""
    return read_fields(order, fields)[0]


def _missing(order: Order, fields: dict) -> list[str]:
    """The required fields a record lacks (absent or blank), as the writer's check counts them."""
    return [n for n in order.required if fields.get(n) is None or isinstance(fields[n], str) and not fields[n].strip()]


def _one_start(a: str, b: str) -> bool:
    """Whether two texts of when a thing starts say the same: one moment, one time of one day (one may name its zone), or, when either gives no
    time, one day."""
    if ":" in a and ":" in b:
        return parse_when(a) == parse_when(b) or a[:16].replace(" ", "T") == b[:16].replace(" ", "T")
    return written_day(a) == written_day(b)


def starts_apart(order: Order, records: list[dict], site: str, numbered: bool = False) -> list[str]:
    """For each record of one page, the start that tells it apart from another of the same required values, else "". A site writes each
    performance of a play, or each day of a class, as an event of its own with one name and one link (Google asks for "a separate
    Event element for each performance"), so two starts on one page are two things. Only the field an order reads from ``startDate`` says
    so: two prices or two closing days may be one thing told twice."""
    from ..handoff import order_record_id
    out = [""] * len(records)
    field_ = next((n for n, path in ((order.how.get("structured") or {}).get("map") or {}).items() if path.split(".")[-1] == "startDate"
                   and order.fields.get(n, {}).get("type") in ("date", "datetime") and n not in order.required), None)
    if field_ is None or not order.required:
        return out
    told: dict[str, list[int]] = {}
    for k, fields in enumerate(records):
        if isinstance(fields.get(field_), str) and not _missing(order, fields):
            told.setdefault(order_record_id(order, fields, site, numbered=numbered), []).append(k)
    for those in told.values():
        starts: list[str] = []
        for k in those:
            said = records[k][field_]
            out[k] = next((s for s in starts if _one_start(s, said)), said)
            if out[k] == said and said not in starts:
                starts.append(said)
        if len(starts) < 2:
            for k in those:
                out[k] = ""
    return out


def one_page_records(order: Order, records: list[dict], site: str) -> list[dict]:
    """The records of one page with each record told twice made one: a page often gives the same thing as JSON-LD and as microdata, or in
    a list and beside it, each with other fields. Two are the same when their id is (``handoff.order_record_id``) and no field they
    both have differs; the one record then has the fields of both. A price that one gives with a sign and the other with a code that
    sign may stand for (``£1,400.00`` and ``1400 GBP``) does not differ, and the code is kept (``money.same``). When a field differs
    they stay apart, as nothing says which is right.
    The words kept for a date (``Order.words_beside``) are not compared, and go when
    the record has the date. Two that start on different days are two things (``starts_apart``)."""
    from ..handoff import order_record_id, sid_names_things
    numbered = sid_names_things(order, records)
    out: list[dict] = []
    at: dict[str, int] = {}
    beside = {words: n for n in order.fields if (words := order.words_beside(n))}
    for fields, start in zip(records, starts_apart(order, records, site, numbered), strict=True):
        rid = "" if not order.required or _missing(order, fields) else order_record_id(order, fields, site, start, numbered)
        k = at.get(rid) if rid else None
        both = {n: v for n, v in fields.items() if k is not None and n in out[k] and n not in order.required and n not in beside}
        if k is not None and all(out[k][n] == v or money.same(out[k][n], v) for n, v in both.items()):
            out[k] = {**fields, **out[k], **{n: price for n, v in both.items() if (price := money.same(out[k][n], v))}}
            for words in [w for w, n in beside.items() if w in out[k] and n in out[k]]:
                del out[k][words]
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
        against the line cap), every other record to ``writer.write`` as before. Answers ``NotWritten`` when a record could not be
        written or kept (a full disk, a file at its cap), else False when one of those others was refused, or every record of an
        order's page."""
        from ..handoff import NotWritten

        def hand_off(recs: list[dict]) -> bool | NotWritten:
            put_off = writer.put_off
            plain = [r for r in recs if "order" not in r]
            before = writer.written
            if plain:
                writer.write(plain)
            all_written = writer.written - before == len(plain)
            pages: dict[tuple[str, str], list[dict]] = {}
            for r in recs:
                if "order" in r:
                    pages.setdefault((r["order"], r["page"]), []).append(r)
            of_orders = writer.written
            for (oid, page), rows in pages.items():
                self._hand_off_page(writer, oid, page, rows)
            if not writer.sync() or writer.put_off > put_off:
                return NotWritten(writer.try_again_at())
            return all_written and (not pages or writer.written > of_orders)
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
        from ..handoff import sid_names_things
        numbered = sid_names_things(o, good)    # asked of the page's records before any two become one
        told = one_page_records(o, good, first["site"])
        things = [order_files.thing(o, f) for f in told]
        alone = Counter(things)
        for fields, start, what in zip(told, starts_apart(o, told, first["site"], numbered), things, strict=True):
            before = dict(writer.reasons)
            replaces = bool(first.get("again")) and what is not None and alone[what] == 1
            if writer.order_record(o, fields, site=first["site"], page=page, stage=first["stage"], taint=first["taint"], start=start,
                                   again=replaces, numbered=numbered):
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
    pauses = order_files.pauses(home) if live else {}
    return Running({o.id: o for o in live}, {o.id: replace(OrderRead.of(o), stored=partial(stored_count, o),
                                                           pauses=tuple(pauses.get(o.id, ()))) for o in live},
                   {o.id: pages_left(conn, o, now) for o in live})


def stored_count(order: Order, records: list[dict]) -> int:
    """How many records one page's mapped records would be: read as the hand-off reads them, told twice made one, and with
    every required field, none of a kind or size the writer refuses. For a page whose records are not kept: only the number
    leaves."""
    from ..handoff import _order_field
    good = [fields for r in records if (fields := typed_fields(order, r))]
    return sum(1 for fields in one_page_records(order, good, "")
               if not _missing(order, fields) and not any(_order_field(v, order.fields[n]) for n, v in fields.items()))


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
