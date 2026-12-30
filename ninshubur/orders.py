# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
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

import contextlib
import difflib
import errno
import json
import os
import re
import sqlite3
import stat
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml

from . import lockfile, money, orderkeep, orderwords
from .explorer import yesno
from .home import data_home
from .logs import now_iso, read_jsonl
from .policy import check_url
from .profilewrites import _next_id, _private_write, history, sha
from .schemas import _TYPES, ORDER_ID, ORDER_LIMITS, register_order
from .settings import _append_audit

ORDERS_DIR = "orders"
AUDIT = "logs/orders.jsonl"
BACKUPS = "backups/orders"
LOCK = "orders.lock"
ID = ORDER_ID
FIELD_NAME = re.compile(r"^[a-z][a-z0-9_]{0,31}\Z")
TYPE_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9]{0,39}$")
LABEL_MAX = 40                              # characters of a label an order names for a field (shown.MAX_LABEL; a test keeps the two equal)
PATH_PART = re.compile(r"^[A-Za-z_@][A-Za-z0-9_@-]{0,59}$")
SOURCE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,59}$")
LOOK_AGAIN = re.compile(r"^([1-9][0-9]{0,2})([dh])$")
STATES = ("draft", "running", "paused", "done", "stopped")
RESERVED_IDS = frozenset({"hiring", "events"})  # the two bundled orders, made in code (SPEC D4)
MAX_BYTES = 65_536
MAX_INT_BITS = 64      # no number of an order comes near; Python refuses to print one of over 4,300 digits, so no refusal could show it
MAX_FIELDS = 30
MAX_PATH_PARTS = 6
PAGES_PER_RUN = 20                          # `explore run --limit`'s default; the timer fires hourly
MAX_PAGES_PER_DAY = PAGES_PER_RUN * 24      # the most the explorer can read in a day: an order's quota lives under it
TOP_KEYS = ("id", "title", "question", "state", "fields", "leave_out", "keep", "where", "how", "much")
FIELD_KEYS = ("type", "required", "values", "max", "max_items", *yesno.KEYS)


class OrderError(ValueError):
    """An order file that is refused. The message is one plain line: which key, what is wrong, what is allowed."""


@dataclass(frozen=True)
class Order:
    """A checked order. ``fields`` keeps each field as written (a spec with ``type`` and, only when given, ``required``,
    ``values``, ``max`` or ``max_items``); ``where``, ``how`` and ``much`` have every key spelt out. ``leave_out`` holds the words that keep
    a row out of the table, by field (``orderwords``), and only the fields that have some; ``keep`` holds the conditions a row has to pass to
    stay in it, by field (``orderkeep``)."""
    id: str
    title: str
    question: str
    state: str
    fields: dict[str, dict]
    where: dict[str, list[str]]
    how: dict[str, Any]
    much: dict[str, Any]
    leave_out: dict[str, list[str]] = field(default_factory=dict)
    keep: dict[str, dict[str, Any]] = field(default_factory=dict)

    @property
    def required(self) -> list[str]:
        return [n for n, spec in self.fields.items() if spec.get("required")]

    def words_beside(self, name: str) -> str:
        """The field that keeps the page's words when a ``date`` field finds words such as "Rolling": an optional ``str``
        field called ``<name>_text`` that the order reads from no path and no label of its own; "" when there is none."""
        beside = f"{name}_text"
        spec, block = self.fields.get(beside), self.how.get("structured") or {}
        if self.fields.get(name, {}).get("type") != "date" or not spec or spec["type"] != "str" or spec.get("required"):
            return ""
        return "" if beside in (block.get("map") or {}) or beside in (block.get("labels") or {}) else beside

    def to_data(self) -> dict:
        """The order as the plain mapping the file holds (what ``render`` writes and ``parse`` reads back)."""
        return {"id": self.id, "title": self.title, "question": self.question, "state": self.state,
                "fields": {n: dict(s) for n, s in self.fields.items()},
                **({"leave_out": {n: list(w) for n, w in self.leave_out.items()}} if self.leave_out else {}),
                **({"keep": {n: {k: list(v) if isinstance(v, list) else v for k, v in c.items()} for n, c in self.keep.items()}} if self.keep else {}),
                "where": {k: list(v) for k, v in self.where.items()},
                "how": {"structured": self.how["structured"], "recipes": self.how["recipes"], "person_fields": "off"}
                if self.how["structured"] else {"recipes": self.how["recipes"], "person_fields": "off"},
                "much": {k: (dict(v) if isinstance(v, dict) else v) for k, v in self.much.items() if v is not None}}


# --- reading ----------------------------------------------------------------------------------------
class _Loader(yaml.SafeLoader):
    """SafeLoader that refuses a key written twice in one mapping (YAML would keep the last one without a word), and turns a value it
    cannot make (2026-02-30 is written like a date and is none) into a refusal with its line, not into an error of its own kind."""

    def construct_object(self, node: yaml.Node, deep: bool = False) -> Any:
        try:
            v = super().construct_object(node, deep)
        except (yaml.YAMLError, RecursionError):
            raise
        except Exception:  # noqa: BLE001 — the constructors raise ValueError, KeyError, IndexError or AttributeError, by the value
            raise yaml.constructor.ConstructorError(None, None, _unreadable(node), node.start_mark) from None
        if isinstance(v, str) and any("\ud800" <= c <= "\udfff" for c in v):
            raise yaml.constructor.ConstructorError(None, None, "a text holds half a character (\\ud800 to \\udfff)", node.start_mark)
        if type(v) is int and v.bit_length() > MAX_INT_BITS:
            raise yaml.constructor.ConstructorError(None, None, "a whole number is too large", node.start_mark)
        return v


def _unreadable(node: yaml.Node) -> str:
    text = node.value if isinstance(node, yaml.ScalarNode) else ""
    shown = ascii(text if len(text) <= 40 else text[:40] + "...")
    kind = str(node.tag).rsplit(":", 1)[-1]
    if kind == "timestamp":
        return f"{shown} is written like a date or time but is none; put it in quotes if it is text"
    kind = {"int": "a whole number", "float": "a number", "bool": "true or false"}.get(kind, ascii(kind[:20]))
    return f"{shown} cannot be read as {kind}; put it in quotes if it is text"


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


class _TypedLoader(_Loader):
    """What ``edited`` reads a typed value with: a whole number is the decimal number it looks like. YAML reads 010 as 8 and 1:30 as 90."""


def _decimal(loader: _TypedLoader, node: yaml.ScalarNode) -> int:
    if not re.fullmatch(r"[+-]?[0-9]+(_[0-9]+)*", node.value):
        raise ValueError(node.value)
    return int(node.value)


_TypedLoader.add_constructor("tag:yaml.org,2002:int", _decimal)


