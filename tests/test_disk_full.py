# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""A crawl this computer can't store (a full disk): the daemon waits before it asks the site again, and says why."""
from __future__ import annotations

import asyncio
import errno
import json
import sqlite3

from ninshubur import heartbeat, schedule
from tests.conftest import DEFAULT_SOURCES, SAMPLE_ROUTES, Env, write_config

TICK = 30.0


def daemon_env(home) -> Env:
    write_config(home, {"confs": DEFAULT_SOURCES["confs"]})
    env = Env(home, SAMPLE_ROUTES)
    env.scheduler.reachable = lambda host: True
    env.scheduler.sync_sources()
    return env


def ticks(env, n: int, monkeypatch) -> None:
    """``n`` ticks of the real daemon loop, each 30 seconds of the test's clock after the one before."""
    stop, left, real = asyncio.Event(), [n], heartbeat.beat

    def beat(*a, **k):
        real(*a, **k)
        env.clock.advance(TICK)
        left[0] -= 1
        if left[0] <= 0:
            stop.set()

    with monkeypatch.context() as m:
        m.setattr(heartbeat, "beat", beat)
        m.setattr(schedule, "first_crawl_beat_wait", lambda *a: 60.0)  # no beat during a crawl: one beat is one tick
        asyncio.run(asyncio.wait_for(env.scheduler.daemon(stop=stop, tick_s=0.001), 60))


def pages(env) -> int:
    return sum(1 for c in env.seen.calls if c[1] != "/robots.txt")


def fill(env) -> None:
    """The database can't grow and its free pages are used up; a write that needs one gets SQLite's own "database or disk
    is full", as on a full disk. A log row more than fits the last page of ``fetches`` is such a write."""
    have = env.conn.execute("PRAGMA page_count").fetchone()[0]
    env.conn.execute(f"PRAGMA max_page_count={have}")
    for size in (2000, 200, 10):
        try:
            while True:
                env.conn.execute("INSERT INTO fetches(ts, source, url) VALUES (1, 'other', ?)", ("x" * size,))
        except sqlite3.OperationalError:
            pass


def whys(home) -> list[str]:
    return [json.loads(x).get("why") for p in sorted((home / heartbeat.DIR).glob("*.jsonl")) for x in p.read_text().splitlines()]


def test_a_full_disk_does_not_make_the_daemon_ask_every_tick_and_with_room_again_the_items_come_in(home, monkeypatch):
    env = daemon_env(home)
    ticks_an_hour = int(3600 / TICK)
    fill(env)
    ticks(env, 1, monkeypatch)
    once = pages(env)
    assert once > 0
    ticks(env, ticks_an_hour, monkeypatch)
    assert pages(env) <= 4 * once  # after 5, 10 and 20 minutes more, not 120 times
    assert "disk_full" in whys(home) and env.source("confs")["fail_count"] == 0
    env.conn.execute("PRAGMA max_page_count=1000000")
    ticks(env, ticks_an_hour, monkeypatch)
    assert env.conn.execute("SELECT COUNT(*) FROM items").fetchone()[0] > 0
    assert env.scheduler._store_failed is None and env.source("confs")["last_run_at"]


def test_the_waits_double_up_to_an_hour_and_a_clock_set_back_ends_one(home):
    sch = daemon_env(home).scheduler
    t = sch.now()
    for n, wait in ((1, 300), (2, 600), (3, 1200), (4, 2400), (5, 3600), (5000, 3600)):
        sch._store_failed = (n, "disk_full", t - wait + 1)
        assert sch._store_wait() == "disk_full"
        sch._store_failed = (n, "disk_full", t - wait)
        assert sch._store_wait() == ""
    sch._store_failed = (1, "disk_full", t + 5000)
    assert sch._store_wait() == ""


def test_only_a_full_disk_is_told_from_other_storage_errors_and_excused_by_the_watchdog():
    conn = sqlite3.connect(":memory:")
    conn.execute("PRAGMA max_page_count=1")
    try:
        conn.execute("CREATE TABLE t(x)")
        raise AssertionError("the database grew")
    except sqlite3.OperationalError as e:
        assert schedule.storage_code(e) == "disk_full"
    assert schedule.storage_code(OSError(errno.ENOSPC, "x")) == "disk_full"
    assert schedule.storage_code(PermissionError(errno.EACCES, "x")) == "store_error"
    assert schedule.storage_code(sqlite3.OperationalError("database is locked")) == "store_error"
    assert schedule.feeds_watchdog(due=True, worked=False, why="disk_full")
    assert not schedule.feeds_watchdog(due=True, worked=False, why="store_error")


def test_a_disk_too_full_for_the_tick_s_first_write_is_a_wait_too_and_feeds_the_watchdog(home, monkeypatch):
    """With nothing at all free, writing the sources' rows fails before the crawl is reached."""
    env = daemon_env(home)
    pings = []
    monkeypatch.setattr(schedule.sdnotify, "notify", pings.append)
    fill(env)
    ticks(env, 1, monkeypatch)
    once, real = pages(env), env.scheduler.sync_sources

    def full():
        env.conn.execute("CREATE TABLE no_room(x)")

    monkeypatch.setattr(env.scheduler, "sync_sources", full)
    pings.clear()
    ticks(env, 30, monkeypatch)
    assert pages(env) == once and whys(home) == ["disk_full"] * 31
    assert pings.count("WATCHDOG=1") == 30
    monkeypatch.setattr(env.scheduler, "sync_sources", real)
    env.conn.execute("PRAGMA max_page_count=1000000")
    ticks(env, 1, monkeypatch)
    assert env.conn.execute("SELECT COUNT(*) FROM items").fetchone()[0] > 0


def test_another_error_in_the_tick_s_first_write_is_no_excuse(home, monkeypatch):
    env = daemon_env(home)
    pings = []
    monkeypatch.setattr(schedule.sdnotify, "notify", pings.append)

    def locked():
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(env.scheduler, "sync_sources", locked)
    ticks(env, 3, monkeypatch)
    assert whys(home) == ["tick_error:operationalerror"] * 3 and "WATCHDOG=1" not in pings
