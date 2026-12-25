# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""RSS 2.0 and Atom 1.0 feeds: refuse what could hurt the XML parser *before* any parser runs, then read rows.

XML can declare its own entities (``<!ENTITY ...>``), point them at files or URLs, and nest them so a few
hundred bytes expand to gigabytes (billion laughs). The standard library's parser (expat) is not asked to
be careful about that here: a body with a declaration before its root element is refused as bytes, and the
parser never sees it. A feed has no use for one. XML allows a DOCTYPE (and the ENTITY declarations inside it)
only there, in the prolog: after the root element starts, expat rejects ``<!DOCTYPE`` or ``<!ENTITY`` as not
well-formed at the marker itself, before reading any of it. So ``<!DOCTYPE html>`` quoted inside a post's CDATA
or a comment is text, not a declaration, and the feed is read. Everything else that is checked first (size,
encoding, element count) is a plain byte or text test; only a body that passes all of them reaches
``xml.etree.ElementTree.fromstring``, and what comes back is walked again for depth.
"""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET  # noqa: S405 - nothing reaches the parser before refuse_before_parsing() has passed it
from dataclasses import dataclass, field
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit

from ..detectors import Finding
from ..schemas import parse_when
from .htmltree import DROP, VOID

MAX_ELEMENTS = 50_000  # "<" characters in the body, an upper bound on elements, comments and CDATA sections
MAX_DEPTH = 24         # real feeds nest 4 to 8 deep (rss > channel > item > ...)
LATIN1 = frozenset({"iso-8859-1", "latin-1", "latin1"})
ALLOWED_ENCODINGS = LATIN1 | {"utf-8", "utf8", "us-ascii", "ascii"}

_DECL = re.compile(rb"^\s*<\?xml\s[^>]*?encoding\s*=\s*[\"']([A-Za-z0-9._-]{1,40})[\"']", re.IGNORECASE)
_DOCTYPE = re.compile(rb"<!\s*(DOCTYPE|ENTITY)", re.IGNORECASE)
_BOMS = (b"\xff\xfe", b"\xfe\xff", b"\x00\x00\xfe\xff", b"\xff\xfe\x00\x00")
_XML_SPACE = b" \t\r\n"


def _declaration_before_root(body: bytes) -> int | None:
    """Byte offset of a ``<!`` that is not a comment before the root element starts, else None.

    The prolog may hold only white space, processing instructions (``<?...?>``), comments (``<!--...-->``) and the
    DOCTYPE. Each is skipped to its first closing marker, as expat does. Anything else ends the walk: a start tag
    (``<`` then a name character) is the root element, after which expat itself rejects a declaration. Whatever this
    walk does not recognise (text, ``<`` then a space, an unclosed comment) falls back to searching the whole rest of
    the body, so an odd body is refused rather than let through."""
    i, n = 0, len(body)
    while i < n:
        if body[i] in _XML_SPACE:
            i += 1
        elif body.startswith(b"<?", i):
            end = body.find(b"?>", i + 2)
            if end < 0:
                break
            i = end + 2
        elif body.startswith(b"<!--", i):
            end = body.find(b"-->", i + 4)
            if end < 0:
                break
            i = end + 3
        elif body.startswith(b"<!", i):
            return i
        elif body.startswith(b"<", i) and i + 1 < n and (chr(body[i + 1]).isalpha() or body[i + 1] in b"_:" or body[i + 1] >= 0x80):
            return None  # the root element's start tag
        else:
            break
    d = _DOCTYPE.search(body, i)
    return d.start() if d else None


def declares_latin1(body: bytes) -> bool:
    """Whether the body's XML declaration names Latin-1, in which any byte is a character."""
    m = _DECL.match(body)
    return bool(m) and m.group(1).decode("ascii").lower() in LATIN1