def _yaml(text: str, loader: type[_Loader] = _Loader) -> Any:
    try:
        for ev in yaml.parse(text, Loader=yaml.SafeLoader):
            if isinstance(ev, yaml.AliasEvent):
                raise OrderError("the file uses a YAML alias (&name or *name); write each value out")
        return yaml.load(text, Loader=loader)  # noqa: S506 - a SafeLoader subclass
    except yaml.YAMLError as e:
        line = getattr(getattr(e, "problem_mark", None), "line", None)
        what = str(getattr(e, "problem", None) or "not valid YAML")
        raise OrderError(f"the file is not valid YAML{f' (line {line + 1})' if line is not None else ''}: {what}") from None
    except RecursionError:
        raise OrderError("the file nests too deeply to read") from None
    except OrderError:
        raise
    except (ValueError, OverflowError):   # a value the loader could not make is refused above, with its line
        raise OrderError("the file is not valid YAML: a \\U code in a text names no character") from None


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
    if not isinstance(t, str) or t not in _TYPES:
        raise OrderError(f"{where}: type {t!r} is not one of {', '.join(sorted(_TYPES))}")
    out: dict = {"type": t}
    if "required" in spec:
        if not isinstance(spec["required"], bool):
            raise OrderError(f"{where}: required must be true or false, got {spec['required']!r}")
        if spec["required"]:
            if t == "money":   # a row's id holds its required values as the page writes them, so one price written two ways is two rows
                raise OrderError(f"{where}: a money field can't be required, because one price written two ways would make two rows; "
                                 "leave required off")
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
    words, why = yesno.order_words(spec)
    if why:
        raise OrderError(f"{where}: {why}")
    return {**out, **words}


def _leave_out(v: Any, declared: dict[str, dict]) -> dict[str, list[str]]:
    """``leave_out``: for a field of the order, the words that keep a row out of the table (``orderwords``). Only a declared field with
    words in it: a record keeps nothing else, and the person can see in the table's own column why a row went."""
    out: dict[str, list[str]] = {}
    block = _map({} if v is None else v, "leave_out")
    for name in block:
        if name not in declared:
            raise OrderError(f"leave_out: {name!r} is not a field of the order (fields: {', '.join(declared)})")
        if (t := declared[name]["type"]) not in orderwords.FIELD_TYPES:
            raise OrderError(f"leave_out: {name} is a {t}, and words are looked for in fields of type {', '.join(orderwords.FIELD_TYPES)} only")
        seen: set[tuple[str, ...]] = set()
        words = _list(block, name, "leave_out", orderwords.MAX_WORDS)
        for word in words:
            if why := orderwords.refusal(word):
                raise OrderError(f"leave_out.{name}: {why}")
            if t == "enum" and not any(orderwords.stands_in(word, v) for v in declared[name]["values"]):
                raise OrderError(f"leave_out.{name}: no value of {name} has {word.strip()!r}, so it would never leave out a row "
                                 f"(values: {', '.join(declared[name]['values'])[:200]})")
            if (said := orderwords.same(word)) in seen:
                raise OrderError(f"leave_out.{name}: {word.strip()!r} is there twice (capitals, accents and punctuation don't matter)")
            seen.add(said)
        if words:
            out[name] = [w.strip() for w in words]
    return out


def _keep(v: Any, declared: dict[str, dict]) -> dict[str, dict[str, Any]]:
    """``keep``: for a field of the order, the conditions a row has to pass to stay in the table (``orderkeep``). One that says nothing is
    refused, not skipped: a person who wrote it believes that it works."""
    out: dict[str, dict[str, Any]] = {}
    for name, rules in _map({} if v is None else v, "keep").items():
        if name not in declared:
            raise OrderError(f"keep: {name!r} is not a field of the order (fields: {', '.join(declared)})")
        t, where = declared[name]["type"], f"keep.{name}"
        if t not in orderkeep.RULES:
            raise OrderError(f"keep: {name} is a {t}, and a condition looks at fields of type {', '.join(orderkeep.RULES)} only")
        allowed = orderkeep.RULES[t]
        if not isinstance(rules, dict):
            raise OrderError(f"{where} must be a mapping with {' or '.join(allowed)}, got {_kind(rules)}")
        _only(rules, allowed, where)
        if not rules:
            raise OrderError(f"{where} says nothing; give {' or '.join(allowed)}")
        out[name] = {}
        for key in allowed:
            if key in rules:
                out[name][key], why = orderkeep.read(t, key, rules[key], declared[name])
                if why:
                    raise OrderError(f"{where}.{key}: {why}")
        if why := orderkeep.clash(t, out[name]):
            raise OrderError(f"{where}: {why}")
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
    _only(s, ("types", "map", "labels", "parts"), "how.structured")
    types = _list(s, "types", "how.structured", 10)
    if not types or not all(isinstance(t, str) and TYPE_NAME.match(t) for t in types):
        raise OrderError("how.structured.types must list 1 to 10 type names such as Course (letters and digits)")
    mapping = _map(s.get("map", {}) if s.get("map") is not None else {}, "how.structured.map")
    from .explorer.shown import of_birth
    out_map: dict[str, str] = {}
    for fname, path in mapping.items():
        if fname not in declared:
            raise OrderError(f"how.structured.map: {fname!r} is not a declared field (fields: {', '.join(declared)})")
        parts = path.split(".") if isinstance(path, str) else []
        if not parts or len(parts) > MAX_PATH_PARTS or not all(PATH_PART.match(p) for p in parts):
            raise OrderError(f"how.structured.map.{fname}: {path!r} must be a dotted name of 1 to {MAX_PATH_PARTS} parts "
                             "such as offers.price")
        if of_birth(fname) or any(map(of_birth, parts)):
            raise OrderError(f"how.structured.map.{fname}: {fname if of_birth(fname) else path!r} is for a birth, and an order never reads when or where "
                             "someone was born; leave it out")
        out_map[fname] = path
    labels = _labels(s.get("labels"), declared, out_map)
    parts = _parts(s.get("parts"), declared, labels, out_map)
    return {"types": list(types), "map": out_map, **({"labels": labels} if labels else {}), **({"parts": parts} if parts else {})}


