# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""The conditions of an order: ``keep: {deadline: {from: today}, fee: {at_most: 5000 EUR}}`` keeps the rows that pass in the table.

Each condition gives one of three answers for a row, from the cell as the table shows it: **yes**, **no** or **unclear**. One "no" leaves the
row out of the table; a row with none and an "unclear" stays, marked with the reason. The rule, by the type of the field (``RULES``):

* **date, datetime**: ``from`` and ``until``, both days included, as ``2027-03-31`` or ``today``. The day is the one the page wrote, never
  moved to another zone. ``today`` is the day now on the page's own clock when the cell has its zone. A day without a zone passes by this
  computer's day; it is a "no" only when no place on Earth has that day any more (or yet), and between the two it is unclear;
* **money**: ``at_least`` and ``at_most``, an amount with its currency or a list of them, one for each currency. An amount is compared with
  the limit in the very currency the cell has and nothing is converted: another currency is unclear, and so is ``$`` beside a limit in USD,
  as several countries write ``$``;
* **int, float**: ``at_least`` and ``at_most``, a number;
* **str, list_str**: ``any_of``, words found as ``leave_out`` finds them (``orderwords``). A word with a "not" beside it is unclear, so is one
  the text may shut out ("outside Serbia", ``orderwords.set_apart``), and so is a text without the words that was cut at the field's limit;
* **enum**: ``any_of``, some of its values.

An empty cell is unclear. That is also what a page's "from €20", "€20–€30" or "5–9 March" becomes, as the page reader leaves those out.

It is about the table only: the records stay stored, nothing here reads a page or writes, and every row that is left out is kept beside the
table with the conditions that did it."""
from __future__ import annotations

import math
import re
import time
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

from . import money, orderwords
from .schemas import ORDER_LIMITS

_DAYS, _SIZES, _WORDS = ("from", "until"), ("at_least", "at_most"), ("any_of",)
RULES = {"date": _DAYS, "datetime": _DAYS, "int": _SIZES, "float": _SIZES, "money": _SIZES, "str": _WORDS, "list_str": _WORDS, "enum": _WORDS}
SAYS = {"from": "from", "until": "until", "at_least": "at least", "at_most": "at most", "any_of": "any of"}
TODAY = "today"
UNCLEAR = "unclear"      # the column that says why a row could not be judged
MAX_WORDS = 60           # of one any_of: every country of a continent fits
MAX_LIMITS = 10          # amounts of one limit, each in its own currency
WORDS_SHOWN = 3
READER_TEXT, READER_ITEMS = 500, 20      # what the page reader itself cuts at (extract.MAPPED_CAPS value and items)

_ISO = re.compile(r"\d{4}-\d{2}-\d{2}", re.ASCII)
_CELL = re.compile(r"(\d{4}-\d{2}-\d{2})(?: \d{2}:\d{2}(?: (UTC|[+-]\d{2}:\d{2}))?)?", re.ASCII)    # what results._moment writes


# -- the order file ------------------------------------------------------------------------------------------------------
def _day(v: Any) -> str:
    """A day of an order file as ``YYYY-MM-DD``, ``today``, or "" for anything else. YAML gives a day without quotes as a date."""
    if v == TODAY:
        return TODAY
    text = v.isoformat() if isinstance(v, date) and not isinstance(v, datetime) else v
    if not isinstance(text, str) or not _ISO.fullmatch(text):
        return ""
    try:
        return date.fromisoformat(text).isoformat()
    except ValueError:
        return ""


def _said(v: Any) -> str:
    return "nothing" if v is None else repr(v)[:80]


def read(kind: str, key: str, v: Any, spec: dict) -> tuple[Any, str]:
    """(the value of one condition as the order keeps it, "") or (None, why it is refused). ``kind`` is the field's type."""
    if key in _DAYS:
        return (day, "") if (day := _day(v)) else (None, f"{_said(v)} is not a day such as 2027-03-31, or {TODAY}")
    if key in _WORDS:
        return _read_words(kind, v, spec)
    if kind != "money":
        if type(v) not in (int, float) or not math.isfinite(v):
            return None, f"{_said(v)} is not a number, written in digits only, such as 5000"
        return v, ""
    limits = v if isinstance(v, list) else [v]
    if not limits:
        return None, "an empty list says nothing"
    if len(limits) > MAX_LIMITS:
        return None, f"lists {len(limits)} amounts; at most {MAX_LIMITS}, each in its own currency"
    out: list[dict] = []
    for one in limits:
        got, why = money.read(str(one) if type(one) in (int, float) else one)
        if got is None:
            return None, f"{_said(one)} is not an amount with its currency, such as 5000 EUR ({why}); for more currencies give a list, one amount for each"
        if got["currency"] in {x["currency"] for x in out}:
            return None, f"names {got['currency']} twice"
        out.append(got)
    texts = [money.text(x) for x in out]
    return texts if isinstance(v, list) else texts[0], ""


