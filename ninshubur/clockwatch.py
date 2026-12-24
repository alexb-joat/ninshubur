# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""Is this clock reading to be believed? Whatever deletes or stops something by its age asks here first, because a clock that is
wrong for one tick would make everything look old, and what a tick deletes does not come back.

A reading is compared with the last time a daemon tick (or an explorer run) believed, kept in ``meta`` under ``clock``. That
time is stored on its own, and not taken from the newest heartbeat or the last sweep, because a tick under a wrong clock and a
``run`` a person starts write those too. They stand in once, when nothing is stored yet (``_older_version``).

* Within ``STEP_S`` of it: believed. A tick is 30 s; clocks that change for daylight saving time move no epoch second.
* Further off: ``HOLD_AGE``. What goes by age waits, everything else goes on: a night off looks like this, and so does a
  clock that is some hours or days wrong.
* More than ``OFF_S`` ahead: ``HOLD_ALL``. The computer was off for long, or the clock is wrong. The daemon does nothing but
  beat, since it would also ask sites before a wait they asked for is over and date what it reads wrongly. ``health`` says so.

The wait ends by itself: at once when the clock is back where it belongs, or when it has run steadily for ``WAIT_S``
(``LONG_WAIT_S`` after ``HOLD_ALL``) while Ninshubur ran. A pause in between (the lid closed) is not counted and loses nothing;
another jump starts the count again. ``ninshubur run`` and the commands that delete on a person's order never ask here."""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from .db import j, one, uj

KEY = "clock"
STEP_S = 3600.0
OFF_S = 4 * 86400.0  # a long weekend off is under it
WAIT_S = 3600.0
LONG_WAIT_S = 3 * 3600.0
HOLD_AGE, HOLD_ALL = "age", "all"


class ClockWait(Exception):
    """The clock is far ahead of the last time believed: the daemon's tick ends here."""


@dataclass
class State:
    known: float  # the last time believed
    at: float  # the last reading
    since: float | None = None  # the first reading of the wait that is on, or None
    steady: float = 0.0  # seconds the clock has run steadily since

    @property
    def hold(self) -> str:
        return "" if self.since is None else HOLD_ALL if self.since - self.known > OFF_S else HOLD_AGE

    @property
    def left(self) -> float:
        return max(0.0, (LONG_WAIT_S if self.hold == HOLD_ALL else WAIT_S) - self.steady)


def load(conn: sqlite3.Connection) -> State | None:
    row = one(conn, "SELECT value FROM meta WHERE key=?", (KEY,))
    try:
        raw = uj(row["value"]) if row else None
        return State(float(raw["known"]), float(raw["at"]), None if raw["since"] is None else float(raw["since"]),
                     float(raw["steady"])) if raw else None
    except (ValueError, TypeError, KeyError):
        return None


def _older_version(conn: sqlite3.Connection, now: float) -> State | None:
    """For a data folder no version with this check has run on: the newest of the last sweep and the last request that is not
    in the future. None for a new folder, where nothing is old."""
    row = one(conn, """SELECT MAX(t) AS t FROM (SELECT CAST(value AS REAL) AS t FROM meta WHERE key='last_sweep_at'
                       UNION ALL SELECT ts FROM fetches) WHERE t <= ?""", (now,))
    return State(float(row["t"]), float(row["t"])) if row and row["t"] else None


def look(conn: sqlite3.Connection, now: float, period_s: float) -> tuple[State, str]:
    """Take one reading and store it. ``period_s`` is how often the caller looks. Returns the state and what changed:
    ``wait`` (one began, or began again), ``settled``, or ""."""
    step = max(STEP_S, 3 * period_s)
    s = load(conn) or _older_version(conn, now) or State(now, now)
    waited, d = s.since is not None, now - s.at
    if abs(now - s.known) <= step:
        s, said = State(now, now), "settled" if waited else ""
    elif not waited or not -step <= d <= OFF_S:
        s, said = State(s.known, now, since=now), "wait"
    else:
        s.at, said = now, ""
        s.steady += d if 0 < d <= step else 0.0
        if not s.left:
            s, said = State(now, now), "settled"
    conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?,?)", (KEY, j(vars(s))))
    return s, said