def _parts(v: Any, declared: dict[str, dict], labels: dict[str, list[str]], paths: dict[str, str]) -> dict[str, str]:
    """``how.structured.parts``: which part of a shared value a field takes (``explorer/parts.py``), and the check of every label named for
    two fields: only when it is sure who gets what."""
    from .explorer.extract import _name_fields
    from .explorer.parts import TEXTS, WORDS, fit, role, shared
    from .explorer.shown import words
    where = "how.structured.parts"
    out: dict[str, str] = {}
    two = shared({n: dict.fromkeys(words(x) for x in xs) for n, xs in labels.items()})
    for fname, part in _map({} if v is None else v, where).items():
        if fname not in declared:
            raise OrderError(f"{where}: {fname!r} is not a declared field (fields: {', '.join(declared)})")
        if not isinstance(part, str) or part not in WORDS:
            raise OrderError(f"{where}.{fname} must be one of {', '.join(WORDS)}, got {part!r}")
        if declared[fname]["type"] not in TEXTS:
            raise OrderError(f"{where}: {fname} is a {declared[fname]['type']}, and only a field of type {' or '.join(sorted(TEXTS))} takes a part named here")
        if not any(fname in names for names in two.values()):
            raise OrderError(f"{where}: {fname} shares no label with another field; name the same label for both under how.structured.labels")
        out[fname] = part
    for said, names in two.items():
        plain = [{words(x, False) for x in labels[n] if words(x) == said} for n in names]
        if not set.intersection(*plain):
            a, b = (next(x for x in labels[n] if words(x) == said) for n in names[:2])
            raise OrderError(f"how.structured.labels: {a!r} for {names[0]} and {b!r} for {names[1]} mean the same to the page reader, so it can't tell "
                             "the two apart; name another label for one of them, or the same label for both when the site has the two in one")
    called = _name_fields({n: tuple(p.split(".")) for n, p in paths.items()})
    for said, names in two.items():
        label = next(x for x in labels[names[-1]] if words(x) == said)
        both = f"how.structured.labels: {label!r} is named for {'both ' if len(names) == 2 else ''}{' and '.join(names)}"
        if len(names) > 2:
            raise OrderError(f"{both}; a label can fill two fields at most")
        if name := next((n for n in names if n in called), None):
            raise OrderError(f"{both}; {name} holds the thing's name, and a name is never cut")
        from .explorer.shown import said_of_people
        if said_of_people(label):
            raise OrderError(f"{both}; what stands there is mostly a person's name, and none is cut out of a value")
        if fit(*(role(declared[n]["type"], None) for n in names)) and (told := next((n for n in names if n in out), None)):
            other = names[1 - names.index(told)]
            raise OrderError(f"{where}: {told} shares {label!r} with {other}, {'an' if declared[other]['type'] == 'int' else 'a'} {declared[other]['type']}, "
                             f"and gets the text beside it by itself; take {told} out of parts")
        if not fit(*(role(declared[n]["type"], out.get(n)) for n in names)):
            raise OrderError(f"{both}; a label can fill two fields only when one is a text and the other an int, a float or a money, or when "
                             f"{where} says which text takes the time, or what stands before and after the dash: "
                             f"{{{names[0]}: time}} or {{{names[0]}: before, {names[1]}: after}}")
    return out


def _labels(v: Any, declared: dict[str, dict], paths: dict[str, str]) -> dict[str, list[str]]:
    """``how.structured.labels``: for a field, the labels a site itself writes beside its value (``fee: [Money]``). Each is matched whole,
    small and capital letters alike (``shown.words``); none may be for a person or a way to reach one (``shown.refused``)."""
    from .explorer.extract import _URL_PROPS
    from .explorer.shown import MAX_NAMED, about_a_person, of_birth, refused, words
    where, none_of_these = "how.structured.labels", "an address or a way to reach someone, and an order reads none of these"
    no_birth = "and an order never reads when or where someone was born"
    out: dict[str, list[str]] = {}
    for fname, labels in _map({} if v is None else v, where).items():
        if fname not in declared:
            raise OrderError(f"{where}: {fname!r} is not a declared field (fields: {', '.join(declared)})")
        if of_birth(fname):
            raise OrderError(f"{where}: the field {fname!r} is for a birth, {no_birth}")
        if about_a_person(fname.replace("_", " ")):
            raise OrderError(f"{where}: the field {fname!r} is for a person, {none_of_these}")
        if declared[fname]["type"] == "url" or paths.get(fname, "").split(".")[-1] in _URL_PROPS:
            raise OrderError(f"{where}: {fname!r} is a link, and links are not read from a label")
        if not isinstance(labels, list) or not 1 <= len(labels) <= MAX_NAMED:
            raise OrderError(f"{where}.{fname} must list 1 to {MAX_NAMED} labels as the page writes them, such as [Money]")
        out[fname] = []
        for label in labels:
            if not isinstance(label, str) or not 1 <= len(label.strip()) <= LABEL_MAX or not label.strip().isprintable():
                raise OrderError(f"{where}.{fname}: {label!r} must be text of 1 to {LABEL_MAX} characters on one line; put quotes around it")
            label = label.strip()
            if of_birth(label):
                raise OrderError(f"{where}.{fname}: {label!r} tells a birth, {no_birth}; leave it out")
            if refused(label):
                raise OrderError(f"{where}.{fname}: {label!r} names a person, {none_of_these}; leave it out")
            if not words(label):
                raise OrderError(f"{where}.{fname}: {label!r} has no word that tells it from another label")
            out[fname].append(label)
    return out


def who_gets_what(order: Order) -> list[str]:
    """For each label two fields share, a line for ``order preview``: ``Starts: doors takes the time, hall the rest``."""
    from .explorer.parts import SAID, role, shared
    from .explorer.shown import words
    s = order.how.get("structured") or {}
    labels, told, out = s.get("labels", {}), s.get("parts", {}), []
    for said, (one, two) in shared({n: dict.fromkeys(words(x) for x in xs) for n, xs in labels.items()}).items():
        a, b = (SAID[role(order.fields[n]["type"], told.get(n))] for n in (one, two))
        out.append(f"{next(x for x in labels[one] if words(x) == said)}: {one} takes {a}, {two} {b}")
    return out


def _switch(how: dict, key: str) -> None:
    v = how.get(key, False)
    if v is True or v == "on":
        raise OrderError(f"how.{key}: on is not built yet; leave it off")
    if v is not False and v != "off" and v is not None:
        raise OrderError(f"how.{key} must be off (it is not built yet), got {v!r}")


def _recipes(how: dict) -> str:
    """``how.recipes`` as "on" or "off". YAML reads a bare on as true and a bare off as false; a missing key is off. With it on, the
    cycle reads a page with the current recipe for the page's order, site and shape (``recipes.py``), when structured data gave no
    record; with it off, as before."""
    v = how.get("recipes", False)
    if v is True or v == "on":
        return "on"
    if v is False or v == "off" or v is None:
        return "off"
    raise OrderError(f"how.recipes must be on or off, got {v!r}")


# --- what has to fit: one hand-off line, and the sandbox's request line --------------------------------------------------
# ON (Alex, 4 Dec): an order whose declared fields could not go out on one hand-off line is refused at load. The bound counts each value
# at 1 byte a character and sizes the line's envelope from the frontier's ``max_url_len`` (a queued page's URL is never longer), so
# SPEC section 1's order passes (1,244 bytes against the room of 2,621). A value of more bytes than characters, or a page URL that
# somehow is longer, is caught later by the second layer: ``handoff.py`` refuses a line over ``MAX_LINE``, and the cycle drops a record
# over ``extract.MAPPED_RECORD_BYTES``.
ENFORCE_LINE_FIT = True
CONTENT_TYPE_WORST = 100   # characters: the fetcher passes a page's Content-Type header on as it came (it does not cut it); a longer
#                            one reaches the cycle's run-time fallback (``how_too_large``: the page is read without the order's ``how``)


def line_room() -> int:
    """The bytes of one hand-off line that a record's fields may take: ``handoff.MAX_LINE`` less the envelope (the line's keys and the
    values that are not fields), counted as ``extract.LINE_ENVELOPE`` counts it but with the page's URL at the frontier's
    ``max_url_len`` (512 characters) and not at 2,048: a URL longer than that is never queued."""
    from .explorer.caps import RECORD_CAPS
    from .explorer.extract import HANDOFF_MAX_LINE, LINE_ENVELOPE
    from .explorer.frontier import Limits
    return HANDOFF_MAX_LINE - (LINE_ENVELOPE - RECORD_CAPS["url"] + Limits().max_url_len)