def _read_words(kind: str, v: Any, spec: dict) -> tuple[Any, str]:
    if not isinstance(v, list):
        return None, f"must be a list such as [one, two], got {'nothing' if v is None else type(v).__name__}"
    if not v:
        return None, "an empty list says nothing"
    if len(v) > MAX_WORDS:
        return None, f"lists {len(v)}; at most {MAX_WORDS}"
    out: list[str] = []
    for word in v:
        if not isinstance(word, str):
            return None, f"{_said(word)} is not text; put quotes around it"
        word = word.strip()
        if kind == "enum":
            word = next((x for x in spec["values"] if _one_value(word, x)), None)
            if word is None:
                return None, f"{_said(v[len(out)])} is not a value of the field (values: {', '.join(spec['values'])[:200]})"
        elif why := orderwords.refusal(word):
            return None, why
        if any(_one_value(word, x) for x in out):
            return None, f"{_said(v[len(out)])} is there twice (capitals, accents and punctuation don't matter)"
        out.append(word)
    return out, ""


def _one_value(a: str, b: str) -> bool:
    return a == b or bool(orderwords.same(a)) and orderwords.same(a) == orderwords.same(b)


def clash(kind: str, rules: dict) -> str:
    """Why the two ends of a field's condition leave no room between them, or "". ``today`` moves, so it is not compared."""
    if kind in ("date", "datetime"):
        a, b = rules.get("from", TODAY), rules.get("until", TODAY)
        return f"from {a} is after until {b}, so no row could stay" if TODAY not in (a, b) and a > b else ""
    low, high = _limits(rules.get("at_least")), _limits(rules.get("at_most"))
    unit = next((u for u, n in low.items() if u in high and n > high[u]), None)
    if unit is None:
        return ""
    a, b = (f"{x[unit]} {unit}".strip() for x in (low, high))
    return f"at least {a} is over at most {b}, so no row could stay"


def _limits(v: Any) -> dict[str, Any]:
    """A limit by its currency; "" stands for a plain number."""
    if v is None:
        return {}
    if isinstance(v, (int, float)):
        return {"": v}
    pairs = [x.rsplit(" ", 1) for x in (v if isinstance(v, list) else [v]) if isinstance(x, str) and " " in x]
    return {currency: Decimal(amount) for amount, currency in pairs if not money.problem({"amount": amount, "currency": currency})}


def rule_text(key: str, v: Any) -> str:
    """A condition as a person reads it: ``from today``, ``at most 5000 EUR or 4300 £``."""
    if isinstance(v, list) and key in _WORDS:
        more = len(v) - WORDS_SHOWN
        return f"{SAYS[key]} {', '.join(v[:WORDS_SHOWN])}" + (f" and {more} more" if more > 0 else "")
    return f"{SAYS[key]} {' or '.join(map(str, v)) if isinstance(v, list) else v}"


# -- the answers ---------------------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class Today:
    """The moment the table is made. ``zone`` is this computer's offset from UTC in seconds."""
    now: float
    zone: int = 0

    @classmethod
    def at(cls, now: float) -> Today:
        return cls(now, time.localtime(now).tm_gmtoff)

    def day(self, offset: int) -> str:
        return (datetime(1970, 1, 1, tzinfo=UTC) + timedelta(seconds=self.now + offset)).date().isoformat()


_FIRST, _LAST = 14 * 3600, -12 * 3600     # the zones where a day begins first and ends last


def _of_day(key: str, limit: str, cell: Any, today: Today) -> tuple[str, str]:
    m = _CELL.fullmatch(cell) if isinstance(cell, str) else None
    if m is None:
        return "unclear", "not a day"
    day, zone = m[1], m[2]
    if limit != TODAY:
        return ("yes" if (day >= limit if key == "from" else day <= limit) else "no"), ""
    if zone:
        offset = 0 if zone == "UTC" else (-1 if zone[0] == "-" else 1) * (int(zone[1:3]) * 3600 + int(zone[4:6]) * 60)
        there = today.day(offset)
        return ("yes" if (day >= there if key == "from" else day <= there) else "no"), ""
    here = today.day(today.zone)
    if key == "from":
        if day >= here:
            return "yes", ""
        return ("no", "") if day < today.day(_LAST) else ("unclear", "that day is over here, maybe not yet where the page is")
    if day <= here:
        return "yes", ""
    return ("no", "") if day > today.day(_FIRST) else ("unclear", "that day has not begun here, maybe it has where the page is")


def _of_size(key: str, limit: Any, cell: Any, kind: str) -> tuple[str, str]:
    if kind == "money":
        if money.problem(cell):
            return "unclear", "not an amount with a currency"
        size, unit = Decimal(cell["amount"]), cell["currency"]
    elif type(cell) not in (int, float):
        return "unclear", "not a number"
    else:
        size, unit = cell, ""
    limits = _limits(limit)
    if unit not in limits:
        return "unclear", f"in {unit}"
    return ("yes" if (size >= limits[unit] if key == "at_least" else size <= limits[unit]) else "no"), ""


