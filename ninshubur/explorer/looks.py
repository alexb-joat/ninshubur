# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""What a page that answered 200 is really worth: whether a record on it is still live. No model, no network, no state.

On doubt the record is kept: a live job or event that goes missing costs more than a dead one that slips through."""
from __future__ import annotations

import re

from ..schemas import parse_when
from .phrases import BODIES, HEADS

DAY = 86400
# A date is over once it has ended everywhere: a day alone parses as midnight UTC, and that day still runs at UTC-12 until
# 36 hours later. A time with a zone is exact and gets the same margin, so no zone or missing clock closes a record early.
ENDED_EVERYWHERE = 36 * 3600
NO_END = 30 * DAY          # an event that names no end may be a season or an exhibition: its start has to be this old
EARLIEST = 31_536_000      # 1971-01-01: an older date is a placeholder (1970-01-01, 1900-01-01), not one anyone meant


SHORT = 1500   # a failure sentence counts only on a page with less visible text than this
EMPTY = 100    # less than this, no record, few links and a script that was not run: nothing was there to read
FEW_LINKS = 5
_PARTS = re.compile(r"\s+[|\-–—·]\s+")
# Before a closed sentence, in the same sentence and close to it; after it. In doubt the job stays open.
_CONDITION = re.compile(r"\b(until|unless|once|if|when|whether|after|before)\b[^.!?;\n]{0,40}\Z", re.I)
_ONE_WAY = re.compile(r"\s+by\s+(e-?mail|post|phone|fax)\b", re.I)
SAID = {  # what the person is told, by code
    "page_bot_check": "the page asks to prove a human is there; it is left alone",
    "page_login_wall": "the page asks for a sign-in; it is left alone",
    "page_consent_wall": "the page asks for consent before it shows anything; it is left alone",
    "page_not_found": "the page says it was not found, though it answered 200",
    "page_closed": "the page says the job is closed",
    "page_maintenance": "the site says it is down for maintenance",
    "page_empty": "the page holds no text without its scripts",
    "body_too_large": "the page is over the size cap and was not read; its site goes on",
}
WALLS = frozenset({"page_bot_check", "page_login_wall", "page_consent_wall"})  # no link is followed off one


def judge(page, at: float) -> str:
    """The code of a parsed page that holds nothing usable, or "". A page with a live record is not judged: it gave what it
    was read for. A page cut off by the parser is not judged either."""
    if page.limited:
        return ""
    if page.records:
        only = page.records[0] if len(page.records) == 1 else None
        if only is None or only.get("type") != "hiring":
            return ""
        if lapsed(only, at) == "closed":
            return "page_closed"
        if _still_to_close(only, at):  # the job's own date beats a sentence about closing
            return ""
    text = page.text.strip()
    if len(text) < SHORT:
        heads = [part.strip() for h in (page.title, page.heading) for part in _PARTS.split(h) if part.strip()]
        for code, pattern in BODIES:
            if code == "page_closed" and _says_closed(pattern, text):
                return code
        if page.records:
            return ""
        for code, pattern in HEADS:
            if any(pattern.fullmatch(h) for h in heads):
                return code
        for code, pattern in BODIES:
            if code != "page_closed" and pattern.search(text):  # closed was asked above
                return code
    if not page.records and page.scripted and len(text) < EMPTY and len(page.links) < FEW_LINKS:
        return "page_empty"
    return ""


def _says_closed(pattern: re.Pattern, text: str) -> bool:
    """Whether some closed sentence says it outright: not as a condition or a time yet to come ("open until the position
    has been filled"), and not about one way of applying ("no longer accepting applications by post")."""
    return any(not _CONDITION.search(text, 0, m.start()) and not _ONE_WAY.match(text, m.end()) for m in pattern.finditer(text))


def _still_to_close(r: dict, at: float) -> bool:
    """Whether job ``r`` names a closing date that is still to come."""
    start, end = parse_when(r.get("start") or None), parse_when(r.get("end") or None)
    if end is None or end < EARLIEST or start is not None and end < start:
        return False
    return end + ENDED_EVERYWHERE >= at


def lapsed(r: dict, at: float) -> str:
    """Why record ``r`` is no longer live at ``at``: ``closed`` (a job past its ``validThrough``), ``over`` (an event that has
    ended), ``cancelled``, or "" when it is live or nothing says otherwise. A postponed event is kept whatever its date."""
    status = r.get("status")
    if status == "cancelled":
        return "cancelled"
    start, end = parse_when(r.get("start") or None), parse_when(r.get("end") or None)
    if r.get("type") == "hiring":  # its start is the day it was posted
        if end is None or end < EARLIEST or start is not None and end < start:
            return ""
        return "closed" if end + ENDED_EVERYWHERE < at else ""
    if status == "postponed":
        return ""
    last = max((t for t in (start, end) if t is not None), default=None)
    if last is None or last < EARLIEST:
        return ""
    return "over" if last + (ENDED_EVERYWHERE if end is not None else NO_END) < at else ""