def _value_bytes(spec: dict) -> int:
    """The most one field's value can take in a hand-off line: its characters at 1 byte each (a mapped value is read from a page's
    markup, mostly ASCII; one with wider characters is caught by the second layer, see ``ENFORCE_LINE_FIT``), plus its quotes; a
    list takes its items and the ", " between them."""
    from .explorer.caps import RECORD_CAPS
    from .explorer.extract import MAPPED_CAPS
    lim, t = ORDER_LIMITS, spec["type"]
    text = lambda n: 2 + n  # noqa: E731
    if t == "str":
        return text(spec.get("max", lim["str_default"]))
    if t in ("date", "datetime"):
        return text(RECORD_CAPS["start"])
    if t == "host":
        return text(253)
    if t == "url":   # a link longer than the sandbox's value cap is left out of the record, so that cap is the longest that arrives
        return text(min(RECORD_CAPS["url"], MAPPED_CAPS["value"]))
    if t == "enum":
        return text(max(len(v) for v in spec["values"]))
    if t == "list_str":
        n = spec.get("max_items", lim["list_default"])
        return 2 + n * text(spec.get("max", lim["item_default"])) + 2 * (n - 1)
    if t == "money":   # no wider character than the sum allows for: the longest sign takes three bytes, as a code does
        return len(json.dumps(money.WORST))
    return {"bool": 5, "int": 17, "float": 24}[t]   # false; -2**53; -1.2345678901234567e+17


def line_bound(fields: dict[str, dict]) -> tuple[int, dict[str, int]]:
    """The most bytes the ``fields`` of one record take in a hand-off line, written as ``json.dumps(..., ensure_ascii=False)`` writes
    them (``{"key": value, "key": value}``), and what each field takes of it (key, colon and value; the commas are not shared out)."""
    each = {n: len(json.dumps(n)) + 2 + _value_bytes(s) for n, s in fields.items()}
    return 2 + sum(each.values()) + 2 * (len(each) - 1), each


def line_fit(fields: dict[str, dict]) -> str | None:
    """None when the worst case of a record's fields fits one hand-off line, else one plain line: how many bytes over, and which
    fields to shrink. A line is at most ``handoff.MAX_LINE`` bytes; what its envelope takes is ``line_room``'s."""
    from .explorer.extract import HANDOFF_MAX_LINE
    worst, each = line_bound(fields)
    room = line_room()
    if worst <= room:
        return None
    big = sorted(each.items(), key=lambda kv: (-kv[1], kv[0]))
    over, shown, covered = worst - room, [], 0
    for n, b in big:
        shown.append(f"{n} ({b:,} bytes)")
        covered += b
        if covered >= over or len(shown) == 5:
            break
    return (f"the declared fields can take up to {worst:,} bytes in one hand-off line, {over:,} over the {room:,} that fit "
            f"(a line is at most {HANDOFF_MAX_LINE:,} bytes and its envelope takes {HANDOFF_MAX_LINE - room:,}, counting 1 byte a character); "
            f"shrink {', '.join(shown)}: a smaller max or max_items, or fewer fields")


def _sent_how(how: dict, fields: dict[str, dict]) -> dict:
    from .explorer.extract import sent_how
    return sent_how(how, fields)


def request_bytes(how: dict) -> int:
    """The most bytes the sandbox's request line takes for this ``how`` block: the line ``Sandbox.parse`` writes
    (``json.dumps`` of url, content_type, max_bytes and how, then a newline), with a URL of 2048 characters, a content type of
    ``CONTENT_TYPE_WORST`` characters and a ``max_bytes`` of the digits of the fetcher's cap."""
    from .fetch import HARD_CAP
    head = {"url": "u" * 2048, "content_type": "c" * CONTENT_TYPE_WORST, "max_bytes": HARD_CAP, "how": how}
    return len(json.dumps(head).encode()) + 1


def request_fit(how: dict) -> str | None:
    """None when the request line for this ``how`` fits the sandbox's ``MAX_HEADER``, else one plain line: how many bytes over, and
    that ``how`` must shrink."""
    from .explorer.sandbox import MAX_HEADER
    n = request_bytes(how)
    if n <= MAX_HEADER:
        return None
    return (f"how.structured makes the sandbox's request line up to {n:,} bytes, {n - MAX_HEADER:,} over the {MAX_HEADER:,} it reads "
            f"(with a 2,048-character URL); shrink how: fewer types or mapped fields, or shorter paths")


def _never_left_out(leave_out: dict[str, list[str]], structured: dict, fields: dict[str, dict]) -> str | None:
    """One plain line when ``leave_out`` waits for a word that a field never gets from a label it shares ("Sold" beside a price), so that the
    order would keep the rows it is meant to leave out; else None."""
    from .explorer.parts import never_read, role, shared
    from .explorer.shown import words
    for names in shared({n: dict.fromkeys(words(x) for x in xs) for n, xs in structured.get("labels", {}).items()}).values():
        for name in names:
            part = role(fields[name]["type"], structured.get("parts", {}).get(name))
            if word := next((w for w in leave_out.get(name, ()) if never_read(name, part, w)), None):
                return (f"leave_out: {word!r} is never read for {name}, which takes only a part of a label it shares, so no row would be left out; use a "
                        "field for the state, such as status, or one of type enum with its values")
    return None


def labels_fit(how: dict, fields: dict[str, dict]) -> str | None:
    """None when an order that names labels is sent to the page reader with them and all its fields' names (``extract.sent_how`` leaves the
    names out of a larger block, and most labels would then fill nothing), else one plain line."""
    from .explorer.extract import SHOWN_ROOM, sent_size
    if "labels" not in how["structured"] or (n := sent_size(how, fields)) <= SHOWN_ROOM:
        return None
    return (f"how.structured with its labels takes {n:,} characters, {n - SHOWN_ROOM:,} over the {SHOWN_ROOM:,} the page reader is sent "
            "(a letter outside ASCII counts as 6); name fewer or shorter labels, or map fewer fields")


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
    leave_out = _leave_out(data.get("leave_out"), fields)
    keep = _keep(data.get("keep"), fields)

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
    switch = _recipes(how)
    if structured and "labels" in structured and switch == "on":
        raise OrderError("how.structured.labels is not read with how.recipes: on; leave one of them out")
    _switch(how, "person_fields")
    # an order that could never be handed off, or never asked of the sandbox, is refused here and not left to run and give nothing;
    # the request line is measured with the whole how block the cycle sends (OrderRead.of(order).how), not its structured part only
    how_block = {"structured": structured, "recipes": switch, "person_fields": "off"}
    for refusal in (_never_left_out(leave_out, structured, fields) if structured else None,
                    line_fit(fields) if ENFORCE_LINE_FIT else None, labels_fit(how_block, fields) if structured else None,
                    request_fit(_sent_how(how_block, fields)) if structured else None):
        if refusal:
            raise OrderError(refusal)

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
                 how=how_block,
                 much={"pages_per_day": ppd, "budget_share": float(share), "stop": out_stop or None, "look_again": look},
                 leave_out=leave_out, keep=keep)


def path_for(home: Path, order_id: str) -> Path:
    """Where an order's file lives. Raises OrderError for an id that is not a valid order id (so no path escapes the folder), and for
    an orders folder that is a link or no folder: every read and write goes through here, so all of them say the same."""
    if not isinstance(order_id, str) or not ID.match(order_id):
        raise OrderError(f"id {order_id!r} must be 3 to 40 characters: a lower-case letter, then lower-case letters, digits or hyphens")
    if why := folder_refused(home):
        raise OrderError(why)
    return home / ORDERS_DIR / f"{order_id}.yaml"


