# SPDX-License-Identifier: AGPL-3.0-or-later
# Part of Ninshubur; additional terms under section 7 of the licence are in NOTICE.
"""The baseline extractor: model-free and generic. It reads a page's HTML and answers the fields ``fields.py`` declares for a
source, the way anyone could with no knowledge of the site: no per-site code, no model call, no network.

A field is looked for, in this order, and the first answer wins:

1. JSON-LD: a key whose name is the field's name or label (``employment_type`` finds ``employmentType``; ``location``
   finds ``jobLocation``), a dict's text parts joined with commas; for a date field, a key with "date" in it.
2. ``<meta>`` tags: ``name``/``property`` with the usual prefixes (``citation_``, ``dc.``, ``og:``) taken off, matched the same way.
3. Label and value side by side: a line of the page's text that starts with one of the field's labels (its label in
   ``fields.py`` and the quoted names in its hint) and a colon, the value after it; or a line that is only the label, the
   value on the next line.

The value is then cut to the field's kind: a date is the first date the text holds (written ``YYYY-MM-DD``), a number is the
first run of digits, a choice is one of its declared choices, anything else is the text itself. A field that none of these
finds is ``""``: the scorer counts that as "no value", which agrees with an API that has none.

This is a floor, not a product: per-site recipes and a model are later steps, and a low score here is a finding, not a bug.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from html.parser import HTMLParser

from ..parse.htmltree import json_ld, parse_html
from .audit import Field

MAX_LINES = 20_000
MAX_LINE = 400
MAX_VALUE = 300
BLOCK_TAGS = frozenset({"p", "div", "li", "ul", "ol", "tr", "td", "th", "table", "tbody", "thead", "dt", "dd", "dl", "h1", "h2",
                        "h3", "h4", "h5", "h6", "section", "article", "header", "footer", "main", "nav", "aside", "br", "hr",
                        "label", "form", "blockquote", "figure", "figcaption", "title", "body", "html", "option", "summary"})
SKIP_TAGS = frozenset({"script", "style", "template", "iframe", "object", "embed", "svg", "noscript", "canvas", "head"})
META_PREFIX = re.compile(r"^(?:citation|bepress_citation|dc|dcterms|og|article|prism|twitter|eprints)[._:-]")
_WS = re.compile(r"\s+")


@dataclass(frozen=True)
class Hit:
    value: str
    via: str          # "json-ld", "meta", "label" or "" when nothing was found


NOTHING = Hit("", "")


# ---------------------------------------------------------------------------------------------------------------- page

class _Lines(HTMLParser):
    """The page's visible text as lines: a new line at each block-level tag; inline tags keep a line together."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.lines: list[str] = []
        self.cur: list[str] = []
        self.skip = 0

    def _break(self) -> None:
        t = _WS.sub(" ", "".join(self.cur)).strip()
        self.cur = []
        if t and len(self.lines) < MAX_LINES:
            self.lines.append(t[:MAX_LINE])

    def handle_starttag(self, tag, attrs):
        if tag in SKIP_TAGS:
            self.skip += 1
        elif tag in BLOCK_TAGS:
            self._break()

    def handle_endtag(self, tag):
        if tag in SKIP_TAGS:
            self.skip = max(0, self.skip - 1)
        elif tag in BLOCK_TAGS:
            self._break()

    def handle_data(self, data):
        if not self.skip:
            self.cur.append(data)          # as written, so "(<b>cpv</b>)" reads "(cpv)", as a browser shows it


def page_lines(body: bytes | str) -> list[str]:
    if isinstance(body, bytes):
        body = body.decode("utf-8", errors="replace")
    p = _Lines()
    try:
        p.feed(body)
        p.close()
    except Exception:  # noqa: BLE001, S110 - html.parser can raise on pathological input; what was read so far is used
        pass
    p._break()
    return p.lines


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", s.lower())


def _words(s: str) -> set[str]:
    s = re.sub(r"([a-z])([A-Z])", r"\1 \2", s)
    return {w for w in re.split(r"[^a-z0-9]+", s.lower()) if len(w) >= 4}


def _leaves(obj, key: str = "", out: list[tuple[str, str]] | None = None, depth: int = 0) -> list[tuple[str, str]]:
    """``(key, text)`` for every scalar in a JSON-LD structure and, for a dict or a list of scalars under a key, its
    parts joined: ``jobLocation`` gives "San Francisco, California, United States"."""
    out = [] if out is None else out
    if depth > 12 or len(out) > 5000:
        return out
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k.startswith("@"):
                continue
            if isinstance(v, (dict, list)):
                parts = _flat(v)
                if parts:
                    out.append((k, ", ".join(parts)))
            _leaves(v, k, out, depth + 1)
    elif isinstance(obj, list):
        for v in obj:
            _leaves(v, key, out, depth + 1)
    elif key and isinstance(obj, (str, int, float)) and not isinstance(obj, bool):
        out.append((key, str(obj)))
    return out


def _flat(obj, depth: int = 0) -> list[str]:
    if depth > 8:
        return []
    if isinstance(obj, dict):
        return [p for k, v in obj.items() if not k.startswith("@") for p in _flat(v, depth + 1)]
    if isinstance(obj, list):
        return [p for v in obj for p in _flat(v, depth + 1)]
    if isinstance(obj, (str, int, float)) and not isinstance(obj, bool) and str(obj).strip():
        return [str(obj).strip()]
    return []