def refuse_before_parsing(body: bytes, max_bytes: int) -> Finding | None:
    """A structure finding when the body must not reach an XML parser, else None. Pure byte tests, no parsing.

    Codes: ``xml_too_large``, ``xml_encoding`` (not UTF-8, ASCII or Latin-1, so the byte search below could be
    blinded), ``xml_doctype``, ``xml_entity`` (a declaration before the root element), ``xml_too_many_elements``,
    ``xml_empty``."""
    if len(body) > max_bytes:
        return Finding("high", "xml_too_large", f"{len(body)} bytes over {max_bytes}")
    if body.startswith(b"\xef\xbb\xbf"):
        body = body[3:]
    if not body.strip():
        return Finding("high", "xml_empty", "no content")
    if body.startswith(_BOMS) or b"\x00" in body:
        return Finding("high", "xml_encoding", "UTF-16/32 or NUL bytes")  # a wide encoding would hide "<!DOCTYPE" from the search
    m = _DECL.match(body)
    if m and m.group(1).decode("ascii").lower() not in ALLOWED_ENCODINGS:
        return Finding("high", "xml_encoding", m.group(1).decode("ascii")[:40])
    at = _declaration_before_root(body)
    if at is not None:
        d = _DOCTYPE.match(body, at)
        kind = d.group(1).decode("ascii").upper() if d else "DOCTYPE"  # any other <! here (<!ELEMENT, <![CDATA[) counts as one
        return Finding("high", "xml_doctype" if kind == "DOCTYPE" else "xml_entity",
                       f"<!{kind if d else body[at + 2:at + 12].decode('latin-1')} declared before the root element, at byte {at}")
    if body.count(b"<") > MAX_ELEMENTS:
        return Finding("high", "xml_too_many_elements", f"over {MAX_ELEMENTS}")
    return None


def parse_xml(body: bytes, max_bytes: int) -> tuple[ET.Element | None, Finding | None]:
    """The root element of a body that passed ``refuse_before_parsing``, or (None, finding)."""
    f = refuse_before_parsing(body, max_bytes)
    if f:
        return None, f
    try:
        root = ET.fromstring(body)  # noqa: S314 - only reachable after refuse_before_parsing() returned None
    except (ET.ParseError, ValueError, RecursionError, MemoryError) as e:
        return None, Finding("high", "xml_malformed", str(e)[:80])
    depth, stack = 0, [(root, 1)]
    while stack:
        el, d = stack.pop()
        depth = max(depth, d)
        if depth > MAX_DEPTH:
            return None, Finding("high", "xml_too_deep", f"over {MAX_DEPTH} levels")
        stack.extend((c, d + 1) for c in el)
    return root, None


# --- rows ---------------------------------------------------------------------------------------
ATOM = "{http://www.w3.org/2005/Atom}"
MAX_ENTRIES_READ = 2_000  # entries turned into rows; the schema's max_items then flags anything over its own, lower cap
MAX_RAW_TEXT = 20_000     # characters of one element looked at before the schema's own, much lower, caps
_BREAKS = frozenset({"p", "div", "li", "br", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "blockquote", "pre", "ul", "ol", "table"})


@dataclass
class FeedRead:
    rows: list[dict] = field(default_factory=list)
    findings: list[Finding] = field(default_factory=list)
    format: str = ""  # "rss" | "atom" | ""


class _Reducer(HTMLParser):
    """Summary HTML to plain text, in document order; script, style and the other DROP elements are discarded.
    (``htmltree.Node.text`` is not used: it lists a node's own text before its children's, which scrambles a
    sentence with inline markup.) Nothing is normalised here: hidden characters stay visible to the schema's
    detectors."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.skip = 0  # depth inside a dropped element

    def handle_starttag(self, tag, attrs):
        if tag in DROP and tag not in VOID:  # <embed> has no end tag: counting it would drop the rest of the summary
            self.skip += 1
        elif not self.skip and tag in _BREAKS:
            self.parts.append(" ")

    def handle_startendtag(self, tag, attrs):  # <br/>, <svg/>: opens nothing that needs closing
        if not self.skip and tag in _BREAKS:
            self.parts.append(" ")

    def handle_endtag(self, tag):
        if tag in DROP and tag not in VOID:
            self.skip = max(0, self.skip - 1)
        elif not self.skip and tag in _BREAKS:
            self.parts.append(" ")

    def handle_data(self, data):
        if not self.skip:
            self.parts.append(data)


def html_to_text(raw: str) -> str:
    r = _Reducer()
    try:
        r.feed(raw[:MAX_RAW_TEXT])
        r.close()
    except Exception:  # noqa: BLE001, S110 - html.parser can raise on pathological input; what was read so far is kept
        pass
    return "".join(r.parts)


def _text(el: ET.Element | None) -> str | None:
    if el is None:
        return None
    t = "".join(el.itertext())[:MAX_RAW_TEXT].strip()
    return t or None


XML_BASE = "{http://www.w3.org/XML/1998/namespace}base"


def _full(link: str | None, url: str, *elements: ET.Element | None) -> str | None:
    """``link`` as a whole address: a relative one is read against the feed's own, or an ``xml:base`` on the way down to it.
    No link stays no link, never the feed's address."""
    if not link or not link.strip():
        return None
    try:
        if urlsplit(link.strip()).scheme:  # whole already: as written, so an entry stored before is the same entry
            return link
        for el in elements:
            if el is not None and el.get(XML_BASE):
                url = urljoin(url, el.get(XML_BASE, "").strip())
        return urljoin(url, link.strip())
    except ValueError:  # not an address at all: the schema says so
        return link