def folder_refused(home: Path) -> str | None:
    """Why the orders folder cannot be used (one plain line), or None: also when there is none yet."""
    d = home / ORDERS_DIR
    if d.is_symlink():
        return f"the {ORDERS_DIR} folder is a link, and a link is never followed: put a real folder with the order files in its place"
    if d.exists() and not d.is_dir():
        return f"{ORDERS_DIR} in the data folder is not a folder: move that file away"
    return None


def read_file(path: Path, cap: int = MAX_BYTES) -> bytes:
    """The bytes of an order file: a regular file only (never a link, a pipe or a device), at most 64 KB (or ``cap`` bytes)."""
    try:
        if not hasattr(os, "O_NOFOLLOW") and os.path.islink(path):  # Windows has no O_NOFOLLOW: look before opening
            raise OSError(errno.ELOOP, "it is a link")
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    except OSError as e:
        raise OrderError(f"{path.name} cannot be opened ({e.strerror or type(e).__name__})") from None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise OrderError(f"{path.name} is not a regular file")
        if st.st_size > cap:
            raise OrderError(f"{path.name} is over {cap:,} bytes")
        with os.fdopen(fd, "rb", closefd=False) as f:
            return f.read(cap + 1)
    finally:
        os.close(fd)


def load(home: Path, order_id: str) -> Order:
    """The order ``<home>/orders/<id>.yaml``, checked. Raises OrderError (also when the file is missing or unreadable)."""
    return load_with_sha(home, order_id)[0]


def load_with_sha(home: Path, order_id: str) -> tuple[Order, str]:
    """The order and the SHA-256 of the very bytes it was read from: the ``expect`` for a write made from it, so a change that
    lands between the read and the write is refused, not overwritten. Raises OrderError like ``load``."""
    p = path_for(home, order_id)
    raw = read_file(p)
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise OrderError(f"{p.name} is not UTF-8 text") from None
    return parse(text, file_id=order_id), sha(raw)


def load_all(home: Path) -> tuple[list[Order], dict[str, str]]:
    """Every order in the folder, by id, and the files that are refused (file name -> the refusal). One bad file never
    hides the others. A folder that is itself refused is listed as ``orders``."""
    d = home / ORDERS_DIR
    if why := folder_refused(home):
        return [], {ORDERS_DIR: why}
    if not d.is_dir():
        return [], {}
    good: list[Order] = []
    bad: dict[str, str] = {}
    for p in sorted(d.glob("*.yaml")):
        oid = p.name[:-5]
        try:
            good.append(load(home, oid))
        except OrderError as e:
            bad[p.name.encode("utf-8", "backslashreplace").decode()] = str(e)   # a name that is not UTF-8 is shown with its bytes escaped
    return good, bad


def load_running(home: Path) -> list[Order]:
    """The orders whose state is ``running``, by id. A file that is refused is left out (``load_all`` says which)."""
    return [o for o in load_all(home)[0] if o.state == "running"]


def register(order: Order) -> str:
    """Register the schema ``order.<id>.v1`` of this order (schemas.register_order) and return its id, so a record of the
    order goes through the same projection as any adapter's: only the declared fields stay, each capped and checked."""
    return register_order(order.id, order.fields)


# --- making and changing an order (the verbs of ``ninshubur order``; the write itself is ``apply`` below) ------------
SKELETON = {"fields": {"name": {"type": "str", "required": True}, "url": {"type": "url", "required": True}},
            "where": {"sites": [], "search": [], "sources": []},
            "much": {"pages_per_day": 20, "budget_share": 0.1, "look_again": "7d"}}
LIST_KEYS = frozenset({"where.sites", "where.search", "where.sources"})
TEXT_KEYS = frozenset({"title", "question"})
LOCKED_KEYS = frozenset({"id", "state"})   # the id names the file, and the state moves only by apply, pause, resume (never by edit)


def skeleton(order_id: str, *, title: str | None = None, question: str | None = None) -> Order:
    """A new draft with two fields (``name`` and ``url``), no site and the smallest quotas. Nothing about a topic: the person
    fills in the rest with ``edit``. Raises OrderError for an id that is not valid."""
    data = {"id": order_id, "title": title or order_id, "question": question or "What should this order collect?",
            "state": "draft", **{k: dict(v) if isinstance(v, dict) else v for k, v in SKELETON.items()}}
    return parse(yaml.safe_dump(data, sort_keys=False), file_id=order_id)


def copy_of(source: Order, order_id: str) -> Order:
    """``source`` as a new draft with another id (what ``new ID --from OTHER`` writes)."""
    data = {**source.to_data(), "id": order_id, "state": "draft"}
    return parse(yaml.safe_dump(data, sort_keys=False), file_id=order_id)


def with_state(order: Order, state: str) -> Order:
    if state not in STATES:
        raise OrderError(f"state {state!r} must be one of {', '.join(STATES)}")
    return replace(order, state=state)


def _value(key: str, text: str) -> Any:
    """What was typed after ``KEY=``, or None for nothing. ``title`` and ``question`` are the text itself, and so is each item of a
    ``where`` list written without brackets; the rest is YAML, in which nothing typed may be a comment (it would be dropped unseen)."""
    if not text.strip():
        return None
    if key in TEXT_KEYS:
        return text.strip()
    if key in LIST_KEYS and not text.lstrip().startswith("["):
        items = [x.strip() for x in text.split(",") if x.strip()]
        if not items:
            raise OrderError(f"{key}: {text.strip()!r} names nothing; write {key}= to empty the list")
        return items
    try:
        value = _yaml(text, _TypedLoader)
        spans = [(t.start_mark.index, t.end_mark.index) for t in yaml.scan(text, Loader=yaml.SafeLoader) if isinstance(t, yaml.ScalarToken)]
    except OrderError as e:
        raise OrderError(f"{key}: the value {str(e).removeprefix('the file ')}") from None
    if any(c == "#" and not any(a <= n < b for a, b in spans) for n, c in enumerate(text)):
        raise OrderError(f"{key}: the text from '#' on would be left out as a comment; put a value that holds a # in quotes")
    return value


