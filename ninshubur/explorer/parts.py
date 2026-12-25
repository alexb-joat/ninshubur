# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""One label or column that holds two fields: ``Starts: North Hall, 09:40``, ``Path | Alder - Brook``.

An order names the label for both fields (``how.structured.labels``). Which part each takes is told by its type (an amount or a number and a
text beside it) or by the order (``how.structured.parts``: ``time``, ``before``, ``after``). A value is cut only where exactly one place to
cut is there; else both fields stay empty, as a wrong half is worse than none. A name is never cut: a hyphen inside a word is no dash.

Read inside the parser sandbox: no network client, no file, no database."""
from __future__ import annotations

import re
from collections.abc import Iterable, Mapping

from ..money import CODES, SHARED, SIGNS
from .days import WEEKDAYS
from .values import _NO, _YES, MONTHS, NONE, SAYS

WORDS = ("time", "before", "after")          # what an order may say in ``how.structured.parts``
TEXTS = frozenset({"str", "enum"})           # the types that take a text's part
SAID = {"time": "the time", "before": "what stands before the dash", "after": "what stands after it", "amount": "the amount", "number": "the number",
        "rest": "the rest", "choice": "the rest"}
_KINDS = {"money": "amount", "int": "number", "float": "number", "str": "rest", "enum": "choice"}   # a choice is a rest the order lists
_SIDES = frozenset({"before", "after"})


class Named(dict[str, frozenset[tuple[str, ...]]]):
    """The labels an order names for its fields, each as its words, and in ``parts`` what a field takes under a label it shares:
    {(field, label): (its part, the other field's part)}. ``prices`` are the order's fields of type ``money``."""

    def __init__(self, labels: Mapping = {}, roles: Mapping[str, str] | None = None, prices: Iterable[str] = ()) -> None:  # noqa: B006
        super().__init__(labels)
        self.prices = frozenset(prices)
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
    return told or _KINDS.get(kind, "")


def fit(one: str, other: str) -> bool:
    """Whether two parts make up one value."""
    one, other = ("rest" if x == "choice" else x for x in (one, other))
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
_AT = re.compile(r"(?:^|(?<=\s))(?:at|from|@|um|ab|à|a las|alle|ore|om|kl\.?|u|в)\s*$", re.I)
# The time of something else than what the field asks for: anywhere in the value it leaves both fields empty.
_ANOTHER = re.compile(r"\b(?:last|arriv\w*|return\w*|back|check[ -]?(?:in|out)|entry|boarding|lunch|break|finish\w*|ankunft|letzte\w*|retour|derni\w*|"
                      r"llegada|arrivo|povratak|прибытие|последн\w*)\b", re.I)
# A word beside a time that says it is another one, or not sure, and one that says nothing of a place.
_NOT_IT = re.compile(r"\b(?:until|till|til|to|by|before|after|not|no|bis|vor|nach|jusqu\S*|hasta|fino|tot|do|до|about|around|approx\w*|ca|circa|or|and|was|"
                     r"instead|ends?|closes|closing)\b", re.I)
_SAYS_NOTHING = re.compile(r"(?:doors?|open(?:s|ing)?|starts?|begins?|sharp|daily|prompt|time|when|tba|tbc|tbd|deposit|fee|price|cost|total|each|only|cash|"
                           r"approx|noon|midnight|local time|cancelled|postponed|sold out|closed|new|today|tomorrow|tonight|weekly|free)", re.I)
_SIGN = "|".join(sorted((re.escape(s) for s in {*SIGNS, *SHARED}), key=len, reverse=True))
_CODE = "|".join(sorted(CODES))
_NUM = r"\d(?:[\d.,'’]*\d)?(?:\s\d{3}(?!\d))*"
_PRICE = re.compile(rf"(?:(?<![^\W\d_])(?:{_SIGN})|\b(?:{_CODE}))\s?{_NUM}(?:\s?(?:{_CODE})\b)?"
                    rf"|{_NUM}\s?(?:(?:{_SIGN})(?![^\W\d_])|(?:{_CODE})\b|(?i:euros?|pounds?|dollars?|francs?|kronor|kroner|dinara?|złot\w+|руб\w*)\b)")
_COUNT = re.compile(rf"{_NUM}(?!(?:st|nd|rd|th)\b)")
_OF_A_JOURNEY = re.compile(r"\b(?:via|and|or|return|back|daily|closed|cancelled|both|every|only|except|und|oder|et|y|и|i)\b|[,;:()/|&+\d]", re.I)
# Words a place's name has: with one, two capitalised words are no person's name, and a small letter is no sign of a remark ("Village hall").
_PLACE = frozenset("""hall mill lane house barn church park square room centre center station pier harbour harbor port bay isle island bridge gate
    street road hill green common wood woods forest lake river valley beach point cross castle farm inn garden gardens yard field fields village town city
    market gallery museum theatre theater school college library chapel abbey hotel club studio building floor stage terminal airport stop quay dock
    salle maison place parc église théâtre atelier halle haus saal platz kirche schloss sala campo piazza casa teatro chiesa villa plaza parque iglesia
    dom trg dvorana nord süd ost sud est ouest norte sur oeste культуры парк площадь улица зал музей театр центр
    old new upper lower great little north south east west northern southern eastern western central saint st st. san santa sankt sveti sveta""".split())
_SMALL = frozenset("""of the on in upon under near and & de la le les du des del della di da do dos das der den dem am an im van von und et y e i u
    na pod sur sous""".split())
# Words that tell a kind, a level, a state or a season and no place. A side of a dash that has no other word is no place.
_NO_PLACE = frozenset("""sold out reserved available open full new easy moderate hard difficult strenuous gentle steep very medium light beginner beginners
    intermediate advanced expert all level levels loop circular circuit linear oneway round trip single double spring summer autumn fall winter
    season service timetable express local slow fast direct delayed free paid yes no red blue green yellow black white grey gray brown orange purple pink
    adult adults child children concession concessions senior seniors student students member members family families
    morning afternoon evening night outward inward outbound inbound bronze silver gold
    leicht mittel schwer rundweg verkauft reserviert sommer frühling herbst facile moyen difficile vendu été hiver boucle fácil moderado difícil vendido
    verano invierno medio lako srednje teško prodato leto zima легко средне сложно продано лето зима""".split())
# A field for the state of a thing takes these from beside a price ("£450, Sold"); any other text leaves them out (``never_read``).
_STATES = frozenset("status state availability available stock sold situation zustand verfügbarkeit statut disponibilité estado disponibilidad stato "
                    "disponibilità beschikbaarheid dostępność dostupnost статус состояние наличие".split())
_COLOURS_AND_SEASONS = frozenset("red blue green yellow black white grey gray brown orange purple pink spring summer autumn fall winter".split())
_YES_NO = frozenset(p for pair in SAYS.values() for side in pair for p in side) | NONE | _YES | _NO
LONGEST = 120   # characters of a shared value: patterns for numbers get slow on hundreds of digits, and no label's value of two parts is as long
_FROM = frozenset({"from", "origin", "departure", "departs", "departing", "start", "starts", "von", "ab"})
_TO = frozenset({"to", "destination", "arrival", "arrives", "arriving", "end", "ends", "nach", "bis"})
_ENDS = re.compile(r"(?:from|to|origin|destination)(?:_(?:place|town|city|station|stop|port|airport|harbour|harbor|location|point|village))?")
_WORD = re.compile(r"[^\W\d_]+")
_ABOUT_DAYS = frozenset({"day", "days", "date", "dates", "when", "weekday", "time"})


def _days(text: str) -> bool:
    """Whether a part of a value tells a day: a weekday's or a month's word that is not just a part of a name (``Sun Inn``, ``March Hall``)."""
    said = [w if w in WEEKDAYS or w in MONTHS else w.removesuffix("s") for w in _WORD.findall(text.casefold())]
    told = [w for w in said if w in WEEKDAYS or w in MONTHS]
    return bool(told) and (len(told) == len(said) or any(c.isdigit() for c in text) or any(w in WEEKDAYS and len(w) > 4 for w in told))


def _may_be_a_place(text: str) -> bool:
    """Whether every word can be a part of a place's name: none in small letters but the usual ones (``House of the Fen``, ``Village hall``), and
    no score or ratio."""
    said = [w.strip("()'\"’.,") for w in text.split()]
    return not text[:1].islower() and not re.search(r"\d:\d", text) and all(not w[:1].islower() or w in _SMALL or w in _PLACE for w in said)


def _may_be_a_person(text: str) -> bool:
    """Whether a text could be a person's first and last name: two to four words with a capital each, none of them a place's."""
    said = text.split()
    return 2 <= len(said) <= 4 and all(w[0].isupper() for w in said) and not _PLACE & {w.casefold() for w in said}


def _yes_or_no(text: str) -> bool:
    """Whether a text says a yes or no (``Not included``) or has a word that does (``Dogs allowed``)."""
    said = _WORD.findall(text.casefold())
    return " ".join(said) in _YES_NO or not _PLACE & set(said) and any(w in _YES_NO and w not in _SMALL for w in said)


def _is_a_state(text: str) -> bool:
    said = set(_WORD.findall(text.casefold()))
    return bool(said) and (said <= _NO_PLACE or bool(_SAYS_NOTHING.fullmatch(text.strip())) or _yes_or_no(text))


def _only_a_state(text: str) -> bool:
    """Whether a text is a state and nothing else: "available from Ana Novak" has a name behind it, and "Summer Brown" may be one."""
    said = _WORD.findall(text.casefold())
    return _is_a_state(text) and not _COLOURS_AND_SEASONS & set(said) and (
        " ".join(said) in _YES_NO or bool(_SAYS_NOTHING.fullmatch(text.strip())) or all(w in _NO_PLACE or w in _YES_NO for w in said))


def never_read(field: str, part: str, text: str) -> bool:
    """Whether a field that takes this part of a shared value never gets this text, as it tells a state and no place (``Sold``)."""
    return _is_a_state(text) and (part in _SIDES or part == "rest" and not _for_a_state(field))


def _for_a_state(field: str) -> bool:
    return bool(_STATES & set(_WORD.findall(field.casefold().replace("_", " "))))


def _no_place(text: str) -> bool:
    return _days(text) or _may_be_a_person(text) or _yes_or_no(text) or set(_WORD.findall(text.casefold())) <= _NO_PLACE


def _state(value: str, part: str, kind: str) -> str:
    """The state beside the one amount, number or time of a value, or alone in it; "" when there is none. An order's own list settles for an
    ``enum`` whether the text is one of its values."""
    pattern = {"time": _CLOCK, "amount": _PRICE, "number": _COUNT}[kind]
    found = list(pattern.finditer(value))
    if len(found) > 1:
        return ""
    pieces = _pieces(pattern.sub(" ; ", value))
    pieces = [x for x in (x.strip(" ;,()-–—") for x in pieces) if x]
    if not pieces or any(c.isdigit() for x in pieces for c in x) or not (part == "choice" and len(pieces) == 1 or all(map(_only_a_state, pieces))):
        return ""
    return ", ".join(pieces)


def _pieces(value: str) -> list[str]:
    m = _IN_BRACKETS.fullmatch(value)
    return [x.strip() for part in (m.groups() if m else (value,)) for x in _BETWEEN.split(part) if x.strip()]


def _rest(pieces: list[str], field: str) -> str | None:
    """What is left for the text; "" when it says more than one kind of thing, None when the cut itself is in doubt."""
    if any(not any(c.isalpha() for c in x) and not _PRICE.fullmatch(x) and not _CLOCK.fullmatch(x) for x in pieces):
        return None   # a number of its own: the other end of a range
    if any(_PRICE.search(x) or _CLOCK.search(x) or _SAYS_NOTHING.fullmatch(x) for x in pieces):
        return ""
    if any(not _days(x) and _no_place(x) for x in pieces):
        return ""
    if any(map(_days, pieces)) and not (_ABOUT_DAYS & set(field.casefold().split("_")) and all(map(_days, pieces))):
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
    words = before or after
    if _ANOTHER.search(value) or words and not (_may_be_a_place(re.sub(r" vs?\.? ", " ", words)) or _days(words) or _SAYS_NOTHING.fullmatch(words)):
        return None
    others = [*pieces[:i], *([words] if words else []), *pieces[i + 1:]]
    rest = _rest([x for x in others if not re.search(r"\d:\d", x)], field)
    return None if rest is None else (m[0].strip(), rest if all(_may_be_a_place(x) or _days(x) for x in others) else "")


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
    others = pieces[:i] + pieces[i + 1:]
    rest = _rest(others, field)
    return None if rest is None else (pieces[i], rest if all(_may_be_a_place(x) or _days(x) for x in others) else "")


def _side(value: str, which: str) -> str:
    if len(_ANY_DASH.findall(value)) != 1 or len(sides := _DASH.split(value)) != 2:
        return ""
    if any(not any(c.isalpha() for c in s) or _OF_A_JOURNEY.search(s) for s in sides) or sides[0][0].isupper() != sides[1][0].isupper():
        return ""
    if any(map(_no_place, sides)):
        return ""
    return sides[which == "after"].strip()


def cut(value: str, field: str, part: str, other: str) -> str:
    """The part of a shared value one field takes; "" when it isn't sure. ``field`` is the one the part is for."""
    if len(value) > LONGEST:
        return ""
    if part in _SIDES:
        return _side(value, part)
    rest = part in ("rest", "choice")
    kind = other if rest else part
    if rest and kind in ("time", "amount", "number") and (part == "choice" or _for_a_state(field)) and (state := _state(value, part, kind)):
        return state
    got = _at_a_time(value, field) if kind == "time" else _with_a_value(value, kind, field) if kind in ("amount", "number") else None
    return "" if got is None else (got[rest] or "")


def both_ends(field: str, label: str, value: str) -> bool:
    """Whether a value gives two places (``Alder - Brook``) to a field for one end of a way (``from``, ``to``, ``origin``), under a label
    that doesn't say which end: ``From: London - Victoria`` is one place."""
    if not _ENDS.fullmatch(field.casefold()) or any(c.isdigit() for c in value) or not _TWO_ENDS.search(value):
        return False
    said = set(_WORD.findall(label.casefold()))
    return bool(said & _FROM) == bool(said & _TO)