def _rss_date(item: ET.Element) -> str | None:
    """``pubDate``, or ``dc:date`` where there is none or it cannot be read ("Di, 01 Dez 2026")."""
    pub, dc = _text(item.find("pubDate")), _text(item.find("{http://purl.org/dc/elements/1.1/}date"))
    return dc if dc and parse_when(pub) is None and parse_when(dc) is not None else pub


def _rss_rows(root: ET.Element, url: str) -> list[dict]:
    rows: list[dict] = []
    channel = root.find("channel")
    for item in root.findall("./channel/item")[:MAX_ENTRIES_READ]:
        link = _full(_text(item.find("link")), url, root, channel, item, item.find("link"))
        guid = item.find("guid")
        # A guid is a permalink unless it says otherwise (RSS 2.0), and then it is the entry's address when no link is.
        if link is None and guid is not None and guid.get("isPermaLink", "true") != "false":
            permalink = (_text(guid) or "").strip()
            link = permalink if permalink.startswith("https://") else None
        rows.append({
            "id": _text(item.find("guid")) or link,
            "title": _text(item.find("title")),
            "link": link,
            "published": _rss_date(item),
            "summary": html_to_text(_text(item.find("description")) or "") or None,
        })
    return rows


def _atom_link(entry: ET.Element, url: str, root: ET.Element) -> str | None:
    for el in entry.findall(f"{ATOM}link"):
        if el.get("rel", "alternate") == "alternate" and el.get("href"):
            return _full(el.get("href", ""), url, root, entry, el)
    return None


def _atom_rows(root: ET.Element, url: str) -> list[dict]:
    rows: list[dict] = []
    for e in root.findall(f"{ATOM}entry")[:MAX_ENTRIES_READ]:
        body = e.find(f"{ATOM}summary")
        if body is None:
            body = e.find(f"{ATOM}content")
        rows.append({
            "id": _text(e.find(f"{ATOM}id")),
            "title": _text(e.find(f"{ATOM}title")),
            "link": _atom_link(e, url, root),
            "published": _text(e.find(f"{ATOM}published")),
            "updated": _text(e.find(f"{ATOM}updated")),
            "summary": html_to_text(_text(body) or "") or None,
        })
    return rows


def read_feed(body: bytes, max_bytes: int, url: str = "") -> FeedRead:
    """Rows (plain strings, nothing validated yet) from an RSS 2.0 or Atom 1.0 body, or a finding saying why not.
    Only these fields are read: id, title, link, published, updated, summary. No author, no person field."""
    out = FeedRead()
    root, finding = parse_xml(body, max_bytes)
    if finding:
        out.findings.append(finding)
        return out
    if root.tag == "rss":
        out.format, out.rows = "rss", _rss_rows(root, url)
    elif root.tag == f"{ATOM}feed":
        out.format, out.rows = "atom", _atom_rows(root, url)
    else:
        out.findings.append(Finding("high", "xml_not_a_feed", f"root element {root.tag[:60]!r}"))
    out.rows = [{k: v for k, v in r.items() if v is not None} for r in out.rows]
    return out

