# SPDX-License-Identifier: FSL-1.1-ALv2
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""Recipes: small data files that say where each declared field of one order sits on one site's pages of one URL shape, so a page
with no JSON-LD or microdata can still give that order records. The format, its limits and the reader's order of work are in
docs/design/recipes/SPEC.md.

This module is the parent's side: it reads and checks a recipe file (``parse``), measures it on the sandbox's request line (``fit``),
checks it against its order and saved pages (``validate``), and keeps the store under ``<data folder>/recipes/``. It never reads a
page's HTML itself: pages are read by ``extract.recipe_records`` inside the bwrap sandbox, which checks the recipe's shape again with
the same functions this module uses (they live in ``extract.py``, which may import nothing outside the standard library).

A recipe is data: steps, field rules and literal cuts from a closed set. It names no URL and causes no fetch; no page text is stored
with it, only the SHA-256 of the pages it was checked on.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import html
import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

from . import orders
from .explorer import extract as ex
from .schemas import ORDER_ID

MAX_STEPS = ex.RECIPE_CAPS["steps"]
MAX_FIELDS = ex.RECIPE_CAPS["fields"]
MAX_CLASSES = ex.RECIPE_CAPS["classes"]
MAX_NTH = ex.RECIPE_CAPS["nth"]
MAX_CUT = ex.RECIPE_CAPS["cut"]
MAX_BYTES = 16 * 1024
MAX_PAGES = 5           # pages one import or check reads, and hashes the provenance keeps
FORMAT = 1
TOP_KEYS = ("recipe", "id", "order", "site", "shape", "version", "record", "fields", "provenance")
PROVENANCE_KEYS = ("by", "date", "pages", "n", "agreement")
_SITE = re.compile(r"^(?=.{4,253}$)[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)+$")
_SHAPE = re.compile(r"^/[^\s\x00-\x1f\x7f]{0,199}$")
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_HEX = re.compile(r"^[0-9a-f]{64}$")
_AGREEMENT = re.compile(r"^(\d{1,2})/(\d{1,2})$")


class RecipeError(ValueError):
    """A recipe that is refused. The message is one plain line: which key, what is wrong, what is allowed."""


@dataclass(frozen=True)
class Recipe:
    """A checked recipe. ``record`` and ``fields`` are kept as written (plain lists and mappings); ``provenance`` has every key."""
    id: str
    order: str
    site: str
    shape: str
    version: int
    record: list
    fields: dict
    provenance: dict

    def to_data(self) -> dict:
        """The recipe as the plain mapping its file holds (what the store writes and ``from_data`` reads back)."""
        return json.loads(json.dumps({"recipe": FORMAT, "id": self.id, "order": self.order, "site": self.site, "shape": self.shape,
                                      "version": self.version, "record": self.record, "fields": self.fields,
                                      "provenance": self.provenance}))

    def wire(self, need=()) -> dict:
        """What the sandbox is sent in the ``how`` block: the steps and field rules, and the fields a record needs. No
        provenance, site or shape: the cycle chose the recipe for the page already."""
        return json.loads(json.dumps({"id": self.id, "v": self.version, "record": self.record, "fields": self.fields,
                                      "need": list(need)}))

    def with_provenance(self, *, pages: list[str], agreement: tuple[int, int]) -> Recipe:
        """The recipe with the pages it was checked on (their SHA-256 only) and on how many it agreed, as ``recipe import`` writes."""
        prov = {"by": self.provenance["by"], "date": self.provenance["date"], "pages": [{"sha256": h} for h in pages[:MAX_PAGES]],
                "n": len(pages[:MAX_PAGES]), "agreement": f"{agreement[0]}/{agreement[1]}"}
        return Recipe(self.id, self.order, self.site, self.shape, self.version, self.record, self.fields, prov)


# --- reading --------------------------------------------------------------------------------------------------------------
def _no_repeats(pairs: list[tuple[str, Any]]) -> dict:
    out: dict = {}
    for k, v in pairs:
        if k in out:
            raise RecipeError(f"the key {k!r} is written twice")
        out[k] = v
    return out


