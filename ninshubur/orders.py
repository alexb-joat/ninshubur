"""Orders: what to collect, where to look, how to read it and how much to spend, as one file per order.

An order is ``<data folder>/orders/<id>.yaml`` (the layout is section 1 of ``docs/design/orders/SPEC.md``). This module
loads and checks it, and writes it with a backup, one audit line and undo (the pattern of ``profilewrites``).

* ``parse(text)`` and ``load(home, id)`` check every key, type and size and raise :class:`OrderError` with one plain
  line that says which key is wrong and what is allowed. Nothing is coerced: a wrong type is refused, not turned into
  the right one. An unknown key is refused (a typo never goes unseen), and so is a YAML alias or a repeated key.
* An order file is read only as a regular file of at most 64 KB; a link is never followed.
* ``load_running(home)`` is the one door the rest of Ninshubur uses to ask which orders run now.

An order names where to look; it admits nothing. It never writes ``sources``, ``config.yaml`` or ``policy.yaml``, and its
page quota can only be a share inside the explorer's own ceiling (``MAX_PAGES_PER_DAY``): a bigger number is refused.
"""
from __future__ import annotations

import os
import re
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from .policy import check_url
from .schemas import _TYPES, ORDER_LIMITS

ORDERS_DIR = "orders"
ID = re.compile(r"^[a-z][a-z0-9-]{2,39}$")
FIELD_NAME = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
TYPE_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9]{0,39}$")
PATH_PART = re.compile(r"^[A-Za-z_@][A-Za-z0-9_@-]{0,59}$")
SOURCE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,59}$")
LOOK_AGAIN = re.compile(r"^([1-9][0-9]{0,2})([dh])$")
STATES = ("draft", "running", "paused", "done", "stopped")
RESERVED_IDS = frozenset({"hiring", "events"})  # the two bundled orders, made in code (SPEC D4)
MAX_BYTES = 65_536
MAX_FIELDS = 30
MAX_PATH_PARTS = 6
PAGES_PER_RUN = 10                          # `explore run --limit`'s default; the timer fires hourly
MAX_PAGES_PER_DAY = PAGES_PER_RUN * 24      # the most the explorer can read in a day: an order's quota lives under it
TOP_KEYS = ("id", "title", "question", "state", "fields", "where", "how", "much")
FIELD_KEYS = ("type", "required", "values", "max", "max_items")


class OrderError(ValueError):
    """An order file that is refused. The message is one plain line: which key, what is wrong, what is allowed."""


@dataclass(frozen=True)
class Order:
    """A checked order. ``fields`` keeps each field as written (a spec with ``type`` and, only when given, ``required``,
    ``values``, ``max`` or ``max_items``); ``where``, ``how`` and ``much`` have every key spelt out."""
    id: str
    title: str
    question: str
    state: str
    fields: dict[str, dict]
    where: dict[str, list[str]]
    how: dict[str, Any]
    much: dict[str, Any]

    @property
    def required(self) -> list[str]:
        return [n for n, spec in self.fields.items() if spec.get("required")]

    def to_data(self) -> dict:
        """The order as the plain mapping the file holds (what ``render`` writes and ``parse`` reads back)."""
        return {"id": self.id, "title": self.title, "question": self.question, "state": self.state,
                "fields": {n: dict(s) for n, s in self.fields.items()},
                "where": {k: list(v) for k, v in self.where.items()},
                "how": {"structured": self.how["structured"], "recipes": "off", "person_fields": "off"}
                if self.how["structured"] else {"recipes": "off", "person_fields": "off"},
                "much": {k: (dict(v) if isinstance(v, dict) else v) for k, v in self.much.items() if v is not None}}


# --- reading ----------------------------------------------------------------------------------------
class _Loader(yaml.SafeLoader):
    """SafeLoader that refuses a key written twice in one mapping (YAML would keep the last one without a word)."""


def _no_repeats(loader: _Loader, node: yaml.MappingNode, deep: bool = False) -> dict:
    seen: set = set()
    for k, _ in node.value:
        key = loader.construct_object(k, deep=True)
        try:
            if key in seen:
                raise yaml.constructor.ConstructorError(None, None, f"the key {key!r} is written twice", k.start_mark)
            seen.add(key)
        except TypeError:
            raise yaml.constructor.ConstructorError(None, None, "a key that is not a plain value", k.start_mark) from None
    return yaml.SafeLoader.construct_mapping(loader, node, deep)


_Loader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _no_repeats)


