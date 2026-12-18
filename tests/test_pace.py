# SPDX-License-Identifier: FSL-1.1-ALv2
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""Processes on one data folder share one pace per host (pace.py).

Before this, each process kept its own clock per host: the daemon and a manual ``run``, ``look`` or ``lookup`` (or the
explorer) reaching one host at once each sent one request a second, so the host got two or three."""
from __future__ import annotations

import asyncio
import os
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

import pytest

from ninshubur.fetch import Fetcher, HostGate
from ninshubur.pace import FUTURE_MAX_S, SharedPace, pace_path
from tests.conftest import write_config

ROOT = Path(__file__).resolve().parents[1]


class Clock:
    def __init__(self, t: float = 1_000_000.0):
        self.t = t

    def now(self) -> float:
        return self.t

    async def sleep(self, s: float) -> None:
        self.t += s


# --- the shared clock ----------------------------------------------------------------------------------------------------

def test_two_bookers_on_one_file_take_turns(tmp_path):
    clock = Clock()
    a = SharedPace(tmp_path / "pace.db", clock.now)
    b = SharedPace(tmp_path / "pace.db", clock.now)  # another process, as far as the file can tell
    t = clock.t
    assert a.claim("x.example", 1.0, t) == t
    assert b.claim("x.example", 1.0, t) == t + 1
    assert a.claim("x.example", 5.0, t) == t + 6      # the explorer's 5 s counts from the last booked start, whoever made it
    assert b.claim("y.example", 1.0, t) == t          # another host has its own clock
    assert a.claim("x.example", 1.0, t + 100) == t + 100  # a later not_before wins over an old booking


def test_two_gates_on_one_data_folder_pace_together(tmp_path):
    """The bug: two HostGates (two processes) each sent one request a second to the same host."""
    clock = Clock()
    path = tmp_path / "pace.db"
    g1 = HostGate(1.0, clock.sleep, clock.now, SharedPace(path, clock.now))
    g2 = HostGate(1.0, clock.sleep, clock.now, SharedPace(path, clock.now))
    starts = []

    async def go():
        for g in (g1, g2, g1, g2):
            await g.wait("x.example", 0.0, None)
            starts.append(clock.t)
    asyncio.run(go())
    assert [round(s - starts[0], 6) for s in starts] == [0, 1, 2, 3]


def test_two_real_processes_never_start_within_the_gap(tmp_path):
    """Two Python processes book 6 starts each on one file, with the real clock and sleep, at the same time."""
    path = tmp_path / "pace.db"
    code = ("import asyncio, sys, time\n"
            "from ninshubur.fetch import HostGate\n"
            "from ninshubur.pace import SharedPace\n"
            "shared = SharedPace(sys.argv[1], time.time)\n"
            "claim = shared.claim\n"
            "def booked(*a):\n"
            "    t = claim(*a)\n"
            "    print('booked', repr(t), flush=True)\n"
            "    return t\n"
            "shared.claim = booked\n"
            "g = HostGate(5.0, now=time.time, shared=shared)\n"
            "async def go():\n"
            "    for _ in range(6):\n"
            "        await g.wait('x.example', 0.0, None)\n"
            "        print('woke', time.time(), flush=True)\n"
            "asyncio.run(go())\n")
    env = {**os.environ, "PYTHONPATH": str(ROOT)}
    procs = [subprocess.Popen([sys.executable, "-c", code, str(path)], stdout=subprocess.PIPE, text=True, env=env, cwd=ROOT)
             for _ in range(2)]
    lines = [line.split() for p in procs for line in p.communicate(timeout=60)[0].splitlines()]
    assert all(p.returncode == 0 for p in procs)
    booked = sorted(float(v) for k, v in lines if k == "booked")
    woke = sorted(float(v) for k, v in lines if k == "woke")
    assert len(booked) == 12 and len(woke) == 12
    # What the file promises: every start either process booked is 0.2 s (5 rps) after the one before it.
    gaps = [b - a for a, b in zip(booked, booked[1:], strict=False)]
    assert min(gaps) >= 0.2 - 1e-6, gaps
    # And the processes waited for those starts. Wake times are noisy on CI runners (a print 145 ms late seen on macOS,
    # 81 ms on Windows), so this bound is loose; side by side, without the file, the span would be about 1 s.
    assert woke[-1] - woke[0] >= 11 * 0.2 - 0.4, woke
    # asyncio may run a timer up to one clock tick early (15.6 ms on Windows), and time.time() can read a tick behind
    assert all(w >= b - 0.05 for b, w in zip(booked, woke, strict=True)), "no process started before its booked start"


def test_an_unusable_file_keeps_the_own_pace_and_says_so_once(tmp_path):
    clock = Clock()
    (tmp_path / "pace.db").mkdir()  # a folder where the file should be: SQLite can't open it
    errors = []
    shared = SharedPace(tmp_path / "pace.db", clock.now, on_error=errors.append)
    g = HostGate(1.0, clock.sleep, clock.now, shared)

    async def go():
        for _ in range(3):
            await g.wait("x.example", 0.0, None)
    t0 = clock.t
    asyncio.run(go())
    assert clock.t - t0 == pytest.approx(2.0)  # the process's own one-a-second still holds
    assert len(errors) == 1 and shared.error


def test_a_booking_from_before_the_clock_went_back_is_ignored(tmp_path):
    clock = Clock()
    a = SharedPace(tmp_path / "pace.db", clock.now)
    clock.t += FUTURE_MAX_S + 500
    a.claim("x.example", 1.0, clock.t)  # booked with a clock that was then set back
    clock.t -= FUTURE_MAX_S + 500
    b = SharedPace(tmp_path / "pace.db", clock.now)
    assert b.claim("x.example", 1.0, clock.t) == clock.t


def test_a_booking_made_now_for_later_is_kept_however_far_ahead(tmp_path):
    clock = Clock()
    a = SharedPace(tmp_path / "pace.db", clock.now)
    a.claim("x.example", 1.0, clock.t + FUTURE_MAX_S + 500)  # a long wait asked for now, on a clock that stayed put
    b = SharedPace(tmp_path / "pace.db", clock.now)
    assert b.claim("x.example", 1.0, clock.t) == clock.t + FUTURE_MAX_S + 501


def test_a_pace_file_from_before_the_booking_time_was_kept_is_read_and_upgraded(tmp_path):
    clock = Clock()
    path = tmp_path / "pace.db"
    old = sqlite3.connect(path)
    old.execute("CREATE TABLE pace (host TEXT PRIMARY KEY, last_at REAL NOT NULL)")
    old.execute("INSERT INTO pace VALUES ('x.example', ?), ('y.example', ?)", (clock.t + 10, clock.t + FUTURE_MAX_S + 500))
    old.commit()
    old.close()
    book = SharedPace(path, clock.now)
    assert book.claim("x.example", 5.0, clock.t) == clock.t + 15  # an old row near enough ahead still counts
    assert book.claim("y.example", 5.0, clock.t) == clock.t  # an old row too far ahead is read as before: a set-back clock
    assert book.error is None
    cols = [r[1] for r in sqlite3.connect(path).execute("PRAGMA table_info(pace)")]
    assert cols == ["host", "last_at", "made_at"]


@pytest.mark.skipif(os.name == "nt", reason="POSIX file modes")
def test_the_file_is_readable_by_its_owner_only(tmp_path):
    SharedPace(tmp_path / "explorer" / "pace.db", time.time).claim("x.example", 1.0, 0)
    assert (tmp_path / "explorer" / "pace.db").stat().st_mode & 0o077 == 0
    assert (tmp_path / "explorer").stat().st_mode & 0o077 == 0


def test_the_crawler_and_the_explorer_book_in_one_file(home):
    """The explorer's fetchers have the explorer's folder as home and point stop_file at the data folder's STOP."""
    from ninshubur.config import load_config
    from ninshubur.db import connect
    from ninshubur.explorer.store import explorer_home
    from ninshubur.policy import Policy
    write_config(home)
    policy = Policy.load(home)
    cfg = load_config(home, policy=policy)
    conn = connect(home)
    crawler = Fetcher(conn, policy, cfg, home)
    explorer = Fetcher(conn, policy, cfg, explorer_home(home), stop_file=home / "STOP")
    assert crawler.gate.shared.path == explorer.gate.shared.path == pace_path(home) == home / "explorer" / "pace.db"
