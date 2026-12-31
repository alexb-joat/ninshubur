# SPDX-License-Identifier: Apache-2.0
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

import contextlib
import datetime as dt
import errno
import hashlib
import html
import json
import os
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from . import lockfile, orders
from .explorer import extract as ex
from .home import data_home
from .logs import now_iso
from .profilewrites import _next_id, _private_write, history
from .schemas import ORDER_ID

MAX_STEPS = ex.RECIPE_CAPS["steps"]
MAX_FIELDS = ex.RECIPE_CAPS["fields"]
MAX_CLASSES = ex.RECIPE_CAPS["classes"]
MAX_NTH = ex.RECIPE_CAPS["nth"]
MAX_CUT = ex.RECIPE_CAPS["cut"]
MAX_BYTES = 16 * 1024
RETIRE_CAP = 1024 * 1024   # the largest stored file ``retire`` takes to the backups, whatever it holds
MAX_PAGES = 5           # pages one import or check reads, and hashes the provenance keeps
FORMAT = 1
TOP_KEYS = ("recipe", "id", "order", "site", "shape", "version", "record", "fields", "provenance")
PROVENANCE_KEYS = ("by", "date", "pages", "n", "agreement")
_SITE = re.compile(r"^(?=.{4,253}\Z)[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)+\Z")
_SHAPE = re.compile(r"^/[^\s\x00-\x1f\x7f]{0,199}\Z")
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}\Z", re.ASCII)
_HEX = re.compile(r"^[0-9a-f]{64}\Z")
_AGREEMENT = re.compile(r"^(\d{1,2})/(\d{1,2})\Z", re.ASCII)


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


def _is_date(text: str) -> bool:
    try:
        dt.date.fromisoformat(text)
    except ValueError:
        return False
    return True


def _provenance(p: Any) -> dict:
    if not isinstance(p, dict):
        raise RecipeError(f"provenance must be a mapping of {', '.join(PROVENANCE_KEYS)}")
    extra = sorted(str(k) for k in p if k not in PROVENANCE_KEYS)
    if extra:
        raise RecipeError(f"provenance: unknown key {extra[0]!r} (allowed: {', '.join(PROVENANCE_KEYS)})")
    by, date = p.get("by"), _plain(p.get("date"))
    if not isinstance(by, str) or not 1 <= len(by) <= 60 or not by.isprintable():
        raise RecipeError(f"provenance.by must be hand or a model's name, 1 to 60 characters on one line, got {by!r}")
    if not isinstance(date, str) or not _DATE.match(date) or not _is_date(date):
        raise RecipeError(f"provenance.date must be a real date as YYYY-MM-DD, got {date!r}")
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
    """The ``how`` block the cycle sends for a page of this recipe's order: the order's as the parser is sent it, with the recipe's wire form."""
    return {**ex.sent_how(order.how, order.fields), "recipe": recipe.wire(need=order.required)}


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


# --- the store ------------------------------------------------------------------------------------------------------------
# <data folder>/recipes/<id>.json, one file a recipe. Writes go the way order writes go (orders.apply): the file a change replaces is
# kept in backups/recipes/<change>.json, one line goes to logs/recipes.jsonl first (no page text: ids, hashes, a version), then the
# file is renamed into place; recipes.lock keeps two writers apart, and ``undo`` puts a change back.
RECIPES_DIR = "recipes"
AUDIT = "logs/recipes.jsonl"
BACKUPS = "backups/recipes"
LOCK = "recipes.lock"


class Busy(Exception):
    """Another recipe write holds the lock file."""


@dataclass
class Outcome:
    """What ``apply``, ``retire`` or ``undo`` found or did. ``code``: 0 done, 1 the write failed, 2 refused or only previewed."""
    code: int = 2
    refusals: list[str] = field(default_factory=list)
    path: Any = None
    before: str = ""
    after: str = ""
    record: dict | None = None
    error: str = ""
    target: int | None = None
    recipe: Recipe | None = None


def _now() -> float:
    return time.time()


def path_for(home, recipe_id: str):
    """Where a recipe's file lives. Raises RecipeError for an id that is not a recipe id (so no path escapes the folder)."""
    if not isinstance(recipe_id, str) or not ex.RECIPE_ID.match(recipe_id):
        raise RecipeError(f"{recipe_id!r} is not a recipe id")
    return Path(home) / RECIPES_DIR / f"{recipe_id}.json"