def _yaml(text: str) -> Any:
    try:
        for ev in yaml.parse(text, Loader=yaml.SafeLoader):
            if isinstance(ev, yaml.AliasEvent):
                raise OrderError("the file uses a YAML alias (&name or *name); write each value out")
        return yaml.load(text, Loader=_Loader)  # noqa: S506 - a SafeLoader subclass
    except yaml.YAMLError as e:
        line = getattr(getattr(e, "problem_mark", None), "line", None)
        what = str(getattr(e, "problem", None) or "not valid YAML")
        raise OrderError(f"the file is not valid YAML{f' (line {line + 1})' if line is not None else ''}: {what}") from None


def _only(block: dict, allowed: tuple[str, ...], where: str) -> None:
    extra = sorted(str(k) for k in block if k not in allowed)
    if extra:
        raise OrderError(f"{where}: unknown key {', '.join(repr(k) for k in extra)} (allowed: {', '.join(allowed)})")


def _map(v: Any, where: str) -> dict:
    if not isinstance(v, dict):
        raise OrderError(f"{where} must be a mapping, got {_kind(v)}")
    return v


def _kind(v: Any) -> str:
    return "nothing" if v is None else type(v).__name__


def _text(block: dict, key: str, where: str, longest: int) -> str:
    v = block.get(key)
    if not isinstance(v, str):
        raise OrderError(f"{where} must be text of 1 to {longest} characters, got {_kind(v)}")
    if not v.strip() or len(v) > longest or any(ord(c) < 0x20 and c not in "\n\t" or ord(c) == 0x7F for c in v):
        raise OrderError(f"{where} must be text of 1 to {longest} characters without control characters")
    return v.strip()


def _whole(v: Any) -> bool:
    return type(v) is int


def _list(block: dict, key: str, where: str, most: int) -> list:
    v = block.get(key, [])
    if v is None:
        v = []
    if not isinstance(v, list):
        raise OrderError(f"{where}.{key} must be a list, got {_kind(v)}")
    if len(v) > most:
        raise OrderError(f"{where}.{key} lists {len(v)}; at most {most}")
    return v


def _field(name: Any, spec: Any) -> dict:
    if not isinstance(name, str) or not FIELD_NAME.match(name):
        raise OrderError(f"field name {name!r} must be a lower-case letter, then up to 31 lower-case letters, digits or underscores")
    where = f"field {name}"
    spec = _map(spec, where)
    _only(spec, FIELD_KEYS, where)
    t = spec.get("type")
    if t not in _TYPES:
        raise OrderError(f"{where}: type {t!r} is not one of {', '.join(sorted(_TYPES))}")
    out: dict = {"type": t}
    if "required" in spec:
        if not isinstance(spec["required"], bool):
            raise OrderError(f"{where}: required must be true or false, got {spec['required']!r}")
        if spec["required"]:
            out["required"] = True
    lim = ORDER_LIMITS
    if t == "enum":
        vals = spec.get("values")
        if (not isinstance(vals, list) or not 1 <= len(vals) <= lim["enum_values"]
                or not all(isinstance(x, str) and 1 <= len(x) <= lim["enum_value_len"] for x in vals)
                or len(set(vals)) != len(vals)):
            raise OrderError(f"{where}: an enum needs values: 1 to {lim['enum_values']} different texts of 1 to "
                             f"{lim['enum_value_len']} characters")
        out["values"] = list(vals)
    elif "values" in spec:
        raise OrderError(f"{where}: values belongs to type enum only")
    if "max" in spec:
        if t not in ("str", "list_str"):
            raise OrderError(f"{where}: max belongs to types str and list_str only")
        top = lim["str_max"] if t == "str" else lim["item_max"]
        if not _whole(spec["max"]) or not 1 <= spec["max"] <= top:
            raise OrderError(f"{where}: max must be a whole number from 1 to {top}, got {spec['max']!r}")
        out["max"] = spec["max"]
    if "max_items" in spec:
        if t != "list_str":
            raise OrderError(f"{where}: max_items belongs to type list_str only")
        if not _whole(spec["max_items"]) or not 1 <= spec["max_items"] <= lim["list_max"]:
            raise OrderError(f"{where}: max_items must be a whole number from 1 to {lim['list_max']}, got {spec['max_items']!r}")
        out["max_items"] = spec["max_items"]
    return out


