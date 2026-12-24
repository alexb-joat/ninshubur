# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""What a page shows with a label beside it, for the fields of an order: ``Condition | Good`` in a table, ``Deadline: 1 March`` in a list.

About half of web pages carry no structured data, and many that do give only a name, a link and a price there. This reads the rest where the
page itself says what a value is. A label counts for a field only when it has the field's own words (``matches``); a few words that mean the
same on any page (``where`` and ``place``) count as one. Nothing is guessed: a label with two different values on one page gives none.

It runs inside the parser sandbox, on the parsed page, and every walk is bounded by a budget of nodes. Hidden parts, menus, side boxes and
footers are not read, nor is a list that has a column or label for a person's contact details."""
from __future__ import annotations

import re
from collections.abc import Callable, Iterator
from datetime import date

from ..parse.htmltree import Doc, Node, in_page_order

VISITS = 200_000       # nodes one page's labels may visit, all walks together
MAX_ROWS = 50          # extract.MAX_RECORDS (a test keeps the two equal)
MAX_VALUE = 500        # extract.MAPPED_CAPS["value"] (a test keeps the two equal)
MAX_LABEL = 40
MAX_HEADINGS = 500     # a page with more headings of one level is not read as cards
_WS = re.compile(r"\s+")
_WORD = re.compile(r"[^\W_]+")
_HIDING_STYLE = re.compile(r"display\s*:\s*none|visibility\s*:\s*hidden", re.I)
_FILLER = re.compile(r"[-–—?]*|n/a|null|undefined", re.I)
_ASIDE = frozenset({"nav", "aside", "footer", "select", "button", "template", "noscript", "script", "style", "head"})
_STRUCK = frozenset({"s", "del", "strike"})   # what the page takes back
_BLOCKS = frozenset({"p", "div", "li", "ul", "ol", "dl", "dt", "dd", "table", "tbody", "thead", "tr", "td", "th", "section", "article",
                     "h1", "h2", "h3", "h4", "h5", "h6", "form", "main", "header"})
_LINES = frozenset({"li", "p", "div", "span", "dd", "td"})   # where a "Label: value" line may stand
_STOP = frozenset({"a", "an", "the", "of", "or", "and", "in", "for", "to", "on", "by", "is"})
_GENERAL = frozenset({"date", "number", "type", "time", "total", "name"})   # alone, such a label does not say which one it means
_EXTRA = frozenset({"asking", "current", "date"})                           # "asking price" is the price, "closing date" the deadline
_PHRASES = (("apply by", "deadline"), ("closing date", "deadline"), ("due date", "deadline"))
_SAME = {w: g[0] for g in (("place", "location", "where", "town", "city", "venue"), ("price", "cost"), ("deadline", "closes"),
                           ("licence", "license"), ("length", "duration"), ("colour", "color")) for w in g}
_NAMES = frozenset({"name", "title", "item"})
_PEOPLE = frozenset({"email", "mail", "phone", "telephone", "tel", "mobile", "role"})
_PERSONAL = _PEOPLE | {"contact"}   # no label like these is read for any field: an order's person fields are off


_MONTHS = {m[:n]: i for i, m in enumerate(("january", "february", "march", "april", "may", "june", "july", "august", "september", "october",
                                           "november", "december"), 1) for n in (3, len(m))} | {"sept": 9}
_NUMBERS = re.compile(r"([0-9]{1,2})([/.-])([0-9]{1,2})\2([0-9]{4})")
_DAY_MONTH = re.compile(r"([0-9]{1,2})(?:st|nd|rd|th)? ([a-z]+)\.?,? ([0-9]{4})")
_MONTH_DAY = re.compile(r"([a-z]+)\.? ([0-9]{1,2})(?:st|nd|rd|th)?,? ([0-9]{4})")


def _iso(year: str, month: int, day: str) -> str | None:
    try:
        return date(int(year), month, int(day)).isoformat()
    except ValueError:
        return None