def read_file(path, cap: int = MAX_BYTES) -> bytes:
    """A recipe file's bytes: a regular file only (never a link, a pipe or a device), at most ``MAX_BYTES`` (or ``cap``)."""
    try:
        raw = orders.read_file(path, cap=cap)
    except orders.OrderError as e:
        raise RecipeError(str(e)) from None
    if len(raw) > cap:
        raise RecipeError(f"{path.name} is over {cap:,} bytes")
    return raw


def render(recipe: Recipe) -> bytes:
    return (json.dumps(recipe.to_data(), ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def load(home, recipe_id: str) -> Recipe:
    """The stored recipe ``<home>/recipes/<id>.json``, checked. Raises RecipeError."""
    p = path_for(home, recipe_id)
    try:
        r = parse(read_file(p).decode("utf-8"))
    except UnicodeDecodeError:
        raise RecipeError(f"{p.name} is not UTF-8 text") from None
    if r.id != recipe_id:
        raise RecipeError(f"{p.name} holds the recipe {r.id!r}")
    return r


_SCANNED: dict[str, tuple[tuple, list[Recipe], dict[str, str]]] = {}  # recipes/ folder -> (its files' stat, good, bad)


def _stat_key(d: Path) -> tuple | None:
    """What says a file under ``d`` changed: each name with its inode, type, size and times (a link's own, never its target's)."""
    try:
        with os.scandir(d) as it:
            return tuple(sorted((e.name, st.st_ino, st.st_mode, st.st_size, st.st_mtime_ns, st.st_ctime_ns)
                                for e in it for st in (e.stat(follow_symlinks=False),)))
    except OSError:
        return None


def scan(home) -> tuple[list[Recipe], dict[str, str]]:
    """Every stored recipe that loads, by id, and each file that does not, with why. The cycle asks on every page it reads, so the
    files are parsed again only when one of them changed (``_stat_key``) or this process wrote the store (``_write``)."""
    d = Path(home) / RECIPES_DIR
    if not d.is_dir() or d.is_symlink():
        return [], {}
    key = _stat_key(d)
    hit = _SCANNED.get(str(d))
    if key is not None and hit is not None and hit[0] == key:
        return list(hit[1]), dict(hit[2])
    good, bad = [], {}
    for p in sorted(d.glob("*.json")):
        try:
            good.append(load(home, p.name[:-5]))
        except RecipeError as e:
            bad[p.name] = str(e)
    if key is not None:
        _SCANNED[str(d)] = (key, good, bad)
    return list(good), dict(bad)


def load_all(home) -> list[Recipe]:
    return scan(home)[0]


def current(home, order_id: str, site: str, shape: str) -> Recipe | None:
    """The recipe that reads ``order_id`` on ``site`` for pages of ``shape``, or None. A file that does not load is no recipe."""
    return next((r for r in load_all(home) if (r.order, r.site, r.shape) == (order_id, site, shape)), None)


def read_audit(home) -> list[dict]:
    """The audit lines that read as a mapping. A line that is cut off or is not UTF-8 text is skipped, not a failure."""
    out: list[dict] = []
    try:
        with open(Path(home) / AUDIT, "rb") as f:
            for raw in f:
                try:
                    rec = json.loads(raw.decode("utf-8"))
                except ValueError:  # includes UnicodeDecodeError
                    continue
                if isinstance(rec, dict):
                    out.append(rec)
    except OSError:
        return []
    return out


def _append_line(path: Path, rec: dict) -> None:
    """Append one audit line. A file whose last line was cut off (no newline) gets one first, so the new line stands alone."""
    path.parent.mkdir(parents=True, exist_ok=True)
    line = (json.dumps(rec, ensure_ascii=False, separators=(",", ":"), default=str) + "\n").encode("utf-8")
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_APPEND | getattr(os, "O_BINARY", 0), 0o600)  # binary: Windows adds no \r
    try:
        size = os.fstat(fd).st_size
        if size:
            os.lseek(fd, size - 1, os.SEEK_SET)  # not os.pread, which Windows lacks; the append still lands at the end
            if os.read(fd, 1) != b"\n":
                line = b"\n" + line
        os.write(fd, line)
    finally:
        os.close(fd)


def _exclusive(home):
    return lockfile.held(Path(home) / LOCK, Busy)


def _current_bytes(p, cap: int = MAX_BYTES) -> bytes | None:
    return read_file(p, cap) if os.path.lexists(p) else None


def _commit(home, p, new: bytes | None, keep: bytes | None, rec: dict) -> None:
    """Write ``new`` beside ``p`` (None: the file is to go), keep ``keep`` as the backup of this change, log ``rec``, then rename
    into place: a change never happens without its line, and a rename that fails is withdrawn by a ``failed`` line. Raises OSError."""
    home = Path(home)
    tmp = p.with_name(p.name + ".tmp")
    if p.parent.is_symlink():  # ``scan`` reads no recipe through a link, so a file written through one would never be read
        raise OSError(errno.ELOOP, "the recipes folder is a link")
    p.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        if new is not None:
            _private_write(tmp, new)
        if keep is not None:
            _private_write(home / BACKUPS / f"{rec['id']}.json", keep)
        _append_line(home / AUDIT, rec)
    except OSError:
        tmp.unlink(missing_ok=True)
        raise
    try:
        if new is not None:
            os.replace(tmp, p)
        else:
            p.unlink(missing_ok=True)
    except OSError:
        tmp.unlink(missing_ok=True)
        with contextlib.suppress(OSError):
            _append_line(home / AUDIT, {"id": rec["id"], "ts": rec["ts"], "event": "failed", "of": rec["event"]})
        raise


def _sha(b: bytes | None) -> str:
    return hashlib.sha256(b).hexdigest() if b is not None else ""


def _write(home, out: Outcome, p, new: bytes | None, keep: bytes | None, rec: dict) -> Outcome:
    _SCANNED.pop(str(Path(home) / RECIPES_DIR), None)
    try:
        _commit(home, p, new, keep, rec)
    except OSError as e:
        out.code, out.error = 1, f"could not write {p.name}, its backup or {AUDIT} ({e.strerror or type(e).__name__}); nothing was changed"
        return out
    out.code, out.record = 0, rec
    return out


def _same_slot(home, recipe: Recipe) -> list[str]:
    """The ids of the other stored recipes that read the order, site and shape ``recipe`` reads."""
    return [r.id for r in load_all(home) if r.id != recipe.id and (r.order, r.site, r.shape) == (recipe.order, recipe.site, recipe.shape)]


def apply(recipe: Recipe, *, home=None, now: float, verb: str = "import", write: bool = True) -> Outcome:
    """Store ``recipe`` as the current recipe of its id. Refused when its version is not above the stored one, or another stored
    recipe already reads the same order, site and shape. With ``write`` False, only says what it would write."""
    home = Path(home or data_home())
    out = Outcome(recipe=recipe)
    try:
        with _exclusive(home):
            try:
                out.path = p = path_for(home, recipe.id)
                raw = _current_bytes(p)
                old = parse(raw.decode("utf-8")) if raw is not None else None
            except (RecipeError, UnicodeDecodeError) as e:
                out.refusals.append(f"the stored recipe cannot be read ({e}); retire or fix it first")
                return out
            if old is not None and recipe.version <= old.version:
                out.refusals.append(f"version {recipe.version} is not above the current version {old.version}; raise it to import a change")
            for other in _same_slot(home, recipe):
                out.refusals.append(f"{other} already reads {recipe.order} on {recipe.site}, shape {recipe.shape}; retire it "
                                    f"first, or import this as a new version of {other}")
            new = render(recipe)
            out.before, out.after = _sha(raw), _sha(new)
            if out.refusals or not write:
                return out
            rec = {"id": _next_id(read_audit(home)), "ts": now_iso(now), "event": "apply", "verb": verb, "recipe": recipe.id,
                   "order": recipe.order, "file": p.name, "version": recipe.version, "before": out.before or None, "after": out.after}
            return _write(home, out, p, new, raw, rec)
    except Busy as e:
        out.refusals.append(f"another recipe write is running ({e}); try again in a moment")
        return out


def retire(recipe_id: str, *, home=None, now: float, write: bool = True) -> Outcome:
    """Remove a stored recipe: its file goes to the backups, one audit line says so, and its order reads that shape as before."""
    home = Path(home or data_home())
    out = Outcome()
    try:
        with _exclusive(home):
            try:
                out.path = p = path_for(home, recipe_id)
                raw = _current_bytes(p, RETIRE_CAP)  # a file too large to be a recipe can still be retired: it is the way out
            except RecipeError as e:
                out.refusals.append(f"{e}; remove it from {RECIPES_DIR}/ by hand")
                return out
            if raw is None:
                out.refusals.append(f"there is no recipe {recipe_id} to retire (see `ninshubur recipe list`)")
                return out
            try:
                out.recipe = parse(raw.decode("utf-8"))
            except (RecipeError, UnicodeDecodeError):
                out.recipe = None
            out.before = _sha(raw)
            if not write:
                return out
            rec = {"id": _next_id(read_audit(home)), "ts": now_iso(now), "event": "apply", "verb": "retire", "recipe": recipe_id,
                   "order": out.recipe.order if out.recipe else None, "file": p.name,
                   "version": out.recipe.version if out.recipe else None, "before": out.before, "after": None}
            return _write(home, out, p, None, raw, rec)
    except Busy as e:
        out.refusals.append(f"another recipe write is running ({e}); try again in a moment")
        return out


def undo(change: int | None = None, *, home=None, now: float, write: bool = True) -> Outcome:
    """Put back what the change ``change`` replaced (default: the latest not undone yet): the earlier file, or no file if that
    change made it. Refused if the file changed since that change, or its backup is missing or altered."""
    home = Path(home or data_home())
    out = Outcome()
    try:
        with _exclusive(home):
            acts, undone = history(read_audit(home))
            pending = [r for r in acts if r["event"] == "apply" and r["id"] not in undone]
            target = (next((r for r in pending if r["id"] == change), None) if change is not None else (pending[-1] if pending else None))
            if target is None:
                out.refusals.append(f"nothing to undo: change #{change} is not logged in {AUDIT} or is already undone"
                                    if change is not None else f"nothing to undo: no recipe change is logged in {AUDIT}")
                return out
            out.target = target["id"]
            try:
                p = path_for(home, str(target.get("recipe")))
                raw = _current_bytes(p)
            except RecipeError as e:
                out.refusals.append(str(e))
                return out
            out.path, out.before = p, _sha(raw)
            if out.before != (target.get("after") or ""):
                newer = next((r for r in reversed(pending) if r["id"] > target["id"] and r.get("recipe") == target.get("recipe")), None)
                if newer and out.before == (newer.get("after") or ""):  # not by hand: a later change that can be undone first
                    out.refusals.append(f"change #{target['id']} is no longer the last one of {p.name} (#{newer['id']} is); undo "
                                        f"#{newer['id']} first")
                    return out
                out.refusals.append(f"{p.name} changed since change #{target['id']} (by hand or by another tool), so it is not put back")
                return out
            keep: bytes | None = None
            if target.get("before"):
                try:
                    keep = (home / BACKUPS / f"{target['id']}.json").read_bytes()
                except OSError:
                    out.refusals.append(f"the backup of change #{target['id']} is missing from {BACKUPS}; nothing can be put back")
                    return out
                if _sha(keep) != target["before"]:
                    out.refusals.append(f"the backup of change #{target['id']} does not match its logged hash; nothing is put back")
                    return out
            try:
                back = parse(keep.decode("utf-8")) if keep is not None else None
            except (RecipeError, UnicodeDecodeError):
                back = None  # it did not load before either, so it takes no other recipe's place
            for other in _same_slot(home, back) if back else ():
                out.refusals.append(f"{other} already reads {back.order} on {back.site}, shape {back.shape}; retire it first, "
                                    f"then `ninshubur recipe undo {target['id']}`")
            if out.refusals:
                return out
            out.after = target.get("before") or ""
            if not write:
                return out
            rec = {"id": _next_id(read_audit(home)), "ts": now_iso(now), "event": "undo", "undoes": target["id"],
                   "recipe": target.get("recipe"), "order": target.get("order"), "file": p.name,
                   "before": out.before or None, "after": out.after or None}
            return _write(home, out, p, keep, None, rec)
    except Busy as e:
        out.refusals.append(f"another recipe write is running ({e}); try again in a moment")
        return out
