# SPDX-License-Identifier: AGPL-3.0-or-later
# Part of Ninshubur; additional terms under section 7 of the licence are in NOTICE.
"""What the explorer reads from a page. This module runs *inside* the bwrap sandbox (``sandbox.py``), so it imports
only the standard library, the bounded HTML parser and the record caps table (``caps.py``, plain constants): no
network client, no policy file, no database, no YAML.

It returns links and a few declared fields, nothing else:

- ``links``: absolute http(s) URLs from ``<a href>``, resolved against the page URL (a ``<base>`` tag is ignored, so
  a page can't re-point its relative links), without links hidden from people (``hidden``, ``aria-hidden="true"``,
  ``display:none``, ``visibility:hidden`` on the link or an ancestor: honeypots) and without ``rel`` nofollow, ugc
  or sponsored (the site says not to vouch for them);
- ``records``: schema.org ``Event`` (and its subtypes) and ``JobPosting`` objects from JSON-LD, reduced to name, url,
  dates, place and organisation. Person objects are dropped wherever they appear: the explorer stores no person
  fields;
- ``mapped`` (only when an order's ``how`` block is passed in): the fields an order maps from its listed JSON-LD types
  and microdata items, as raw capped strings and string lists (``mapped()`` below). Person objects are not entered there
  either, and ``mapped_notes``, what was dropped for size (``fit_mapped``). Without a ``how`` block the answer has the
  keys it has always had;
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
from urllib.parse import urljoin, urlsplit, urlunsplit

from ..parse.htmltree import KEEP_ATTRS, Doc, Node, parse_html
from .caps import RECORD_CAPS

VERSION = 1
KEEP = KEEP_ATTRS | {"hidden", "aria-hidden", "style", "aria-label", "lang"}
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


def _place(v) -> str:
    if isinstance(v, list):
        v = v[0] if v else None
    if isinstance(v, dict):
        if "VirtualLocation" in _types(v):
            return "online"
        if v.get("name"):
            return _clip(v.get("name"), RECORD_CAPS["place"])
        a = v.get("address")
        if isinstance(a, dict):
            return _clip(", ".join(x for x in (a.get("addressLocality"), a.get("addressCountry") if isinstance(
                a.get("addressCountry"), str) else _name(a.get("addressCountry"))) if isinstance(x, str) and x), RECORD_CAPS["place"])
        return _clip(a, RECORD_CAPS["place"])
    return _clip(v, RECORD_CAPS["place"])


def _record(obj: dict, base: str) -> dict | None:
    types = _types(obj)
    if "JobPosting" in types:
        kind, name = "hiring", _name(obj.get("title")) or _name(obj.get("name"))
        org = obj.get("hiringOrganization")
        org = "" if _is_person(org) else (_clip(org, RECORD_CAPS["org"]) if isinstance(org, str) else _name(org, RECORD_CAPS["org"]))
        start, end = _clip(obj.get("datePosted"), RECORD_CAPS["start"]), _clip(obj.get("validThrough"), RECORD_CAPS["end"])
        place = "remote" if _clip(obj.get("jobLocationType"), 40).upper() == "TELECOMMUTE" else _place(obj.get("jobLocation"))
    elif any(t.endswith("Event") for t in types) or types & _EXTRA_EVENT_TYPES:
        kind, name = "event", _name(obj.get("name"))
        org = obj.get("organizer")
        org = _name(org, RECORD_CAPS["org"]) if isinstance(org, (dict, list)) else ""  # a bare string may be a person's name: dropped
        start, end = _clip(obj.get("startDate"), RECORD_CAPS["start"]), _clip(obj.get("endDate"), RECORD_CAPS["end"])
        place = _place(obj.get("location"))
    else:
        return None
    if not name:
        return None
    url = obj.get("url")
    url = _link(base, url) if isinstance(url, str) else None
    if url and len(url) > RECORD_CAPS["url"]:
        url = None  # a tracking link without end: the record goes on without it, as links() drops such a link
    return {"type": kind, "name": name, "url": url or "", "start": start, "end": end, "place": place, "org": org}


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


def _load(raw: str):
    try:
        return json.loads(raw)
    except (ValueError, RecursionError):
        return None


def records(blobs: list, base: str) -> list[dict]:
    out: list[dict] = []
    for blob in blobs:
        for obj in _walk(blob):
            r = _record(obj, base)
            if r and r not in out:
                out.append(r)
                if len(out) >= MAX_RECORDS:
                    return out
    return out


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


def _spec(how) -> tuple[frozenset[str], dict[str, tuple[str, ...]]] | None:
    """The order's ``how.structured`` block as (types, {field: path segments}); None when it asks for nothing. Entries that
    are not what a map holds (not a string, too long, an empty segment) are left out, and Person is never a type to read."""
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
    return (types, fields) if types and fields else None


def _step(cur, seg: str):
    """One path segment: a property of an object; for a list, of its first item that has the property. A Person has none."""
    if isinstance(cur, list):
        for x in cur[: MAPPED_CAPS["scan"]]:
            if isinstance(x, dict) and not _is_person(x) and x.get(seg) is not None:
                return x[seg]
        return None
    return cur.get(seg) if isinstance(cur, dict) and not _is_person(cur) else None


def _scalar(v, cap: int = MAPPED_CAPS["value"]) -> str:
    """A number, a boolean or text as a string of at most ``cap`` characters (a JSON ``true`` is ``"true"``, so an order's
    ``bool`` field can read it strictly); a value object (``@value``) or an object with a name as that value; else empty."""
    if isinstance(v, dict) and not _is_person(v):
        v = v["@value"] if "@value" in v else v.get("name")
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return _clip(repr(v), cap) if math.isfinite(v) else ""
    return _clip(v, cap)


def _value(cur, last: str, base: str):
    """The end of a path as a string, or a list of strings, or None. A property that names a URL is resolved against the
    page and kept only as an http(s) link of the length a link may have."""
    is_url = last in _URL_PROPS
    cap = MAX_URL + 1 if is_url else MAPPED_CAPS["value"]  # a link is kept whole or not at all, never cut
    items = cur[: MAPPED_CAPS["items"] * 2] if isinstance(cur, list) else None
    texts = [t for t in (_scalar(x, cap) for x in items) if t] if items is not None else [_scalar(cur, cap)]
    if is_url:
        texts = [u for u in (_link(base, t) for t in texts if t) if u and len(u) <= MAX_URL]
    texts = [t for t in texts if t][: MAPPED_CAPS["items"]]
    if not texts:
        return None
    return texts if items is not None else texts[0]


def _read(obj, fields: dict[str, tuple[str, ...]], base: str) -> dict:
    out = {}
    for key, segs in fields.items():
        cur = obj
        for seg in segs:
            cur = _step(cur, seg)
            if cur is None:
                break
        else:
            v = _value(cur, segs[-1], base)
            if v is not None:
                out[key] = v
    return out


def _md_value(c: Node, budget: list[int]) -> str:
    """An itemprop's value as microdata gives it: ``content``, else ``datetime``, else an anchor's ``href``, else its text
    (read until it is long enough, and counted against the page's visit budget)."""
    a = c.attrs
    if a.get("content"):
        return a["content"]
    if a.get("datetime"):
        return a["datetime"]
    if c.tag == "a" and a.get("href"):
        return a["href"]
    parts, total = [], 0
    stack = [c]
    while stack and budget[0] > 0 and total < MAPPED_CAPS["value"]:
        n = stack.pop()
        budget[0] -= 1
        for t in n.texts:
            if t.strip():
                parts.append(t)
                total += len(t)
        stack.extend(reversed(n.children))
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


def mapped(doc: Doc, base: str, how) -> list[dict]:
    """The records an order's ``how.structured`` block reads from a page: for each JSON-LD object of a listed type, then
    each microdata item whose itemtype ends in a listed type, a dict of the mapped fields that have a value (raw strings
    cut to ``MAPPED_CAPS``, or lists of strings). At most ``MAX_RECORDS``; none when the block asks for nothing or the page
    has no such object. Person objects are skipped wherever they are, and their properties are never read."""
    spec = _spec(how)
    if spec is None:
        return []
    wanted, fields = spec
    out: list[dict] = []

    def take(obj) -> bool:
        rec = _read(obj, fields, base)
        if rec and rec not in out:
            out.append(rec)
        return len(out) >= MAX_RECORDS

    for raw in doc.ld_blocks:
        blob = None if _too_deep(raw) else _load(raw)
        for obj in _walk(blob, ordered=True) if blob is not None else ():
            if not _is_person(obj) and _types(obj) & wanted and take(obj):
                return out
    for obj in _microdata_objects(doc, wanted):
        if take(obj):
            break
    return out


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
    it is exactly what it has always been, so a caller that never asks gets the shape it already checks."""
    out = {"v": VERSION, "title": "", "description": "", "lang": "", "links": [], "hidden_links": 0, "records": [],
           "attr_texts": [], "text": "", "limited": False, "nodes": 0}
    if how is not None:
        out["mapped"], out["mapped_notes"] = [], []
    if "json" in content_type.lower():
        data = _load(body.decode("utf-8", errors="replace"))
        out["records"] = records([data], url) if data is not None else []
        out["limited"] = data is None
        return out
    doc = parse_html(body, keep_attrs=KEEP)
    titles = doc.find_all("title")
    html = doc.find_all("html")
    out.update(
        title=_clip(titles[0].own_text(), 300) if titles else "",
        description=_clip(_meta(doc, "description", "og:description"), 500),
        lang=_clip(html[0].attrs.get("lang", ""), 20) if html else "",
        records=records([b for b in (_load(raw) for raw in doc.ld_blocks) if b is not None], url),
        attr_texts=attr_texts(doc), text=doc.text(MAX_TEXT), limited=doc.limited, nodes=doc.count)
    out["links"], out["hidden_links"] = links(doc, url)
    if how is not None:
        out["mapped"], out["mapped_notes"] = fit_mapped(mapped(doc, url, how), out)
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
