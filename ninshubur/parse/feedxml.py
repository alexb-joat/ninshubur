"""RSS 2.0 and Atom 1.0 feeds: refuse what could hurt the XML parser *before* any parser runs, then read rows.

XML can declare its own entities (``<!ENTITY ...>``), point them at files or URLs, and nest them so a few
hundred bytes expand to gigabytes (billion laughs). The standard library's parser (expat) is not asked to
be careful about that here: a body that mentions ``<!DOCTYPE`` or ``<!ENTITY`` anywhere is refused as bytes,
and the parser never sees it. A feed has no use for either. Everything else that is checked first (size,
encoding, element count) is a plain byte or text test; only a body that passes all of them reaches
``xml.etree.ElementTree.fromstring``, and what comes back is walked again for depth.
"""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET  # noqa: S405 - nothing reaches the parser before refuse_before_parsing() has passed it

from ..detectors import Finding

MAX_ELEMENTS = 50_000  # "<" characters in the body, an upper bound on elements, comments and CDATA sections
MAX_DEPTH = 24         # real feeds nest 4 to 8 deep (rss > channel > item > ...)
ALLOWED_ENCODINGS = frozenset({"utf-8", "utf8", "us-ascii", "ascii", "iso-8859-1", "latin-1", "latin1"})

_DECL = re.compile(rb"^\s*<\?xml\s[^>]*?encoding\s*=\s*[\"']([A-Za-z0-9._-]{1,40})[\"']", re.IGNORECASE)
_DOCTYPE = re.compile(rb"<!\s*(DOCTYPE|ENTITY)", re.IGNORECASE)
_BOMS = (b"\xff\xfe", b"\xfe\xff", b"\x00\x00\xfe\xff", b"\xff\xfe\x00\x00")


def refuse_before_parsing(body: bytes, max_bytes: int) -> Finding | None:
    """A structure finding when the body must not reach an XML parser, else None. Pure byte tests, no parsing.

    Codes: ``xml_too_large``, ``xml_encoding`` (not UTF-8, ASCII or Latin-1, so the byte search below could be
    blinded), ``xml_doctype``, ``xml_entity``, ``xml_too_many_elements``, ``xml_empty``."""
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
    d = _DOCTYPE.search(body)
    if d:
        kind = d.group(1).decode("ascii").upper()
        return Finding("high", "xml_doctype" if kind == "DOCTYPE" else "xml_entity", f"<!{kind} declared at byte {d.start()}")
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