def dates(texts: list[str]) -> list[str]:
    """The dates one list writes under one label, as year-month-day; a text that is no date stays as it is. ``5/1/2027`` is a day in January
    or in May: it is read only when another date of the same list shows which comes first (``14/1/2027``) and none says the other."""
    numbers = [m for t in texts if (m := _NUMBERS.fullmatch(t))]
    first, second = any(int(m[1]) > 12 for m in numbers), any(int(m[3]) > 12 for m in numbers)
    out = []
    for t in texts:
        got = None
        if (m := _NUMBERS.fullmatch(t)) and first != second:
            got = _iso(m[4], int(m[3]), m[1]) if first else _iso(m[4], int(m[1]), m[3])
        elif (m := _DAY_MONTH.fullmatch(t.casefold())) and m[2] in _MONTHS:
            got = _iso(m[3], _MONTHS[m[2]], m[1])
        elif (m := _MONTH_DAY.fullmatch(t.casefold())) and m[1] in _MONTHS:
            got = _iso(m[3], _MONTHS[m[1]], m[2])
        out.append(got or t)
    return out


def _dated(recs: list[dict[str, str]], names: list[str]) -> None:
    for name in names:
        of = [r for r in recs if name in r]
        for r, v in zip(of, dates([r[name] for r in of]), strict=True):
            r[name] = v


def words(label: str) -> list[str]:
    """The words that say what a label means, in order: small letters, one form for words that mean the same, no filler words."""
    text = " ".join(_WORD.findall(label.casefold()))
    for phrase, word in _PHRASES:
        text = re.sub(rf"\b{phrase}\b", word, text)
    out = []
    for w in text.split():
        if w not in _STOP:
            w = _SAME.get(w, w)
            out.append(w[:-1] if len(w) > 3 and w.endswith("s") and not w.endswith("ss") else w)
    return out


def matches(field: str, label: str) -> bool:
    """Whether a label on a page names an order's field: the same words in any order; or fewer of them, when they have the field's main
    word: ``Deadline`` for ``application_deadline``, ``Rooms`` or ``Number`` of ``number_of_rooms``, any of the words in ``fee_or_stipend``."""
    parts = field.casefold().split("_")
    f, said = words(field.replace("_", " ")), words(label)
    if not f or not said or _PERSONAL & {*f, *said}:
        return False
    if set(said) == set(f) or set(f) < set(said) and set(said) - set(f) <= _EXTRA:
        return True
    if not set(said) < set(f) or set(said) <= _GENERAL:
        return False
    if "or" in parts:
        return True
    mains = [words(part.replace("_", " ")) for part in field.casefold().split("_of_")]
    return any(m and m[-1] in said for m in mains)


def _said_in_full(field: str, label: str) -> bool:
    return matches(field, label) and set(words(label)) == set(words(field.replace("_", " ")))


def _hides(n: Node) -> bool:
    a = n.attrs
    return "hidden" in a or a.get("aria-hidden", "").strip().lower() == "true" or bool(_HIDING_STYLE.search(a.get("style", "")))


def _walk(root: Node, budget: list[int]) -> Iterator[Node]:
    """The nodes a reader sees below ``root``, in page order, without menus, side boxes and footers."""
    stack = list(reversed(root.children))
    while stack and budget[0] > 0:
        n = stack.pop()
        budget[0] -= 1
        if n.tag in _ASIDE or _hides(n):
            continue
        yield n
        stack.extend(reversed(n.children))


def _lines(node: Node, budget: list[int]) -> list[str]:
    """A node's visible text without what is struck through, a line for each ``br``."""
    parts: list[str] = []
    total, stack = 0, [node]
    while stack and total <= 8 * MAX_VALUE and budget[0] > 0:
        n = stack.pop()
        if isinstance(n, str):
            parts.append(_WS.sub(" ", n))
            total += len(n)
            continue
        budget[0] -= 1
        if n.tag == "br":
            parts.append("\n")
        elif n.tag not in _STRUCK and not _hides(n):
            stack.extend(reversed(in_page_order(n)))
    return [t for t in (_WS.sub(" ", line).strip() for line in " ".join(parts).split("\n")) if t]


