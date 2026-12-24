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

An earlier time moves ``known`` back by the same two ways: ``LONG_WAIT_S`` without a break, or two sessions (``back``). A computer that
starts with an unset clock reads the same old date each time until the time server answers: those sessions are never ``APART_S``
apart, and a date before this folder was made (``born``) is no candidate at all. Ages go by the earlier of ``known`` and the clock in any case (``age_now``).

``State.hold`` is a second, short matter: after more than ``OFF_S`` without a tick the daemon does nothing but beat until it has run
for ``FETCH_WAIT_S``, because a clock that was wrong at the start is most often set right within minutes. ``health`` says so.

``known`` is stored on its own (``meta``, key ``clock``), and not taken from the newest heartbeat or the last sweep, because a tick under
a wrong clock and a ``run`` a person starts write those too. They stand in once, when nothing is stored yet (``_older_version``).
``ninshubur run`` and the commands that delete on a person's order never ask here."""
from __future__ import annotations

import math
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path

from .db import j, one, uj

KEY = "clock"
STEP_S = 3600.0
OFF_S = 4 * 86400.0  # a long weekend off is under it
WAIT_S = 3600.0
LONG_WAIT_S = 3 * 3600.0
FETCH_WAIT_S = 600.0
SETTLE_S = 120.0
APART_S = 20 * 3600.0
GONE = ("persons", "quarantine", "snapshots", "gold_pages", "sources")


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
    back: float | None = None  # as ``cand``, for a time before ``known``
    back_boot: str = ""
    back_up: float = 0.0
    leaps: list = field(default_factory=list)  # [believed time, {what: how many went by it}] for each step over ``OFF_S``
    ahead: float = 0.0  # a time the clock came back from after something had gone by it, when it came back, and what had gone
    back_at: float = 0.0
    lost: dict = field(default_factory=dict)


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
        # only `cand` and `back` may be None; anything else that is no number is junk, and junk is no state
        if s is None or not (isinstance(s.boot, str) and isinstance(s.back_boot, str)):
            return None
        counts = [s.lost, *(gone for _, gone in s.leaps)]
        numbers = [v for k, v in vars(s).items() if k not in ("boot", "back_boot", "leaps", "lost") and not (k in ("cand", "back") and v is None)]
        numbers += [to for to, _ in s.leaps] + [v for gone in counts for v in gone.values()]
        return s if all(math.isfinite(v) for v in numbers) else None
    except (ValueError, TypeError, AttributeError):
        return None


def save(conn: sqlite3.Connection, s: State) -> None:
    conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?,?)", (KEY, j(vars(s))))


def went(conn: sqlite3.Connection, counts: dict[str, int]) -> None:
    """What a sweep deleted, or how many sources a lapsed review stopped, noted at the last long step of the believed time."""
    s = load(conn)
    if s is None or not s.leaps or not any(counts.get(k) for k in GONE):
        return
    gone = s.leaps[-1][1]
    for k in GONE:
        if counts.get(k):
            gone[k] = gone.get(k, 0) + int(counts[k])
    save(conn, s)


def _older_version(conn: sqlite3.Connection, now: float) -> State | None:
    """For a data folder no version with this check has run on: the newest of the last sweep and the last request that is not
    in the future. None for a new folder, where nothing is old."""
    row = one(conn, """SELECT MAX(t) AS t FROM (SELECT CAST(value AS REAL) AS t FROM meta WHERE key='last_sweep_at'
                       UNION ALL SELECT ts FROM fetches) WHERE t <= ?""", (now,))
    return State(float(row["t"]), float(row["t"])) if row and row["t"] else None


def _apart(first: float | None, boot: str, first_up: float, now: float, up: tuple[str, float] | None) -> bool:
    """Is this another session than the one that read ``first``?"""
    if first is None or now - first < APART_S:
        return False
    return not (up and up[0] == boot) or up[1] - first_up >= APART_S


def _believe(s: State, t: float) -> None:
    if t - s.known > OFF_S:
        s.leaps = [*s.leaps, [t, {}]][-20:]
    s.known = t


def _go_back(s: State, t: float) -> None:
    s.known, s.leaps = t, [x for x in s.leaps if x[0] <= t + STEP_S]


def look(conn: sqlite3.Connection, now: float, period_s: float, up: tuple[str, float] | None = None) -> tuple[State, str]:
    """Take one reading and store it. ``period_s`` is how often the caller looks, ``up`` what ``machine`` says. Returns the state
    and what changed about the hold: ``wait``, ``settled``, or ""."""
    step = max(STEP_S, 3 * period_s)
    s = load(conn) or _older_version(conn, now) or State(now, now)
    s.born = s.born or s.known
    held, d, s.at = s.hold > 0, now - s.at, now
    boot, up_s = up or ("", 0.0)
    if -step <= d <= step:
        s.stretch, s.hold = s.stretch + max(0.0, d), max(0.0, s.hold - max(0.0, d))
    else:
        s.stretch = 0.0
        if d < 0:  # set right
            s.hold = 0.0
            gone = [g for to, g in s.leaps if g and to - now > OFF_S]
            if s.born <= now and gone:
                s.ahead, s.back_at, s.lost = s.known, now, {k: n for k in GONE if (n := sum(g.get(k, 0) for g in gone))}
        elif d > OFF_S:
            s.hold, s.jump, s.jumped_at = s.hold or FETCH_WAIT_S, d, now
    if s.ahead and now >= s.ahead - step:  # it was right after all
        s.ahead, s.back_at, s.lost = 0.0, 0.0, {}
    settled = s.stretch >= SETTLE_S
    if settled and now >= s.known - step:
        s.back = None
    if abs(now - s.known) <= step:
        s.known = max(s.known, now)
        if settled:
            s.cand = None
    elif now < s.known:
        if s.stretch >= LONG_WAIT_S:
            _go_back(s, now)
            s.cand = s.back = None
        elif settled and now >= s.born:
            if _apart(s.back, s.back_boot, s.back_up, now, up) and s.back is not None:
                _go_back(s, s.back)
                s.back, s.cand, s.boot, s.up = None, now, boot, up_s
            elif s.back is None or now < s.back:
                s.back, s.back_boot, s.back_up = now, boot, up_s
    elif s.stretch >= (LONG_WAIT_S if now - s.stretch - s.known > OFF_S else WAIT_S):
        _believe(s, now)
        s.cand = None
    elif settled:
        apart = _apart(s.cand, s.boot, s.up, now, up)
        if apart and s.cand is not None:
            _believe(s, max(s.known, s.cand))
        if apart or s.cand is None or now < s.cand:
            s.cand, s.boot, s.up = now, boot, up_s
    save(conn, s)
    return s, "" if held == (s.hold > 0) else "settled" if held else "wait"
