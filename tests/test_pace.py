"""Processes on one data folder share one pace per host (pace.py).

Before this, each process kept its own clock per host: the daemon and a manual ``run``, ``look`` or ``lookup`` (or the
explorer) reaching one host at once each sent one request a second, so the host got two or three."""
from __future__ import annotations

import asyncio
import os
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
            "g = HostGate(5.0, now=time.time, shared=SharedPace(sys.argv[1], time.time))\n"
            "async def go():\n"
            "    for _ in range(6):\n"
            "        await g.wait('x.example', 0.0, None)\n"
            "        print(time.time(), flush=True)\n"
            "asyncio.run(go())\n")
    env = {**os.environ, "PYTHONPATH": str(ROOT)}
    procs = [subprocess.Popen([sys.executable, "-c", code, str(path)], stdout=subprocess.PIPE, text=True, env=env, cwd=ROOT)
             for _ in range(2)]
    starts = sorted(float(x) for p in procs for x in p.communicate(timeout=60)[0].split())
    assert all(p.returncode == 0 for p in procs)
    assert len(starts) == 12
    gaps = [b - a for a, b in zip(starts, starts[1:], strict=False)]
    # The file books starts 0.2 s apart (5 rps); a time is printed when a process wakes, and a late wake shortens the
    # next gap by as much. Without the shared file the two run side by side: about half this span, gaps near 0.
    assert starts[-1] - starts[0] >= 11 * 0.2 - 0.05, gaps
    # Wakes are late by a few ms on Linux and macOS; on Windows CI by up to 66 ms seen (timer ticks of 15.6 ms).
    assert min(gaps) >= (0.2 - 0.02 if os.name == "posix" else 0.1), gaps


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
    a.claim("x.example", 1.0, clock.t + FUTURE_MAX_S + 500)  # booked with a clock that was then set back
    b = SharedPace(tmp_path / "pace.db", clock.now)
    assert b.claim("x.example", 1.0, clock.t) == clock.t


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