def edited(order: Order, assignments: list[str]) -> Order:
    """``order`` with each ``KEY=VALUE`` applied, then checked as a whole (``parse``): KEY is dotted (``much.pages_per_day``,
    ``fields.price.type``, ``where.sites``). ``title`` and ``question`` are kept as typed; for the three lists in ``where``, the words
    of ``leave_out.FIELD`` and ``keep.FIELD.any_of`` and a field's ``means_yes`` and ``means_no`` a plain ``a,b`` is split at the
    commas and each item is kept as typed; every other VALUE, and a list in brackets, is read as YAML (``30``, ``0.2``,
    ``[a.example, b.example]``). An empty VALUE removes the key. The id and the state are not editable. Raises OrderError, and
    nothing is changed in that case."""
    if not assignments:
        raise OrderError("nothing to change: give KEY=VALUE (for example much.pages_per_day=30)")
    data = {**order.to_data()}
    for a in assignments:
        key, eq, raw = a.partition("=")
        key = key.strip()
        if not eq or not key:
            raise OrderError(f"{a!r} is not KEY=VALUE")
        if key in LOCKED_KEYS:
            raise OrderError(f"{key} cannot be edited ({'it names the file' if key == 'id' else 'use apply, pause or resume'})")
        val = _value(key, raw)
        parts = key.split(".")
        condition = parts[0] == "keep"
        if (key in LIST_KEYS or key.startswith("leave_out.") or parts[-1] in yesno.KEYS or condition and parts[-1] == "any_of") and isinstance(val, str):
            val = [x.strip() for x in val.split(",") if x.strip()]
        node: Any = data
        for p in parts[:-1]:
            if not isinstance(node, dict) or p not in node:
                if isinstance(node, dict) and (condition or p in ("structured", "labels", "parts", "stop", "leave_out")) and val is not None:
                    node[p] = {}
                else:
                    raise OrderError(f"{key}: there is no {p!r} in the order to change (see `ninshubur order preview`)")
            node = node[p]
        if not isinstance(node, dict):
            raise OrderError(f"{key}: {parts[-2]!r} is not a mapping")
        if val is None:
            node.pop(parts[-1], None)
            if condition and len(parts) == 3 and not node:   # its last condition is gone, and an empty one is refused
                data["keep"].pop(parts[1], None)
        else:
            node[parts[-1]] = val
    return parse(yaml.safe_dump(data, sort_keys=False), file_id=order.id)


def record_lines(home: Path, order_id: str) -> list[dict]:
    """The version 2 lines of this order in the hand-off files the explorer still keeps (14 days)."""
    folder = home / "explorer" / "out"
    out: list[dict] = []
    for f in sorted(folder.glob("*.jsonl")) if folder.is_dir() and not folder.is_symlink() else []:
        out += [r for r in read_jsonl(f) if isinstance(r, dict) and r.get("order") == order_id]
    return out


def _said(value: Any, kind: str) -> Any:
    """A value without what one thing is written in two ways by: a text's case, spacing and closing signs (those inside stay, as
    "C" and "C++" are two things), a link's session id and the like (``traps.canonical``)."""
    if isinstance(value, list):
        return [_said(v, kind) for v in value]
    if not isinstance(value, str):
        return value
    if kind == "url":
        from .explorer.traps import canonical
        try:
            return canonical(value)
        except ValueError:
            return value
    return " ".join(value.casefold().split()).strip(" .,;:!") if kind in ("str", "list_str") else value


def thing(order: Order, fields: dict) -> str | None:
    """What a record is about, apart from what may change in it: its name (the first text field), its links and days, and its
    required texts. A price, a number, a yes or no, a choice and an optional text are not part of it. None for a record with no
    name and no link, which cannot be told from another."""
    name = next((n for n, s in order.fields.items() if s["type"] == "str"), None)
    part = [n for n, s in order.fields.items() if s["type"] in ("url", "host", "date", "datetime")
            or n == name or s["type"] in ("str", "list_str") and n in order.required]
    if not any(fields.get(n) for n in part if n == name or order.fields[n]["type"] == "url"):
        return None
    return json.dumps([[n, _said(fields.get(n), order.fields[n]["type"])] for n in part], ensure_ascii=False, default=str)


def different(lines: list[dict], order: Order | None = None) -> int:
    """How many different records the hand-off lines hold. A line's ``id`` is its record's (``handoff.order_record_id``: the order, the
    site and the values of the required fields), and main keeps one row an id, so a record on two pages of a site, or read again, is one.
    A line without an id (none is written) counts by itself. With the order, a second read's line that replaced an earlier record
    of its page (``again``, ``thing``) counts with it."""
    now_is: dict = {}   # a replaced record's id -> the id that took its place
    last: dict = {}     # (page, thing) -> the id of the latest line
    ids = []
    for n, r in enumerate(lines):
        i = r["id"] if isinstance(r.get("id"), str) else n
        ids.append(i)
        if order is not None and isinstance(r.get("fields"), dict) and (what := thing(order, r["fields"])) is not None:
            key = (str(r.get("page")), what)
            if r.get("again") and key in last and last[key] != i:
                now_is[last[key]] = i
                now_is.pop(i, None)   # a value that went and came back
            last[key] = i
    for n, i in enumerate(ids):
        seen = {i}
        while i in now_is and now_is[i] not in seen:
            i = now_is[i]
            seen.add(i)
        ids[n] = i
    return len(set(ids))


def records_since(home: Path, order: Order, since: float) -> int:
    """The different records handed off for the order since ``since``: what its stop rule counts and the page shows beside it."""
    return different([r for r in record_lines(home, order.id) if isinstance(r.get("found_at"), (int, float)) and r["found_at"] >= since],
                     order)


def _ts(text: Any) -> float | None:
    try:
        return datetime.strptime(str(text), "%Y-%m-%dT%H:%M:%S%z").timestamp()
    except ValueError:
        return None


def running_since(home: Path, order: Order) -> float | None:
    """When the order's current stretch of running began: the latest audit line (an apply, or an undo, which logs the state it put
    back) that set it running after a line that did not, so an undo that turns a finished order back to running starts the stretch
    again, as resume does. An undo logged without a state (older logs) starts it again too. The file's own time when the log has
    no such line (a file written by hand). A line a ``failed`` line withdraws changed nothing and is passed over (``history``). None
    when the order is not running."""
    if order.state != "running":
        return None
    since: float | None = None
    prev = None
    for r in history(read_audit(home))[0]:
        if r.get("order") != order.id:
            continue
        if r["event"] == "undo" and "state" not in r:
            since, prev = _ts(r.get("ts")), None
            continue
        state = r.get("state")
        if state == "running" and prev != "running":
            since = _ts(r.get("ts"))
        prev = state
    if since is None:
        try:
            since = path_for(home, order.id).stat().st_mtime
        except OSError:
            return None
    return since


def ran_stretches(home: Path) -> dict[str, list[tuple[float, float]]]:
    """Order id -> the finished stretches in which the order was running, each from its start to its end, read from the audit log
    alone: from a line that set it running to the next line of that order that did not. A stretch whose start or end has no
    readable time is left out, and so is one with no end in the log (still running, or its file was changed by hand). A line a
    ``failed`` line withdraws changed nothing. ``stopped`` (a safety code) drops every stretch before it. The log's times are whole
    seconds, cut and not rounded, so the end of a stretch is never later than the change that ended it."""
    out: dict[str, list[tuple[float, float]]] = {}
    began: dict[str, float | None] = {}   # the orders running at this point of the log
    for r in history(read_audit(home))[0]:
        oid, state, at = r.get("order"), r.get("state"), _ts(r.get("ts"))
        if not isinstance(oid, str):
            continue
        if state == "running":
            began.setdefault(oid, at)
            continue
        start = began.pop(oid, None)
        if state == "stopped":
            out.pop(oid, None)
        elif start is not None and at is not None:
            out.setdefault(oid, []).append((start, at))
    return out


