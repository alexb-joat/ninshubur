# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""What time is it, as far as something may be deleted or stopped by its age? A clock that is wrong for one tick would make
everything look old, and what a tick deletes does not come back. So ages are judged by ``State.known``, the last time that is
believed, and not by the clock's reading.

A reading within ``STEP_S`` of ``known`` is believed at once (a tick is 30 s; summer time moves no epoch second). A later one, after
a night off or a jump, is believed when

* the clock has run on from there without a break for ``WAIT_S`` (``LONG_WAIT_S`` when it is more than ``OFF_S`` ahead); or
* a second session agrees. Each session names one reading, ``cand``, once it has run for ``SETTLE_S``. When a session at least
  ``APART_S`` later also reads a later time, ``cand`` is believed, the older of the two. A settled reading before ``cand`` takes its
  place. So a computer that is only ever on for minutes lags by a session or two, and a clock has to be wrong in two sessions a day
  apart to be believed. Where the machine tells how long it has been up (Linux), two jumps while it runs are not two sessions.

An earlier reading moves ``known`` back only after ``LONG_WAIT_S`` without a break: a computer that starts with an unset clock reads
an old date until the time server answers. Ages go by the earlier of ``known`` and the clock in any case (``age_now``).

``State.hold`` is a second, short matter: after more than ``OFF_S`` without a tick the daemon does nothing but beat until it has run
for ``FETCH_WAIT_S``, because a clock that was wrong at the start is most often set right within minutes. ``health`` says so.

``known`` is stored on its own (``meta``, key ``clock``), and not taken from the newest heartbeat or the last sweep, because a tick under
a wrong clock and a ``run`` a person starts write those too. They stand in once, when nothing is stored yet (``_older_version``).
``ninshubur run`` and the commands that delete on a person's order never ask here."""
from __future__ import annotations

import math
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from .db import j, one, uj
from .erase import last_sweep_age

KEY = "clock"
STEP_S = 3600.0
OFF_S = 4 * 86400.0  # a long weekend off is under it
WAIT_S = 3600.0
LONG_WAIT_S = 3 * 3600.0
FETCH_WAIT_S = 600.0
SETTLE_S = 120.0
APART_S = 20 * 3600.0


class ClockWait(Exception):
    """The daemon has only just come back from a long gap: its tick ends here."""


@dataclass
class State:
    known: float  # the time ages are judged by
    at: float  # the last reading
    stretch: float = 0.0  # seconds the clock has run without a break
    cand: float | None = None  # what the last session read, not believed yet
    boot: str = ""  # the machine's start and seconds up at ``cand``, where known
    up: float = 0.0
    hold: float = 0.0  # seconds the daemon still only beats
    jump: float = 0.0  # the pause that began the hold, and when it ended
    jumped_at: float = 0.0
    born: float = 0.0  # the first ``known`` of this folder
    ahead: float = 0.0  # a time the clock came back from after a sweep had gone by it, and when it came back
    back_at: float = 0.0


def machine() -> tuple[str, float] | None:
    """Which start of the machine this is and how long it has been up, suspends included (Linux; None elsewhere)."""
    try:
        return Path("/proc/sys/kernel/random/boot_id").read_text().strip(), float(Path("/proc/uptime").read_text().split()[0])
    except (OSError, ValueError, IndexError):
        return None


def load(conn: sqlite3.Connection) -> State | None:
    row = one(conn, "SELECT value FROM meta WHERE key=?", (KEY,))
    try:
        s = State(**uj(row["value"])) if row else None
        # only `cand` may be None; anything else that is no number is junk, and junk is no state
        return s if s and isinstance(s.boot, str) and all(
            math.isfinite(v) for k, v in vars(s).items() if k != "boot" and (k, v) != ("cand", None)) else None
    except (ValueError, TypeError):
        return None


def _older_version(conn: sqlite3.Connection, now: float) -> State | None:
    """For a data folder no version with this check has run on: the newest of the last sweep and the last request that is not
    in the future. None for a new folder, where nothing is old."""
    row = one(conn, """SELECT MAX(t) AS t FROM (SELECT CAST(value AS REAL) AS t FROM meta WHERE key='last_sweep_at'
                       UNION ALL SELECT ts FROM fetches) WHERE t <= ?""", (now,))
    return State(float(row["t"]), float(row["t"])) if row and row["t"] else None


def _apart(s: State, now: float, up: tuple[str, float] | None) -> bool:
    """Is this another session than the one that named ``cand``?"""
    if s.cand is None or now - s.cand < APART_S:
        return False
    return not (up and up[0] == s.boot) or up[1] - s.up >= APART_S


def look(conn: sqlite3.Connection, now: float, period_s: float, up: tuple[str, float] | None = None) -> tuple[State, str]:
    """Take one reading and store it. ``period_s`` is how often the caller looks, ``up`` what ``machine`` says. Returns the state
    and what changed about the hold: ``wait``, ``settled``, or ""."""
    step = max(STEP_S, 3 * period_s)
    s = load(conn) or _older_version(conn, now) or State(now, now)
    s.born = s.born or s.known
    held, d, s.at = s.hold > 0, now - s.at, now
    if -step <= d <= step:
        s.stretch, s.hold = s.stretch + max(0.0, d), max(0.0, s.hold - max(0.0, d))
    else:
        s.stretch = 0.0
        if d < 0:  # set right
            s.hold = 0.0
            swept = last_sweep_age(conn)
            if s.born <= now and swept is not None and swept - now > OFF_S:
                s.ahead, s.back_at = swept, now
        elif d > OFF_S:
            s.hold, s.jump, s.jumped_at = s.hold or FETCH_WAIT_S, d, now
    if s.ahead and now >= s.ahead - step:  # it was right after all
        s.ahead = s.back_at = 0.0
    if abs(now - s.known) <= step:
        s.known = max(s.known, now)
        if s.stretch >= SETTLE_S:
            s.cand = None
    elif now < s.known:
        if s.stretch >= LONG_WAIT_S:
            s.known, s.cand = now, None
    elif s.stretch >= (LONG_WAIT_S if now - s.stretch - s.known > OFF_S else WAIT_S):
        s.known, s.cand = now, None
    elif s.stretch >= SETTLE_S:
        apart = _apart(s, now, up)
        if apart and s.cand is not None:
            s.known = max(s.known, s.cand)
        if apart or s.cand is None or now < s.cand:
            s.cand, (s.boot, s.up) = now, up or ("", 0.0)
    conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?,?)", (KEY, j(vars(s))))
    return s, "" if held == (s.hold > 0) else "settled" if held else "wait"