def parse(text: str) -> Recipe:
    """The recipe in ``text`` (JSON or YAML), checked. Raises RecipeError."""
    n = len(text.encode("utf-8", "replace"))
    if n > MAX_BYTES:
        raise RecipeError(f"the recipe is {n:,} bytes; a recipe is at most {MAX_BYTES:,} bytes")
    if text.lstrip().startswith("{"):
        try:
            data = json.loads(text, object_pairs_hook=_no_repeats)
        except (ValueError, RecursionError) as e:
            if isinstance(e, RecipeError):
                raise
            raise RecipeError(f"the recipe is not valid JSON: {getattr(e, 'msg', type(e).__name__)}") from None
    else:
        try:
            data = orders._yaml(text)
        except orders.OrderError as e:
            raise RecipeError(str(e).replace("the file", "the recipe")) from None
    return from_data(data)


def _plain(v: Any) -> Any:
    """YAML reads an unquoted date as a date: the recipe keeps it as the text it was."""
    return v.isoformat() if isinstance(v, dt.date) else v


def _provenance(p: Any) -> dict:
    if not isinstance(p, dict):
        raise RecipeError(f"provenance must be a mapping of {', '.join(PROVENANCE_KEYS)}")
    extra = sorted(str(k) for k in p if k not in PROVENANCE_KEYS)
    if extra:
        raise RecipeError(f"provenance: unknown key {extra[0]!r} (allowed: {', '.join(PROVENANCE_KEYS)})")
    by, date = p.get("by"), _plain(p.get("date"))
    if not isinstance(by, str) or not 1 <= len(by) <= 60 or not by.isprintable():
        raise RecipeError(f"provenance.by must be hand or a model's name, 1 to 60 characters on one line, got {by!r}")
    if not isinstance(date, str) or not _DATE.match(date):
        raise RecipeError(f"provenance.date must be YYYY-MM-DD, got {date!r}")
    pages = p.get("pages", [])
    if (not isinstance(pages, list) or len(pages) > MAX_PAGES
            or not all(isinstance(x, dict) and set(x) == {"sha256"} and isinstance(x["sha256"], str) and _HEX.match(x["sha256"])
                       for x in pages)):
        raise RecipeError(f"provenance.pages must list at most {MAX_PAGES} entries of {{sha256: <64 hex digits>}}")
    n = p.get("n", len(pages))
    if type(n) is not int or n != len(pages):
        raise RecipeError(f"provenance.n must be the number of pages listed ({len(pages)}), got {n!r}")
    agreement = p.get("agreement", f"0/{n}")
    m = _AGREEMENT.match(agreement) if isinstance(agreement, str) else None
    if not m or int(m.group(2)) != n or int(m.group(1)) > n:
        raise RecipeError(f"provenance.agreement must be k/{n} with k at most {n}, got {agreement!r}")
    return {"by": by, "date": date, "pages": [dict(x) for x in pages], "n": n, "agreement": agreement}