def pauses(home: Path) -> dict[str, list[tuple[float, float]]]:
    """Order id -> the times in which the order did not run between two stretches in which it did, from the change that ended the one to
    the change that began the next, oldest first (whole seconds, cut, as the log has them). A pause that has not ended is not among them."""
    out: dict[str, list[tuple[float, float]]] = {}
    ended: dict[str, float] = {}
    runs: set[str] = set()
    for r in history(read_audit(home))[0]:
        oid, at = r.get("order"), _ts(r.get("ts"))
        if not isinstance(oid, str) or at is None:
            continue
        if r.get("state") != "running":
            if oid in runs:
                runs.discard(oid)
                ended[oid] = at
        elif oid not in runs:
            runs.add(oid)
            if oid in ended:
                out.setdefault(oid, []).append((ended.pop(oid), at))
    return out


def stop_met(order: Order, home: Path, now: float) -> str | None:
    """Which of the order's stop rules is met now (a plain line), or None. Different records are counted (``different``), from the hand-off
    files the explorer still keeps (14 days) since the order's current stretch of running began; days are counted from that moment too.
    The rule only ever ends an order: its pages a day, its share of the bytes and every site's own limits hold whatever it counts."""
    stop = order.much.get("stop")
    since = running_since(home, order)
    if not stop or since is None:
        return None
    if "days" in stop and now - since >= stop["days"] * 86400.0:
        return f"days: it has run {stop['days']} days"
    if "records" in stop:
        n = records_since(home, order, since)
        if n >= stop["records"]:
            return f"records: {n} of {stop['records']}"
    return None


# --- writing ----------------------------------------------------------------------------------------
class Busy(Exception):
    """Another order write holds the lock file. The message is the lock file's path."""


class _Bare(str):
    """``off`` or ``on`` written bare, as the spec shows it (a plain string would be quoted; YAML reads it back as false)."""


class _Dumper(yaml.SafeDumper):
    def ignore_aliases(self, data: Any) -> bool:
        return True


_Dumper.add_representer(_Bare, lambda d, v: d.represent_scalar("tag:yaml.org,2002:bool", str(v)))
HEADER = "# An order for Ninshubur: written by `ninshubur order apply`. See docs/design/orders/SPEC.md for the format.\n"


def render(order: Order) -> str:
    """The order as file text, laid out as section 1 of the spec shows it (fields and lists on one line each)."""
    d = order.to_data()
    d["how"] = {**d["how"], "recipes": _Bare(order.how["recipes"]), "person_fields": _Bare("off")}
    body = yaml.dump(d, Dumper=_Dumper, sort_keys=False, default_flow_style=None, allow_unicode=True, width=110)
    return HEADER + body


@dataclass
class Outcome:
    """What ``preview``, ``apply`` or ``undo`` found or did."""
    code: int = 0                                      # 0 done or nothing to do, 1 the write failed, 2 refused or only previewed
    refusals: list[str] = field(default_factory=list)  # one plain line each; nothing is written while there is one
    path: Path | None = None                           # the order's file
    diff: str = ""                                     # unified diff of the whole file, old -> new
    before: str = ""                                   # SHA-256 of the file now ("" when there is none)
    after: str = ""                                    # SHA-256 of the file after the change ("" when it will be gone)
    nothing: bool = False                              # the file already holds exactly this
    record: dict | None = None                         # the audit line written (None: nothing was written)
    error: str = ""                                    # the write failed, and nothing was changed
    target: int | None = None                          # undo: the apply that is (or would be) undone
    order: Order | None = None
    new_text: str = field(default="", repr=False)


def exclusive(home: Path) -> contextlib.AbstractContextManager[None]:
    """Hold ``orders.lock`` while a write reads the log, numbers its line and writes (lockfile.py). Raises Busy."""
    return lockfile.held(home / LOCK, Busy)


def read_audit(home: Path) -> list[dict]:
    return [r for r in read_jsonl(home / AUDIT) if isinstance(r, dict)]


def _current(p: Path) -> bytes | None:
    return read_file(p) if os.path.lexists(p) else None


def _diff(old: bytes | None, new: bytes | None, name: str, *, new_label: str = "after") -> str:
    a = (old or b"").decode("utf-8", "replace").splitlines(keepends=True)
    b = (new or b"").decode("utf-8", "replace").splitlines(keepends=True)
    return "".join(difflib.unified_diff(a, b, fromfile=f"{name} (now)", tofile=f"{name} ({new_label})"))


def _commit(home: Path, p: Path, new: bytes | None, keep: bytes | None, rec: dict) -> None:
    """Write ``new`` beside ``p`` (None: the file is to go), keep ``keep`` as the backup of this apply, log ``rec``, then
    rename into place. The line goes down before the rename, so a change never happens without its line; a rename that
    fails is withdrawn by a ``failed`` line. Raises OSError."""
    tmp = p.with_name(p.name + ".tmp")
    p.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        if new is not None:
            _private_write(tmp, new)
        if keep is not None:
            _private_write(home / BACKUPS / f"{rec['id']}.yaml", keep)
        _append_audit(home / AUDIT, rec)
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
            _append_audit(home / AUDIT, {"id": rec["id"], "ts": rec["ts"], "event": "failed", "of": rec["event"]})
        raise


def _preview(order: Order, home: Path, expect: str | None) -> tuple[Outcome, bytes | None]:
    out = Outcome(code=2, order=order)
    try:
        out.path = p = path_for(home, order.id)
        out.new_text = text = render(order)
        if parse(text, file_id=order.id) != order:
            out.refusals.append("the order does not read back the same as it is written; nothing is written")
            return out, None
        raw = _current(p)
    except OrderError as e:
        out.refusals.append(str(e))
        return out, None
    new = text.encode("utf-8")
    out.before, out.after = (sha(raw) if raw is not None else ""), sha(new)
    if expect is not None and expect != out.before:
        out.refusals.append(f"{p.name} changed since you previewed it; preview again")
    out.nothing = raw == new
    out.diff = _diff(raw, new, p.name)
    if out.nothing and not out.refusals:
        out.code = 0
    return out, raw


def preview(order: Order, *, home: Path | None = None, expect: str | None = None) -> Outcome:
    """What ``apply`` would do, and the diff of the file. Writes nothing."""
    return _preview(order, home or data_home(), expect)[0]


def apply(order: Order, *, home: Path | None = None, expect: str | None = None, now: float, note: str | None = None) -> Outcome:
    """Write the order's file. ``expect`` is the SHA-256 the preview showed ("" for no file yet): if the file changed since,
    nothing is written. The file it replaces is kept in ``backups/orders/<audit id>.yaml``, and one line goes to
    ``logs/orders.jsonl``: id, time, event, order id, file name, the SHA-256 before and after, and the order's state. No
    title, question or site is logged."""
    home = home or data_home()
    try:
        with exclusive(home):
            out, raw = _preview(order, home, expect)
            if out.refusals or out.nothing or out.path is None:
                return out
            rec = {"id": _next_id(read_audit(home)), "ts": now_iso(now), "event": "apply", "order": order.id, "file": out.path.name,
                   "state": order.state, "before": out.before or None, "after": out.after}
            if note:
                rec["note"] = "".join(c for c in note if c >= " " and c != "\x7f")[:200]
            try:
                _commit(home, out.path, out.new_text.encode("utf-8"), raw, rec)
            except OSError as e:
                out.code, out.error = 1, (f"could not write {out.path.name}, its backup or {AUDIT} "
                                          f"({e.strerror or type(e).__name__}); nothing was changed")
                return out
            out.code, out.record = 0, rec
            return out
    except Busy as e:
        return Outcome(code=2, order=order, refusals=[f"another order write is running ({e}); try again in a moment"])