def _site(s: Any) -> str:
    if not isinstance(s, str) or not s.strip():
        raise OrderError(f"where.sites: {s!r} is not a public host name or https URL")
    s = s.strip()
    url = s if "://" in s else f"https://{s}/"
    code = check_url(url) if url.startswith("https://") and ("://" in s or "/" not in s) else "not_a_host_or_https_url"
    if code:
        raise OrderError(f"where.sites: {s!r} is not a public host name or https URL ({code})")
    return s


def _structured(v: Any, declared: dict[str, dict]) -> dict | None:
    if v is None:
        return None
    s = _map(v, "how.structured")
    _only(s, ("types", "map"), "how.structured")
    types = _list(s, "types", "how.structured", 10)
    if not types or not all(isinstance(t, str) and TYPE_NAME.match(t) for t in types):
        raise OrderError("how.structured.types must list 1 to 10 type names such as Course (letters and digits)")
    mapping = _map(s.get("map", {}) if s.get("map") is not None else {}, "how.structured.map")
    out_map: dict[str, str] = {}
    for fname, path in mapping.items():
        if fname not in declared:
            raise OrderError(f"how.structured.map: {fname!r} is not a declared field (fields: {', '.join(declared)})")
        parts = path.split(".") if isinstance(path, str) else []
        if not parts or len(parts) > MAX_PATH_PARTS or not all(PATH_PART.match(p) for p in parts):
            raise OrderError(f"how.structured.map.{fname}: {path!r} must be a dotted name of 1 to {MAX_PATH_PARTS} parts "
                             "such as offers.price")
        out_map[fname] = path
    return {"types": list(types), "map": out_map}


def _switch(how: dict, key: str) -> None:
    v = how.get(key, False)
    if v is True or v == "on":
        raise OrderError(f"how.{key}: on is not built yet; leave it off")
    if v is not False and v != "off" and v is not None:
        raise OrderError(f"how.{key} must be off (it is not built yet), got {v!r}")


def parse(text: str, *, file_id: str | None = None) -> Order:
    """The order in ``text``, checked. ``file_id`` is the id the file is named for; the file must say the same. Raises OrderError."""
    if len(text.encode("utf-8", "replace")) > MAX_BYTES:
        raise OrderError(f"the file is over {MAX_BYTES:,} bytes")
    data = _yaml(text)
    if not isinstance(data, dict):
        raise OrderError(f"the file must be a mapping of keys, got {_kind(data)}")
    _only(data, TOP_KEYS, "the order")
    oid = data.get("id")
    if not isinstance(oid, str) or not ID.match(oid):
        raise OrderError(f"id {oid!r} must be 3 to 40 characters: a lower-case letter, then lower-case letters, digits or hyphens")
    if oid in RESERVED_IDS:
        raise OrderError(f"id {oid!r} is a bundled order made in code; choose another id")
    if file_id is not None and oid != file_id:
        raise OrderError(f"the file is named {file_id}.yaml but its id is {oid!r}")
    title = _text(data, "title", "title", 120)
    question = _text(data, "question", "question", 500)
    state = data.get("state", "draft")
    if state not in STATES:
        raise OrderError(f"state {state!r} must be one of {', '.join(STATES)}")
    raw_fields = data.get("fields")
    if not isinstance(raw_fields, dict) or not 1 <= len(raw_fields) <= MAX_FIELDS:
        raise OrderError(f"fields must list 1 to {MAX_FIELDS} fields, got "
                         f"{len(raw_fields) if isinstance(raw_fields, dict) else _kind(raw_fields)}")
    fields = {n: _field(n, s) for n, s in raw_fields.items()}

    where = _map(data.get("where", {}) if data.get("where") is not None else {}, "where")
    _only(where, ("sites", "search", "sources"), "where")
    sites = [_site(s) for s in _list(where, "sites", "where", 30)]
    search = _list(where, "search", "where", 10)
    if not all(isinstance(t, str) and 1 <= len(t.strip()) <= 100 and "\n" not in t for t in search):
        raise OrderError("where.search must list texts of 1 to 100 characters on one line")
    sources = _list(where, "sources", "where", 20)
    if not all(isinstance(t, str) and SOURCE_ID.match(t) for t in sources):
        raise OrderError("where.sources must list source ids (letters, digits, dots, hyphens, underscores)")

    how = _map(data.get("how", {}) if data.get("how") is not None else {}, "how")
    _only(how, ("structured", "recipes", "person_fields"), "how")
    structured = _structured(how.get("structured"), fields)
    _switch(how, "recipes")
    _switch(how, "person_fields")

    much = _map(data.get("much"), "much") if data.get("much") is not None else {}
    _only(much, ("pages_per_day", "budget_share", "stop", "look_again"), "much")
    ppd = much.get("pages_per_day")
    if not _whole(ppd) or not 1 <= ppd <= MAX_PAGES_PER_DAY:
        raise OrderError(f"much.pages_per_day must be a whole number from 1 to {MAX_PAGES_PER_DAY} (the explorer reads at most "
                         f"{PAGES_PER_RUN} pages a run, once an hour), got {ppd!r}")
    share = much.get("budget_share")
    if isinstance(share, bool) or not isinstance(share, (int, float)) or not 0 < share <= 1:
        raise OrderError(f"much.budget_share must be above 0 and at most 1 (a share of the daily byte budget), got {share!r}")
    stop = much.get("stop")
    out_stop: dict[str, int] = {}
    if stop is not None:
        stop = _map(stop, "much.stop")
        _only(stop, ("records", "days"), "much.stop")
        for key, top in (("records", 1_000_000), ("days", 3650)):
            if key in stop:
                if not _whole(stop[key]) or not 1 <= stop[key] <= top:
                    raise OrderError(f"much.stop.{key} must be a whole number from 1 to {top:,}, got {stop[key]!r}")
                out_stop[key] = stop[key]
    look = much.get("look_again", "7d")
    m = LOOK_AGAIN.match(look) if isinstance(look, str) else None
    if not m or (m.group(2) == "d" and int(m.group(1)) > 365):
        raise OrderError(f"much.look_again must be a number of hours or days such as 12h or 7d (at most 365d), got {look!r}")
    return Order(id=oid, title=title, question=question, state=state, fields=fields,
                 where={"sites": sites, "search": [t.strip() for t in search], "sources": list(sources)},
                 how={"structured": structured, "recipes": "off", "person_fields": "off"},
                 much={"pages_per_day": ppd, "budget_share": float(share), "stop": out_stop or None, "look_again": look})