def text_of(node: Node, budget: list[int]) -> str:
    """The node's visible text as one value; "" when it is a filler or too long for a value (a cut value would be a wrong one)."""
    text = " ".join(_lines(node, budget))
    return "" if len(text) > MAX_VALUE or _FILLER.fullmatch(text) else text


def _cells(row: Node) -> list[Node]:
    return [c for c in row.children if c.tag in ("td", "th") and not _hides(c)]


def _rows(table: Node, budget: list[int]) -> list[Node]:
    """The table's rows; [] when it holds another table."""
    out = []
    for n in _walk(table, budget):
        if n.tag == "table":
            return []
        if n.tag == "tr":
            out.append(n)
    return out


def _pairs(nodes: list[Node], budget: list[int]) -> list[tuple[str, str, Node]]:
    """Each label with its value, and the node it stands in: ``dt`` and ``dd``, a row of one ``th`` and one ``td``, a "Label: value" line."""
    out = []
    for n in nodes:
        if budget[0] <= 0:
            break
        if n.tag in ("dl", "div"):
            for dt, dd, more in zip(n.children, n.children[1:], [*n.children[2:], None], strict=False):
                if dt.tag == "dt" and dd.tag == "dd" and (more is None or more.tag != "dd") and not _hides(dt) and not _hides(dd):
                    out.append((text_of(dt, budget), text_of(dd, budget), dt))
        if n.tag == "tr":
            cells = _cells(n)
            if [c.tag for c in cells] == ["th", "td"]:
                out.append((text_of(cells[0], budget), text_of(cells[1], budget), n))
        elif n.tag in _LINES and not any(c.tag in _BLOCKS for c in n.children):
            if n.tag == "span" and n.parent is not None and n.parent.tag in _LINES:
                continue   # read with the line it is a part of
            for line in _lines(n, budget):
                label, colon, value = line.partition(":")
                value = value.strip()
                if (colon and 0 < len(label) <= MAX_LABEL and value and len(value) <= MAX_VALUE and not value.startswith("//")
                        and not re.search(r"\w:(\s|$)", value)):   # two labels on one line: where the first value ends is not said
                    out.append((label, "" if _FILLER.fullmatch(value) else value, n))
    return [(label.rstrip(" :?"), value, n) for label, value, n in out if 0 < len(label) <= MAX_LABEL + 2]


def _taken(pairs: list[tuple[str, str]], names: list[str]) -> dict[str, str]:
    """The value of each field whose label is there with one value only. The field's exact words go before fewer of them."""
    out: dict[str, str] = {}
    for name in names:
        exact = {v for label, v in pairs if v and _said_in_full(name, label)}
        found = exact or {v for label, v in pairs if v and matches(name, label)}
        if len(found) == 1:
            [out[name]] = found
    return out


def _of_people(labels: list[str]) -> bool:
    return any(_PEOPLE & {w for w in _WORD.findall(label.casefold())} for label in labels)


def beside(doc: Doc, names: list[str], budget: list[int], dated: list[str]) -> dict[str, str]:
    """The fields a page about one thing shows with their labels. Not read: what stands in a block with a linked heading of its own (another
    thing the page mentions), and a label that is there more than twice (a list's)."""
    nodes = list(_walk(doc.root, budget))
    own: set[int] = set()
    for h in (n for n in nodes if n.tag == "h1"):
        own.update({id(h)} | {id(a) for a in h.ancestors()})
    others: set[int] = set()
    for h in (n for n in nodes if n.tag in ("h2", "h3", "h4", "h5", "h6")):
        up = list(h.ancestors())
        if any(a.tag == "a" for a in up) or any(c.tag == "a" and c.attrs.get("href") for c in _walk(h, budget)):
            for a in up:
                if id(a) in own or id(a) in others:
                    break
                others.add(id(a))
    pairs = [(label, v) for label, v, n in _pairs(nodes, budget) if id(n) not in others and not any(id(a) in others for a in n.ancestors())]
    if budget[0] <= 0:
        return {}
    times: dict[str, int] = {}
    for label, _ in pairs:
        key = " ".join(words(label))
        times[key] = times.get(key, 0) + 1
    rec = _taken([(label, v) for label, v in pairs if times[" ".join(words(label))] <= 2], names)
    _dated([rec], dated)
    return rec