def _state_of(raw: bytes | None, oid: str) -> str | None:
    """The state of the order in ``raw`` (the bytes an undo puts back), or None when it removes the file or the bytes don't load."""
    if raw is None:
        return None
    try:
        return parse(raw.decode("utf-8"), file_id=oid).state
    except (OrderError, UnicodeDecodeError):
        return None


def undo(audit_id: int | None = None, *, home: Path | None = None, write: bool = True, now: float) -> Outcome:
    """Put back what the apply ``audit_id`` replaced (default: the latest apply not undone yet): the earlier bytes, or no
    file if that apply made it. Refused if the file changed since that apply, or its backup is missing or altered."""
    home = home or data_home()
    out = Outcome(code=2)
    try:
        with exclusive(home):
            acts, undone = history(read_audit(home))
            pending = [r for r in acts if r["event"] == "apply" and r["id"] not in undone]
            target = (next((r for r in pending if r["id"] == audit_id), None) if audit_id is not None
                      else (pending[-1] if pending else None))
            if target is None:
                out.refusals.append(f"nothing to undo: change #{audit_id} is not logged in {AUDIT} or is already undone"
                                    if audit_id is not None else f"nothing to undo: no order change is logged in {AUDIT}")
                return out
            out.target = target["id"]
            try:
                p = path_for(home, str(target.get("order")))
                raw = _current(p)
            except OrderError as e:
                out.refusals.append(str(e))
                return out
            out.path, out.before = p, (sha(raw) if raw is not None else "")
            if out.before != (target.get("after") or ""):
                newer = next((r for r in reversed(pending) if r["id"] > target["id"] and r.get("order") == target.get("order")), None)
                if newer and out.before == (newer.get("after") or ""):  # not by hand: a later change that can be undone first
                    out.refusals.append(f"change #{target['id']} is no longer the last one of {p.name} (#{newer['id']} is); nothing was "
                                        "undone. Look again")
                    return out
                out.refusals.append(f"{p.name} changed since change #{target['id']} (by hand or by another tool), so it is not put "
                                    "back; edit it by hand instead")
                return out
            keep: bytes | None = None
            if target.get("before"):
                try:
                    keep = (home / BACKUPS / f"{target['id']}.yaml").read_bytes()
                except OSError:
                    out.refusals.append(f"the backup of change #{target['id']} is missing from {BACKUPS}; nothing can be put back")
                    return out
                if sha(keep) != target["before"]:
                    out.refusals.append(f"the backup of change #{target['id']} does not match its logged hash; nothing is put back")
                    return out
            out.after = target.get("before") or ""
            out.diff = _diff(raw, keep, p.name, new_label="after undo")
            if not write:
                return out
            rec = {"id": _next_id(read_audit(home)), "ts": now_iso(now), "event": "undo", "undoes": target["id"],
                   "order": target.get("order"), "file": p.name, "state": _state_of(keep, str(target.get("order"))),
                   "before": out.before or None, "after": out.after or None}
            try:
                _commit(home, p, keep, None, rec)
            except OSError as e:
                out.code, out.error = 1, f"could not write {p.name} or {AUDIT} ({e.strerror or type(e).__name__}); nothing was changed"
                return out
            out.code, out.record = 0, rec
            return out
    except Busy as e:
        out.refusals.append(f"another order write is running ({e}); try again in a moment")
        return out


def unread_by_main(home: Path, order_id: str) -> bool:
    """Whether the hand-off files still hold a line of this order that main has not read (past its offset in ``explorer_inbox``).
    With no main database there is no reader to wait for; one that cannot be read, or has read no hand-off yet, has read nothing."""
    from .db import connect_readonly
    offsets: dict[str, int] = {}
    try:
        conn = connect_readonly(home)
    except FileNotFoundError:
        return False
    except (OSError, sqlite3.Error):
        conn = None
    if conn is not None:
        try:
            offsets = {r["file"]: int(r["offset"]) for r in conn.execute("SELECT file, offset FROM explorer_inbox")}
        except sqlite3.Error:
            pass  # no table yet: main has never read a hand-off file
        finally:
            conn.close()
    folder = home / "explorer" / "out"
    for f in sorted(folder.glob("*.jsonl")) if folder.is_dir() and not folder.is_symlink() else []:
        try:
            with open(f, "rb") as fh:
                fh.seek(offsets.get(f.name, 0))
                rest = fh.read().split(b"\n")[:-1]   # whole lines; a torn tail is no record
        except OSError:
            continue
        for raw in rest:
            try:
                rec = json.loads(raw)
            except (ValueError, RecursionError):
                continue
            if isinstance(rec, dict) and rec.get("order") == order_id:
                return True
    return False


def finish_met(home: Path, now: float, *, age_now: float | None = None) -> list[tuple[Order, str, Outcome]]:
    """Set ``done`` on every running order whose stop rule is met (``stop_met``), one write and one audit line each (note: the rule).
    ``age_now``: the time its days are judged by, when that is not ``now`` (``clockwatch``).
    Returns each order, the rule and the write's outcome; an outcome with code 1 means the file could not be written (the explorer's
    service may write only its own folder), and the order stays running in its file: ``cycle`` readers skip it all the same
    (``running_unmet``), and the next command a person runs writes it. An order with a record main has not read yet stays running until
    it has: main takes no record of an order that is done (G57), so ``done`` written first lost the very records that met the rule."""
    out: list[tuple[Order, str, Outcome]] = []
    for listed in load_running(home):
        try:
            o, seen = load_with_sha(home, listed.id)  # the bytes the rule is judged on are the bytes the write may replace
        except OrderError:
            continue
        why = stop_met(o, home, now if age_now is None else age_now) if o.state == "running" else None
        if why and not unread_by_main(home, o.id):
            try:
                res = apply(with_state(o, "done"), home=home, expect=seen, now=now, note=f"stop rule met, {why}")
            except OSError as e:  # the lock file or the folder cannot be written from here
                res = Outcome(code=1, order=o, error=f"could not write {o.id}.yaml ({e.strerror or type(e).__name__}); nothing was changed")
            out.append((o, why, res))
    return out


def running_unmet(home: Path, now: float) -> list[Order]:
    """The running orders whose stop rule is not met: the ones the explorer may read pages for."""
    return [o for o in load_running(home) if not stop_met(o, home, now)]


__all__ = ["AUDIT", "BACKUPS", "MAX_PAGES_PER_DAY", "ORDERS_DIR", "STATES", "Busy", "Order", "OrderError", "Outcome", "apply",
           "copy_of", "edited", "exclusive", "finish_met", "load", "load_all", "load_running", "load_with_sha", "parse", "path_for", "pauses", "preview",
           "different", "ran_stretches", "read_audit", "read_file", "record_lines", "records_since", "register", "render",
           "running_since", "running_unmet", "skeleton", "stop_met",
           "undo", "unread_by_main", "with_state"]