def path_for(home: Path, order_id: str) -> Path:
    """Where an order's file lives. Raises OrderError for an id that is not a valid order id (so no path escapes the folder)."""
    if not isinstance(order_id, str) or not ID.match(order_id):
        raise OrderError(f"id {order_id!r} must be 3 to 40 characters: a lower-case letter, then lower-case letters, digits or hyphens")
    return home / ORDERS_DIR / f"{order_id}.yaml"


def read_file(path: Path) -> bytes:
    """The bytes of an order file: a regular file only (never a link, a pipe or a device), at most 64 KB."""
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    except OSError as e:
        raise OrderError(f"{path.name} cannot be opened ({e.strerror or type(e).__name__})") from None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise OrderError(f"{path.name} is not a regular file")
        if st.st_size > MAX_BYTES:
            raise OrderError(f"{path.name} is over {MAX_BYTES:,} bytes")
        with os.fdopen(fd, "rb", closefd=False) as f:
            return f.read(MAX_BYTES + 1)
    finally:
        os.close(fd)


def load(home: Path, order_id: str) -> Order:
    """The order ``<home>/orders/<id>.yaml``, checked. Raises OrderError (also when the file is missing or unreadable)."""
    p = path_for(home, order_id)
    try:
        text = read_file(p).decode("utf-8")
    except UnicodeDecodeError:
        raise OrderError(f"{p.name} is not UTF-8 text") from None
    return parse(text, file_id=order_id)


def load_all(home: Path) -> tuple[list[Order], dict[str, str]]:
    """Every order in the folder, by id, and the files that are refused (file name -> the refusal). One bad file never
    hides the others."""
    d = home / ORDERS_DIR
    if not d.is_dir() or d.is_symlink():
        return [], {}
    good: list[Order] = []
    bad: dict[str, str] = {}
    for p in sorted(d.glob("*.yaml")):
        oid = p.name[:-5]
        try:
            good.append(load(home, oid))
        except OrderError as e:
            bad[p.name] = str(e)
    return good, bad


def load_running(home: Path) -> list[Order]:
    """The orders whose state is ``running``, by id. A file that is refused is left out (``load_all`` says which)."""
    return [o for o in load_all(home)[0] if o.state == "running"]


__all__ = ["MAX_PAGES_PER_DAY", "ORDERS_DIR", "STATES", "Order", "OrderError", "load", "load_all", "load_running", "parse",
           "path_for", "read_file"]
