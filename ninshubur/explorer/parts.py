# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""One label or column that holds two fields: ``Starts: North Hall, 09:40``, ``Path | Alder - Brook``.

An order names the label for both fields (``how.structured.labels``). Which part each takes is told by its type (an amount or a number and a
text beside it) or by the order (``how.structured.parts``: ``time``, ``before``, ``after``). A value is cut only where exactly one place to
cut is there; else both fields stay empty, as a wrong half is worse than none. A name is never cut: a hyphen inside a word is no dash.

Read inside the parser sandbox: no network client, no file, no database."""
from __future__ import annotations

import re
from collections.abc import Mapping

from .. import money
from .days import WEEKDAYS
from .values import MONTHS

WORDS = ("time", "before", "after")          # what an order may say in ``how.structured.parts``
TEXTS = frozenset({"str", "enum"})           # the types that take a text's part
SAID = {"time": "the time", "before": "what stands before the dash", "after": "what stands after it", "amount": "the amount", "number": "the number",
        "rest": "the rest"}
_KINDS = {"money": "amount", "int": "number", "float": "number"}
_SIDES = frozenset({"before", "after"})


class Named(dict[str, frozenset[tuple[str, ...]]]):
    """The labels an order names for its fields, each as its words, and in ``parts`` what a field takes under a label it shares:
    {(field, label): (its part, the other field's part)}."""

    def __init__(self, labels: Mapping = {}, roles: Mapping[str, str] | None = None) -> None:  # noqa: B006
        super().__init__(labels)
        self.parts: dict[tuple[str, tuple[str, ...]], tuple[str, str]] = {}
        for said, names in shared(self).items():
            for name in names:
                other = names[1 - names.index(name)] if len(names) == 2 else ""
                self.parts[name, said] = ((roles or {}).get(name, ""), (roles or {}).get(other, ""))


def shared(labels: Mapping[str, object]) -> dict[tuple[str, ...], list[str]]:
    """The labels named for more than one field, with these fields."""
    of: dict[tuple[str, ...], list[str]] = {}
    for name, said in labels.items():
        for label in said:  # type: ignore[attr-defined]
            of.setdefault(label, []).append(name)
    return {label: names for label, names in of.items() if len(names) > 1}


def role(kind: str, told: str | None) -> str:
    """What a field takes of a shared value: what the order says, else what its type says ("rest" for a text, "" for a type that takes none)."""
    return told or _KINDS.get(kind) or ("rest" if kind in TEXTS else "")


def fit(one: str, other: str) -> bool:
    """Whether two parts make up one value."""
    return {one, other} == _SIDES or {one, other} in ({"time", "rest"}, {"amount", "rest"}, {"number", "rest"})


# --- cutting -------------------------------------------------------------------------------------------------------------------
_DASH = re.compile(r"\s+(?:[-–—]|->|=>|→|⇒|➔|➜|➝)\s+")
_ANY_DASH = re.compile(r"(?:^|\s)[-–—]|[-–—](?:\s|$)|[–—→⇒➔➜➝↔⇄⇆←]|->|=>|<-")
_TWO_ENDS = re.compile(r"[^\W\d_](?:[^\w\s]*\s+[-–—]\s+|\s*(?:->|=>|[→⇒➔➜➝↔⇄⇆])\s*)[^\W\d_]")
_BETWEEN = re.compile(r"\s*[,;]\s+|\s*[|•·]\s*|\s+[-–—/]\s+")   # where one part of a value ends and the next begins
_IN_BRACKETS = re.compile(r"([^()]+?)\s*\(([^()]+)\)")
_CLOCK = re.compile(r"(?<![\w.:,/-])(?:(?:[01]?\d|2[0-3])(?::[0-5]\d)(?!:?\d)(?:\s?(?:[ap]\.?m\b\.?|uhr\b|hrs?\b|h\b|GMT\b|UTC\b|BST\b|CES?T\b))?"
                    r"|(?:1[0-2]|0?[1-9])(?:\.[0-5]\d)?\s?[ap]\.?m\b\.?|(?:[01]?\d|2[0-3])(?:\.[0-5]\d)?\s?uhr\b|(?:[01]?\d|2[0-3])h[0-5]\d\b)"
                    r"(?![\w:/-])", re.I)
_AT = re.compile(r"(?:^|(?<=\s))(?:at|from|@|um|ab|à|a las|alle|om|kl\.?|u|в)\s*$", re.I)
# A word beside a time that says it is another one, or not sure, and one that says nothing of a place.
_NOT_IT = re.compile(r"\b(?:until|till|til|to|by|before|after|not|no|bis|vor|nach|jusqu\S*|hasta|fino|tot|do|до|about|around|approx\w*|ca|circa|or|and|was|"
                     r"instead|ends?|closes|closing)\b", re.I)
_SAYS_NOTHING = re.compile(r"(?:doors?|open(?:s|ing)?|starts?|begins?|sharp|daily|prompt|time|when|tba|tbc|tbd|deposit|fee|price|cost|total|each|only|cash|"
                           r"approx|noon|midnight|local time|cancelled|postponed|sold out|closed|new|today|tomorrow|tonight|weekly|free)", re.I)
_SIGN = "|".join(sorted((re.escape(s) for s in {*money.SIGNS, *money.SHARED}), key=len, reverse=True))
_CODE = "|".join(sorted(money.CODES))
_NUM = r"\d(?:[\d.,'’]*\d)?(?:\s\d{3}(?!\d))*"
_PRICE = re.compile(rf"(?:(?<![^\W\d_])(?:{_SIGN})|\b(?:{_CODE}))\s?{_NUM}(?:\s?(?:{_CODE})\b)?"
                    rf"|{_NUM}\s?(?:(?:{_SIGN})(?![^\W\d_])|(?:{_CODE})\b|(?i:euros?|pounds?|dollars?|francs?|kronor|kroner|dinara?|złot\w+|руб\w*)\b)")
_COUNT = re.compile(rf"{_NUM}(?!(?:st|nd|rd|th)\b)")
_OF_A_JOURNEY = re.compile(r"\b(?:via|and|or|return|back|daily|closed|cancelled|both|every|only|except|und|oder|et|y|и|i)\b|[,;:()/|&+\d]", re.I)
_FROM = frozenset({"from", "origin", "departure", "start", "von", "ab"})
_TO = frozenset({"to", "destination", "arrival", "end", "nach", "bis"})
_ENDS = re.compile(r"(?:from|to|origin|destination)(?:_(?:place|town|city|station|stop|port|airport|harbour|harbor|location|point|village))?")
_WORD = re.compile(r"[^\W\d_]+")
_ABOUT_DAYS = frozenset({"day", "days", "date", "dates", "when", "weekday", "time"})


def _days(text: str) -> bool:
    """Whether a part of a value tells a day: a weekday's or a month's word that is not just a part of a name (``Sun Inn``, ``March Hall``)."""
    said = _WORD.findall(text.casefold())
    return any(w in WEEKDAYS and len(w) > 4 or (w in WEEKDAYS or w in MONTHS) and (len(said) == 1 or any(c.isdigit() for c in text)) for w in said)


def _pieces(value: str) -> list[str]:
    m = _IN_BRACKETS.fullmatch(value)
    return [x.strip() for part in (m.groups() if m else (value,)) for x in _BETWEEN.split(part) if x.strip()]


def _rest(pieces: list[str], field: str) -> str | None:
    """What is left for the text; "" when it says more than one kind of thing, None when the cut itself is in doubt."""
    if any(not any(c.isalpha() for c in x) and not _PRICE.fullmatch(x) and not _CLOCK.fullmatch(x) for x in pieces):
        return None   # a number of its own: the other end of a range
    if any(_PRICE.search(x) or _CLOCK.search(x) or _SAYS_NOTHING.fullmatch(x) for x in pieces):
        return ""
    if any(map(_days, pieces)) and not _ABOUT_DAYS & set(field.casefold().split("_")):
        return ""
    return ", ".join(pieces)


def _at_a_time(value: str, field: str) -> tuple[str, str | None] | None:
    found = list(_CLOCK.finditer(value))
    if len(found) != 1:
        return None
    pieces = _pieces(value)
    i, m = next(((i, m) for i, x in enumerate(pieces) if (m := _CLOCK.search(x))), (0, None))
    if m is None:
        return None
    before, after = _AT.sub("", pieces[i][:m.start()]).strip(), pieces[i][m.end():].strip()
    if before and after or _NOT_IT.search(before) or _NOT_IT.match(after) or after[:1].islower() or before[-1:].isdigit():
        return None   # a time in the middle of words, or one with a word that changes it
    rest = _rest([*pieces[:i], *(x for x in (before or after,) if x), *pieces[i + 1:]], field)
    return None if rest is None else (m[0].strip(), rest)


def _with_a_value(value: str, kind: str, field: str) -> tuple[str, str | None] | None:
    """The one piece with an amount or a number as it stands, remark and all: whether it is a good one is asked later, as of any value."""
    if len(prices := list(_PRICE.finditer(value))) != (kind == "amount"):
        return None
    pieces = _pieces(value)
    if kind == "amount":
        i = next((i for i, x in enumerate(pieces) if _PRICE.search(x)), None)
    else:
        if len(re.findall(r"\d+(?:[.,]\d+)*(?:\s\d{3}(?!\d))*", value)) != 1 or _CLOCK.search(value) or "%" in value:
            return None
        i = next((i for i, x in enumerate(pieces) if _COUNT.match(x) and not re.match(r"\d+(?:st|nd|rd|th)\b", x)), None)
    if i is None or kind == "number" and _days(pieces[i]) or prices and _NOT_IT.match(pieces[i]) or i and _NOT_IT.fullmatch(pieces[i - 1]):
        return None
    rest = _rest(pieces[:i] + pieces[i + 1:], field)
    return None if rest is None else (pieces[i], rest)


def _side(value: str, which: str) -> str:
    if len(_ANY_DASH.findall(value)) != 1 or len(sides := _DASH.split(value)) != 2:
        return ""
    if any(not any(c.isalpha() for c in s) or _OF_A_JOURNEY.search(s) for s in sides) or sides[0][0].isupper() != sides[1][0].isupper():
        return ""
    return sides[which == "after"].strip()


def cut(value: str, field: str, part: str, other: str) -> str:
    """The part of a shared value one field takes; "" when it isn't sure. ``field`` is the one the part is for."""
    if part in _SIDES:
        return _side(value, part)
    kind = other if part == "rest" else part
    got = _at_a_time(value, field) if kind == "time" else _with_a_value(value, kind, field) if kind in ("amount", "number") else None
    return "" if got is None else (got[part == "rest"] or "")


def both_ends(field: str, label: str, value: str) -> bool:
    """Whether a value gives two places (``Alder - Brook``) to a field for one end of a way (``from``, ``to``, ``origin``), under a label
    that doesn't say which end: ``From: London - Victoria`` is one place."""
    if not _ENDS.fullmatch(field.casefold()) or any(c.isdigit() for c in value) or not _TWO_ENDS.search(value):
        return False
    said = set(_WORD.findall(label.casefold()))
    return bool(said & _FROM) == bool(said & _TO)
