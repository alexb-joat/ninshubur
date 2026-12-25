# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""What the explorer reads from a page. This module runs *inside* the bwrap sandbox (``sandbox.py``), so it imports
only the standard library, the bounded HTML parser, the record caps table (``caps.py``, plain constants) and the reader
of labels (``shown.py``, held to the same rule): no network client, no policy file, no database, no YAML.

It returns links and a few declared fields, nothing else:

- ``links``: absolute http(s) URLs from ``<a href>``, resolved against the page URL (a ``<base>`` tag is ignored, so
  a page can't re-point its relative links), without links hidden from people (``hidden``, ``aria-hidden="true"``,
  ``display:none``, ``visibility:hidden`` on the link or an ancestor: honeypots) and without ``rel`` nofollow, ugc
  or sponsored (the site says not to vouch for them);
- ``records``: schema.org ``Event`` (and its subtypes) and ``JobPosting`` objects from JSON-LD, reduced to name, url,
  dates, place and organisation, and for an event, when the page states one, ``published``: the date the page says it was
  published (see ``page_published``). Not the event's own dates, not ``dateModified``.
  Person objects are dropped wherever they appear: the explorer stores no person
  fields;
- ``mapped`` (only when an order's ``how`` block is passed in): the fields an order maps from its listed JSON-LD types
  and microdata items, as raw capped strings and string lists (``mapped()`` below). Person objects are not entered there
  either, and ``mapped_notes``, what was dropped for size (``fit_mapped``). Without a ``how`` block the answer has the
  keys it has always had;
- ``recipe`` (only when the ``how`` block carries a recipe): when structured data gave no record, the switch is on and person
  fields are off, ``mapped`` holds what the recipe read (``recipe_records`` below: every value one piece of one visible node's
  text or kept attribute), and this key says so in counts: the recipe's id and version, whether it was used, roots and records;
- ``title``, ``description``, ``lang``, the visible ``text`` (first 20,000 characters) and ``attr_texts`` (alt,
  title, aria-label and meta text), so the parent can scan the page and its hidden channels for injection. The text
  is scanned and then dropped: it is never stored.

The parent treats every byte of this output as untrusted: it checks the shape and sizes again, scans the text for
taint, and sends links through the frontier like any other offer.
"""
from __future__ import annotations

import json
import math
import re
import sys
from bisect import bisect_left, bisect_right, insort
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from decimal import Decimal
from html import unescape
from urllib.parse import urljoin, urlsplit, urlunsplit

from ..parse.htmltree import KEEP_ATTRS, Doc, Node, in_page_order, iter_nodes, parse_html
from .caps import RECORD_CAPS
from .days import day_first, finished, in_figures, year_of
from .parts import Named, role, shared
from .shown import (
    MAX_NAMED,
    VISITS,
    a_home,
    beside,
    for_a_person,
    is_a_town,
    may_be_private,
    one_thing,
    refused,
    speaks_of,
    words,
)
from .shown import rows as shown_rows
from .values import MONTHS, comma_decimals, doubted, euros_ungrouped, groups_with, ungrouped

VERSION = 1
KEEP = KEEP_ATTRS | {"hidden", "aria-hidden", "style", "aria-label", "lang", "src", "value"}
MAX_LINKS = 200
MAX_URL = 2048
MAX_RECORDS = 50
MAX_ATTR_TEXTS = 40
MAX_TEXT = 20_000
MAX_HEADER = 4096
_WS = re.compile(r"\s+")
_HIDING_STYLE = re.compile(r"display\s*:\s*none|visibility\s*:\s*hidden", re.I)
_SKIP_REL = frozenset({"nofollow", "ugc", "sponsored"})
_META_TEXT = frozenset({"description", "keywords", "og:title", "og:description", "twitter:title", "twitter:description"})
_EXTRA_EVENT_TYPES = frozenset({"Hackathon", "Festival", "CourseInstance"})


def _clip(s, n: int) -> str:
    return _WS.sub(" ", s).strip()[:n] if isinstance(s, str) else ""


def _hidden(node: Node) -> bool:
    for n in (node, *node.ancestors()):
        a = n.attrs
        if "hidden" in a or a.get("aria-hidden", "").strip().lower() == "true" or _HIDING_STYLE.search(a.get("style", "")):
            return True
    return False


def _link(base: str, href: str) -> str | None:
    try:
        u = urlsplit(urljoin(base, href.strip()))
    except ValueError:
        return None
    if u.scheme not in ("http", "https") or not u.netloc:
        return None
    return urlunsplit((u.scheme, u.netloc, u.path or "/", u.query, ""))


def links(doc: Doc, base: str) -> tuple[list[str], int]:
    out: list[str] = []
    seen: set[str] = set()
    hidden = 0
    for node in doc.find_all("a"):
        href = node.attrs.get("href")
        if not href:
            continue
        if _hidden(node):
            hidden += 1
            continue
        if _SKIP_REL & set(node.attrs.get("rel", "").lower().split()):
            continue
        u = _link(base, href)
        if u and u not in seen and len(u) <= MAX_URL:
            seen.add(u)
            out.append(u)
            if len(out) >= MAX_LINKS:
                break
    return out, hidden


def _types(obj: dict) -> set[str]:
    """The object's types by their bare names: ``http://schema.org/Person`` and ``schema:Person`` are ``Person``,
    so a type written as an IRI or with a prefix is the same type to every check below, the Person one first."""
    t = obj.get("@type")
    names = [t] if isinstance(t, str) else [x for x in t if isinstance(x, str)] if isinstance(t, list) else []
    return {re.split(r"[/#:]", x.strip())[-1] for x in names}


def _is_person(v) -> bool:
    return isinstance(v, dict) and "Person" in _types(v)


def _name(v, n: int = RECORD_CAPS["name"]) -> str:
    """A text value, the first string of a list, or the name of an object, never of a Person."""
    if isinstance(v, list):
        v = next((x for x in v if isinstance(x, (str, dict)) and not _is_person(x)), "")
    if isinstance(v, dict):
        return "" if _is_person(v) else _clip(v.get("name"), n)
    return _clip(v, n)


def _venue(v) -> str:
    """One location that is not virtual: a venue's name with the city and country the name leaves out, never its street."""
    if not isinstance(v, dict):
        return _clip(v, RECORD_CAPS["place"])
    name, a = _clip(v.get("name"), RECORD_CAPS["place"]), v.get("address")
    if not isinstance(a, dict):
        return name or _clip(a, RECORD_CAPS["place"])  # an address in one string may hold a street, so a name goes without it
    country = a.get("addressCountry")
    out = name
    for part in (a.get("addressLocality"), country if isinstance(country, str) else _name(country)):
        part = _clip(part, RECORD_CAPS["place"])
        if part and not re.search(rf"(?<!\w){re.escape(part)}(?!\w)", out, re.IGNORECASE):  # whole words: "US" is not in "Campus"
            out = f"{out}, {part}" if out else part
    return _clip(out, RECORD_CAPS["place"])


def _place(v, find: Callable[[str], dict | None]) -> str:
    """Where it is: the first real place, or "online" when the only place given is a virtual one. A hybrid event lists both, often
    the virtual one first. A location that only points to a node of the page (``{"@id": ...}``) is read there, through ``find``."""
    virtual = False
    for x in v if isinstance(v, list) else [v]:
        if isinstance(x, dict) and isinstance(x.get("@id"), str) and x.keys() <= {"@id", "@type"}:
            x = find(x["@id"]) or x
        if isinstance(x, dict) and "VirtualLocation" in _types(x):
            virtual = True
        elif venue := _venue(x):
            return venue
    return "online" if virtual else ""


def _record(obj: dict, base: str, find: Callable[[str], dict | None]) -> dict | None:
    types = _types(obj)
    if "JobPosting" in types:
        kind, name = "hiring", _name(obj.get("title")) or _name(obj.get("name"))
        org = obj.get("hiringOrganization")
        org = "" if _is_person(org) else (_clip(org, RECORD_CAPS["org"]) if isinstance(org, str) else _name(org, RECORD_CAPS["org"]))
        start, end = _clip(obj.get("datePosted"), RECORD_CAPS["start"]), _clip(obj.get("validThrough"), RECORD_CAPS["end"])
        place = "remote" if _clip(obj.get("jobLocationType"), 40).upper() == "TELECOMMUTE" else _place(obj.get("jobLocation"), find)
    elif any(t.endswith("Event") for t in types) or types & _EXTRA_EVENT_TYPES:
        kind, name = "event", _name(obj.get("name"))
        org = obj.get("organizer")
        org = _name(org, RECORD_CAPS["org"]) if isinstance(org, (dict, list)) else ""  # a bare string may be a person's name: dropped
        start, end = _clip(obj.get("startDate"), RECORD_CAPS["start"]), _clip(obj.get("endDate"), RECORD_CAPS["end"])
        place = _place(obj.get("location"), find)
    else:
        return None
    if not name:
        return None
    url = obj.get("url")
    url = _link(base, url) if isinstance(url, str) else None
    if url and len(url) > RECORD_CAPS["url"]:
        url = None  # a tracking link without end: the record goes on without it, as links() drops such a link
    rec = {"type": kind, "name": name, "url": url or "", "start": start, "end": end, "place": place, "org": org}
    if kind == "event" and (published := _clip(obj.get("datePublished"), RECORD_CAPS["published"])):
        rec["published"] = published  # the event's own statement of when it was published, as the page wrote it
    return rec


def _walk(obj, budget: int = 20_000, *, ordered: bool = False):
    """Every dict of a JSON-LD structure outside any Person, at most ``budget`` nodes visited. ``ordered`` yields them in
    document order (the default keeps the order today's records come in)."""
    stack, seen = [obj], 0
    while stack and seen < budget:
        cur = stack.pop()
        seen += 1
        if isinstance(cur, dict):
            if _is_person(cur):
                continue  # the root of a document can be a Person too: nothing in it is read
            yield cur
            kids = [v for v in cur.values() if isinstance(v, (dict, list)) and not _is_person(v)]
            stack.extend(reversed(kids) if ordered else kids)
        elif isinstance(cur, list):
            kids = [x for x in cur if not _is_person(x)]
            stack.extend(reversed(kids) if ordered else kids)


# What old templates put around a script so that a browser of their time would not show it: a CDATA mark or an HTML comment, each in a
# script comment or not.
_WRAP_START = re.compile(r"(?://|/\*)?[ \t]{0,4}(?:<!\[CDATA\[|<!--)(?:[ \t]{0,4}\*/)?")
_WRAP_END = re.compile(r"(?://|/\*)?[ \t]{0,4}(?:\]\]>|-->)(?:[ \t]{0,4}\*/)?\Z")


def _load(raw: str):
    """A JSON text, or None. A line break or a tab inside a string, which a template leaves there when a person typed the text into a
    form, does not cost the page its data (``strict=False``), nor does the wrapper of an old template around the whole text."""
    raw = raw.strip()
    start = _WRAP_START.match(raw)
    if start:
        end = _WRAP_END.search(raw, max(start.end(), len(raw) - 40))   # the mark is short: only the end of the text is looked at
        raw = raw[start.end():end.start() if end else len(raw)]
    try:
        return json.loads(raw, strict=False)
    except (ValueError, RecursionError):
        return None


def _places_by_id(blobs: list) -> dict[str, dict]:
    """The page's nodes that say where something is, by their ``@id``, the first of each. None is a Person or inside one."""
    out: dict[str, dict] = {}
    for blob in blobs:
        for obj in _walk(blob, ordered=True):
            i = obj.get("@id")
            if isinstance(i, str) and (obj.get("name") or obj.get("address") or "VirtualLocation" in _types(obj)):
                out.setdefault(i, obj)
    return out


def records(blobs: list, base: str, left: list[int] | None = None) -> list[dict]:
    """``left``, when given, gets the number of further records the page lists past ``MAX_RECORDS``."""
    out: list[dict] = []
    over: set[str] = set()
    by_id: dict[str, dict] | None = None

    def find(ref: str) -> dict | None:
        nonlocal by_id
        if by_id is None:  # once a page, and only for a page with such a pointer
            by_id = _places_by_id(blobs)
        return by_id.get(ref)

    for blob in blobs:
        for obj in _walk(blob):
            r = _record(obj, base, find)
            if r and r not in out:
                if len(out) < MAX_RECORDS:
                    out.append(r)
                elif left is None:
                    return out
                else:
                    over.add(repr(r))
    if left is not None:
        left.append(len(over))
    return out


# -- published: the date the page says it was published -----------------------------------------------------------------
#
# An event's own ``datePublished`` is read in ``_record``. When the event has none, the page's own statement is used, but only
# when the page declares exactly one event (on a list of events a page date says nothing about any one of them), only from the
# page's own markup (a JSON-LD page or article object at the top of a block, a microdata ``datePublished`` of a page, article or
# event item, ``<meta property="article:published_time">``) and only when those statements agree. A review's or a comment's
# ``datePublished`` is theirs. Nothing is parsed here: the text is clipped as the other dates are, and the parent and main
# read it (``schemas.parse_when``), drop what does not parse and what lies in the future.
_PAGE_TYPES = ("Page", "Article", "BlogPosting")


def _page_like(types: set[str]) -> bool:
    return any(t.endswith(_PAGE_TYPES) or t.endswith("Event") or t in _EXTRA_EVENT_TYPES for t in types)


def _ld_page_dates(blobs: list) -> list[str]:
    out: list[str] = []
    for blob in blobs:
        roots = blob if isinstance(blob, list) else [blob]
        roots = [x for x in roots if isinstance(x, dict)]
        roots += [g for r in roots if isinstance(r.get("@graph"), list) for g in r["@graph"] if isinstance(g, dict)]
        for r in roots[:MAX_RECORDS]:
            if _is_person(r) or not _page_like(_types(r)) or any(t.endswith("Event") for t in _types(r)):
                continue  # an event's own date is read in ``_record``
            if v := _clip(r.get("datePublished"), RECORD_CAPS["published"]):
                out.append(v)
    return out


def _md_page_dates(doc: Doc) -> list[str]:
    out: list[str] = []
    budget = [MD_VISITS]
    for n in doc.find_all(pred=lambda x: "datepublished" in x.attrs.get("itemprop", "").lower().split()):
        scope = next((a for a in n.ancestors() if "itemscope" in a.attrs), None)
        types = {_bare(t) for t in _md_tokens(scope)} if scope is not None else set()
        if not _page_like(types) or "Person" in types:
            continue
        if "itemscope" in n.attrs:
            continue
        if v := _clip(_md_value(n, budget), RECORD_CAPS["published"]):
            out.append(v)
        if len(out) >= MAPPED_CAPS["items"]:
            break
    return out


def page_published(doc: Doc, blobs: list) -> str:
    """The one publication date the page's markup states, or empty when it states none or two that differ."""
    found = _ld_page_dates(blobs) + _md_page_dates(doc)
    if v := _meta(doc, "article:published_time"):
        found.append(_clip(v, RECORD_CAPS["published"]))
    found = [v for v in found if v]
    return found[0] if found and len(set(found)) == 1 else ""


# -- mapped: what an order's ``how`` block reads out of a page --------------------------------------------------------
#
# The order lists schema.org types and a map of field name -> dotted path. This reads those types from JSON-LD, then from
# microdata, and returns for each object the fields that have a value, as raw strings (or lists of strings) cut to the
# caps below. Nothing is typed here (that is the hand-off's job), no field is named here, and a Person is never entered:
# not as an object to read, not on the way to a value. Every loop is bounded by a count, so the cost is linear in the
# page, which the parser has already bounded.

MAPPED_CAPS = {"value": 500, "items": 20, "fields": 40, "name": 40, "path": 8, "segment": 80, "types": 20, "scan": 100}
MD_VISITS = 50_000      # nodes all microdata items together may visit (one page, not one item)
LD_DEPTH = 32           # JSON nesting a JSON-LD block may have before it is not read (detectors.load_json's number)
_URL_PROPS = frozenset({"url", "@id", "contentUrl", "sameAs", "image", "logo", "thumbnailUrl", "embedUrl"})
_FILLER = re.compile(r"[-–—]+|n/a|null|undefined", re.I)   # what a template writes when it has no value: the page gives none
_JSON_MARKS = re.compile(r'["\[\]{}]')


def _too_deep(text: str, limit: int = LD_DEPTH) -> bool:
    """True when a JSON text opens more than ``limit`` brackets at once; one pass, no recursion (``json.loads`` on
    Python 3.14 has no depth guard of its own). Brackets inside strings don't count."""
    if text.count("[") + text.count("{") <= limit:
        return False
    depth, in_string = 0, False
    for m in _JSON_MARKS.finditer(text):
        ch = m.group()
        if ch == '"':
            if in_string:
                i = m.start() - 1
                while i >= 0 and text[i] == "\\":
                    i -= 1
                if (m.start() - 1 - i) % 2:
                    continue
            in_string = not in_string
        elif not in_string:
            depth += 1 if ch in "[{" else -1
            if depth > limit:
                return True
    return False


def _bare(name) -> str:
    return re.split(r"[/#:]", name.strip().rstrip("/"))[-1] if isinstance(name, str) else ""


SHOWN_ROOM = 1200   # characters the block may have with the names of the unmapped fields in it (a request line leaves about 1,900)


def sent_size(how: dict, fields: dict[str, dict]) -> int:
    """The characters an order's ``how`` block takes with the names of its unmapped fields and its dates in it (``sent_how``)."""
    return len(json.dumps(_with_names(how, fields)))


def _with_names(how: dict, fields: dict[str, dict]) -> dict:
    s = how["structured"]
    said = {"shown": [n for n in fields if n not in s["map"]], "dates": [n for n, f in fields.items() if f.get("type") == "date"]}
    two = shared({n: {words(x) for x in labels} for n, labels in s.get("labels", {}).items()})
    said["parts"] = {n: role(fields.get(n, {}).get("type", ""), s.get("parts", {}).get(n)) for names in two.values() for n in names}
    return {**how, "structured": {**s, **_money(s, fields), **{k: v for k, v in said.items() if v}}}


def _money(s: dict, fields: dict[str, dict]) -> dict:
    names = [n for n in s["map"] if fields.get(n, {}).get("type") == "money"]
    return {"money": names} if names else {}


def sent_how(how: dict, fields: dict[str, dict]) -> dict:
    """An order's ``how`` block as the parser is asked with it: the order's own, and in ``structured`` the names of its mapped ``money``
    fields, so the currency the page's markup names beside such a price is read with it (``_read``), and of the fields that have no path,
    which are read only where the page shows their name as a label (``shown``), of the dates, the numbers and the prices without a path, and
    of the required fields beside the name and the address, without which a page about one thing gives no record (``shown.one_thing``).
    These are left out when the block is large, so an order
    that fits the request line without them still does. An order that names labels is refused instead when it is too large (``orders.parse``).
    Without either, the order's own."""
    s = how.get("structured")
    if not s:
        return how
    if how.get("recipes") != "on" and sent_size(how, fields) <= SHOWN_ROOM:
        sent = _with_names(how, fields)
        numbers = [n for n, f in fields.items() if f.get("type") in ("int", "float")]
        prices = [n for n, f in fields.items() if f.get("type") == "money" and n not in s["map"]]
        paths = {n: tuple(path.split(".")) for n, path in s["map"].items()}
        own = {*_own_name(paths), *(n for n, segs in paths.items() if segs in (("name",), ("url",)))}   # what every record has: its name and its page
        needs = [n for n, f in fields.items() if f.get("required") and n not in own]
        for key, names in (("numbers", numbers), ("prices", prices), ("needs", needs)):   # the first to be left out, the last of them first
            more = {**sent, "structured": {**sent["structured"], key: names}}
            sent = more if names and len(json.dumps(more)) <= SHOWN_ROOM else sent
        return sent
    return {**how, "structured": {**s, **money}} if (money := _money(s, fields)) else how


def says_its_numbers(how: dict, fields: dict[str, dict]) -> bool:
    """Whether the page reader is told which fields are numbers (``sent_how``), so that it can say what a comma means on the page."""
    return "numbers" in (sent_how(how, fields).get("structured") or {})


def _spec(how) -> tuple[frozenset[str], dict[str, tuple[str, ...]], frozenset[str]] | None:
    """The order's ``how.structured`` block as (types, {field: path segments}, the fields of type ``money``); None when it asks for
    nothing. Entries that are not what a map holds (not a string, too long, an empty segment) are left out, and Person is never a type
    to read."""
    s = how.get("structured") if isinstance(how, dict) else None
    if not isinstance(s, dict) or not isinstance(s.get("types"), list) or not isinstance(s.get("map"), dict):
        return None
    c = MAPPED_CAPS
    types = frozenset(b for b in (_bare(t) for t in s["types"][: c["types"]]) if b and b != "Person")
    fields: dict[str, tuple[str, ...]] = {}
    for key, path in s["map"].items():
        if len(fields) >= c["fields"]:
            break
        segs = tuple(path.split(".")) if isinstance(path, str) else ()
        if (isinstance(key, str) and 0 < len(key) <= c["name"] and 0 < len(segs) <= c["path"]
                and all(0 < len(g) <= c["segment"] for g in segs)):
            fields[key] = segs
    named = s.get("money")
    money = frozenset(n for n in named if isinstance(n, str)) if isinstance(named, list) else frozenset()
    return (types, fields, money) if types and fields else None


def _holder(cur, seg: str) -> dict | None:
    """The object one path segment is read in: this object; of a list, its first item that has the property. Never a Person."""
    if isinstance(cur, list):
        return next((x for x in cur[: MAPPED_CAPS["scan"]] if isinstance(x, dict) and not _is_person(x) and x.get(seg) is not None), None)
    return cur if isinstance(cur, dict) and not _is_person(cur) else None


def _currency(obj: dict) -> str:
    """The currency an object names for the amounts in it (schema.org: ``priceCurrency`` of an offer, ``currency`` of a MonetaryAmount),
    a code in capitals. Two that differ come as both, so the amount is left out and none is picked. Empty when it names none."""
    found: list[str] = []
    for key in ("priceCurrency", "currency"):
        v = obj.get(key)
        for x in v[:3] if isinstance(v, list) else [v]:
            t = _clip(x, 20)
            t = t.upper() if re.fullmatch(r"[A-Za-z]{3}", t) else t
            if t and t not in found:
                found.append(t)
    return " ".join(found)


def _with_currency(value, currency: str):
    """A price's text with the currency its markup names after it, as a person would write the two (``1400.0 GBP``). The order's reader
    (``money.read``) takes it only when a sign or code in the price itself agrees."""
    if isinstance(value, list):
        return [_with_currency(v, currency) for v in value]
    both = f"{value} {currency}"
    return both if len(both) <= MAPPED_CAPS["value"] else value


def _node_id(i: str, base: str) -> str:
    """An ``@id`` as the address it stands for on this page, so ``#jane`` and the same told in full are one."""
    try:
        u = urlsplit(urljoin(base, i))
    except ValueError:
        return i
    return urlunsplit((u.scheme, u.netloc.lower(), u.path or ("/" if u.netloc else ""), u.query, u.fragment))


def _nodes_by_id(blobs: list, base: str, budget: int = 20_000) -> dict[str, dict]:
    """The page's JSON-LD nodes by their ``@id`` (``_node_id``), for the pointers to them (``{"@id": "#org"}``). A node told in several
    places has the properties of all, the first of each. A Person is not in it, nor is anything with the id of one, wherever on the page
    that Person is told; no property told inside a Person is taken."""
    out: dict[str, dict] = {}
    people: set[str] = set()
    for blob in blobs:
        stack, seen = [(blob, False)], 0
        while stack and seen < budget:
            cur, in_person = stack.pop()
            seen += 1
            if isinstance(cur, list):
                stack.extend((v, in_person) for v in reversed(cur))
            elif isinstance(cur, dict):
                i = cur.get("@id")
                key = _node_id(i, base) if isinstance(i, str) else None
                if _is_person(cur):
                    in_person = True   # looked through only for the ids of other people
                    if key is not None:
                        people.add(key)
                elif not in_person and key is not None and cur.keys() - {"@id", "@type"}:
                    node = out.setdefault(key, {})   # filled in place: a copy for each telling would cost their number squared
                    for k, v in cur.items():
                        node.setdefault(k, v)
                stack.extend((v, in_person) for v in reversed(cur.values()) if isinstance(v, (dict, list)))
    return {i: node for i, node in out.items() if i not in people}


def _told(v, find: Callable[[str], dict | None] | None):
    """A value with each pointer in it (an object with an ``@id`` and nothing else but a type) as the node it points to, where the page
    tells it: one step, as the node's own pointers are followed when the path goes on through them."""
    if isinstance(v, list):
        return [_told(x, find) for x in v[: MAPPED_CAPS["scan"]] if not isinstance(x, list)]
    if find is None or not isinstance(v, dict) or not isinstance(v.get("@id"), str) or v.keys() - {"@id", "@type"} or _is_person(v):
        return v
    return find(v["@id"]) or v


_PART_OF = re.compile(r"(?:isP|p)artOf([A-Z][A-Za-z]*)?")   # isPartOf, partOfSeries: a property that names the whole a thing is part of
_LAST_WORD = re.compile(r"([A-Za-z][a-z]*?)s?\Z")


def _wholes(blobs: list, budget: int = 20_000) -> dict[int, dict]:
    """For each JSON-LD object told inside another as a part of it, that other one, by the ``id()`` of the part. The property says it is a
    part: ``hasPart``, or a property named after the part's own kind (``episode`` or ``containsSeason``, with an object of a type that
    ends in that word). Nothing inside a Person is looked at."""
    out: dict[int, dict] = {}
    for blob in blobs:
        for obj in _walk(blob, budget, ordered=True):
            for name, value in obj.items():
                parts = [v for v in (value if isinstance(value, list) else [value]) if isinstance(v, dict)]
                if not parts or name.startswith("@") or len(name) > MAPPED_CAPS["segment"]:
                    continue
                word = _LAST_WORD.search(name)
                kind = word.group(1).capitalize() if word else ""
                for part in parts:
                    if name == "hasPart" or kind and any(t.endswith(kind) for t in _types(part)):
                        out.setdefault(id(part), obj)
    return out


def _whole(obj: dict, seg: str, wholes: dict[int, dict]) -> dict | None:
    """What an object is part of, for a property that asks it and that the object leaves out: the nearest thing it is told inside, for
    ``partOfSeries`` the nearest whose type ends in ``Series``."""
    asked = _PART_OF.fullmatch(seg)
    if asked is None:
        return None
    kind, cur = asked.group(1) or "", wholes.get(id(obj))
    while cur is not None and not any(t.endswith(kind) for t in _types(cur) or {""}):
        cur = wholes.get(id(cur))   # a whole is told outside its part, so this ends at the root
    return cur


def _price_told(cur, seg: str, find: Callable[[str], dict | None] | None) -> dict | None:
    """The ``priceSpecification`` that holds an offer's ``price`` (and its currency) when the offer itself gives none (schema.org has both
    forms). Only when it leaves no choice: one specification, with a price, not said to be of a special type such as a struck-through one."""
    holder = _holder(cur, "priceSpecification") if seg in ("price", "priceCurrency") else None
    spec = _told(holder.get("priceSpecification"), find) if holder is not None else None
    if isinstance(spec, list) and len(spec) == 1:
        [spec] = spec
    return spec if isinstance(spec, dict) and spec.get("price") is not None and not spec.get("priceType") else None


def _scalar(v, cap: int = MAPPED_CAPS["value"], keys: tuple[str, ...] = ("name",)) -> str:
    """A number, a boolean or text as a string of at most ``cap`` characters (a JSON ``true`` is ``"true"``, so an order's
    ``bool`` field can read it strictly); a value object (``@value``) as that value, or an object by the first of ``keys`` it has;
    else empty, as is a filler a template writes for no value (``_FILLER``)."""
    if isinstance(v, dict) and not _is_person(v):
        v = v["@value"] if "@value" in v else next((v[k] for k in keys if v.get(k)), None)
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return _clip(repr(v), cap) if math.isfinite(v) else ""
    text = _clip(v, cap)
    return "" if _FILLER.fullmatch(text) else text


def _value(cur, last: str, base: str):
    """The end of a path as a string, or a list of strings, or None. A property that names a URL is resolved against the
    page and kept only as an http(s) link of the length a link may have; an object there (an ``ImageObject``) is its file's address,
    else its ``url``, never its name."""
    is_url = last in _URL_PROPS
    keys = ("contentUrl", "url") if is_url else ("name",)
    cap = MAX_URL + 1 if is_url else MAPPED_CAPS["value"]  # a link is kept whole or not at all, never cut
    items = cur[: MAPPED_CAPS["items"] * 2] if isinstance(cur, list) else None
    texts = [t for t in (_scalar(x, cap, keys) for x in items) if t] if items is not None else [_scalar(cur, cap, keys)]
    if is_url:
        texts = [u for u in (_link(base, t) for t in texts if t) if u and len(u) <= MAX_URL]
    texts = [t for t in texts if t][: MAPPED_CAPS["items"]]
    if not texts:
        return None
    return texts if items is not None else texts[0]


def _read(obj, fields: dict[str, tuple[str, ...]], base: str, money: frozenset[str] = frozenset(),
          find: Callable[[str], dict | None] | None = None, whole: Callable[[dict, str], dict | None] | None = None) -> dict:
    """The mapped fields of one object. A ``money`` field's value has the currency beside it, named by the nearest object on its path
    that names one. ``find`` answers the node of an ``@id``, so a path goes on through a pointer to it; ``whole`` answers what the object
    is told as a part of, for a path that asks it (``_whole``)."""
    out = {}
    for key, segs in fields.items():
        cur, currency = obj, ""
        for n, seg in enumerate(segs):
            outer, holder = cur, _holder(cur, seg)
            cur = _told(holder.get(seg), find) if holder is not None else None
            if cur is None and n == 0 and whole is not None:
                cur = whole(obj, seg)
            if cur is None and (spec := _price_told(outer, seg, find)) is not None:
                currency = _currency(_holder(outer, "priceSpecification") or {}) or currency if key in money else ""
                holder, cur = spec, spec.get(seg)
            if cur is None:
                break
            if key in money:
                currency = _currency(holder) or currency
        else:
            v = _value(cur, segs[-1], base)
            if currency and isinstance(cur, float) and re.fullmatch(r"[0-9]+\.[0-9]{3}", v or ""):
                v += "0"   # a JSON number's point is its decimal mark: 1.659 can't be read as thousands, as the text "1.659" can
            if v is not None:
                out[key] = _with_currency(v, currency) if currency else v
    return out


# Where HTML keeps the value of an ``itemprop`` when it is not the element's text (the microdata section of the HTML standard), for the
# elements the parser keeps.
_MD_ATTR = {"a": "href", "area": "href", "link": "href", "img": "src", "source": "src", "track": "src", "data": "value", "meter": "value"}


def _md_value(c: Node, budget: list[int]) -> str:
    """An itemprop's value as microdata gives it: ``content``, else ``datetime``, else the attribute its element keeps the value in
    (``_MD_ATTR``: a link's ``href``, an image's ``src``, the ``value`` of ``data``), else its text in the order of the page (read until
    it is long enough, and counted against the page's visit budget)."""
    a = c.attrs
    for name in ("content", "datetime", _MD_ATTR.get(c.tag, "")):
        if a.get(name):
            return a[name]
    parts, total = [], 0
    stack: list[Node | str] = [c]
    while stack and budget[0] > 0 and total < MAPPED_CAPS["value"]:
        n = stack.pop()
        if isinstance(n, str):
            if n.strip():
                parts.append(n)
                total += len(n)
            continue
        budget[0] -= 1
        stack.extend(reversed(in_page_order(n)))
    return " ".join(parts)


def _md_add(props: dict, name: str, value) -> None:
    if name not in props:
        props[name] = value
    elif isinstance(props[name], list):
        if len(props[name]) < MAPPED_CAPS["items"]:
            props[name].append(value)
    else:
        props[name] = [props[name], value]


def _md_tokens(node: Node) -> list[str]:
    return node.attrs.get("itemtype", "").split()[:8]


def _md_object(item: Node, budget: list[int]) -> dict:
    """An itemscope as the same shape JSON-LD has: properties by name, a nested itemscope as an object with ``@type``.
    A nested Person is a bare ``{"@type": "Person"}``: its properties are never read."""
    root: dict = {"@type": _md_tokens(item)}
    stack = [(c, root) for c in reversed(item.children)]  # pre-order: a property's first occurrence is the first in the page
    while stack and budget[0] > 0:
        c, target = stack.pop()
        budget[0] -= 1
        names = c.attrs.get("itemprop", "").split()[:4]
        if "itemscope" in c.attrs:
            if not names:
                continue  # an item that is no property of this one is not part of it
            sub: dict = {"@type": _md_tokens(c)}
            for n in names:
                _md_add(target, n, sub)
            if not _is_person(sub):
                stack.extend((k, sub) for k in reversed(c.children))
            continue
        for n in names:
            _md_add(target, n, _md_value(c, budget))
        stack.extend((k, target) for k in reversed(c.children))
    return root


def _microdata_objects(doc: Doc, wanted: frozenset[str]):
    budget = [MD_VISITS]
    for n in doc.find_all(pred=lambda x: "itemscope" in x.attrs):
        types = {_bare(t) for t in _md_tokens(n)}
        if "Person" in types or not types & wanted:
            continue
        if budget[0] <= 0:
            return
        yield _md_object(n, budget)


def _page_of(obj: dict, base: str, heading: str, names: Iterable = ()) -> str:
    """The address of the page an object without a ``url`` is the main thing of, or "": the page it names itself (schema.org's
    ``mainEntityOfPage``), else this page when its one heading is the object's name. Under any other heading the page may be a list
    with one thing on it, so nothing is said, and nothing takes the place of a ``url`` the object gives that is no link. ``names`` are what
    the order reads as its name, for a type that keeps it under another property."""
    if obj.get("url"):
        return ""
    v = obj.get("mainEntityOfPage")
    if isinstance(v, dict) and not _is_person(v):
        v = v.get("@id") or v.get("url")
    if isinstance(v, str) and v.strip():
        said = _link(base, v)
        return said if said and len(said) <= MAX_URL else ""
    return _link(base, base) or "" if _is_named(obj, heading, names) else ""


_ENDING = re.compile(r"\s+[|–—·-]\s+|\s*\|\s*")   # between a thing's name and what a site puts after it


def _without_ending(name: str, heading: str) -> str:
    """The page's heading when the name is that heading with an ending after a dash or a bar (``Oak loom | Used``, ``Oak loom - The Loom
    Shop``), as sites write into their markup; else the name as it is."""
    if heading and len(name) > len(heading) and name.casefold().startswith(heading.casefold()) and _ENDING.match(name, len(heading)):
        return heading
    return name


_NAME_PROPS = ("name", "headline", "title", "legalName")   # where schema.org's types keep a thing's name: an article has a ``headline``, a job a ``title``


def _name_fields(fields: dict[str, tuple[str, ...]]) -> dict[str, tuple[str, ...]]:
    """The order's fields for the thing's name: those read from ``name``, else from the first other property for one, else a field called
    ``name`` or ``title`` wherever it is read from (``itemOffered.name``)."""
    for prop in _NAME_PROPS:
        if found := {n: segs for n, segs in fields.items() if segs == (prop,)}:
            return found
    return {n: segs for n, segs in fields.items() if n in ("name", "title") and segs[-1] not in _URL_PROPS}


def _own_name(fields: dict[str, tuple[str, ...]]) -> list[str]:
    """Those of the order's name fields that surely hold the thing's own name: read from a property for one, or from what an offer is of. A
    field called ``name`` that is read from ``author.name`` or ``brand.name`` holds another's, so it makes no row and gives no address."""
    return [n for n, segs in _name_fields(fields).items() if len(segs) == 1 and segs[0] in _NAME_PROPS or segs == ("itemOffered", "name")]


def _is_named(obj: dict, heading: str, more: Iterable = ()) -> bool:
    """Whether the page's heading is the object's ``name``, or one of ``more``: what the order reads as its name (``_own_name``)."""
    names = [unescape(x) for x in (_scalar(obj.get("name")), *more) if isinstance(x, str) and x]
    return any(_without_ending(name, heading).casefold() == heading.casefold() for name in names)


def _one_thing(told: list[tuple[dict, str]]) -> bool:
    """Whether records, each with its name, tell of one thing: there is one, or all have the same name and no field two of them have
    differs. Without a name nothing says two are one (an article has a ``headline``, a job posting a ``title``), so they are two."""
    if len(told) == 1:
        return True
    seen: dict = {}
    return len({name for _, name in told}) == 1 and bool(told[0][1]) and all(
        seen.setdefault(key, value) == value for rec, _ in told for key, value in rec.items())


def _heading(doc: Doc) -> str:
    """The text of the page's one visible ``h1``; "" when it has none or several."""
    found = [n for n in doc.find_all("h1") if not _hidden(n)][:2]
    return _clip(_md_value(found[0], [1000]), MAPPED_CAPS["value"]) if len(found) == 1 else ""


def _ld_blobs(doc: Doc) -> list:
    return [b for b in (None if _too_deep(raw) else _load(raw) for raw in doc.ld_blocks) if b is not None]


# -- what the data says against what the page shows ----------------------------------------------------------------------------------
# A page's structured data can be older than its text, or hold a placeholder. A value from the data that the visible text speaks against
# is left empty. Nothing is put in its place.
MAX_STRUCK = 50   # struck prices of the data's amounts looked at on one page
MAX_VALUE_SAID = 120   # characters of a line that may say a price
_SAID = re.compile(r"[^\W\d_]+")
_PRICE_PROPS = frozenset({"price", "lowPrice", "highPrice", "minPrice", "maxPrice"})
_TAKEN_BACK = frozenset({"s", "del", "strike"})
_UNSEEN = frozenset({"head", "title", "script", "style", "template", "noscript"})
_APART = frozenset({"nav", "aside", "footer", "button", "select"})   # another thing's price stands here
_SIDE_CLASSES = frozenset("related recommended recommendations similar upsell upsells cookie cookies consent review reviews newsletter delivery "
                          "shipping cart basket minicart".split())
_INLINE = frozenset("a abbr b bdi cite code data del em font i ins label mark meter q s small span strike strong sub sup time u var".split())
_AMOUNT = re.compile(r"(?<![0-9])[0-9]{1,3}(?:[ \u00a0\u2009\u202f.,'’][0-9]{3}(?![0-9]))+(?:[.,][0-9]{1,2}(?![0-9]))?"
                     r"|[0-9]+(?:[.,][0-9]+)?")
_PLAIN_AMOUNT = re.compile(r"[0-9]+(?:[.,][0-9]+)?")
_A_CURRENCY = re.compile(r"[$€£¥₹₽₴₩₺₫₪฿]|\b(?:EUR|USD|GBP|CHF|PLN|SEK|NOK|DKK|CZK|RSD|HUF|RON|JPY|CNY|AUD|CAD|NZD)\b|zł|Kč|\bkr\b|\bFt\b|руб|дин")


def _readings(amount: str) -> set[Decimal]:
    """The numbers an amount may stand for: ``1.890`` is 1890 or 1.89, ``1,890.00`` is 1890 only."""
    s = re.sub(r"[^0-9.,]", "", amount)
    marks = [c for c in s if c in ".,"]
    if not marks:
        return {Decimal(s)}
    if len(set(marks)) == 2:   # the last mark is the decimal one
        cut = max(s.rfind("."), s.rfind(","))
        return {Decimal(re.sub(r"[.,]", "", s[:cut]) + "." + s[cut + 1:])}
    whole, tail = re.sub(r"[.,]", "", s), len(s) - s.rfind(marks[0]) - 1
    if len(marks) > 1:
        return {Decimal(whole)}
    point = Decimal(s.replace(",", "."))
    return {point, Decimal(whole)} if tail == 3 else {point}


def _amounts(text: str) -> set[Decimal]:
    return {n for form in (_AMOUNT, _PLAIN_AMOUNT) for m in form.finditer(text) for n in _readings(m.group())}


def _hides_itself(n: Node) -> bool:
    a = n.attrs
    return "hidden" in a or "aria-hidden" in a and a["aria-hidden"].strip().lower() == "true" or "style" in a and bool(_HIDING_STYLE.search(a["style"]))


def _read_the_page(doc: Doc) -> tuple[str, list[tuple[str, str]], list[tuple[Node, str]]]:
    """One walk over what a reader sees: the text that is not struck through; its lines, each with the tag of its block, without links alone,
    carts, menus and side boxes; and each struck element outside those, with its text."""
    plain: list[str] = []
    lines: list[tuple[str, str]] = []
    line: list[str] = []
    struck: list[tuple[Node, list[str]]] = []
    tag, unlinked = "", False
    stack: list[tuple[Node | str | None, list[str] | None, bool, str, bool]] = [(doc.root, None, False, "", False)]
    left = VISITS
    while stack and left > 0:
        n, into, apart, block, linked = stack.pop()
        if isinstance(n, str):
            if into is not None:
                into.append(n)
                continue
            plain.append(n)
            if not apart and not n.isspace():
                line.append(n)
                tag, unlinked = block, unlinked or not linked
            continue
        if n is None or n.tag not in _INLINE:   # a block begins or ends, or a line breaks
            if line and unlinked:
                lines.append((" ".join(" ".join(line).split()), tag))
            line, unlinked = [], False
        if n is None:
            continue
        left -= 1
        if n.tag in _UNSEEN or n.attrs and _hides_itself(n):   # its ancestors were looked at on the way here
            continue
        apart = apart or n.tag in _APART or bool(n.attrs and (cls := n.attrs.get("class")) and _SIDE_CLASSES & set(_SAID.findall(cls.casefold())))
        linked = linked or n.tag == "a"
        if into is None and not n.children and n.tag not in _INLINE and n.tag not in _TAKEN_BACK:   # most of a dense page: a block of text alone
            if line and unlinked:
                lines.append((" ".join(" ".join(line).split()), tag))
            line, unlinked = [], False
            plain.extend(n.texts)
            if not apart and not linked and n.texts and (own := " ".join(" ".join(n.texts).split())):
                lines.append((own, n.tag))
            continue
        if into is None and n.tag in _TAKEN_BACK:
            into = []
            if not apart:
                struck.append((n, into))
        if n.tag not in _INLINE:
            block = n.tag
            stack.append((None, None, False, "", False))
        stack.extend((c, into, apart, block, linked) for c in reversed(in_page_order(n) if n.texts else n.children))
    if line and unlinked:
        lines.append((" ".join(" ".join(line).split()), tag))
    return " ".join(" ".join(plain).split()), lines, [(n, t) for n, t in ((n, " ".join(" ".join(parts).split())) for n, parts in struck) if t]


def _whole_amounts(text: str) -> set[Decimal]:
    """The readings of the amounts in a text, none taken out of a longer one: "1,890.00" holds no 0, "1 290" no 290."""
    return {n for m in _AMOUNT.finditer(text) if not (re.search(r"[0-9][.,]$", text[max(m.start() - 2, 0):m.start()])
                                                      or re.match(r"[.,][0-9]", text[m.end():m.end() + 2])) for n in _readings(m.group())}


def _struck_as_prices(struck: list[tuple[Node, str]], told: set[Decimal]) -> list[tuple[Node, str, set[Decimal]]]:
    """The struck elements that strike one of the data's amounts as a price: the text names a currency, or is the amount and nothing else."""
    out, found = [], {}
    for node, text in struck:
        if text not in found:
            priced = _A_CURRENCY.search(text) or not any(c.isalnum() for c in _AMOUNT.sub("", text))
            found[text] = _whole_amounts(text) & told if priced else set()
        if found[text]:
            out.append((node, text, found[text]))
    return out


# -- whose price a struck amount is -------------------------------------------------------------------------------------------------
_WORD_OF_A_PRICE_LINE = frozenset("""was now price only just from instead of rrp uvp statt jetzt nur ab old new sale offer our reg regular
    previously save ancien nouveau prix au lieu de antes ahora precio prima ora было стало цена сейчас teraz cena""".split())
_SOLD_OUT = re.compile(r"sold ?out|unavailable|out of stock|ausverkauft|épuisé|agotado|esaurito|распродано|нет в наличии|wyprzedane|uitverkocht")
_OTHER_THINGS = re.compile(r"(?:also|might|may) like|you may|recently viewed|related|similar|bought together|customers|more (?:from|like)|other "
                           r"|ähnliche|auch interessant|похожие")
_ENDS_A_THING = frozenset({"li", "tr", "article", "section", "body", "ul", "ol", "table"})
_PRICED = re.compile(rf"({_A_CURRENCY.pattern})\s?(?:{_AMOUNT.pattern})|(?:{_AMOUNT.pattern})\s?(?:,[-–]\s?)?({_A_CURRENCY.pattern})")
_ONE_CURRENCY = {"€": "eur", "£": "gbp", "$": "usd", "zł": "pln", "kč": "czk"}
_LINE_TEXT = 300   # characters: more is no price line


def _currencies(found) -> set[str]:
    return {_ONE_CURRENCY.get(c.casefold(), c.casefold()) for c in found}


def _unstruck(nodes: list) -> str | None:
    """The visible text of these nodes without what is struck; None when it is longer than a price line."""
    parts, total, stack = [], 0, list(reversed(nodes))
    while stack:
        n = stack.pop()
        if isinstance(n, str):
            parts.append(n)
            total += len(n.strip())
        elif n.tag not in _UNSEEN and n.tag not in _TAKEN_BACK and not _hides_itself(n):
            total += 1   # so that a page of empty elements ends the walk too
            stack.extend(reversed(in_page_order(n)))
        if total > _LINE_TEXT:
            return None
    return " ".join(" ".join(parts).split())


def _price_line(node: Node, text: str, seen: dict) -> Node | None:
    """The element in which another price in the same currency stands beside this struck one, unstruck: in the same line, or in the block
    next to it. None for a price struck alone, sold out, or with other words beside it."""
    wanted = _currencies(m.group() for m in _A_CURRENCY.finditer(text))
    cur = node
    for _ in range(4):
        parent = cur.parent
        if parent is None:
            return None
        if id(parent) not in seen:   # once an element: a page may strike a great number of prices in one
            line = all(c.tag in _INLINE or c.tag == "br" for c in parent.children)
            order = [] if line else in_page_order(parent)
            seen[id(parent)] = line, order, {id(x): i for i, x in enumerate(order)}
        line, order, at = seen[id(parent)]
        if line:
            around = _unstruck([parent])
        else:
            i = at[id(cur)]
            around = _unstruck(order[max(i - 1, 0):i] + order[i + 1:i + 2])
        if around is None or _SOLD_OUT.search(f"{text} {around}".casefold()):
            return None
        other = _currencies(m[1] or m[2] for m in _PRICED.finditer(around))
        if other and (not wanted or other & wanted):
            return parent
        if parent.tag in _ENDS_A_THING or set(_SAID.findall(around.casefold())) - _WORD_OF_A_PRICE_LINE:
            return None
        cur = parent
    return None


def _whose(line: Node, names: list[str]) -> list[int]:
    """Which of the records a price line speaks of. Of one record: not under a heading of other things, nor in a list's item that links
    elsewhere. Of several: the one whose name alone stands in the nearest element with a name."""
    for a in (line, *line.ancestors()):
        for c in a.children:
            if c.tag in ("h1", "h2", "h3", "h4", "h5", "h6") and _OTHER_THINGS.search((_unstruck([c]) or "").casefold()):
                return []
    if len(names) == 1:
        item = next((a for a in (line, *line.ancestors()) if a.tag == "li"), line)
        return [] if any(n.tag == "a" and n.attrs.get("href", "#")[:1] != "#" for n in iter_nodes(item)) else [0]
    for a in (line, *line.ancestors()):
        around = _unstruck([a])
        if around is None:
            break
        found = [i for i, name in enumerate(names) if name and name in around.casefold()]
        if found:
            return found if len({names[i] for i in found}) == 1 else []
    return []


def _struck_for(struck: list[tuple[Node, str]], told: set[Decimal], text: str, names: list[str]) -> list[set[Decimal]]:
    """For each record, the amounts of the data that the page shows struck through in its price line and nowhere unstruck."""
    out: list[set[Decimal]] = [set() for _ in names]
    found = _struck_as_prices(struck, told)
    if not found:
        return out
    shown, seen = _amounts(text), {}
    for node, said, amounts in [f for f in found if f[2] - shown][:MAX_STRUCK]:
        if (line := _price_line(node, said, seen)) is not None:
            for i in _whose(line, names):
                out[i] |= amounts - shown
    return out


def _price_amount(value) -> set[Decimal]:
    """The readings of the one amount in a price from the data; none when it holds no amount or several."""
    found = _AMOUNT.findall(value) if isinstance(value, str) else []
    return _readings(found[0]) if len(found) == 1 else set()


_PRICE_WORDS = frozenset(w for p in ("price", "cost", "fee", "admission", "entry", "entrance", "ticket", "tickets", "preis", "eintritt", "kosten",
                                     "prix", "tarif", "entrée", "precio", "entrada", "prezzo", "ingresso", "prijs", "toegang", "cena", "wstęp",
                                     "цена", "стоимость", "вход", "vstup", "belépés", "ulaz", "inträde", "entré") for w in words(p))
# The whole of what a page's line says when there is nothing to pay: a closed list, so "Free pick-up" or "£0 - ask us" is not on it.
_NOTHING_TO_PAY = (
    "free", "free of charge", "free entry", "free entrance", "free admission", "free event", "entry free", "entry is free", "admission free",
    "admission is free", "no charge", "gratis", "kostenlos", "kostenfrei", "frei", "eintritt frei", "eintritt ist frei", "der eintritt ist frei",
    "freier eintritt", "gratis toegang", "toegang gratis", "gratuit", "gratuite", "entrée gratuite", "entrée libre", "libre", "gratuito", "gratuita",
    "entrada libre", "entrada gratis", "entrada gratuita", "libero", "ingresso libero", "ingresso gratuito", "fri entré", "za darmo", "wstęp wolny",
    "wstęp bezpłatny", "bezpłatny", "bezpłatne", "bezpłatnie", "darmowy", "darmowe", "бесплатно", "свободный", "бесплатный", "вход свободный",
    "вход бесплатный", "свободный вход", "бесплатный вход", "besplatno", "besplatan", "ulaz slobodan", "ulaz besplatan", "slobodan ulaz",
    "besplatan ulaz", "zdarma", "vstup zdarma", "ingyenes", "ingyen", "belépés ingyenes", "a belépés ingyenes")
_FREE = rf"(?:{'|'.join(sorted(map(re.escape, _NOTHING_TO_PAY), key=len, reverse=True))})"
_SIGN = r"(?:[$€£¥₹]|eur|gbp|usd|chf|pln|zł|kč|kr|rsd|din)"
_ZERO = rf"(?:{_SIGN}\s?)?0(?:[.,](?:00?|-|–))?(?:\s?{_SIGN})?"
_HARMLESS = (r"(?:\s*[,;(–—-]\s*(?:booking (?:is )?(?:needed|required|essential|recommended)|no booking (?:needed|required)|all (?:are )?welcome)\)?"
             r"|\s+(?:for all|for everyone|to all))?\s*[.!]?")
_SAYS_NOTHING_TO_PAY = re.compile(rf"(?:{_FREE}|{_ZERO}){_HARMLESS}")
_ALONE = re.compile(rf"(?:{_FREE}|{_SIGN}\s?0(?:[.,](?:00?|-|–))?|0(?:[.,](?:00?|-|–))?\s?{_SIGN}){_HARMLESS}")   # a bare "0" says nothing
_LABEL_AND_NOTHING_TO_PAY = re.compile(rf"(?P<label>[^0-9:$€£¥₹]{{1,40}}?)\s+(?:{_FREE}|{_ZERO}){_HARMLESS}")
# Every line on the list has one of these in it: the quick look that spares the others on a large page.
_MAY_SAY_NOTHING = re.compile("0|free|gratis|kosten|frei|gratu|libre|libero|entré|darmo|bezpłat|свободн|бесплат|besplat|slobod|zdarma|ingye|charge")
# A bare "Free" under one of these words is about that.
_OF_SOMETHING_ELSE = frozenset("""delivery shipping postage returns parking pickup collection wifi wi fi cancellation booking membership setup deposit
    breakfast refreshments versand lieferung livraison envío spedizione доставка dostawa bezorging verzending""".split())


def _nothing_to_pay(lines: list[tuple[str, str]]) -> tuple[set[str], bool]:
    """Looks at the page's lines once: the labels that say there is nothing to pay (``Admission: free``, ``Price 0 €``, a label in the cell or
    line before), and whether a line that is nothing else says so (``Free entry``, ``£0.00``). The word "free" elsewhere says nothing."""
    labels: set[str] = set()
    alone = False
    before, cell_before = "", ""
    for text, tag in lines:
        line, previous, of_cell = text.casefold(), before, cell_before
        before, cell_before = line, tag
        if len(line) > MAX_VALUE_SAID or not _MAY_SAY_NOTHING.search(line):
            continue
        label, colon, value = line.partition(":")
        if colon and value.strip():
            if _SAYS_NOTHING_TO_PAY.fullmatch(value.strip()):
                labels.add(label.strip())
            continue
        if both := _LABEL_AND_NOTHING_TO_PAY.fullmatch(line):
            labels.add(both["label"])
        if not _SAYS_NOTHING_TO_PAY.fullmatch(line):
            continue
        short = previous.rstrip(" :?")
        labels.add(short)
        labelled = previous.endswith(":") or of_cell in ("dt", "th") or (tag == "td" and of_cell == "td")   # then its label decides
        if not labelled and _ALONE.fullmatch(line) and not (len(short) <= 40 and _OF_SOMETHING_ELSE & set(_SAID.findall(short))):
            alone = True
    return {label for label in labels if 0 < len(label) <= 40}, alone


def _says_free(said_free: tuple[set[str], bool], field: str, named: Named) -> bool:
    """Whether one of those lines speaks of this price: its label is one for the price or for admission, or, for a price or admission, the
    line stands alone."""
    labels, alone = said_free
    own = set(words(field.replace("_", " ")))
    if alone and own <= _PRICE_WORDS:   # a bare "Free" is no word about a delivery fee or a deposit
        return True
    for label in labels:
        said = set(words(label))
        if words(label) in named.get(field, ()) or (said <= _PRICE_WORDS | own and said & (_PRICE_WORDS | own)
                                                    and own - _PRICE_WORDS <= said):   # "Admission" is not the delivery fee
            return True
    return False


_A_YEAR_SAID = re.compile(r"(?<![0-9])(?:19|20)[0-9]{2}(?![0-9])")
_SEASONS = ("spring summer autumn fall winter frühling sommer herbst printemps été automne hiver primavera verano otoño invierno "
            "весна весной лето летом осень осенью зима зимой").split()
_MONTH_NAMES = "|".join(sorted(map(re.escape, [*MONTHS, *_SEASONS]), key=len, reverse=True))
_A_MONTH = rf"(?:(?<![^\W\d_])(?:{_MONTH_NAMES})(?![^\W\d_])\.?)"
_A_DAY = r"[0-9]{1,2}(?:st|nd|rd|th|er|\.)?(?:\s?[-–—]\s?[0-9]{1,2}(?:st|nd|rd|th|\.)?)?(?![0-9:])"
# A year that belongs to a day or a month: "8 May 2027", "May 8, 2027", "2027 May 8", "2027-05-08", "08.05.2027". Not "8 May, 2000 hrs".
_YEAR_OF_A_DATE = re.compile(
    rf"{_A_MONTH}(?:\s+{_A_DAY})?\s*,?\s*(?:(?:de|del|of)\s+)?((?:19|20)[0-9]{{2}})(?![0-9])(?!\s?(?:h|hrs?|hours|uhr|uur|ч)\b)"
    rf"|(?<![0-9])((?:19|20)[0-9]{{2}})(?:\s+{_A_MONTH}|[-./][0-9]{{1,2}}[-./][0-9]{{1,2}}(?![0-9]))"
    rf"|(?<![0-9])[0-9]{{1,2}}[-./][0-9]{{1,2}}[-./]((?:19|20)[0-9]{{2}})(?![0-9])")
_IN_BRACKETS = re.compile(r"\([^()]*\)")   # "(updated 3 December 2025)" is not the day of the thing


def _years_of_dates(said: str) -> list[int]:
    return [int(next(filter(None, m.groups()))) for m in _YEAR_OF_A_DATE.finditer(_IN_BRACKETS.sub(" ", said.casefold()))]


# A time told in UTC just before or after New Year, and the day on the other side of it.
_AT_NEW_YEAR = re.compile(r"([0-9]{4})-(12-31|01-01)T[0-9:.]+(?:Z|\+00:?00)")


def _across_new_year(value: str, said: str) -> bool:
    if not (m := _AT_NEW_YEAR.fullmatch(value)):
        return False
    of, day, year = (1, "1", int(m[1]) + 1) if m[2] == "12-31" else (12, "31", int(m[1]) - 1)
    month = f"(?:{'|'.join(map(re.escape, (name for name, n in MONTHS.items() if n == of)))})"
    text = said.casefold()
    return year in _years_of_dates(said) and bool(
        re.search(rf"(?<![0-9]){day}(?![0-9])\.?\s*{month}|{month}\s+{day}(?![0-9])|{year}-{'01-01' if day == '1' else '12-31'}", text))


def _another_year(value: str, said: str) -> bool:
    """Whether the page's value names days or months with their year, and none of the data's years is among them or between them."""
    years = _years_of_dates(said)
    told = [int(y) for y in _A_YEAR_SAID.findall(value)]
    return bool(years and told) and not any(min(years) <= y <= max(years) for y in told)


def _without_doubted(doc: Doc, how, fields: dict[str, tuple[str, ...]], money: frozenset[str], recs: list[dict],
                     from_data: list[set[str]], own: bool) -> None:
    """Takes out of the records the values from the data (``from_data`` names them, record by record) that the page speaks against:
    a price the page shows only struck through beside another price, and a price of 0 no label of the page's own says,
    and, on a page about one thing, a date of another year than the one its label shows
    (``own``). A page with no visible text raises no doubt."""
    prices = [n for n, segs in fields.items() if n in money or segs[-1] in _PRICE_PROPS]
    dates = [n for n in _dates(how) if own and n in from_data[0] and isinstance(recs[0].get(n), str)]
    if not dates and not any(n in had for had in from_data for n in prices):
        return
    text, lines, struck = _read_the_page(doc)
    if not text and not struck:
        return
    if dates and any(_another_year(recs[0][n], year) for year in {f"May {y}" for y in _years_of_dates(text)} for n in dates):
        [rec] = recs   # the page names another year somewhere: does the label of the field say it
        for n, said in beside(doc, dates, [VISITS], _dates(how), _named(how), sorted({*fields, *_labelled(how, fields)})).items():
            if _another_year(rec[n], said) and not _across_new_year(rec[n], said):
                del rec[n]
    told = {a for rec, had in zip(recs, from_data, strict=True) for n in prices if n in had and n in rec
            for v in (rec[n] if isinstance(rec[n], list) else [rec[n]]) for a in _price_amount(v)}
    called = _name_fields(fields)
    names = [next((" ".join(unescape(rec[n]).casefold().split()) for n in called if isinstance(rec.get(n), str)), "") for rec in recs]
    gone = _struck_for(struck, told, text, names)
    named = _named(how)
    free: dict[str, bool] = {}
    said_free: tuple[set[str], bool] | None = None
    def doubt(i: int, field: str, value) -> bool:
        nonlocal said_free
        amount = _price_amount(value)
        if amount & gone[i]:
            return True
        if amount != {0}:
            return False
        if field not in free:
            said_free = said_free or _nothing_to_pay(lines)
            free[field] = _says_free(said_free, field, named)
        return not free[field]

    for i, (rec, had) in enumerate(zip(recs, from_data, strict=True)):
        for n in [n for n in prices if n in had and n in rec]:
            values = rec[n] if isinstance(rec[n], list) else [rec[n]]
            if all(doubt(i, n, v) for v in values):
                del rec[n]


def mapped(doc: Doc, base: str, how, left: list[int] | None = None) -> list[dict]:
    """The records an order's ``how.structured`` block reads from a page: for each JSON-LD object of a listed type, then
    each microdata item whose itemtype ends in a listed type, a dict of the mapped fields that have a value (raw strings
    cut to ``MAPPED_CAPS``, or lists of strings). At most ``MAX_RECORDS``; none when the block asks for nothing or the page
    has no such object. Person objects are skipped wherever they are, and their properties are never read. A pointer to a node told
    elsewhere on the page is followed (``_nodes_by_id``), an object that gives no ``url`` has the address of its own page where the
    page says which that is (``_page_of``), a JSON-LD object told as a part of another is part of it (``_whole``), and an offer's price may
    be in its ``priceSpecification`` (``_price_told``).
    ``left``, when given, gets the number of further records the page lists past ``MAX_RECORDS``."""
    spec = _spec(how)
    if spec is None:
        return []
    wanted, fields, money = spec
    addresses = [name for name, segs in fields.items() if segs == ("url",)]
    called, own_name = _name_fields(fields), _own_name(fields)
    towns = [n for n in _labelled(how, fields) if n in _TOWN_FIELDS and n not in fields]
    blobs = _ld_blobs(doc)
    nodes: dict[str, dict] | None = None
    wholes: dict[int, dict] | None = None
    heading: str | None = None
    people: set[str] = set()   # the fields whose path meets a Person: left empty, so the page's text does not fill them either
    out: list[tuple[dict, str, str]] = []   # each record, and for one without its ``url`` the page it is the main thing of, and its name

    def find(ref: str) -> dict | None:
        nonlocal nodes
        if nodes is None:   # once a page, and only for a page with such a pointer
            nodes = _nodes_by_id(blobs, base)
        return nodes.get(_node_id(ref, base))

    def whole(obj: dict, seg: str) -> dict | None:
        nonlocal wholes
        if not _PART_OF.fullmatch(seg):
            return None
        if wholes is None:   # once a page, and only for an order that asks what a thing is part of
            wholes = _wholes(blobs)
        return _whole(obj, seg, wholes)

    over: set[str] = set()

    def take(obj) -> bool:
        nonlocal heading
        rec, page = _read(obj, fields, base, money, find, whole), ""
        if rec and any(n not in rec for n in addresses):
            if heading is None:
                heading = _heading(doc)
            page = _page_of(obj, base, heading, [rec.get(n) for n in own_name])
        if rec and towns and (town := _own_town(obj, find)):
            rec.update({n: town for n in towns if n not in rec})
        for n in [n for n, segs in fields.items() if n in rec and _may_name_a_person(obj, n, segs, find)]:
            del rec[n]
        if len(out) < MAX_RECORDS:
            people.update(n for n, segs in fields.items() if n not in rec and _person_at(obj, segs, find))
        entry = (rec, page, unescape(_scalar(obj.get("name"))) if page else "")
        if rec and entry not in out:
            if len(out) < MAX_RECORDS:
                out.append(entry)
            else:
                over.add(repr(entry))
        return left is None and len(out) >= MAX_RECORDS

    def all_taken() -> None:
        for blob in blobs:
            for obj in _walk(blob, ordered=True):
                if not _is_person(obj) and _types(obj) & wanted and take(obj):
                    return
        for obj in _microdata_objects(doc, wanted):
            if take(obj):
                return

    all_taken()
    if left is not None:
        left.append(len(over))
    claims: dict[str, list[tuple[dict, str]]] = {}
    for rec, page, name in out:
        if page:
            claims.setdefault(page, []).append((rec, name))
    for page, told in claims.items():
        if _one_thing(told):   # two things can't both be the main thing of one page: neither gets its address
            for rec, _ in told:
                rec.update({n: page for n in addresses if n not in rec})
    recs = [rec for rec, _, _ in out]
    from_data = [set(rec) for rec in recs]   # what the page's text fills below is not doubted
    own = False   # one record, and the page's own: only then does a label on the page speak of it
    if len(recs) == 1:   # of several, an ending may be what tells them apart ("Oak loom - 60 cm", "Oak loom - 90 cm")
        [rec] = recs
        heading = _heading(doc) if heading is None else heading
        rec.update({n: _without_ending(unescape(rec[n]), heading) for n in called if isinstance(rec.get(n), str)})
        labelled = [n for n in _labelled(how, fields) if n not in rec and n not in people]
        own = _is_the_pages(rec, called, addresses, heading, base)
        if labelled and own:
            told = beside(doc, labelled, [VISITS], _dates(how), _named(how), sorted({*fields, *_labelled(how, fields)} - people))
            rec.update(_with_room(rec, {n: v for n, v in told.items() if not for_a_person(n)}))
            _with_town(doc, blobs, base, how, recs, labelled)
            _without_doubted(doc, how, fields, money, recs, from_data, own)
            return recs
    if recs and called and how.get("recipes") != "on":
        _filled_from_rows(doc, base, how, fields, recs, people)
    _without_doubted(doc, how, fields, money, recs, from_data, own)
    return recs


def _filled_from_rows(doc: Doc, base: str, how, fields: dict[str, tuple[str, ...]], recs: list[dict], people: set[str]) -> None:
    """Fills the fields a page's structured records leave empty from its rows and blocks (``shown.rows``): from the row with the same name, when
    both have that name once and their addresses don't differ. Adds no record, name or address."""
    called, addresses = _name_fields(fields), [n for n, segs in fields.items() if segs == ("url",)]
    names = [n for n in _labelled(how, fields) if n not in people]
    if not names or all(n in rec for rec in recs for n in names):
        return
    said = [next((unescape(rec[n]) for n in called if isinstance(rec.get(n), str)), "") for rec in recs]
    rows = _shown(doc, base, how, called, names)
    for name, url, more in rows:
        same = [i for i, x in enumerate(said) if x and _same_name(x, name)]
        if len(same) == 1 and sum(_same_name(said[same[0]], x) for x, _, _ in rows) == 1:
            rec = recs[same[0]]
            if not url or all(rec.get(n, url).partition("#")[0].rstrip("/") == url.partition("#")[0].rstrip("/") for n in addresses):
                rec.update(_with_room(rec, {n: v for n, v in more.items() if n not in rec and not for_a_person(n)}))


def _same_name(a: str, b: str) -> bool:
    """The same but for spaces and capitals. "Oak desk - large" is not "Oak desk": the ending may tell two sizes apart."""
    return " ".join(a.split()).casefold() == " ".join(b.split()).casefold()


# -- the town of the business a page is of -----------------------------------------------------------------------------------
#
# A shop's or a shelter's page often says only in its business data which town it is in, and what it offers is there. So a field for a town
# that is still empty takes that town, when the page leaves no doubt about it. Only the town is taken from an address, never its street.
_TOWN_FIELDS = frozenset({"town", "city", "place", "location"})
# schema.org's LocalBusiness and the kinds of it whose things are where the business is. Left out are the agents, movers, trades and
# lawyers: what they offer is elsewhere, or they are often one person.
_BUSINESSES = frozenset("""
    LocalBusiness AnimalShelter ArchiveOrganization ChildCare DryCleaningOrLaundry InternetCafe Library RecyclingCenter ShoppingCenter
    AutomotiveBusiness AutoBodyShop AutoDealer AutoPartsStore AutoRental AutoRepair AutoWash GasStation MotorcycleDealer MotorcycleRepair
    EntertainmentBusiness AmusementPark ArtGallery Casino ComedyClub MovieTheater NightClub
    FoodEstablishment Bakery BarOrPub Brewery CafeOrCoffeeShop Distillery FastFoodRestaurant IceCreamShop Restaurant Winery
    HealthAndBeautyBusiness BeautySalon DaySpa HairSalon HealthClub NailSalon TattooParlor
    LodgingBusiness BedAndBreakfast Campground Hostel Hotel Motel Resort SkiResort VacationRental
    SportsActivityLocation BowlingAlley ExerciseGym GolfCourse PublicSwimmingPool SportsClub StadiumOrArena TennisComplex
    Store BikeStore BookStore ClothingStore ComputerStore ConvenienceStore DepartmentStore ElectronicsStore Florist FurnitureStore GardenStore
    GroceryStore HardwareStore HobbyShop HomeGoodsStore JewelryStore LiquorStore MensClothingStore MobilePhoneStore MovieRentalStore MusicStore
    OfficeEquipmentStore OutletStore PawnShop PetStore ShoeStore SportingGoodsStore TireShop ToyStore WholesaleStore""".split())
_WHOSE = ("seller", "offeredBy", "vendor", "merchant", "provider", "soldBy", "broker")                        # who offers a thing
_WHERE = ("location", "availableAtOrFrom", "itemLocation", "contentLocation", "jobLocation")                 # where a thing is


def _town(blobs: list, base: str, budget: int = 20_000) -> str:
    """The town of the one business this page is of, by its JSON-LD; "" when there is any doubt: no such business or two, two towns on the
    page, an address in one text, someone else who offers a thing or another place where one is, a business that is a person, an event or a
    job that doesn't say where, or more data than the budget reaches."""
    nodes = _nodes_by_id(blobs, base)
    found: list[dict] = []
    towns: set[str] = set()
    others: list[tuple[str, object]] = []
    stack = list(blobs)
    while stack:
        budget -= 1
        if budget < 0:
            return ""
        cur = stack.pop()
        if isinstance(cur, list):
            stack.extend(cur)
        if not isinstance(cur, dict) or _is_person(cur):
            continue
        types = _types(cur)
        if types & _BUSINESSES and cur.keys() - {"@id", "@type"}:
            found.append(cur)
        if cur.get("addressLocality") is not None:
            towns.add(_town_name(cur))
        if (any(t.endswith("Event") for t in types) or types & _EXTRA_EVENT_TYPES) and not cur.get("location"):
            return ""
        if "JobPosting" in types and not cur.get("jobLocation"):
            return ""
        others += [(key, x) for key in (*_WHOSE, *_WHERE) if cur.get(key) for x in (cur[key] if isinstance(cur[key], list) else [cur[key]])]
        stack.extend(v for v in cur.values() if isinstance(v, (dict, list)))
    ids = {_node_id(x["@id"], base) for x in found if isinstance(x.get("@id"), str)}
    names = {_scalar(x.get("name")).casefold() for x in found} - {""}
    if not found or len(ids) > 1 or len(names) > 1 or len({t.casefold() for t in towns}) != 1 or "" in towns or ids - nodes.keys():
        return ""
    told = [a for x in found if (a := _told(x.get("address"), lambda ref: nodes.get(_node_id(ref, base)))) is not None]
    if not told or not all(isinstance(a, dict) and a.get("addressLocality") for a in told):
        return ""
    for key, x in others:
        if isinstance(x, dict):
            same = not _is_person(x) and (_scalar(x.get("name")).casefold() in names
                                          or isinstance(x.get("@id"), str) and _node_id(x["@id"], base) in ids
                                          or key in _WHERE and isinstance(a := x.get("address"), dict) and bool(a.get("addressLocality")))
        else:
            same = isinstance(x, str) and (x.casefold() in names or _node_id(x, base) in ids)
        if not same:
            return ""
    return _town_name(told[0])


def _town_name(address: dict) -> str:
    v = address.get("addressLocality")
    text = _WS.sub(" ", unescape(v)).strip() if isinstance(v, str) else ""
    return text if is_a_town(text) and not _FILLER.fullmatch(text) else ""


_ORGANISED = re.compile(r"Organization|Business|Corporation|Store|Shop|School|University|College|Library|Museum|Club|Team|Group|NGO|Place|Agency")


_PARTICLE = re.compile(r"\s(?:(?:de|der|den|di|da|del|della|dos|du|la|le|ten|ter|van|von|zu)\s)+")   # "Jan de Vries"
_BEHIND = (*_WHOSE, "hiringOrganization", "employer", "organizer", "organiser", "performer", "performers", "author", "host")   # who may have a thing at home


def _from_a_home(obj: dict, find: Callable[[str], dict | None]) -> bool:
    """Whether a private person or a household may be behind a thing or an offer of it: a Person, a text or a name like one, or a pointer to
    something the page doesn't tell (``_nodes_by_id`` leaves people out)."""
    offers = obj.get("offers")
    for of in (obj, *(o for o in (offers if isinstance(offers, list) else [offers])[: MAPPED_CAPS["scan"]] if isinstance(o, dict))):
        for key in _BEHIND:
            for who in (of[key] if isinstance(of.get(key), list) else [of.get(key)])[: MAPPED_CAPS["scan"]]:
                who = _told(who, find)
                if isinstance(who, dict) and not _types(who) and isinstance(who.get("name"), str):
                    who = who["name"]   # nothing says it is an organisation
                if isinstance(who, str) and a_home(_PARTICLE.sub(" ", who)):
                    return True
                if isinstance(who, dict) and (_is_person(who) or not who.keys() - {"@id", "@type"} or _named_as_a_home(who, whole=False)):
                    return True
    return False


def _named_as_a_home(thing: dict, whole: bool = True) -> bool:
    """Whether a place's name is a person's or a home's; for an organisation (not ``whole``) only a household's, as "Fen Walks" has the
    capitals of a person's name too."""
    name = thing.get("name")
    return any(isinstance(n, str) and a_home(n if whole else n.lower()) for n in (name if isinstance(name, list) else [name]))


def _own_town(obj: dict, find: Callable[[str], dict | None]) -> str:
    """The town a thing's own data puts it in (its ``location`` or ``jobLocation``); "" without one, with two, when a place has none, or when
    it may be a private person's home, a person's name or a street."""
    if _from_a_home(obj, find):
        return ""
    places = [p for key in ("location", "jobLocation") for p in (obj.get(key) if isinstance(obj.get(key), list) else [obj.get(key)]) if p]
    towns = []
    for p in places[:20]:
        p = _told(p, find)
        a = _told(p.get("address"), find) if isinstance(p, dict) and not _is_person(p) and not _named_as_a_home(p) else None
        towns.append(_town_name(a) if isinstance(a, dict) else "")
    return towns[0] if towns and not may_be_private(towns[0]) and len(places) <= 20 and len({t.casefold() for t in towns}) == 1 else ""


def _md_doubt(doc: Doc, town: str) -> bool:
    """Whether the page's microdata names who offers a thing, where one is, or another town."""
    for n in doc.find_all(pred=lambda x: "itemprop" in x.attrs):
        props = set(n.attrs["itemprop"].split())
        if props & {*_WHOSE, *_WHERE} or "addressLocality" in props and _clip(_md_value(n, [100]), 100).casefold() != town.casefold():
            return True
    return False


def _with_town(doc: Doc, blobs: list, base: str, how, recs: list[dict], names: list[str]) -> None:
    """Fills the empty fields for a town in ``recs`` (``_town``). A page that has a label for the field, with a value or not, says itself where
    its things are: what it says was read, or left out for a reason."""
    empty = [n for n in names if n in _TOWN_FIELDS and any(n not in rec for rec in recs)]
    if not empty or not (town := _town(blobs, base)) or _md_doubt(doc, town):
        return
    said = speaks_of(doc, empty, [VISITS], _named(how))
    for rec in recs:
        rec.update(_with_room(rec, {n: town for n in empty if n not in rec and n not in said}))


def _person_at(obj: dict, segs: tuple[str, ...], find: Callable[[str], dict | None] | None) -> bool:
    """Whether a field's path meets a Person, at its end or on the way."""
    cur = [obj]
    for seg in segs:
        told = [_told(x.get(seg), find) for x in cur]
        cur = [x for v in told for x in (v if isinstance(v, list) else [v]) if isinstance(x, dict)][: MAPPED_CAPS["scan"]]
        if any(_is_person(x) for x in cur):
            return True
    return False


def _may_name_a_person(obj: dict, field: str, segs: tuple[str, ...], find: Callable[[str], dict | None] | None) -> bool:
    """Whether a field for a person (by its own name or a property on its path) gets a text that no organisation on the path vouches for."""
    if segs[-1] in _URL_PROPS or not (for_a_person(field) or any(map(for_a_person, segs))):
        return False
    cur = [obj]
    for seg in segs:
        told = [_told(x.get(seg), find) for x in cur]
        named = [x for v in told for x in (v if isinstance(v, list) else [v]) if x and not _is_person(x)][: MAPPED_CAPS["scan"]]
        if named and isinstance(named[0], dict) and _ORGANISED.search(" ".join(_types(named[0]))):
            return False   # the value is the first one's that is no Person
        cur = [x for x in named if isinstance(x, dict)]
    return True


def _labelled(how, fields: dict[str, tuple[str, ...]]) -> list[str]:
    """The fields that may be read where the page shows their name as a label: those without a path (``sent_how`` names them) and the
    mapped ones, but not a record's name and links, which have places of their own."""
    s = how.get("structured")
    unmapped = s.get("shown") if isinstance(s.get("shown"), list) else []
    called = _name_fields(fields)
    names = [n for n, segs in fields.items() if n not in called and segs[-1] not in _URL_PROPS]
    names += [n for n in unmapped if isinstance(n, str) and 0 < len(n) <= MAPPED_CAPS["name"] and n not in fields]
    return names[: MAPPED_CAPS["fields"]]


_MARKED = re.compile(r"[0-9][.,][0-9]{3}(?![0-9])")
_FIGURE = re.compile(r"[0-9][/.-] ?[0-9]{1,2}[/.-] ?[0-9]")


def _dates(how) -> list[str]:
    named = how["structured"].get("dates")
    return [n for n in named if isinstance(n, str)] if isinstance(named, list) else []


def _numbers(how) -> list[str]:
    named = how["structured"].get("numbers")
    return [n for n in named if isinstance(n, str)] if isinstance(named, list) else []


def _with_the_years(doc: Doc, recs: list[dict], how) -> None:
    """A day without its year in a date field gets the one year of the page's heading ("Concerts 2027"), when its weekday agrees."""
    if not recs or (year := year_of(_heading(doc))) is None:
        return
    for name in _dates(how):
        for r in recs:
            if isinstance(r.get(name), str):
                r[name] = finished(name, r[name], year)


def _with_the_figures(doc: Doc, recs: list[dict], how, lang: str) -> None:
    """A date field's day in figures (``07.03.2027``) as year-month-day, where it has one reading. The page's order counts only for a text the
    page shows: markup may be written by a plugin with another country's order."""
    if not any(isinstance(v := r.get(name), str) and _FIGURE.search(v) for name in _dates(how) for r in recs):
        return
    shown = " ".join(doc.text(MAX_TEXT).split())
    first = day_first(lang, shown)
    for name in _dates(how):
        for r in recs:
            if isinstance(v := r.get(name), str):
                r[name] = in_figures(name, v, first if " ".join(v.split()) in shown else None, shown)


def _without_the_marks(doc: Doc, recs: list[dict], how, lang: str) -> None:
    """A number field's whole number in groups of three (``3.418 m``) without the mark, where the page settles what the mark means. Only
    a text the page shows is settled: markup writes decimals with a point in every language. An ``int`` field takes a comma there for thousands, so
    on a page that writes its decimals with one the text is changed (``values.doubted``), which leaves the field empty."""
    names = _numbers(how)
    if not any(isinstance(v := r.get(name), str) and _MARKED.search(v) for name in names for r in recs):
        return
    shown = " ".join(doc.text(MAX_TEXT).split())
    for name in names:
        for r in recs:
            if isinstance(v := r.get(name), str) and _MARKED.search(v):
                told = ungrouped(v, groups_with(lang, shown, v)) if " ".join(v.split()) in shown else v
                r[name] = doubted(v) if told == v and comma_decimals(lang, shown) else told


def _with_whole_euros(doc: Doc, recs: list[dict], how, lang: str) -> None:
    """A ``money`` field's ``7.350 €`` without the point, where the page shows it so and its other prices say that a point marks thousands."""
    names = [n for key in ("money", "prices") if isinstance(said := how["structured"].get(key), list) for n in said if isinstance(n, str)]
    if not any(isinstance(v := r.get(name), str) and _MARKED.search(v) for name in names for r in recs):
        return
    shown = " ".join(doc.text(MAX_TEXT).split())
    for name in names:
        for r in recs:
            if isinstance(v := r.get(name), str) and _MARKED.search(v):
                own = re.escape(" ".join(v.split()))
                if re.search(rf"(?<![\w.,]){own}(?!\w|[.,][0-9]|\s?/)", shown):
                    r[name] = euros_ungrouped(lang, shown, name, v)


def _named(how) -> Named:
    """The labels the order names for its fields (``how.structured.labels``), each as its words. One the order's own check refuses is left out
    here too."""
    told, roles = how["structured"].get("labels"), how["structured"].get("parts")
    return Named({n: frozenset(said for x in labels[:MAX_NAMED] if isinstance(x, str) and (said := words(x)) and not refused(x))
                  for n, labels in told.items() if isinstance(labels, list)} if isinstance(told, dict) else {},
                 roles if isinstance(roles, dict) else None)


def _with_room(rec: dict, more: dict[str, str]) -> dict[str, str]:
    """The values read by their labels, without the longest ones when the record would not fit its hand-off line with them: a record over
    the line's size is dropped whole (``fit_mapped``), and it had a place without them."""
    kept = dict(more)
    while kept and _json_bytes({**rec, **kept}, ascii_only=False) > MAPPED_RECORD_BYTES:
        del kept[max(kept, key=lambda n: len(kept[n]))]
    return kept


def _is_the_pages(rec: dict, called: Iterable[str], addresses: list[str], heading: str, base: str) -> bool:
    """Whether a record is what its page is about: it has the page's one heading as its name, and no address of another page."""
    here = _link(base, base)
    return bool(heading) and any(str(rec.get(n, "")).casefold() == heading.casefold() for n in called) and all(
        rec.get(n, here) == here for n in addresses)


def _shown(doc: Doc, base: str, how, called: Iterable[str], names: list[str]) -> list[tuple[str, str | None, dict[str, str]]]:
    """The rows and blocks a page shows with labels, each with its name, its own link and its values."""
    named = _named(how)
    heads = frozenset(label for n in called for label in named.get(n, ()))
    return shown_rows(doc, names, lambda href: _link(base, href), [VISITS], _dates(how), named, heads, numbers=_numbers(how))


# What a site's own frame says of itself on any page. Data of any other type says that the page is about something else, or has a person on it.
_FRAME = frozenset("""WebSite WebPage ItemPage BreadcrumbList ListItem SearchAction EntryPoint ImageObject PropertyValueSpecification Organization
                      PostalAddress""".split())


def _only_a_frame(doc: Doc) -> bool:
    """Whether a page's data leaves it open that the page is about one thing: no type in it but those of a site's frame, and not called an
    article or a profile."""
    if _meta(doc, "og:type").strip().lower() in ("article", "profile") or _meta(doc, "article:published_time", "author", "article:author"):
        return False
    stack: list = [None if _too_deep(raw) else _load(raw) for raw in doc.ld_blocks]
    if None in stack or any({_bare(t) for t in _md_tokens(n)} - _FRAME for n in iter_nodes(doc.root) if "itemtype" in n.attrs):
        return False   # a block that can't be read may name a person
    budget = 20_000
    while stack and budget > 0:
        budget -= 1
        cur = stack.pop()
        if isinstance(cur, dict):
            if _types(cur) - _FRAME or cur.keys() & {"author", "creator"}:
                return False
            stack.extend(cur.values())
        elif isinstance(cur, list):
            stack.extend(cur)
    return budget > 0


def _the_one_thing(doc: Doc, base: str, how, fields: dict[str, tuple[str, ...]], called: list[str], names: list[str]) -> list[dict]:
    """The record of a page about one single thing (``shown.one_thing``), for an order that requires a fact beside the name and the address."""
    needs = how["structured"].get("needs")
    if not isinstance(needs, list) or not needs or how.get("recipes") == "on" or not _only_a_frame(doc):
        return []
    found = one_thing(doc, names, needs, [VISITS], _dates(how), _named(how), sorted(n for n in {*fields, *names} if not for_a_person(n)))
    if found is None:
        return []
    page = _link(base, base)
    own = {**dict.fromkeys(called, found[0]), **{n: page for n, segs in fields.items() if segs == ("url",) and page}}
    more = _with_room(own, found[1])
    return [{**own, **more}] if more == found[1] else []


def shown_records(doc: Doc, base: str, how) -> list[dict]:
    """The records of a page without structured data: the rows of its tables and its blocks, read by their labels (``shown.rows``), or the
    one thing the page is about (``_the_one_thing``). A row's link is its name's, else the page's own address. An order that reads the name
    from another property than ``name`` is for things that have a title, so for it a name that may be a person's makes no row, unless its
    column says otherwise."""
    spec = _spec(how)
    if spec is None:
        return []
    fields = spec[1]
    called = _own_name(fields)
    names = _labelled(how, fields)
    if not called or not names:
        return []
    page = _link(base, base)
    by_name = any(fields[n] == ("name",) for n in called)
    named = _named(how)
    heads = frozenset(label for n in called for label in named.get(n, ()))
    out: list[dict] = []
    for name, url, rec in shown_rows(doc, names, lambda href: _link(base, href), [VISITS], _dates(how), named, heads, not by_name, _numbers(how)):
        address = url or page
        own = {**dict.fromkeys(called, name), **{n: address for n, segs in fields.items() if segs == ("url",) and address}}
        rec = {**own, **_with_room(own, rec)}
        if rec not in out:
            out.append(rec)
    if out and _TOWN_FIELDS & set(names):
        here = [r for r, own in ((r, [r[n] for n, segs in fields.items() if segs == ("url",) and n in r]) for r in out)
                if all(urlsplit(u).netloc == urlsplit(page or "").netloc for u in own)]
        _with_town(doc, _ld_blobs(doc), base, how, here, names)
    return out or _the_one_thing(doc, base, how, fields, called, names)


# What fits. Each mapped record must go out on one hand-off line (``handoff.MAX_LINE`` bytes, the line written with
# ``json.dumps(line, ensure_ascii=False)``): the line is the record's ``fields`` plus an envelope of keys and the values that are
# not fields, so the record gets what the envelope's worst case leaves. Bytes are counted encoded as UTF-8, not characters.
HANDOFF_MAX_LINE = 4096      # handoff.MAX_LINE (a test keeps the two equal)
LINE_ENVELOPE = (
    107    # the line's keys, quotes, colons and commas with every value empty: {"v": 2, "id": "", "order": "", "fields": , ...}
    + 24   # id: a hash cut to 24 characters (handoff.CAPS["id"])
    + 40   # order: an order id, at most 40 characters (store.MAX_ORDER_ID)
    + 253  # site: a host name, at most 253 characters
    + 2048  # page: the page's URL, at most 2048 characters (RECORD_CAPS["url"])
    + 8    # stage: "admitted", the longest of "trial" and "admitted"
    + 18   # found_at: a time as a float, with room for more digits than today's 14
    + 512  # taint: the codes of the detectors a page tripped (all of today's codes as one list take 332 bytes)
    + 1)   # the newline that ends the line: the writer appends json + "\n" and MAX_LINE counts it
MAPPED_RECORD_BYTES = HANDOFF_MAX_LINE - LINE_ENVELOPE   # the most a mapped record's JSON may be: one over is dropped, never cut
# The whole answer is checked against ``max_output``, which is never under this (sandbox.limits_from, SandboxLimits). The mapped
# list may use only what the rest of the answer leaves of it, so it can't make the parent refuse a page's links and events.
ANSWER_FLOOR = 2_000_000
ANSWER_RESERVE = 2_048       # for the ``mapped`` and ``mapped_notes`` keys and their punctuation


def _json_bytes(v, *, ascii_only: bool) -> int:
    return len(json.dumps(v, ensure_ascii=ascii_only).encode("utf-8"))


def _within_value_cap(rec: dict) -> tuple[dict, int]:
    """The record without any value over ``MAPPED_CAPS["value"]`` characters, and how many were left out. Only a link can be
    that long (it is kept whole up to ``MAX_URL``, never cut); the parent takes no value over the cap and would refuse the
    whole answer for it, so such a link is left out here, as a link too long is left out of ``links``."""
    cap, cut, out = MAPPED_CAPS["value"], 0, {}
    for k, v in rec.items():
        if isinstance(v, list):
            kept = [x for x in v if len(x) <= cap]
            cut += len(v) - len(kept)
            if kept:
                out[k] = kept
        elif len(v) <= cap:
            out[k] = v
        else:
            cut += 1
    return out, cut


def fit_mapped(recs: list[dict], answer: dict) -> tuple[list[dict], list[str]]:
    """The mapped records that may go out, and notes saying what was dropped. A record whose JSON, as a hand-off line carries
    it, is over ``MAPPED_RECORD_BYTES`` is dropped whole (a cut value would be a wrong value). Then records are kept in order
    for as long as the whole answer (written as ``sandbox_main`` writes it) stays under ``ANSWER_FLOOR``; the rest are dropped.
    ``answer`` is the answer so far, without ``mapped``: its links, events and texts are never given up for these."""
    room = ANSWER_FLOOR - ANSWER_RESERVE - _json_bytes(answer, ascii_only=True)
    keep: list[dict] = []
    too_big = no_room = long_links = 0
    for r in recs:
        r, cut = _within_value_cap(r)
        long_links += cut
        if not r:
            continue
        if _json_bytes(r, ascii_only=False) > MAPPED_RECORD_BYTES:
            too_big += 1
            continue
        cost = _json_bytes(r, ascii_only=True) + 2
        if cost > room:
            no_room += 1
            continue
        room -= cost
        keep.append(r)
    notes = []
    if long_links:
        notes.append(f"{long_links} mapped link(s) dropped: over {MAPPED_CAPS['value']} characters, more than the parent takes of a value")
    if too_big:
        notes.append(f"{too_big} mapped record(s) dropped: over {MAPPED_RECORD_BYTES} bytes, more than one hand-off line holds")
    if no_room:
        notes.append(f"{no_room} mapped record(s) dropped: the page's answer had no room for them")
    return keep, notes


# --- recipes ------------------------------------------------------------------------------------------------------------------
# A recipe (``ninshubur/recipes.py``, docs/design/recipes/SPEC.md) says where each field of one order sits on one site's pages of one
# URL shape. It reaches this module as data, in the ``how`` block (``how["recipe"]``, its wire form), and is checked again here
# against the closed set below before a node is visited: one this side does not accept is not used. ``recipes.from_data`` runs the
# same checks (it imports them from here), so a recipe the store took is one the sandbox takes.
#
# What a recipe can do is follow steps (a tag, classes, one kept attribute, a position, child or descendant) and take one node's
# visible text or one kept attribute, cut by two literal texts. There is no expression, no constant, no join and no URL in it:
# every value is one contiguous piece of one visible node's text or attribute, or the page's own address. A field may read above its
# record (``from: above``: the heading over a list, the page's title): the same path, takes and cuts, from the page's root.
RECIPE_CAPS = {"steps": 6, "fields": 30, "classes": 4, "nth": 50, "cut": 40, "token": 80, "attr": 200}
RECIPE_VISITS = 200_000   # nodes one page's recipe may visit, the walks and the text reads together
RECIPE_TEXT = 4_000       # characters of one node's visible text read for a value (a value is at most MAPPED_CAPS["value"])
RECIPE_WIRE_KEYS = ("id", "v", "record", "fields", "need")
RECIPE_STEP_KEYS = ("tag", "class", "attr", "nth", "in")
RECIPE_FIELD_KEYS = ("path", "from", "take", "after", "before")
RECIPE_ATTRS = ("itemprop", "name", "property", "rel", "type", "title", "alt")
RECIPE_TAKES = ("text", "href", "content", "datetime", "title", "alt", "page")
RECIPE_ID = re.compile(r"^[a-z][a-z0-9-]{2,39}\Z")       # as an order id (schemas.ORDER_ID); \Z: $ lets a final newline through
RECIPE_FIELD = re.compile(r"^[a-z][a-z0-9_]{0,31}\Z")    # as an order's field name (orders.FIELD_NAME)
_RECIPE_TAG = re.compile(r"^(\*|[a-z][a-z0-9-]{0,31})\Z")


def _unknown(d: dict, allowed: tuple[str, ...], where: str) -> str | None:
    extra = sorted(str(k) for k in d if k not in allowed)
    return f"{where}: unknown key {extra[0]!r} (allowed: {', '.join(allowed)})" if extra else None


def recipe_url_problem(obj, where: str = "the recipe") -> str | None:
    """A recipe names no URL: no key or text anywhere in it may hold ``://``."""
    stack, seen = [obj], 0
    while stack:
        x = stack.pop()
        seen += 1
        if seen > 10_000:
            return f"{where} is too large to check"
        if isinstance(x, str):
            if "://" in x:
                return f"{where} names no URL, but holds {x[:60]!r}"
        elif isinstance(x, dict):
            stack += list(x.keys()) + list(x.values())
        elif isinstance(x, list):
            stack += x
    return None


def recipe_step_problem(s, where: str) -> str | None:
    c = RECIPE_CAPS
    if not isinstance(s, dict):
        return f"{where} is not a mapping of {', '.join(RECIPE_STEP_KEYS)}"
    if p := _unknown(s, RECIPE_STEP_KEYS, where):
        return p
    tag = s.get("tag")
    if not isinstance(tag, str) or not _RECIPE_TAG.match(tag):
        return f"{where}: tag must be * or a tag name in lower case, got {tag!r}"
    if "class" in s:
        cl = s["class"]
        if (not isinstance(cl, list) or not 1 <= len(cl) <= c["classes"]
                or not all(isinstance(x, str) and 0 < len(x) <= c["token"] and not any(ch.isspace() for ch in x) for x in cl)):
            return f"{where}: class must list 1 to {c['classes']} class names, each one word of at most {c['token']} characters"
    if "attr" in s:
        a = s["attr"]
        if not isinstance(a, dict) or len(a) != 1:
            return f"{where}: attr must hold exactly one name: value pair"
        [(k, v)] = a.items()
        if k not in RECIPE_ATTRS:
            return f"{where}: attr {k!r} cannot be matched (allowed: {', '.join(RECIPE_ATTRS)})"
        if not isinstance(v, str) or not 0 < len(v) <= c["attr"]:
            return f"{where}: attr {k} must be a text of 1 to {c['attr']} characters"
    if "nth" in s and (type(s["nth"]) is not int or not 1 <= s["nth"] <= c["nth"]):
        return f"{where}: nth must be a whole number from 1 to {c['nth']}, got {s['nth']!r}"
    if "in" in s and s["in"] not in ("child", "any"):
        return f"{where}: in must be child or any, got {s['in']!r}"
    return None


def recipe_path_problem(path, where: str) -> str | None:
    if not isinstance(path, list) or len(path) > RECIPE_CAPS["steps"]:
        return f"{where} must be a list of at most {RECIPE_CAPS['steps']} steps"
    for i, s in enumerate(path, 1):
        if p := recipe_step_problem(s, f"{where} step {i}"):
            return p
    return None


def recipe_field_problem(name, rule) -> str | None:
    if not isinstance(name, str) or not RECIPE_FIELD.match(name):
        return f"field name {name!r} must be a lower-case letter, then lower-case letters, digits or underscores (at most 32)"
    where = f"fields.{name}"
    if not isinstance(rule, dict):
        return f"{where} is not a mapping of {', '.join(RECIPE_FIELD_KEYS)}"
    if p := _unknown(rule, RECIPE_FIELD_KEYS, where):
        return p
    if "from" in rule and rule["from"] != "above":
        return f"{where}: from must be above (leave it out to read inside the record), got {rule['from']!r}"
    take = rule.get("take", "text")
    if take not in RECIPE_TAKES:
        return f"{where}: take must be one of {', '.join(RECIPE_TAKES)}, got {take!r}"
    if take == "page":
        if rule.get("path") or "from" in rule or "after" in rule or "before" in rule:
            return f"{where}: take page is the page's own address, with no path, no from and no after or before"
        return recipe_path_problem(rule.get("path", []), f"{where}.path")
    if p := recipe_path_problem(rule.get("path", []), f"{where}.path"):
        return p
    if "from" in rule and not rule.get("path"):
        return f"{where}: from above needs a path of at least one step, from the page's root"
    for cut in ("after", "before"):
        if cut in rule and (not isinstance(rule[cut], str) or not 0 < len(rule[cut]) <= RECIPE_CAPS["cut"]):
            return f"{where}: {cut} must be a text of 1 to {RECIPE_CAPS['cut']} characters, got {rule[cut]!r}"
    return None


def recipe_fields_problem(fields) -> str | None:
    if not isinstance(fields, dict) or not 1 <= len(fields) <= RECIPE_CAPS["fields"]:
        return f"fields must map 1 to {RECIPE_CAPS['fields']} field names to field rules"
    for name, rule in fields.items():
        if p := recipe_field_problem(name, rule):
            return p
    return None


def recipe_problem(w) -> str | None:
    """None when ``w`` is a recipe's wire form this module runs, else one plain line. The parent's import checks the same."""
    if not isinstance(w, dict) or set(w) != set(RECIPE_WIRE_KEYS):
        return f"the recipe is not a mapping of {', '.join(RECIPE_WIRE_KEYS)}"
    if not isinstance(w["id"], str) or not RECIPE_ID.match(w["id"]):
        return "the recipe's id is not a recipe id"
    if type(w["v"]) is not int or w["v"] < 1:
        return "the recipe's version is not a whole number from 1"
    if p := recipe_url_problem(w):
        return p
    if p := recipe_path_problem(w["record"], "record"):
        return p
    if p := recipe_fields_problem(w["fields"]):
        return p
    need = w["need"]
    if (not isinstance(need, list) or len(need) > RECIPE_CAPS["fields"]
            or not all(isinstance(n, str) and RECIPE_FIELD.match(n) for n in need)):
        return "need must list field names"
    return None


def _hides(n: Node) -> bool:
    """The node itself is hidden from people (``_hidden`` without its ancestors: the walks below never enter a hidden node, so
    every node they reach has visible ancestors)."""
    a = n.attrs
    return "hidden" in a or a.get("aria-hidden", "").strip().lower() == "true" or bool(_HIDING_STYLE.search(a.get("style", "")))


def _below(node: Node, child: bool, budget: list[int]):
    """The visible nodes below ``node`` in page order: its children, or all its descendants. Each node looked at costs one visit;
    a hidden one is skipped with everything under it."""
    if child:
        for n in node.children:
            if budget[0] <= 0:
                return
            budget[0] -= 1
            if not _hides(n):
                yield n
        return
    stack = list(reversed(node.children))
    while stack and budget[0] > 0:
        n = stack.pop()
        budget[0] -= 1
        if _hides(n):
            continue
        yield n
        stack.extend(reversed(n.children))


def _matches(n: Node, s: dict) -> bool:
    if n.tag.startswith("#") or (s["tag"] != "*" and n.tag != s["tag"]):
        return False
    if "class" in s and not set(s["class"]) <= set(n.classes):
        return False
    if "attr" in s:
        [(k, v)] = s["attr"].items()
        return n.attrs.get(k) == v
    return True


def _follow(starts: list[Node], path: list[dict], budget: list[int], *, first: bool = False) -> list[Node]:
    """The nodes a path picks from ``starts``: each step keeps its matches under each node the step before kept (the nth only,
    with ``nth``), in page order, each node once. With ``first``, the last step stops at its first match."""
    cur = starts
    for i, s in enumerate(path):
        last = i == len(path) - 1
        nxt: list[Node] = []
        seen: set[int] = set()
        for c in cur:
            k = 0
            for n in _below(c, s.get("in") == "child", budget):
                if not _matches(n, s):
                    continue
                k += 1
                if "nth" in s and k != s["nth"]:
                    continue
                if id(n) not in seen:
                    seen.add(id(n))
                    nxt.append(n)
                if "nth" in s or (first and last):
                    break
            if (first and last and nxt) or budget[0] <= 0:
                break
        cur = nxt
        if not cur:
            break
    return cur


def _visible_text(node: Node, budget: list[int]) -> str | None:
    """The node's text without the text of hidden descendants, whitespace collapsed, at most ``RECIPE_TEXT`` characters. None
    when the visit budget ran out before the text was read (a text cut short there would be a wrong value)."""
    parts, total, stack = [], 0, [node]
    while stack and total < RECIPE_TEXT:
        n = stack.pop()
        if isinstance(n, str):
            parts.append(n)
            total += len(n)
            continue
        if budget[0] <= 0:
            return None
        budget[0] -= 1
        if not _hides(n):
            stack.extend(reversed(in_page_order(n)))
    return _WS.sub(" ", " ".join(parts)).strip()[:RECIPE_TEXT]


def _cut(v: str, rule: dict) -> str | None:
    if "after" in rule:
        i = v.find(rule["after"])
        if i < 0:
            return None
        v = v[i + len(rule["after"]):]
    if "before" in rule:
        i = v.find(rule["before"])
        if i < 0:
            return None
        v = v[:i]
    return v.strip() or None


def _field_value(node: Node, rule: dict, base: str, budget: list[int]) -> str | None:
    take = rule.get("take", "text")
    raw = _visible_text(node, budget) if take == "text" else node.attrs.get(take)
    v = _cut(raw, rule) if raw else None
    if v and take == "href":
        v = _link(base, v)
    return v if v and len(v) <= MAPPED_CAPS["value"] else None


_SECTIONS = frozenset({"section", "article", "aside", "nav"})
_HEADINGS = ("h1", "h2", "h3", "h4", "h5", "h6")


@dataclass
class _AboveIndex:
    """Where the page's nodes stand, for the fields read from above a record: ``at`` numbers every node in page order (hidden ones
    too) and ``end`` is the number of the last node inside it. ``root`` is the record root nearest around a node (or the node itself),
    ``nested`` the roots with another root inside. ``heads`` has the places of the headings a list a level, in page order: those
    outside every root, and those of a root once ``ends_reach`` took them over from ``held``."""
    at: dict[int, int]
    end: list[int]
    root: dict[int, int]
    nested: set[int]
    heads: dict[str, list[int]]
    held: dict[int, list[tuple[str, int]]]


@dataclass
class _Above:
    """What one field's path finds: ``out`` the nodes outside every root, by place; ``held`` the places of those inside one, by root;
    ``ends`` the held places that end the reach of what stands before them (``ends_reach``), in page order."""
    out: list[tuple[int, Node]]
    held: dict[int, list[int]]
    ends: list[int]


def _above_index(doc: Doc, roots: list[Node], budget: list[int]) -> _AboveIndex | None:
    """One walk over the whole page, one visit a node. None when the visit budget does not reach the end of the page."""
    ix = _AboveIndex({}, [], {id(r): id(r) for r in roots}, set(), {h: [] for h in _HEADINGS}, {})
    nodes: list[Node] = []
    for n in iter_nodes(doc.root):
        if budget[0] <= 0:
            return None
        budget[0] -= 1
        ix.at[id(n)] = len(nodes)
        around = ix.root.get(id(n.parent)) if n.parent is not None else None
        if around is not None:
            if id(n) in ix.root:
                ix.nested.add(around)
            else:
                ix.root[id(n)] = around
        if n.tag in ix.heads:
            if id(n) in ix.root:
                ix.held.setdefault(ix.root[id(n)], []).append((n.tag, len(nodes)))
            else:
                ix.heads[n.tag].append(len(nodes))
        nodes.append(n)
    ix.end = list(range(len(nodes)))
    for i in range(len(nodes) - 1, 0, -1):
        up = ix.at[id(nodes[i].parent)]
        ix.end[up] = max(ix.end[up], ix.end[i])
    return ix


def _found_above(doc: Doc, path: list[dict], ix: _AboveIndex, budget: list[int]) -> _Above:
    """What a path finds from the page's root. Nothing when the visit budget ran out on the way: the nearest node may be one the walk
    did not reach."""
    f = _Above([], {}, [])
    nodes = _follow([doc.root], path, budget)
    if budget[0] <= 0:
        return f
    for i, n in sorted(((ix.at[id(n)], n) for n in nodes), key=lambda x: x[0]):
        if id(n) in ix.root:
            f.held.setdefault(ix.root[id(n)], []).append(i)
        else:
            f.out.append((i, n))
    return f


def _ends_reach(root: Node, ix: _AboveIndex, found: dict[str, _Above]) -> None:
    """A root that gives no record, or has other roots inside, may be a group's label in a row of its own: its headings and what a
    path finds in it end the reach of what stands before them. In a record they are the record's own and end nothing."""
    for tag, i in ix.held.get(id(root), ()):
        insort(ix.heads[tag], i)
    for f in found.values():
        for i in f.held.get(id(root), ()):
            insort(f.ends, i)


def _between(places: list[int], i: int, here: int) -> bool:
    return bisect_left(places, here) > bisect_right(places, i)


def _heading_of(n: Node, ix: _AboveIndex) -> tuple[int, int] | None:
    """The level (0 is h1) and the last place of the heading a node is, is in, or holds (the highest one it holds)."""
    head = n if n.tag in _HEADINGS else next((a for a in n.ancestors() if a.tag in _HEADINGS), None)
    if head is not None:
        return _HEADINGS.index(head.tag), ix.end[ix.at[id(head)]]
    i = ix.at[id(n)]
    return next(((lv, ix.end[i]) for lv, h in enumerate(_HEADINGS) if _between(ix.heads[h], i, ix.end[i] + 1)), None)


def _nearest_above(root: Node, f: _Above, ix: _AboveIndex) -> Node | None:
    """The last found node before ``root``, when it belongs to it, else None and never an earlier node. It does not when the root is
    inside it, when the section it sits in does not hold the root, when a group's label of the same path stands between them, or when
    it is a heading, is in one or holds one, and a heading of that level or a higher one (hidden ones count) stands between them."""
    here = ix.at[id(root)]
    k = bisect_left(f.out, here, key=lambda x: x[0]) - 1
    if k < 0:
        return None
    i, n = f.out[k]
    if ix.end[i] >= here or _between(f.ends, i, here):
        return None
    section = next((a for a in n.ancestors() if a.tag in _SECTIONS), None)
    if section is not None and ix.end[ix.at[id(section)]] < here:
        return None
    if head := _heading_of(n, ix):
        level, last = head
        if any(_between(ix.heads[h], last, here) for h in _HEADINGS[:level + 1]):
            return None
    return n


def recipe_records(doc: Doc, base: str, w: dict, budget: list[int]) -> tuple[list[dict], int]:
    """The records a recipe (its checked wire form) gives on a page, and how many roots it found. Each root gives a record when it
    has a value for every field in ``need`` and at least one value read from inside it; repeats are dropped. It stops at
    ``MAX_RECORDS`` records: a root that gives none takes no place among them, and costs a visit a field. A field with
    ``from: above`` takes the nearest node its path finds before the root (``_nearest_above``)."""
    roots = _follow([doc.root], w["record"], budget) if w["record"] else [doc.root]
    above = {name: rule for name, rule in w["fields"].items() if "from" in rule}
    ix = _above_index(doc, roots, budget) if above and roots else None
    found = {name: _found_above(doc, rule["path"], ix, budget) for name, rule in above.items()} if ix else {}
    told: dict[tuple[str, int], str | None] = {}   # a field's value from one node above: read once, for all its records
    page = _link(base, base)
    out: list[dict] = []
    for r in roots:
        if len(out) >= MAX_RECORDS or budget[0] <= 0:
            break
        rec: dict[str, str] = {}
        read = False
        for name, rule in w["fields"].items():
            if rule.get("take") == "page":
                if page and len(page) <= MAPPED_CAPS["value"]:
                    rec[name] = page
                continue
            if budget[0] <= 0:
                break
            budget[0] -= 1
            if name in above:
                n = _nearest_above(r, found[name], ix) if ix else None
                if n is not None:
                    key = (name, id(n))
                    if key not in told:
                        told[key] = _field_value(n, rule, base, budget)
                    if v := told[key]:
                        rec[name] = v
                continue
            nodes = _follow([r], rule.get("path", []), budget, first=True) if rule.get("path") else [r]
            v = _field_value(nodes[0], rule, base, budget) if nodes else None
            if v:
                rec[name] = v
                read = True
        if ix and (id(r) in ix.nested or not (read and all(k in rec for k in w["need"] if k not in above))):
            _ends_reach(r, ix, found)
        if read and all(k in rec for k in w["need"]) and rec not in out:
            out.append(rec)
    return out, len(roots)


def _recipe_info(how: dict) -> dict:
    """The ``recipe`` key of the answer before the recipe is used: its id and version as sent (or empty), no counts."""
    w = how.get("recipe")
    rid = w.get("id") if isinstance(w, dict) and isinstance(w.get("id"), str) and RECIPE_ID.match(w["id"]) else ""
    v = w.get("v") if isinstance(w, dict) and type(w.get("v")) is int and w["v"] >= 0 else 0
    return {"id": rid, "v": v, "used": False, "roots": 0, "records": 0}


def _by_recipe(doc: Doc, base: str, how: dict, structured: list[dict]) -> tuple[list[dict], dict, list[str]]:
    """The page's mapped records with the order's recipe: the structured ones when there are any (structured data first), else
    what the recipe gives, when the switch is on, person fields are off and the recipe passes the checks above. Then the
    ``recipe`` key of the answer (counts only) and a note when the visit budget ran out."""
    w = how.get("recipe")
    info = _recipe_info(how)
    if structured or how.get("recipes") != "on" or how.get("person_fields") != "off" or recipe_problem(w) is not None:
        return structured, info, []
    budget = [RECIPE_VISITS]
    recs, roots = recipe_records(doc, base, w, budget)
    info.update(used=True, roots=min(roots, MAX_RECORDS))   # the parent takes a count up to MAX_RECORDS
    notes = []   # one at most: the parent takes four, and fit_mapped may add three
    if budget[0] <= 0:
        notes.append(f"the recipe stopped at its budget of {RECIPE_VISITS:,} visited nodes")
    elif len(recs) >= MAX_RECORDS and roots > MAX_RECORDS:
        notes.append(f"the recipe gave {MAX_RECORDS} records, the most for one page; {roots:,} blocks of the page match it")
    return recs, info, notes


def attr_texts(doc: Doc) -> list[str]:
    out: list[str] = []
    for n in doc.find_all():
        a = n.attrs
        vals = [a.get("alt"), a.get("title"), a.get("aria-label")]
        if n.tag == "meta" and (a.get("name") or a.get("property") or "").lower() in _META_TEXT:
            vals.append(a.get("content"))
        for v in vals:
            if isinstance(v, str) and v.strip():
                out.append(v[:300])
                if len(out) >= MAX_ATTR_TEXTS:
                    return out
    return out


def _meta(doc: Doc, *names: str) -> str:
    for n in doc.find_all("meta"):
        if (n.attrs.get("name") or n.attrs.get("property") or "").lower() in names:
            return n.attrs.get("content", "")
    return ""


def extract(body: bytes, url: str, content_type: str, how=None) -> dict:
    """The page's answer. With an order's ``how`` block the answer also carries ``mapped`` (see ``mapped``); without one
    it is exactly what it has always been, so a caller that never asks gets the shape it already checks. A ``how`` block with a
    ``recipe`` in it adds the ``recipe`` key (``_by_recipe``); one without stays as it was."""
    out = {"v": VERSION, "title": "", "description": "", "lang": "", "links": [], "hidden_links": 0, "records": [],
           "attr_texts": [], "text": "", "limited": False, "nodes": 0}
    if how is not None:
        out["mapped"], out["mapped_notes"] = [], []
    if "json" in content_type.lower():
        data = _load(body.decode("utf-8", errors="replace"))
        out["records"] = records([data], url) if data is not None else []
        out["limited"] = data is None
        if isinstance(how, dict) and "recipe" in how:
            out["recipe"] = _recipe_info(how)  # a recipe reads HTML only: on JSON it is unused, and the answer still says so
        return out
    doc = parse_html(body, keep_attrs=KEEP)
    titles = doc.find_all("title")
    html = doc.find_all("html")
    blobs = [b for b in (_load(raw) for raw in doc.ld_blocks) if b is not None]
    out.update(
        title=_clip(titles[0].own_text(), 300) if titles else "",
        description=_clip(_meta(doc, "description", "og:description"), 500),
        lang=_clip(html[0].attrs.get("lang", ""), 20) if html else "",
        records=records(blobs, url, left := []),
        attr_texts=attr_texts(doc), text=doc.text(MAX_TEXT), limited=doc.limited, nodes=doc.count)
    out["links"], out["hidden_links"] = links(doc, url)
    events = [r for r in out["records"] if r["type"] == "event"]
    if len(events) == 1 and "published" not in events[0] and (page_date := page_published(doc, blobs)):
        events[0]["published"] = page_date
    if how is not None:
        recs, info, notes = mapped(doc, url, how, left := []), None, []  # the order's count, not the events'
        if isinstance(how, dict) and "recipe" in how:
            recs, info, notes = _by_recipe(doc, url, how, recs)
        if not recs and not (info and info["used"]):
            recs = shown_records(doc, url, how)
        if _spec(how) is not None:
            _with_the_years(doc, recs, how)
            _with_the_figures(doc, recs, how, out["lang"])
            _without_the_marks(doc, recs, how, out["lang"])
            _with_whole_euros(doc, recs, how, out["lang"])
        out["mapped"], fit_notes = fit_mapped(recs, out)
        out["mapped_notes"] = (fit_notes + notes)[:4]
        if info is not None:
            info["records"] = len(out["mapped"]) if info["used"] else 0
            out["recipe"] = info
    if left and left[0]:
        out["left_out"] = left[0]
    return out


def sandbox_main() -> None:
    """Entry point inside the sandbox: one JSON header line (``url``, ``content_type``, ``max_bytes``), then the
    body; one JSON object out on stdout."""
    raw = sys.stdin.buffer
    header = json.loads(raw.readline(MAX_HEADER))
    body = raw.read(int(header["max_bytes"]) + 1)
    if len(body) > int(header["max_bytes"]):
        raise SystemExit("body over max_bytes")
    sys.stdout.buffer.write(json.dumps(extract(body, str(header["url"]), str(header["content_type"]),
                                               header.get("how"))).encode())