@dataclass
class Page:
    ld: list[tuple[str, str]]
    meta: list[tuple[str, str]]
    lines: list[str]


def read_page(body: bytes | str) -> Page:
    doc = parse_html(body)
    ld: list[tuple[str, str]] = []
    for obj in json_ld(doc):
        _leaves(obj, "", ld)
    meta = []
    for n in doc.find_all("meta"):
        name = n.attrs.get("name") or n.attrs.get("property") or n.attrs.get("itemprop") or ""
        content = _WS.sub(" ", n.attrs.get("content", "")).strip()
        if name and content:
            meta.append((META_PREFIX.sub("", name.lower()), content))
    return Page(ld, meta, page_lines(body))


# ---------------------------------------------------------------------------------------------------------------- fields

def labels_of(f: Field) -> list[str]:
    """What the page may call this field: its label, the names quoted in its hint, its name spelled out."""
    out = [f.label]
    out += [q.strip().rstrip(":").strip() for q in re.findall(r'"([^"]{2,60})"', f.hint) if "not on the page" not in q.lower()]
    out.append(f.name.replace("_", " "))
    seen, res = set(), []
    for x in out:
        k = x.lower()
        if x and k not in seen:
            seen.add(k)
            res.append(x)
    return res


_MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")


def find_date(s: str) -> str:
    """The first date in ``s`` as YYYY-MM-DD (or YYYY-MM), or ""."""
    m = re.search(r"(?<!\d)(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})(?!\d)", s)
    if m and 1 <= int(m.group(2)) <= 12 and 1 <= int(m.group(3)) <= 31:
        return f"{m.group(1)}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"
    m = re.search(r"(?<!\d)(\d{1,2})[./](\d{1,2})[./](\d{4})(?!\d)", s)                      # day first, as EU pages write it
    if m and 1 <= int(m.group(2)) <= 12 and 1 <= int(m.group(1)) <= 31:
        return f"{m.group(3)}-{int(m.group(2)):02d}-{int(m.group(1)):02d}"
    m = re.search(r"(?<!\d)(\d{1,2})\s+([A-Za-z]{3,9})\.?,?\s+(\d{4})(?!\d)", s)             # 3 Dec 2024
    if m and m.group(2)[:3].lower() in _MONTHS:
        return f"{m.group(3)}-{_MONTHS.index(m.group(2)[:3].lower()) + 1:02d}-{int(m.group(1)):02d}"
    m = re.search(r"([A-Za-z]{3,9})\.?\s+(\d{1,2}),?\s+(\d{4})(?!\d)", s)                    # December 3, 2024
    if m and m.group(1)[:3].lower() in _MONTHS:
        return f"{m.group(3)}-{_MONTHS.index(m.group(1)[:3].lower()) + 1:02d}-{int(m.group(2)):02d}"
    return ""


def shape(f: Field, text: str) -> str:
    """``text`` cut to the field's kind; "" when it holds nothing of that kind."""
    text = _WS.sub(" ", text).strip()
    if not text:
        return ""
    if f.kind == "date":
        return find_date(text)
    if f.kind == "number":
        m = re.search(r"\d+", text)
        return m.group(0) if m else ""
    if f.kind == "choice":
        flat = _norm(text)
        for c in f.choices:
            if _norm(c) and _norm(c) in flat:
                return c
        return ""
    return text[:MAX_VALUE]


def _key_matches(key: str, names: set[str]) -> bool:
    k = _norm(key)
    return any(k == n or (len(n) >= 5 and k.endswith(n)) for n in names if n)


def _from_pairs(f: Field, pairs: list[tuple[str, str]]) -> str:
    names = {_norm(f.name), _norm(f.label)}
    for key, val in pairs:
        if _key_matches(key, names):
            v = shape(f, val)
            if v:
                return v
    if f.kind == "date":    # no key of that name: a key with "date" in it, the one sharing most words with the field first
        want = _words(f.name) | _words(f.label)
        cand = [(-(len(_words(k) & want)), i, v) for i, (k, v) in enumerate(pairs) if "date" in k.lower()]
        for _, _, val in sorted(cand):
            v = shape(f, val)
            if v:
                return v
    return ""


def _from_lines(f: Field, lines: list[str]) -> str:
    for label in labels_of(f):
        lab = label.lower()
        for i, line in enumerate(lines):
            low = line.lower()
            if low.startswith(lab):
                rest = line[len(label):].strip()
                if rest.startswith(":"):
                    v = rest[1:].strip()
                    if not v and i + 1 < len(lines):
                        v = lines[i + 1]
                elif not rest and i + 1 < len(lines):
                    v = lines[i + 1]
                else:
                    continue
                v = shape(f, v)
                if v:
                    return v
    return ""


def extract_field(f: Field, page: Page) -> Hit:
    for via, fn, src in (("json-ld", _from_pairs, page.ld), ("meta", _from_pairs, page.meta), ("label", _from_lines, page.lines)):
        v = fn(f, src)
        if v:
            return Hit(v, via)
    return NOTHING


def extract(body: bytes | str, fields: tuple[Field, ...]) -> dict[str, Hit]:
    page = read_page(body)
    return {f.name: extract_field(f, page) for f in fields}