def from_data(d: Any) -> Recipe:
    """The recipe a parsed file holds, checked against the closed set of the format. Raises RecipeError."""
    if not isinstance(d, dict):
        raise RecipeError("the recipe must be a mapping of keys")
    extra = sorted(str(k) for k in d if k not in TOP_KEYS)
    if extra:
        raise RecipeError(f"the recipe: unknown key {extra[0]!r} (allowed: {', '.join(TOP_KEYS)})")
    missing = [k for k in TOP_KEYS if k not in d]
    if missing:
        raise RecipeError(f"the recipe has no {missing[0]}")
    if d["recipe"] != FORMAT or type(d["recipe"]) is not int:
        raise RecipeError(f"recipe must be {FORMAT} (the format's version), got {d['recipe']!r}")
    if p := ex.recipe_url_problem(d):
        raise RecipeError(p)
    rid = d["id"]
    if not isinstance(rid, str) or not ex.RECIPE_ID.match(rid):
        raise RecipeError(f"id {rid!r} must be 3 to 40 characters: a lower-case letter, then lower-case letters, digits or hyphens")
    if not isinstance(d["order"], str) or not ORDER_ID.match(d["order"]):
        raise RecipeError(f"order {d['order']!r} is not an order id")
    if not isinstance(d["site"], str) or not _SITE.match(d["site"]):
        raise RecipeError(f"site {d['site']!r} must be a registrable domain in lower case, such as example.org")
    if not isinstance(d["shape"], str) or not _SHAPE.match(d["shape"]):
        raise RecipeError(f"shape {d['shape']!r} must start with / and be at most 200 characters with no space (as the explorer "
                          "writes a URL's shape: digits as #, query values dropped)")
    v = d["version"]
    if type(v) is not int or not 1 <= v <= 1_000_000:
        raise RecipeError(f"version must be a whole number from 1, got {v!r}")
    if p := ex.recipe_path_problem(d["record"], "record"):
        raise RecipeError(p)
    if p := ex.recipe_fields_problem(d["fields"]):
        raise RecipeError(p)
    prov = _provenance(d["provenance"])
    plain = json.loads(json.dumps({"record": d["record"], "fields": d["fields"]}))
    return Recipe(rid, d["order"], d["site"], d["shape"], v, plain["record"], plain["fields"], prov)


# --- the request line -----------------------------------------------------------------------------------------------------
def how_with(recipe: Recipe, order) -> dict:
    """The ``how`` block the cycle sends for a page of this recipe's order: the order's own, with the recipe's wire form."""
    return {**order.how, "recipe": recipe.wire(need=order.required)}


def line_bytes(recipe: Recipe, order) -> int:
    """The most bytes the sandbox's request line takes with this recipe in the order's ``how`` block (``orders.request_bytes``:
    a 2,048-character URL, the longest content type and the fetcher's byte cap)."""
    return orders.request_bytes(how_with(recipe, order))


def fit(recipe: Recipe, order) -> str | None:
    """None when the recipe fits the sandbox's request line with its order's ``how`` block, else one plain line with both sizes."""
    from .explorer.sandbox import MAX_HEADER
    n = line_bytes(recipe, order)
    if n <= MAX_HEADER:
        return None
    return (f"the recipe does not fit the sandbox's request line: with {order.id}'s how block the line takes up to {n:,} bytes, "
            f"{n - MAX_HEADER:,} over the {MAX_HEADER:,} the sandbox reads; shrink the recipe (fewer or shorter steps, fewer classes)")


# --- the validator --------------------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class PageIn:
    """A page to check a recipe on: its address, its bytes and its content type. Nothing here fetches it."""
    url: str
    body: bytes
    content_type: str = "text/html"


@dataclass
class PageVerdict:
    url: str
    sha256: str
    used: bool
    records: list[dict]
    agrees: bool


@dataclass
class Verdict:
    """What ``validate`` found: every refusal as one plain line, each page's records, and the agreement (k, n)."""
    refusals: list[str] = field(default_factory=list)
    pages: list[PageVerdict] = field(default_factory=list)
    agreement: tuple[int, int] = (0, 0)
    line_bytes: int = 0

    @property
    def ok(self) -> bool:
        return not self.refusals


Reader = Callable[[bytes, str, str, dict], dict]
_TAG = re.compile(r"<[^>]*>")
_WS = re.compile(r"\s+")
_HREF = re.compile(r"""href\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+))""", re.I)


def sandbox_reader(policy=None) -> Reader:
    """Pages read the way the cycle reads them: through the bwrap sandbox, with the explorer's limits."""
    from .explorer.frontier import Limits
    from .explorer.sandbox import Sandbox, limits_from
    sb = Sandbox(limits_from(Limits.from_policy(policy))) if policy is not None else Sandbox()

    def read(body: bytes, url: str, content_type: str, how: dict) -> dict:
        return sb.parse(body, url, content_type, how=how)
    return read