def _href(nodes: list[Node], link: Callable[[str], str | None]) -> str | None:
    """The one address the links in these nodes give; None when there is none or several."""
    found = {u for n in nodes if n.tag == "a" and n.attrs.get("href") and (u := link(n.attrs["href"]))}
    return found.pop() if len(found) == 1 else None


def _enough(rec: dict[str, str], names: list[str]) -> bool:
    return bool(rec) and 2 * len(rec) >= len(names)


def _table(rows: list[Node], names: list[str], link, budget: list[int]) -> list[tuple[str, str | None, dict[str, str]]]:
    head = _cells(rows[0]) if rows else []
    if len(head) < 2 or any(c.tag != "th" for c in head):
        return []
    labels = [text_of(c, budget) for c in head]
    if _of_people(labels):
        return []
    called = [i for i, label in enumerate(labels) if set(words(label)) and set(words(label)) <= _NAMES]
    at: dict[str, int] = {}
    for name in names:
        exact = [i for i, label in enumerate(labels) if _said_in_full(name, label)]
        found = exact or [i for i, label in enumerate(labels) if matches(name, label)]
        if len(found) == 1:
            at[name] = found[0]
    if len(called) != 1 or not _enough(dict.fromkeys(at, ""), names):
        return []
    out = []
    for row in rows[1:]:
        cells = _cells(row)
        if budget[0] <= 0 or len(out) >= MAX_ROWS:
            break
        if len(cells) != len(head) or any(c.attrs.get("colspan") or c.attrs.get("rowspan") for c in cells):
            continue   # which column a cell belongs to is not sure
        cell = cells[called[0]]
        name = "" if any(n.tag in _STRUCK for n in _walk(cell, budget)) else text_of(cell, budget)
        if name:
            out.append((name, _href(list(_walk(cell, budget)), link), {f: v for f, i in at.items() if (v := text_of(cells[i], budget))}))
    return out


def _cards(nodes: list[Node], level: str, names: list[str], link, budget: list[int]) -> list[tuple[str, str | None, dict[str, str]]]:
    """Blocks with one heading of this level each: the heading is the name, the labels in the block give the values."""
    heads = [n for n in nodes if n.tag == level]
    if not 2 <= len(heads) <= MAX_HEADINGS:
        return []
    holds: dict[int, int] = {}
    for h in heads:
        for a in h.ancestors():
            holds[id(a)] = holds.get(id(a), 0) + 1
    out = []
    for h in heads:
        card = h
        while card.parent is not None and holds[id(card.parent)] == 1:
            card = card.parent
        if card is h or budget[0] <= 0 or len(out) >= MAX_ROWS:
            continue
        pairs = [(label, v) for label, v, _ in _pairs(list(_walk(card, budget)), budget)]
        name = "" if any(n.tag in _STRUCK for n in _walk(h, budget)) else text_of(h, budget)
        rec = _taken(pairs, names)
        if name and _enough(rec, names) and not _of_people([label for label, _ in pairs]):
            around = [a for a in h.ancestors() if a.tag == "a"][:1]
            out.append((name, _href([*around, *_walk(h, budget)], link), rec))
    return out if len(out) >= 2 else []


def rows(doc: Doc, names: list[str], link: Callable[[str], str | None], budget: list[int],
         dated: list[str]) -> list[tuple[str, str | None, dict[str, str]]]:
    """The things a page lists with labels, each with its name, its link (None when its name has none) and the fields read. First the tables
    with a row of headings, then blocks with a heading each. Only a list that has a name and at least half of the order's fields."""
    nodes = list(_walk(doc.root, budget))
    out = []
    for t in nodes:
        if t.tag == "table":
            found = _table(_rows(t, budget), names, link, budget)
            _dated([rec for _, _, rec in found], dated)
            out += found
    for level in ("h2", "h3", "h4"):
        if not out:
            out = _cards(nodes, level, names, link, budget)
            _dated([rec for _, _, rec in out], dated)
    return out[:MAX_ROWS] if budget[0] > 0 else []