def _of_words(words: list[str], cell: Any, kind: str, spec: dict) -> tuple[str, str]:
    if kind == "enum":
        if cell not in spec["values"]:
            return "unclear", "not a value of the field now"
        return ("yes" if any(_one_value(w, cell) for w in words) else "no"), ""
    texts = [t for t in (cell if isinstance(cell, list) else [cell]) if isinstance(t, str)]
    if not texts:
        return "unclear", "not a text"
    stands = [(w, t) for w in words for t in texts if orderwords.stands_in(w, t)]
    if any(not orderwords.set_apart(w, t) for w, t in stands):
        return "yes", ""
    if stands:
        return "unclear", "the word may be excluded"
    if any(orderwords.is_there(w, t) for w in words for t in texts):
        return "unclear", "a “not” beside the word"
    longest = min(spec.get("max", ORDER_LIMITS["str_default" if kind == "str" else "item_default"]), READER_TEXT)
    if any(len(t) >= longest - 1 for t in texts):      # the cut may have taken the space at the end too
        return "unclear", f"cut at {longest} characters"
    if kind == "list_str" and len(texts) >= (most := min(spec.get("max_items", ORDER_LIMITS["list_default"]), READER_ITEMS)):
        return "unclear", f"cut at {most} items"
    return "no", ""


def answers(keep: dict[str, dict], cells: dict[str, Any], fields: dict[str, dict], today: Today) -> list[dict[str, str]]:
    """Every condition's answer to one row: ``{"field", "rule", "answer": yes, no or unclear, "why"}``, ``why`` only beside unclear."""
    out = []
    for name, rules in keep.items():
        cell, spec = cells.get(name), fields[name]
        blank = cell is None or cell == [] or isinstance(cell, str) and not cell.strip()
        for key, v in rules.items():
            if blank:
                answer, why = "unclear", "empty"
            elif key in _DAYS:
                answer, why = _of_day(key, v, cell, today)
            elif key in _SIZES:
                answer, why = _of_size(key, v, cell, spec["type"])
            else:
                answer, why = _of_words(v, cell, spec["type"], spec)
            out.append({"field": name, "rule": rule_text(key, v), "answer": answer, "why": why})
    return out


# -- the table -----------------------------------------------------------------------------------------------------------
def named(by: dict) -> str:
    return f"{by['field']} {by['rule']}"


def split(keep: dict[str, dict], rows: list[dict], fields: dict[str, dict], today: Today) -> tuple[list[dict], dict]:
    """(the rows that stay, ``{"line", "conditions", "rows"}``). A row that stays has ``unclear``: why it could not be judged, "" when it
    could. Each condition comes with how many ``rows`` it left out and how many that stay are ``unclear`` by it, and ``why``; the rows that go
    have the conditions that did it under ``by``."""
    stay, go, no, open_ = [], [], Counter(), {}
    for r in rows:
        got = answers(keep, r["fields"], fields, today)
        if by := [{"field": a["field"], "rule": a["rule"]} for a in got if a["answer"] == "no"]:
            go.append({**r, "by": by})
            no.update((b["field"], b["rule"]) for b in by)
            continue
        unsure = [a for a in got if a["answer"] == "unclear"]
        for a in unsure:
            open_.setdefault((a["field"], a["rule"]), Counter())[a["why"]] += 1
        stay.append({**r, UNCLEAR: "; ".join(f"{named(a)}: {a['why']}" for a in unsure)})
    conditions = []
    for name, rules in keep.items():
        for key, v in rules.items():
            at = (name, rule_text(key, v))
            why = open_.get(at, Counter())
            conditions.append({"field": name, "rule": at[1], "rows": no[at], "unclear": why.total(), "why": dict(why.most_common())})
    marked = sum(bool(r[UNCLEAR]) for r in stay)
    line = f"{len(go)} row{'' if len(go) == 1 else 's'} left out by the order's conditions: {counts(conditions)}"
    line += " (some rows fail more than one)" if any(len(r["by"]) > 1 for r in go) else ""
    if marked:
        line += f"; {marked} of the rows that stay {'is' if marked == 1 else 'are'} unclear: {unclear_counts(conditions)}"
    return stay, {"line": line, "conditions": conditions, "rows": go}


def counts(conditions: list[dict]) -> str:
    return ", ".join(f"“{named(c)}” {c['rows']}" for c in conditions)


def unclear_counts(conditions: list[dict]) -> str:
    """``“fee at most 5000 EUR” 4 (in CHF 3, empty 1)``: the reasons say what to change, such as a limit in one more currency."""
    def why(c: dict) -> str:
        return ", ".join(w if len(c["why"]) == 1 else f"{w} {n}" for w, n in c["why"].items())
    return ", ".join(f"“{named(c)}” {c['unclear']} ({why(c)})" for c in conditions if c["unclear"])
