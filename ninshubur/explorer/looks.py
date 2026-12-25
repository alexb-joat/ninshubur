# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""What a page that answered 200 is really worth: whether a record on it is still live. No model, no network, no state.

On doubt the record is kept: a live job or event that goes missing costs more than a dead one that slips through."""
from __future__ import annotations

from ..schemas import parse_when

DAY = 86400
# A date is over once it has ended everywhere: a day alone parses as midnight UTC, and that day still runs at UTC-12 until
# 36 hours later. A time with a zone is exact and gets the same margin, so no zone or missing clock closes a record early.
ENDED_EVERYWHERE = 36 * 3600
NO_END = 30 * DAY          # an event that names no end may be a season or an exhibition: its start has to be this old
EARLIEST = 31_536_000      # 1971-01-01: an older date is a placeholder (1970-01-01, 1900-01-01), not one anyone meant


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
