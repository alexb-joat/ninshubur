# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""A page that was cut off: a server or a proxy sent the first part of a good page and stopped.

Such a page gives no items (the parser refuses it whole), so it changes nothing stored. Before 25 Dec 2026 it was read
like any other broken document: the source became ``suspect`` and everything it sent afterwards was held until a person
cleared it. Now the source recovers by itself after ``CLEAN_READS`` whole reads of the cut address, with these limits:

- only a page that ends in the middle of a feed or of a JSON document counts, and only while the source was ``ok``;
- the text that did arrive must trip no high content detector;
- while recovering, new items are held and items already shown keep their last good text; one edited to text a detector
  doubts is stored and held, as on any source;
- an address taken out of the config is no longer waited for;
- any high finding, schema drift or low reputation ends the recovery, and a person has to look;
- an address that stays cut, with no whole read between, is one fault; a new cut after a whole read counts again toward
  quarantine as before, and more than ``CUTS_A_WEEK`` faults in seven days need a person.
"""
from __future__ import annotations

import codecs
import hashlib
import json
import re
import xml.etree.ElementTree as ET
from xml.parsers import expat

from . import detectors

REASON = "a page was cut off"  # the source's health_reason while it recovers by itself
OFTEN = "pages cut off again and again"
STATE = "cut:"  # + the source's name, a key in ``meta``: {"since", "cuts", "spent", "pages": {fetch key: {"good"}}}
CLEAN_READS = 3
CUTS_A_WEEK = 3
WEEK_S = 7 * 86400
CODES = frozenset({"xml_malformed", "xml_empty", "not_json"})  # what a parser says of a page it could not finish

_AT_THE_END = frozenset(expat.errors.codes[m] for m in (
    expat.errors.XML_ERROR_NO_ELEMENTS, expat.errors.XML_ERROR_UNCLOSED_TOKEN, expat.errors.XML_ERROR_PARTIAL_CHAR,
    expat.errors.XML_ERROR_UNCLOSED_CDATA_SECTION))  # expat says these only when the input has run out
# the root element only: before it may stand white space, processing instructions and comments
_FEED = re.compile(r"(?:\s|<\?(?:(?!\?>).)*\?>|<!--(?:(?!-->).)*-->)*<(?:rss|feed|rdf:RDF)(?:[\s>/]|$)", re.DOTALL)
_DECLARATION = re.compile(r"<!(?:DOCTYPE|ENTITY)", re.IGNORECASE)


def config_mark(params: dict | None) -> str:
    """Tells whether a source's params are still those it had when its page was cut."""
    return hashlib.sha256(json.dumps(params or {}, sort_keys=True, default=str).encode()).hexdigest()[:16]


def _text(body: bytes) -> str | None:
    """The body as text, without a last character that was cut in two. None when it is not UTF-8 anywhere else."""
    try:
        return codecs.getincrementaldecoder("utf-8-sig")().decode(body, final=False)
    except UnicodeDecodeError:
        return None


def _json_cut(text: str) -> bool:
    if detectors.nesting_over(text, 64):
        return False
    try:
        json.loads(text)
    except json.JSONDecodeError as e:
        if e.msg.startswith("Extra data"):
            return False
        # an open string, or nothing but one half-written number or word after the place the reader gave up
        return e.msg.startswith("Unterminated string") or not re.search(r'[\s,:\[\]{}"]', text[e.pos:].rstrip())
    except (ValueError, RecursionError):
        return False
    return False


def _feed_cut(body: bytes, text: str) -> bool:
    if not _FEED.match(text) or _DECLARATION.search(text):
        return False
    try:
        ET.fromstring(body)  # noqa: S314 - no declaration anywhere in it, checked above
    except ET.ParseError as e:
        return e.code in _AT_THE_END
    except (ValueError, LookupError):
        return False
    return False


def looks_cut(body: bytes, *, allowlisted_hosts: tuple[str, ...] = ()) -> bool:
    """Whether ``body`` is the first part of a feed or a JSON document and carries nothing a high detector trips on. An
    empty body counts: it says nothing at all."""
    text = _text(body)
    if text is None:
        return False
    text = text.strip()
    if not text:
        return True
    if any(f.severity == "high" for f in detectors.scan_text(text, allowlisted_hosts=allowlisted_hosts)):
        return False
    if text[0] in "{[":
        return _json_cut(text)
    return text[0] == "<" and _feed_cut(body, text)
