# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""A crawl this computer can't store (a full disk): the daemon waits before it asks the site again, and says why."""
from __future__ import annotations

import asyncio
import errno
import json
import shutil
import sqlite3
from types import SimpleNamespace

import pytest

from ninshubur import health, heartbeat, schedule
from ninshubur.__main__ import main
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
                env.conn.execute("INSERT INTO fetches(ts, source, url) VALUES (?, 'other', ?)", (env.clock.t, "x" * size))
        except sqlite3.OperationalError:
            pass


def hold_the_write_lock(env):
    """Another program holds the database's write lock: reading works, every write gets "database is locked"."""
    env.conn.execute("PRAGMA busy_timeout=0")
    other = sqlite3.connect(env.home / "ninshubur.db", isolation_level=None)
    other.execute("BEGIN IMMEDIATE")

    def free():
        other.execute("ROLLBACK")
        other.close()

    return free


def read_only(env):
    """SQLite's own "attempt to write a readonly database", as after the file system was remounted read-only."""
    env.conn.execute("PRAGMA query_only=ON")
    return lambda: env.conn.execute("PRAGMA query_only=OFF")


@pytest.mark.parametrize("fault", [hold_the_write_lock, read_only])
def test_a_locked_or_read_only_database_does_not_make_the_daemon_ask_every_tick(home, monkeypatch, fault):
    env = daemon_env(home)
    ticks_an_hour = int(3600 / TICK)
    free = fault(env)
    ticks(env, 1 + ticks_an_hour, monkeypatch)
    assert 0 <= pages(env) <= 4 * len(DEFAULT_SOURCES["confs"].get("urls", [1]))
    print("pages asked in an hour:", pages(env), sorted({str(w) for w in whys(home)}))
    assert env.source("confs")["fail_count"] == 0
    free()
    ticks(env, ticks_an_hour, monkeypatch)
    assert env.conn.execute("SELECT COUNT(*) FROM items").fetchone()[0] > 0


@pytest.mark.parametrize("fault", [hold_the_write_lock, read_only])
def test_a_database_locked_or_turned_read_only_after_the_page_came_in_is_waited_out_too(home, monkeypatch, fault):
    env = daemon_env(home)
    ticks_an_hour = int(3600 / TICK)
    store, freed = env.ingestor.ingest, []

    def ingest(*a, **k):
        if not freed:
            freed.append(fault(env))
        return store(*a, **k)

    env.ingestor.ingest = ingest
    ticks(env, 1, monkeypatch)
    once = pages(env)
    assert once > 0 and freed
    ticks(env, ticks_an_hour, monkeypatch)
    assert pages(env) <= 4 * once
    freed[0]()
    ticks(env, ticks_an_hour, monkeypatch)
    assert env.conn.execute("SELECT COUNT(*) FROM items").fetchone()[0] > 0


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


# -- health says it: the daemon can't, its heartbeats need the same disk --------------------------------------------------
def free(monkeypatch, n, total=10**9) -> None:
    """The data folder's disk has ``n`` bytes left (an injected answer; a really full disk was tried by hand)."""
    monkeypatch.setattr(shutil, "disk_usage", lambda path: SimpleNamespace(total=total, used=total - n, free=n))


def test_health_names_a_full_disk_at_once_and_writes_nothing(home, monkeypatch, capsys):
    env = daemon_env(home)
    env.run_once()
    before = {p: (p.stat().st_size, p.stat().st_mtime_ns) for p in home.rglob("*") if not p.name.endswith("-shm")}
    for n in (0, 160 * 1024):  # with 160 KiB the first crawl already failed on a real disk
        free(monkeypatch, n)
        h = health.read(home, env.clock.now())
        assert (h.state, [r.code for r in h.why]) == ("degraded", ["cannot_store"]) and "can't be stored" in h.why[0].text
    assert main(["health"]) == 1 and "cannot_store" in capsys.readouterr().out
    assert {p: (p.stat().st_size, p.stat().st_mtime_ns) for p in home.rglob("*") if not p.name.endswith("-shm")} == before


def test_the_room_a_tick_needs_grows_with_the_sources_and_a_small_disk_with_it_is_fine(home, monkeypatch):
    env = daemon_env(home)
    need = health.TICK_CRAWL_BYTES + health.WAL_FRAME_BYTES
    free(monkeypatch, need, total=3 * 2**20)
    assert health.check(home, env.clock.now()).state == "ok"
    free(monkeypatch, need - 1, total=3 * 2**20)
    assert [r.code for r in health.check(home, env.clock.now()).why] == ["cannot_store"]


def test_a_disk_whose_free_space_can_t_be_read_raises_no_alarm(home, monkeypatch, tmp_path):
    def unreadable(path):
        raise OSError(errno.EIO, "x")

    monkeypatch.setattr(shutil, "disk_usage", unreadable)
    assert health.check(home, 0).state == "ok"
    free(monkeypatch, 0, total=0)  # some network and virtual disks answer nought to everything
    assert health.check(home, 0).state == "ok"
    free(monkeypatch, 0)
    assert health.check(tmp_path / "not there", 0).state == "ok"


@pytest.mark.parametrize("daemon", [False, True])
def test_a_folder_that_can_t_be_written_to_is_a_fault_only_where_a_daemon_works_in_it(home, monkeypatch, daemon):
    """A copy on a read-only disk (which has no free space either) is only being looked at."""
    env = daemon_env(home)
    free(monkeypatch, 0)
    monkeypatch.setattr(health.os, "access", lambda path, mode: False)
    monkeypatch.setattr("ninshubur.live.supported", lambda: True)  # Windows has no such socket
    monkeypatch.setattr("ninshubur.live._answers", lambda path: daemon)
    h = health.check(home, env.clock.now())
    assert [r.code for r in h.why] == (["cannot_store"] if daemon else [])