def _is_piece(v: str, take: str, url: str, text: str, raw: str) -> bool:
    """A value is a piece of the page: a text value of the page's text (tags as spaces, references decoded, whitespace collapsed),
    an attribute value of the decoded page, a link one the page names, the page's address itself."""
    if take == "page":
        return v == ex._link(url, url)
    if take == "text":
        return _WS.sub(" ", v) in text
    if take == "href":
        if v in raw:
            return True
        for m in _HREF.finditer(raw):
            h = html.unescape(next(g for g in m.groups() if g is not None))
            if h and (ex._link(url, h) == v or v.endswith(h)):
                return True
        u = urlsplit(v)
        tail = u.path + (f"?{u.query}" if u.query else "")
        return tail not in ("", "/") and tail in raw
    return v in raw


def validate(recipe: Recipe, order, pages: list[PageIn], *, read: Reader | None = None) -> Verdict:
    """Check a recipe against its order and the pages given. Pure apart from ``read`` (the sandbox by default): no network, no file.

    It checks that the recipe is for this order, that every field it maps is declared and every field the order requires is
    mapped, that it fits the request line, and on each page that each value is a piece of the page and passes the order's own
    line check (``handoff._order_field`` after ``typed_fields``), and that it gave a record with every field it maps (agreement)."""
    from .explorer.handoff import _order_field
    from .explorer.reach.orders import typed_fields
    v = Verdict()
    if recipe.order != order.id:
        v.refusals.append(f"the recipe reads for order {recipe.order!r}, not {order.id!r}")
    for name in recipe.fields:
        if name not in order.fields:
            v.refusals.append(f"fields.{name} is not a declared field of {order.id}")
    for name in order.required:
        if name not in recipe.fields:
            source = "" if name in (order.how.get("structured") or {}).get("map", {}) else " (nor does how.structured map it)"
            v.refusals.append(f"{name} is required by {order.id} and the recipe does not map it{source}: a record without it is refused")
    v.line_bytes = line_bytes(recipe, order)
    if why := fit(recipe, order):
        v.refusals.append(why)
    if v.refusals:
        return v
    read = read or sandbox_reader()
    how = {"structured": None, "recipes": "on", "person_fields": "off", "recipe": recipe.wire(need=order.required)}
    for i, p in enumerate(pages[:MAX_PAGES], 1):
        sha = hashlib.sha256(p.body).hexdigest()
        try:
            o = read(p.body, p.url, p.content_type, how)
        except Exception as e:  # noqa: BLE001 — the sandbox's refusal of a page is the page's verdict, not a crash
            v.refusals.append(f"page {i}: the sandbox did not read it ({getattr(e, 'code', type(e).__name__)})")
            v.pages.append(PageVerdict(p.url, sha, False, [], False))
            continue
        used = bool((o.get("recipe") or {}).get("used"))
        recs = [dict(r) for r in o.get("mapped", [])] if used else []
        raw = html.unescape(p.body.decode("utf-8", "replace"))
        text = _WS.sub(" ", html.unescape(_TAG.sub(" ", p.body.decode("utf-8", "replace"))))
        for r in recs:
            for name, value in r.items():
                take = recipe.fields.get(name, {}).get("take", "text")
                if not isinstance(value, str) or not _is_piece(value, take, p.url, text, raw):
                    v.refusals.append(f"page {i}: fields.{name} gave a value that is not a piece of the page")
            typed = typed_fields(order, r)
            for name in r:
                spec = order.fields.get(name)
                if spec is None:
                    continue
                if name not in typed:
                    v.refusals.append(f"page {i}: fields.{name} gave a value that does not read as {spec['type']}")
                elif why := _order_field(typed[name], spec):
                    v.refusals.append(f"page {i}: fields.{name} gave a value the order's line check refuses ({why})")
        agrees = any(set(recipe.fields) <= set(r) for r in recs)
        if not used:
            v.refusals.append(f"page {i}: the sandbox did not use the recipe")
        v.pages.append(PageVerdict(p.url, sha, used, recs, agrees))
    k, n = sum(1 for p in v.pages if p.agrees), len(v.pages)
    v.agreement = (k, n)
    if k < n:
        v.refusals.append(f"the recipe gave a record with every field it maps on {k} of {n} pages")
    v.refusals = list(dict.fromkeys(v.refusals))
    return v
