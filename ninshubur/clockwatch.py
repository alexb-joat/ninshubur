# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""What time is it, as far as something may be deleted or stopped by its age? A clock that is wrong for one tick would make
everything look old, and what a tick deletes does not come back. So ages are judged by ``State.known``, the last time that is
believed, and not by the clock's reading.

A reading within ``STEP_S`` of ``known`` is believed at once (a tick is 30 s; summer time moves no epoch second). Any other one, after
a night off or a jump, is on trial, and ``known`` stays where it is until

* the clock has run from there without a break for ``WAIT_S`` (``LONG_WAIT_S`` when it came after more than ``OFF_S``): then ``known``
  is now; or
* it has run that long in all, added up over pauses of any length: then ``known`` is the reading the trial began with, and the
  newest one goes on trial. So a computer that is only ever on for minutes gets there too, some sessions late, and a clock
  that jumps again during a trial is not believed by the time that ran before it.

A clock that goes back behind the reading on trial ends that trial, so what jumped ahead is never acted on.

``State.hold`` is a second, short matter: after more than ``OFF_S`` without a tick the daemon does nothing but beat until it has run
for ``FETCH_WAIT_S``, because a clock that was wrong at the start is most often set right within minutes. ``health`` says so.

``known`` is stored on its own (``meta``, key ``clock``), and not taken from the newest heartbeat or the last sweep, because a tick under
a wrong clock and a ``run`` a person starts write those too. They stand in once, when nothing is stored yet (``_older_version``).
``ninshubur run`` and the commands that delete on a person's order never ask here."""
from __future__ import annotations

import math
import sqlite3
from dataclasses import dataclass

from .db import j, one, uj

KEY = "clock"
STEP_S = 3600.0
OFF_S = 4 * 86400.0  # a long weekend off is under it
WAIT_S = 3600.0
LONG_WAIT_S = 3 * 3600.0
FETCH_WAIT_S = 600.0


class ClockWait(Exception):
    """The daemon has only just come back from a long gap: its tick ends here."""


@dataclass
class State:
    known: float  # the time ages are judged by
    at: float  # the last reading
    since: float | None = None  # the reading on trial, or None
    need: float = 0.0  # seconds the trial takes
    ran: float = 0.0  # seconds the clock has run since the trial began, pauses left out
    stretch: float = 0.0  # the same since the last pause
    gap: float = 0.0  # how long the last pause was
    hold: float = 0.0  # seconds the daemon still only beats
    jump: float = 0.0  # the pause that began the hold, and when it ended
    jumped_at: float = 0.0


def load(conn: sqlite3.Connection) -> State | None:
    row = one(conn, "SELECT value FROM meta WHERE key=?", (KEY,))
    try:
        s = State(**uj(row["value"])) if row else None
        # only `since` may be None; anything else that is no number is junk, and junk is no state
        return s if s and all(math.isfinite(v) for k, v in vars(s).items() if (k, v) != ("since", None)) else None
    except (ValueError, TypeError):
        return None


def _older_version(conn: sqlite3.Connection, now: float) -> State | None:
    """For a data folder no version with this check has run on: the newest of the last sweep and the last request that is not
    in the future. None for a new folder, where nothing is old."""
    row = one(conn, """SELECT MAX(t) AS t FROM (SELECT CAST(value AS REAL) AS t FROM meta WHERE key='last_sweep_at'
                       UNION ALL SELECT ts FROM fetches) WHERE t <= ?""", (now,))
    return State(float(row["t"]), float(row["t"])) if row and row["t"] else None


def _need(gap: float) -> float:
    return LONG_WAIT_S if gap > OFF_S else WAIT_S


def look(conn: sqlite3.Connection, now: float, period_s: float) -> tuple[State, str]:
    """Take one reading and store it. ``period_s`` is how often the caller looks. Returns the state and what changed about the
    hold: ``wait``, ``settled``, or ""."""
    step = max(STEP_S, 3 * period_s)
    s = load(conn) or _older_version(conn, now) or State(now, now)
    held, d = s.hold > 0, now - s.at
    if abs(now - s.known) <= step:
        s = State(now, now)
    else:
        if s.since is None or now < s.since - step:  # a trial begins, or the clock went back behind the one on trial
            s = State(s.known, s.at, since=now, need=_need(now - s.known), hold=s.hold if d > 0 else 0.0,
                      jump=s.jump, jumped_at=s.jumped_at)
        if -step <= d <= step:
            s.ran, s.stretch, s.hold = s.ran + max(0.0, d), s.stretch + max(0.0, d), max(0.0, s.hold - max(0.0, d))
        else:
            s.stretch, s.gap = 0.0, d
            if d < 0:  # set right
                s.hold = 0.0
            if d > OFF_S:
                s.hold, s.jump, s.jumped_at = s.hold or FETCH_WAIT_S, d, now
        if s.stretch >= max(s.need, _need(s.gap)):
            s = State(now, now, hold=s.hold, jump=s.jump, jumped_at=s.jumped_at)
        elif s.ran >= s.need and s.ran > s.stretch:
            s.known, s.since, s.need, s.ran = s.since, now, _need(s.gap), s.stretch
        s.at = now
    conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?,?)", (KEY, j(vars(s))))
    return s, "" if held == (s.hold > 0) else "settled" if held else "wait"
