# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""``ninshubur order try ID URL``: what an order would read from one page, shown and never stored.

One page is fetched in memory through the explorer's own fetcher (``fetch.Fetcher``, the one ``explorer/gate.py`` wraps) in its
*look* mode, with the explorer's caps: the STOP files, the URL policy and trap rules of the frontier, robots.txt, the pinned
public address, the byte caps, the transport detectors and the daily byte budget. The body goes to the parser sandbox with the
order's ``how`` block, the way the cycle asks for it (``cycle._parse``), and the answer is checked and taint-scanned like any
page's (``sandbox.read_page``). What comes out is each field of the order with the value the page gives, or "not on this page"; the
other schema.org types the page carries; for each type, the paths an order could read there with the values the explorer would read
(``read_paths``: an order's "read from" is picked, not guessed); the bytes; and what each gate said.

Limits (``docs/guardrails.md``, G59):

* one page per host per ``TRY_EVERY_S`` (10 minutes): the fetch log's own lines say when the host was last tried, so the limit
  survives a restart and is the same for the command and, later, the page that calls this;
* the page's bytes count in the explorer's 24-hour byte budget, through one line in ``explorer/logs/fetch.jsonl`` marked
  ``"look": true`` whose source is ``order-try:<host>`` (that is how a look has always been counted, ``Fetcher.looks``); a try is
  refused when the budget is spent;
* nothing else is written: the explorer's database is opened read-only (an in-memory one stands in when there is none), robots.txt
  answers stay in memory, no frontier row, candidate, site count or ladder step is made, and the body is never written. What
  every fetch also does stays: the booking of its start in the shared clock (``explorer/pace.db``) and, for a refusal, the
  fetcher's line in ``explorer/logs/policy.jsonl``, and the line for its robots.txt read in ``explorer/logs/requests.jsonl``;
* nothing is followed: a redirect, even to the same host or its www twin, is reported and not asked for (each try asks the one
  host it names, so the 10-minute limit can't be passed by a redirect);
* a request that would reach a denied address is refused and *not* counted toward the tripwire (that counts the explorer's own
  attempts; a try is a person's instruction and writes nothing but the log line);
* a try is refused, before any request, when the parser sandbox can't run (a page that can't be read is not fetched), when the
  order's state is ``stopped``, and when the site is not open in the explorer's own table.

This module is also imported *inside* the parser sandbox (``sandbox_main``, for the page's types), which has the standard library
and this package only: so everything outside that function imports its heavier parts when it runs.
"""
from __future__ import annotations

import asyncio
import json
import re
import sqlite3
import sys
import time
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any
from urllib.parse import urljoin

from . import money

TRY_EVERY_S = 600
LOG_SOURCE = "order-try"      # the fetch-log source of a try is "order-try:<host>"
MAX_TYPES = 20                # distinct types a page is asked to list
MAX_COUNT = 10_000
MAX_SHOWN = 3                 # records of the page shown in full
MAX_PATHS = 40                # paths listed for one type
MAX_PARTS = 6                 # parts of a listed path (``orders.MAX_PATH_PARTS``; a test keeps the two equal)
VALUES_KEPT = 5               # different values kept for a path: its type is offered only when each of them reads as it
VALUE_SHOWN = 120             # characters of a listed value (a link is kept whole)
LINK_LEN = 2048
PATH_PART = re.compile(r"^[A-Za-z_@][A-Za-z0-9_@-]{0,59}$")   # ``orders.PATH_PART``, which the sandbox can't import (the same test)
NOT_LISTED = frozenset({"@type", "@context", "@graph"})
# Properties schema.org gives for a person in a role: their plain texts are not listed, as an order reads no person fields, and an object
# inside one is entered only when the page gives it a type (an organization that organizes; a Person is never entered).
PERSONAL = frozenset({"actor", "alumni", "attendee", "author", "composer", "contributor", "creator", "designer", "director", "editor", "employee",
                      "founder", "illustrator", "instructor", "member", "organizer", "performer", "reviewedBy", "translator"})
# Parts of a person's name and contact details, on whatever object a page puts them: never listed or entered.
NAME_PARTS = ("givenname", "familyname", "additionalname", "middlename", "firstname", "lastname", "surname", "honorificprefix",
              "honorificsuffix")
CONTACT_WORDS = frozenset({"contact", "contacts", "email", "emails", "mail", "phone", "phones", "telephone", "fax"})
CONTACT_NAMES = frozenset({"contactpoint", "contactpoints", "faxnumber", "mobile", "mobilenumber", "mobilephone", "phonenumber", "tel"})
TYPE_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9]{0,39}$")
INSIDE = "/opt/ninshubur"     # where the sandbox mounts the package (``sandbox.INSIDE``)
BOOT = (f"import sys; sys.path.insert(0, {INSIDE!r}); "
        "from ninshubur.ordertry import sandbox_main; sandbox_main()")
NOT_ON_PAGE = "not on this page"


# -- the part that runs inside the sandbox -------------------------------------------------------------------------------
def seen_types(body: bytes, content_type: str) -> dict[str, int]:
    """The schema.org types the page declares in JSON-LD and microdata, by bare name, with how many objects of each (at most
    ``MAX_TYPES`` types). Nothing inside a Person is entered, and Person is never named. HTML only: a JSON body has none.
    Runs in the sandbox, on the bounded tree the parser has built."""
    from .explorer import extract as x
    if "json" in content_type.lower():
        return {}
    doc = x.parse_html(body, keep_attrs=x.KEEP)
    out: dict[str, int] = {}

    def add(names) -> None:
        for n in names:
            if n and n != "Person" and (n in out or len(out) < MAX_TYPES):
                out[n] = min(out.get(n, 0) + 1, MAX_COUNT)

    for raw in doc.ld_blocks:
        blob = None if x._too_deep(raw) else x._load(raw)
        for obj in x._walk(blob) if blob is not None else ():
            add(x._types(obj) - {"Person"})
    for item in doc.find_all(pred=lambda n: "itemscope" in n.attrs):
        names = {x._bare(t) for t in x._md_tokens(item)}
        inside, up = False, item.parent
        while up is not None and not inside:  # an item inside a Person's own scope is part of the Person
            inside = "itemscope" in up.attrs and "Person" in {x._bare(t) for t in x._md_tokens(up)}
            up = up.parent
        if not inside and "Person" not in names:
            add(names)
    return out


def _private(name: str) -> bool:
    """A part of a person's name or a contact detail, by the words of its property: ``givenName``, ``e-mail``, ``sales_phone``."""
    words = [w.lower() for w in re.findall(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|[0-9]+", name)]
    joined = "".join(words)
    return joined.endswith(NAME_PARTS) or joined in CONTACT_NAMES or not CONTACT_WORDS.isdisjoint(words)


def _paths_of(obj: dict) -> list[tuple[str, ...]]:
    """The paths of one object that may hold a value, the nearest first: a property by its name, one of an object inside it after a dot.
    A list of objects is followed as an order's path is: to the first of them that has the property. Nothing inside a Person is entered."""
    from .explorer import extract as x
    out: list[tuple[str, ...]] = []
    queue: list[tuple[tuple[str, ...], object]] = [((), obj)]
    while queue and len(out) < 4 * MAX_PATHS:
        at, cur = queue.pop(0)
        inside = [o for o in (cur[:x.MAPPED_CAPS["scan"]] if isinstance(cur, list) else [cur]) if isinstance(o, dict) and not x._is_person(o)]
        for name in dict.fromkeys(k for o in inside for k in o):
            if name in NOT_LISTED or not PATH_PART.match(name) or _private(name):
                continue
            v = next((o[name] for o in inside if o.get(name) is not None), None)
            objects = [o for o in (v if isinstance(v, list) else [v]) if isinstance(o, dict) and "@value" not in o]
            entered = [o for o in objects if "@type" in o] if name in PERSONAL else objects
            if entered and len(at) + 1 < MAX_PARTS:
                queue.append(((*at, name), entered if name in PERSONAL else v))
            if not (name in PERSONAL or len(objects) == 1 and not isinstance(v, list)):   # one object is read by a property of its own
                out.append((*at, name))
    return out


def seen_paths(body: bytes, content_type: str, base: str, types: list[str]) -> dict[str, list]:
    """For each of ``types``: how many of its objects the page has, and ``[path, values, objects that have it, a list?, longest text,
    most items]`` for each path (at most ``MAX_PATHS``). A value is read by ``extract._read``, the reader of an order's map, so what is
    listed is what an order would get. Runs in the sandbox."""
    from .explorer import extract as x
    if "json" in content_type.lower():
        return {}
    doc = x.parse_html(body, keep_attrs=x.KEEP)
    blobs = [b for b in (None if x._too_deep(raw) else x._load(raw) for raw in doc.ld_blocks) if b is not None]
    out: dict[str, list] = {}
    for kind in types:
        want = frozenset({kind})
        objects = [o for b in blobs for o in x._walk(b, ordered=True) if x._types(o) & want]
        objects = [*objects[:x.MAX_RECORDS], *x._microdata_objects(doc, want)][:x.MAX_RECORDS] if kind not in ("Person", "ContactPoint") else []
        found: dict[tuple[str, ...], list] = {}
        for obj in objects:
            for segs in _paths_of(obj):
                if segs not in found and len(found) >= MAX_PATHS:
                    continue
                v = x._read(obj, {"v": segs}, base).get("v")
                if v is None:
                    continue
                if isinstance(v, str):   # with the currency the markup names beside it, as a money field would read it
                    priced = x._read(obj, {"v": segs}, base, frozenset({"v"})).get("v")
                    v = priced if money.read(priced)[0] else v
                e = found.setdefault(segs, [[], 0, False, 0, 0])
                e[1] += 1
                e[2] = e[2] or isinstance(v, list)
                items = v if isinstance(v, list) else [v]
                e[3], e[4] = max(e[3], *map(len, items)), max(e[4], len(items))
                cap = LINK_LEN if segs[-1] in x._URL_PROPS else VALUE_SHOWN
                e[0].extend(t for t in dict.fromkeys(i[:cap].strip() for i in items) if t not in e[0])
                del e[0][VALUES_KEPT:]
        if found:
            nearest = sorted(found, key=len)   # stable: a page's own order inside each depth
            out[kind] = [len(objects), [[".".join(p), *found[p]] for p in nearest]]
    return out


def sandbox_main() -> None:
    """Entry point inside the sandbox: one JSON header line (``content_type``, ``max_bytes``; with ``base`` and ``types``, the paths of
    those types are asked for instead of the page's types), then the body; one JSON object out."""
    raw = sys.stdin.buffer
    header = json.loads(raw.readline(8192))
    body = raw.read(int(header["max_bytes"]) + 1)
    if len(body) > int(header["max_bytes"]):
        raise SystemExit("body over max_bytes")
    if "base" in header:
        paths = seen_paths(body, str(header["content_type"]), str(header["base"]), [str(t) for t in header["types"][:MAX_TYPES]])
        sys.stdout.buffer.write(json.dumps({"paths": paths}).encode())
        return
    sys.stdout.buffer.write(json.dumps({"types": seen_types(body, str(header["content_type"]))}).encode())


def read_types(sandbox, body: bytes, content_type: str) -> dict[str, int]:
    """The page's types, asked of the sandbox and checked again here: a short mapping of plain type names to counts. A name
    that is not a plain identifier, or that a text detector flags, is left out (the page chose it)."""
    from . import detectors
    from .explorer.sandbox import SandboxError
    head = json.dumps({"content_type": content_type[:200], "max_bytes": len(body)}).encode()
    try:
        o = json.loads(sandbox.run(BOOT, head + b"\n" + body))
    except (ValueError, RecursionError):
        raise SandboxError("parser_output_invalid", "the types answer is not JSON") from None
    t = o.get("types") if isinstance(o, dict) and set(o) == {"types"} else None
    if not isinstance(t, dict) or len(t) > MAX_TYPES:
        raise SandboxError("parser_output_invalid", "the types answer has the wrong shape")
    out: dict[str, int] = {}
    for name, n in t.items():
        if not isinstance(name, str) or type(n) is not int or not 0 < n <= MAX_COUNT:
            raise SandboxError("parser_output_invalid", "the types answer has a name or count of the wrong kind")
        if TYPE_NAME.match(name) and name != "Person" and not detectors.scan_text(name):
            out[name] = n
    return out


@dataclass
class PathRead:
    """One path a page gives for a type, as an order's "read from" would name it."""
    path: str
    values: list[str]               # different ones, at most VALUES_KEPT; empty when the texts were withheld
    records: int                    # on how many of the page's objects of the type
    of: int
    type: str                       # the narrowest field type that reads every one of ``values``, by the explorer's own reading
    field: str                      # a name for the field
    withheld: bool = False          # a detector flagged a value, or the URL policy refuses a link: no value is shown
    max: int | None = None          # the field size that holds the longest text seen, when the default would leave it out
    max_items: int | None = None    # the same for the longest list


def _type_for(path: str, values: list[str], is_list: bool) -> str:
    """The field type that reads every value as the explorer reads it (``reach.orders``), or ``str``. A price is a ``float`` even when the
    ones seen are whole. No number type is offered for a text with a comma: `4,625` is thousands on one page and 4.625 on another, so the
    page's own text is kept, and a person who knows the page may choose ``int``."""
    from .explorer.extract import _URL_PROPS
    from .explorer.reach.orders import _NOT_TYPED, _dated, _typed
    last = path.split(".")[-1]
    if is_list:
        return "list_str"
    if last in _URL_PROPS:
        return "url"
    if values and all(money.read(v)[0] for v in values):
        return "money"
    for kind in ("bool", "int", "float"):
        if values and all("," not in v and _typed(kind, v) is not _NOT_TYPED for v in values):
            return "float" if kind == "int" and last.lower().endswith("price") else kind
    if values and all(_dated("date", v) is not _NOT_TYPED for v in values):
        return "datetime" if all(":" in v and _dated("datetime", v) == v for v in values) else "date"
    return "str"


def _field_for(path: str, taken: set[str]) -> str:
    """A field name for a path: its last part (the part before it for a ``name`` or a ``value``: ``width.value`` is a width), in the letters a
    field name may have; with the part before it, then a number, when another path has that name."""
    parts = [re.sub(r"[^a-z0-9]+", "_", re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", p).lower()).strip("_") for p in path.split(".")]
    if len(parts) > 1 and parts[-1] in ("name", "value"):
        parts.pop()
    base = parts[-1]
    if base in taken and len(parts) > 1:
        base = f"{parts[-2]}_{base}"
    base = (base if base[:1].isalpha() else f"f_{base}".rstrip("_"))[:28].rstrip("_")
    name, n = base, 2
    while name in taken:
        name, n = f"{base}_{n}", n + 1
    taken.add(name)
    return name


def read_paths(sandbox, body: bytes, content_type: str, base: str, types) -> dict[str, list[PathRead]]:
    """What ``seen_paths`` found for ``types``, asked of the sandbox and checked again here: a path an order may name, a short list of
    short texts, counts that agree. A value goes through the cleaning of an order's own values (``sandbox``: a link by the URL policy); a
    path with a text that a detector flags, or a link the policy refuses, is listed without its values."""
    from . import detectors
    from .explorer.extract import _URL_PROPS, MAX_RECORDS
    from .explorer.sandbox import SandboxError, record_url
    from .schemas import ORDER_LIMITS, sanitize_str
    types = [t for t in types if TYPE_NAME.match(t) and t != "Person"][:MAX_TYPES]
    head = json.dumps({"content_type": content_type[:200], "max_bytes": len(body), "base": base[:LINK_LEN], "types": types}).encode()
    try:
        o = json.loads(sandbox.run(BOOT, head + b"\n" + body))
        answer = {t: (of, [(*e,) for e in found]) for t, (of, found) in o["paths"].items()} if set(o) == {"paths"} else None
    except (ValueError, RecursionError, KeyError, TypeError, AttributeError):
        answer = None
    if answer is None or not set(answer) <= set(types) or any(len(e) != 6 for _, found in answer.values() for e in found):
        raise SandboxError("parser_output_invalid", "the paths answer has the wrong shape")
    out: dict[str, list[PathRead]] = {}
    for kind, (of, found) in answer.items():
        if type(of) is not int or not 0 < of <= MAX_RECORDS or len(found) > MAX_PATHS:
            raise SandboxError("parser_output_invalid", "the paths answer has a count or a list of the wrong size")
        taken: set[str] = set()
        out[kind] = []
        for path, values, n, is_list, longest, most in found:
            if (not isinstance(path, str) or not isinstance(values, list) or len(values) > VALUES_KEPT or type(n) is not int or not 0 < n <= of
                    or type(is_list) is not bool or type(longest) is not int or type(most) is not int or longest < 0 or most < 0
                    or not all(isinstance(v, str) and len(v) <= LINK_LEN for v in values)):
                raise SandboxError("parser_output_invalid", "the paths answer has a path of the wrong kind")
            parts = path.split(".")
            if len(parts) > MAX_PARTS or not all(PATH_PART.match(p) for p in parts) or detectors.scan_text(path):
                continue   # not a path an order may name
            link = parts[-1] in _URL_PROPS
            shown = [record_url(sanitize_str(v, LINK_LEN) or "") if link else sanitize_str(v, VALUE_SHOWN) or "" for v in values]
            bad = not all(shown) or any(detectors.scan_text(v) for v in values)
            ftype = _type_for(path, shown, is_list)
            size, room = {"str": (ORDER_LIMITS["str_default"], ORDER_LIMITS["str_max"]),
                          "list_str": (ORDER_LIMITS["item_default"], ORDER_LIMITS["item_max"])}.get(ftype, (longest, None))
            out[kind].append(PathRead(path, [] if bad else shown, n, of, ftype, _field_for(path, taken), bad,
                                      room if longest > size else None,
                                      ORDER_LIMITS["list_max"] if is_list and most > ORDER_LIMITS["list_default"] else None))
    return {k: v for k, v in out.items() if v}


# -- what a try says -----------------------------------------------------------------------------------------------------
@dataclass
class Gate:
    name: str
    verdict: str            # ok, refused, failed or not reached
    detail: str = ""


@dataclass
class FieldRead:
    name: str
    type: str
    required: bool
    value: str | int | float | bool | dict | list[str] | None   # None: not on this page; an int, float, money or bool field as the explorer reads it
    problem: str = ""               # why the hand-off would refuse this value (its reason code), "" when it would take it
    left_out: bool = False          # the page gives something and the explorer leaves the field out of the record (``read_fields``)
    left_why: str = ""              # why, in words (``reach.orders._why_not``), or a link the URL rules refuse


@dataclass
class RecordRead:
    fields: list[FieldRead]
    handed_off: bool                # every required field is there and every value is what the field declares


@dataclass
class TryResult:
    order: str
    url: str
    verdict: str                    # read, refused (nothing was asked of the host) or failed (asked; no page to read)
    code: str = ""
    reason: str = ""
    status: int | None = None
    bytes: int = 0
    content_type: str = ""
    final_url: str = ""
    record_count: int = 0
    records: list[RecordRead] = field(default_factory=list)   # the first MAX_SHOWN
    types_listed: dict[str, int] = field(default_factory=dict)   # in the order's own list, with how many objects
    types_other: dict[str, int] = field(default_factory=dict)
    paths: dict[str, list[PathRead]] = field(default_factory=dict)   # type -> what an order could read there; the order's own types first
    gates: list[Gate] = field(default_factory=list)
    taint: str | None = None
    taint_codes: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    budget_used: int | None = None
    budget_limit: int | None = None
    next_try_at: float | None = None
    asked: bool = True              # False: refused by a check that costs no request

    def as_json(self) -> dict:
        return asdict(self)


def _refused(order_id: str, url: str, code: str, reason: str, **kw) -> TryResult:
    return TryResult(order=order_id, url=url, verdict="refused", code=code, reason=reason, asked=False,
                     gates=[Gate("before any request", "refused", reason)], **kw)


# -- the checks that cost no request -------------------------------------------------------------------------------------
def _minutes(s: float) -> str:
    m = max(1, int(s // 60 + (1 if s % 60 else 0)))
    return f"{m} min"


def _open_explorer_db(path: Path):
    """The explorer's database to read, or an in-memory one with the same tables when there is none yet."""
    from .db import connect_readonly, migrate
    try:
        return connect_readonly(path=path)
    except FileNotFoundError:
        conn = sqlite3.connect(":memory:", isolation_level=None)
        conn.row_factory = sqlite3.Row
        migrate(conn)
        return conn


def _url_refusal(url: str, policy, lim, now: float) -> tuple[str, str, str]:
    """(canonical url, code, why) with the code empty when the explorer's frontier would take the URL: the same functions it
    asks (``Frontier.offer``), without its writes."""
    from .explorer import traps
    from .explorer.frontier import to_https
    from .policy import check_url, host_of
    url = to_https(url.strip())
    code = check_url(url)
    if code:
        return url, code, f"the URL policy refuses it ({code})"
    url = traps.canonical(url)
    if policy.host_denied(host_of(url)):
        return url, "host_denied", "the host is on the policy's denied list"
    code = traps.url_trap(url, max_len=lim.max_url_len, max_depth=lim.max_depth, max_query_params=lim.max_query_params,
                          year_min=lim.year_min, year_max=time.gmtime(now).tm_year + lim.years_ahead)
    if code:
        return url, code, f"the explorer would never queue this URL ({code})"
    return url, "", ""


def preflight(home: Path, policy, order, url: str, *, now: float, sandbox, looks=None) -> tuple[str, TryResult | None]:
    """The URL as the explorer would queue it, and a refusal when one of the checks that need no request says no."""
    from . import control
    from .explorer import psl
    from .explorer.frontier import Limits
    from .fetch import LookLedger
    from .policy import host_of
    lim = Limits.from_policy(policy)
    if order.state == "stopped":
        return url, _refused(order.id, url, "order_stopped", f"order {order.id} is stopped for a safety code and waits for Alex")
    if control.stop_path(home).exists():
        return url, _refused(order.id, url, "stopped", "all fetching is stopped (`ninshubur resume` starts it again)")
    explorer = Path(home) / "explorer"
    if (explorer / "STOP").exists():
        return url, _refused(order.id, url, "explorer_stopped", "the explorer is stopped (`ninshubur explore resume` starts it again)")
    url, code, why = _url_refusal(url, policy, lim, now)
    if code:
        return url, _refused(order.id, url, code, why)
    host = host_of(url)
    conn = _open_explorer_db(explorer / "explorer.db")
    try:
        row = conn.execute("SELECT status, status_reason FROM explorer_sites WHERE site=?", (psl.registrable(host),)).fetchone()
    except sqlite3.OperationalError:  # no frontier tables yet: the explorer has not met any site
        row = None
    finally:
        conn.close()
    if row is not None and row["status"] != "open":
        return url, _refused(order.id, url, f"site_{row['status']}",
                             f"the explorer has stopped {psl.registrable(host)} ({row['status_reason'] or row['status']})")
    looks = looks or LookLedger(explorer / "logs" / "fetch.jsonl")
    last = looks.last(f"{LOG_SOURCE}:{host}", now)
    if last is not None and last + TRY_EVERY_S > now:
        ago = "under a minute" if now - last < 60 else f"{int((now - last) // 60)} min"
        return url, _refused(order.id, url, "rate_limit",
                             f"{host} was tried {ago} ago; one page per host per {TRY_EVERY_S // 60} min, the next in "
                             f"{_minutes(last + TRY_EVERY_S - now)}", next_try_at=last + TRY_EVERY_S)
    why = sandbox.unavailable()
    if why:
        return url, _refused(order.id, url, "sandbox_unavailable", f"{why}; a page that can't be read is not fetched")
    return url, None


# -- the try -------------------------------------------------------------------------------------------------------------
STAGES = ("budget", "address", "robots.txt", "transfer", "page text")


def _stage_of(code: str) -> str:
    """The gate a refusal or failure belongs to, in the order the fetcher asks them."""
    if code == "byte_budget":
        return "budget"
    if code in ("private_address", "address_refused", "NameNotResolved"):
        return "address"
    if code.startswith("robots"):
        return "robots.txt"
    return "transfer"


def _gates(stage: str | None, verdict: str, code: str, detail: dict[str, str]) -> list[Gate]:
    """One line per gate: ``ok`` before the gate that stopped the try, that gate with its verdict and code, ``not reached`` after."""
    out, hit = [], False
    for name in STAGES:
        if hit:
            out.append(Gate(name, "not reached"))
        elif name == stage:
            out.append(Gate(name, verdict, code))
            hit = True
        else:
            out.append(Gate(name, "ok", detail.get(name, "")))
    return out


def _structured(order) -> dict:
    s = order.how.get("structured") if isinstance(order.how, dict) else None
    return s if isinstance(s, dict) else {}


def _field_reads(order, rec: dict) -> RecordRead:
    """Each field as the explorer would hand it off: read by ``read_fields`` first, as the cycle does before its writer (an int, float,
    bool or date strictly, several values for a field that holds one left out), then the hand-off's own check of the value against its
    field, so the verdict is the run's. An empty text is a link the URL policy refused (``sandbox._clean_mapped``)."""
    from .explorer.handoff import _order_field
    from .explorer.reach.orders import read_fields
    typed, why = read_fields(order, {k: v for k, v in rec.items() if v != ""})
    reads, keep = [], True
    for name, spec in order.fields.items():
        v = rec.get(name) or typed.get(name, rec.get(name))   # a date's words come to a field the page gave nothing for
        blank = v is None or (isinstance(v, str) and not v.strip())
        req = bool(spec.get("required"))
        if v == "":
            why[name] = "a link the URL rules refuse"
        left_out = name in why
        if not blank and not left_out:
            v = typed[name]
        problem = "" if blank or left_out else _order_field(v, spec)
        if (req and (blank or left_out)) or problem:
            keep = False
        reads.append(FieldRead(name, spec["type"], req, None if blank else v, problem, left_out, why.get(name, "")))
    return RecordRead(reads, keep)


def _cell(kind: str, v: Any) -> Any:
    """A value read from a page as the order's table would show it: a day or a time is stored as a moment and written back (``results._moment``)."""
    from .results import _moment
    from .schemas import parse_when, written_day, written_zone
    if kind not in ("date", "datetime"):
        return v
    at = parse_when((written_day(v) if kind == "date" else None) or v)
    return v if at is None else _moment(at, written_zone(v) if kind == "datetime" else 0)


def _judged(order, records: list[RecordRead], now: float) -> list[str]:
    """What the order's conditions say of each record of the page: left out of the table, or in it and marked."""
    from . import orderkeep
    out, today = [], orderkeep.Today.at(now)
    for n, rec in enumerate(records, 1):
        got = orderkeep.answers(order.keep, {f.name: _cell(f.type, f.value) for f in rec.fields if not f.left_out}, order.fields, today)
        if by := [orderkeep.named(a) for a in got if a["answer"] == "no"]:
            out.append(f"record {n} would be left out of the order's table by its conditions: {', '.join(by)}")
        elif unsure := [f"{orderkeep.named(a)}: {a['why']}" for a in got if a["answer"] == "unclear"]:
            out.append(f"record {n} would stay in the order's table, marked unclear: {'; '.join(unsure)}")
    return out


async def try_page(home: Path, policy, cfg, order, url: str, *, now=time.time, transport=None, resolve=None, sleep=asyncio.sleep,
                   sandbox=None) -> TryResult:
    """One try. Never raises for a page's sake: a refusal, a failed fetch and a page that could not be read are each a result."""
    from . import orderwords
    from .adapters.base import AdapterSpec, FetchPlan
    from .explorer.cycle import OrderRead, _parse
    from .explorer.extract import _bare
    from .explorer.frontier import Limits
    from .explorer.gate import SOURCE, Outcome, StopTransport, _error_code, network_transport
    from .explorer.sandbox import Sandbox, SandboxError, limits_from
    from .fetch import Fetcher
    from .policy import host_of
    t = now()
    lim = Limits.from_policy(policy)
    sandbox = sandbox or Sandbox(limits_from(lim))
    url, refusal = preflight(home, policy, order, url, now=t, sandbox=sandbox)
    if refusal:
        return refusal
    host = host_of(url)
    explorer = Path(home) / "explorer"
    inner = transport or network_transport()
    resolved: list[str] = []
    real_resolve = resolve

    def remember(h: str) -> list[str]:
        from .fetch import resolve_host
        addrs = list((real_resolve or resolve_host)(h))
        resolved[:] = addrs
        return addrs

    conn = _open_explorer_db(explorer / "explorer.db")
    fetcher = Fetcher(conn, policy, cfg, explorer, transport=StopTransport(inner, explorer / "STOP"), sleep=sleep, now=now,
                      resolve=remember, stop_file=Path(home) / "STOP", look=True)
    fetcher.daily_bytes = min(fetcher.daily_bytes or lim.daily_bytes, lim.daily_bytes)
    fetcher.max_hops = 0  # G59: a try follows no redirect, not even to its own host or the www twin the explorer would follow
    max_bytes = min(lim.max_body_bytes, fetcher.hard_cap)
    expected = "|".join(lim.content_types)
    spec = AdapterSpec(name="explorer", kind="discovery", hosts=frozenset(), schema="", expected_content_type=expected,
                       base_interval_s=86400, max_interval_s=86400 * 7, default_tier=3, legal_basis="public_business_info",
                       min_delay_s=lim.min_delay_s, dynamic_hosts=True)
    src = replace(SOURCE, name=f"{LOG_SOURCE}:{host}")
    plan = FetchPlan(url=url, key=f"order-try:{url}", max_bytes=max_bytes, expected_content_type=expected, purpose="order try")
    error, detail, f = "error", None, None
    try:
        f = await fetcher.fetch(plan, src, spec, extra_hosts=(host,))
        error = f.error or "error"
    except BaseException as e:
        cancelled = isinstance(e, (asyncio.CancelledError, KeyboardInterrupt))
        error = "cancelled" if cancelled else "error"
        detail = "stopped before it finished (a time limit or Ctrl-C)" if cancelled else type(e).__name__
        raise
    finally:
        fetcher.log_look(src.name, url, t, error, detail)   # exactly one line, however the try ends
        used, limit = int(fetcher.bytes_today()), int(fetcher.daily_bytes or 0)
        await fetcher.aclose()
        conn.close()
    res = TryResult(order=order.id, url=url, verdict="read", status=f.status, bytes=len(f.body), final_url=f.final_url or url,
                    content_type=f.headers.get("content-type", ""), budget_used=used, budget_limit=limit,
                    next_try_at=t + TRY_EVERY_S)
    out = Outcome(url=url, status=f.status, code="ok", body=b"", bytes=len(f.body), content_type=res.content_type,
                  final_url=res.final_url)
    if f.error:
        out.code = _error_code(f)
        if f.error in ("Stopped", "stopped") or fetcher.stopped:
            out.code = "stopped"
    elif f.findings:
        out.code = ",".join(x.code for x in f.findings)
        if any(x.code == "off_host_redirect" for x in f.findings) and f.headers.get("location"):
            to = host_of(urljoin(url, f.headers["location"])) or "an address the URL rules refuse"
            res.notes.append(f"the page redirects (to {to}); a try follows no redirect, so try the address it points to")
    elif f.status == 200:
        out.body = f.body
    else:
        out.code = f"http_{f.status}"
    details = {"address": ", ".join(resolved), "transfer": f"{res.content_type or 'no content type'}, {res.bytes:,} B of "
                                                          f"{max_bytes:,} B allowed"}
    if out.code != "ok":
        res.verdict = "refused" if f.error and f.error.startswith("refused:") or out.code == "stopped" else "failed"
        res.code, res.reason = out.code, f.error_detail or f.error or out.code
        res.gates = _gates(_stage_of(out.code), res.verdict, out.code, details)
        return res
    try:
        page, how_refused = _parse(sandbox, out, url, OrderRead.of(order))
        types = read_types(sandbox, out.body, out.content_type)
    except SandboxError as e:
        res.verdict, res.code, res.reason = "failed", e.code, f"the parser sandbox said {e.code}"
        res.gates = _gates("page text", "failed", e.code, details)
        return res
    res.gates = _gates(None, "", "", {**details, "page text": ("no finding" if page.taint is None else
                                                              f"{page.taint}: {', '.join(page.taint_worst)}")})
    if page.taint:
        res.taint, res.taint_codes = page.taint, list(page.taint_codes)
    if how_refused:
        res.notes.append("the order's how block is too large for the parser's request line: the page was read without it")
    elif not _structured(order):
        res.notes.append("the order has no structured types and map yet: nothing is read from this page by it")
    elif "json" in res.content_type.lower():
        res.notes.append("mapped fields are read from HTML (JSON-LD and microdata); this page is JSON")
    if page.taint == "high":
        res.notes.append("high taint: the page's records would not be used, so no field is shown")
    wanted = {_bare(x) for x in _structured(order).get("types", [])}
    res.types_listed = {k: v for k, v in types.items() if k in wanted}
    res.types_other = {k: v for k, v in types.items() if k not in wanted}
    if page.taint != "high" and types:
        try:
            res.paths = read_paths(sandbox, out.body, out.content_type, res.final_url, [*res.types_listed, *res.types_other])
        except SandboxError as e:   # the record above it stands: only the list of paths is missing
            res.notes.append(f"what else this page gives could not be listed ({e.code})")
    res.record_count = len(page.mapped)
    res.records = [_field_reads(order, r) for r in page.mapped[:MAX_SHOWN]]
    if order.leave_out:
        for n, rec in enumerate(res.records, 1):
            if by := orderwords.found(order.leave_out, {f.name: f.value for f in rec.fields if not f.left_out}):
                res.notes.append(f"record {n} would be left out of the order's table: {', '.join(map(orderwords.named, by))}")
    if order.keep:
        res.notes += _judged(order, res.records, now())
    if not page.mapped:
        res.records = [_field_reads(order, {})] if page.taint != "high" else []
    return res


# -- what a person reads -------------------------------------------------------------------------------------------------
def _value(v) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    return " | ".join(v) if isinstance(v, list) else money.text(v)


def _path_lines(r: TryResult) -> list[str]:
    """What the page gives for the order's types (for the type with most paths when it has none of them), and how to read one."""
    kinds = [t for t in r.types_listed if t in r.paths] or sorted(r.paths, key=lambda t: -len(r.paths[t]))[:1]
    out = []
    for t in kinds:
        found = r.paths[t]
        width = max(len(p.path) for p in found)
        here, of = max(r.types_listed.get(t, 0), r.types_other.get(t, 0), found[0].of), found[0].of
        out.append(f"what this page gives for {t} ({here} on the page{f', the first {of} read' if here > of else ''}): path, on how many, field type, values")
        for p in found:
            shown = "(withheld: a check flagged the text)" if p.withheld else " · ".join(" ".join(v.split())[:40] for v in p.values[:3])
            out.append(f"  {p.path:<{width}}  {f'{p.records} of {p.of}':<8}  {p.type:<8}  {shown}")
    if kinds:
        out.append("  to read one: name its type and its path in the order's how.structured, and declare the field")
    return out


def lines(r: TryResult, *, local=lambda t: time.strftime("%H:%M", time.localtime(t))) -> list[str]:
    out = [f"order try {r.order} {r.url}"]
    if not r.asked:
        out.append(f"refused ({r.code}): {r.reason}")
        out.append("nothing was asked of the host")
        return out
    head = f"{r.status or '-'}  {r.bytes:,} B  {r.content_type or 'no content type'}"
    if r.verdict != "read":
        out += [f"{'refused' if r.verdict == 'refused' else 'failed'} ({r.code}): {r.reason}", head]
    else:
        out.append(head)
        shown = len(r.records) if r.record_count else 0
        if r.record_count:
            out.append(f"{r.record_count} record{'s' if r.record_count != 1 else ''} on this page"
                       + (f", the first {shown} shown" if r.record_count > shown else ""))
        elif r.taint == "high":
            out.append("records withheld: a detector flagged this page high, so the cycle would use none of its records")
        else:
            out.append("no record on this page for this order's types: every field is " + NOT_ON_PAGE)
        width = max((len(f.name) for rec in r.records for f in rec.fields), default=0)
        for i, rec in enumerate(r.records, 1):
            if r.record_count:
                out.append(f"record {i}: " + ("would be handed off" if rec.handed_off else "would not be handed off"))
            for f in rec.fields:
                if f.value is None and not f.left_out:
                    word = NOT_ON_PAGE + (" (required)" if f.required else "")
                else:
                    word = ("" if f.value is None else _value(f.value)) + (f"   (the hand-off would refuse it: {f.problem})" if f.problem else "")
                    if f.left_out:
                        word += f"{'' if f.value is None else '   '}(left out: {f.left_why}" + (", required)" if f.required else ")")
                out.append(f"  {f.name:<{width}}  {word}")
        if r.types_other:
            out.append("other structured types on this page: " + ", ".join(f"{k} x{v}" for k, v in sorted(r.types_other.items()))
                       + " (list one in the order's types to read it)")
        elif r.types_listed:
            out.append("no other structured type on this page")
        else:
            out.append("no structured type on this page")
        out += _path_lines(r)
    out += [f"note: {n}" for n in r.notes]
    out.append("gates")
    out += [f"  {g.name:<11} {g.verdict:<11} {g.detail}".rstrip() for g in r.gates]
    if r.budget_limit:
        out.append(f"byte budget: {r.budget_used:,} of {r.budget_limit:,} B used in 24 h (this try is counted)")
    out.append("nothing from this page was stored; one fetch-log line counts its bytes")
    if r.next_try_at:
        out.append(f"next try on this host: after {local(r.next_try_at)}")
    return out


# -- the commands --------------------------------------------------------------------------------------------------------
def cmd_try(args, app) -> int:
    """0 a page was read, 1 the fetch failed or the page could not be read, 2 refused."""
    from .orders import OrderError, load
    try:
        order = load(app.home, args.id)
    except OrderError as e:
        print(f"order try: {e}", file=sys.stderr)
        return 2
    res = asyncio.run(try_page(app.home, app.policy, app.cfg, order, args.url, now=app.now,
                               transport=getattr(app, "_transport", None)))
    if args.json:
        print(json.dumps(res.as_json(), ensure_ascii=True))
    else:
        print("\n".join(lines(res, local=app.local)))
    return 0 if res.verdict == "read" else 2 if res.verdict == "refused" else 1


def cmd_results(args, app) -> int:
    from . import results
    return results.cmd_order_results(args, app)


def cmd_changes(args, app) -> int:
    from . import orderchanges
    return orderchanges.cmd_order_changes(args, app)


def add_verbs(osub) -> None:
    """``order try``, ``order results`` and ``order changes`` beside the other order verbs (``ordercli.add_commands`` returns ``osub``).
    Neither opens ninshubur.db for writing."""
    t = osub.add_parser("try", help="show what an order reads from one page (one page per host per 10 minutes; nothing stored)",
                        description="Fetches one page in memory through the explorer's fetcher (robots.txt, pinned public "
                                    "addresses, byte caps, every detector), counted in the explorer's byte budget by one log line "
                                    "marked as a try, and shows each field with the value the page gives or 'not on this page'. "
                                    "Writes nothing else.")
    t.add_argument("id", help="an order id (`ninshubur order list`)")
    t.add_argument("url", help="the page to read (https)")
    t.add_argument("--json", action="store_true", help="the result as one JSON document")
    t.set_defaults(fn=cmd_try, main_db=False)
    r = osub.add_parser("results", help="what an order found: one row per record (--csv or --json for export)")
    r.add_argument("id", help="an order id")
    r.add_argument("--left-out", action="store_true", help="only the rows that the order's leave_out words keep out of the table, with the words")
    fmt = r.add_mutually_exclusive_group()
    fmt.add_argument("--csv", action="store_true", help="CSV, through the export formula guard")
    fmt.add_argument("--json", action="store_true", help="the rows as one JSON document")
    r.set_defaults(fn=cmd_results, main_db=False)
    c = osub.add_parser("changes", help="what changed in an order's records: was X, now Y, with the link and both dates")
    c.add_argument("id", help="an order id")
    c.add_argument("--since", type=float, metavar="DAYS", help="only changes seen in the last DAYS days")
    c.add_argument("--json", action="store_true", help="the report as one JSON document")
    c.set_defaults(fn=cmd_changes, main_db=False)
