# SPDX-License-Identifier: AGPL-3.0-or-later
# Part of Ninshubur; additional terms under section 7 of the licence are in NOTICE.
"""One crawl at a time per data folder (schedule.CRAWL_LOCK, G45).

Before this, the daemon's tick and a manual `ninshubur run` could crawl the same sources at once."""
from __future__ import annotations

import os
import time

import pytest

from ninshubur import lockfile
from ninshubur.logs import read_jsonl
from ninshubur.schedule import CRAWL_LOCK, CrawlBusy
from tests.conftest import DEFAULT_SOURCES, SAMPLE_ROUTES, Env, write_config


def hold_crawl_lock(home):
    return lockfile.held(home / CRAWL_LOCK, CrawlBusy)


def test_a_crawl_refuses_while_another_holds_the_lock(home):
    write_config(home, {"confs": DEFAULT_SOURCES["confs"]})
    env = Env(home, SAMPLE_ROUTES)
    with hold_crawl_lock(home), pytest.raises(CrawlBusy) as e:
        env.run_once(force=True)
    assert e.value.holder() == f"pid {os.getpid()}"
    assert env.seen.calls == []
    assert env.run_once(force=True)  # and runs once the lock is gone
    assert not (home / CRAWL_LOCK).exists()


def test_a_manual_run_says_who_holds_the_lock(home, capsys):
    from ninshubur.__main__ import main
    write_config(home, {"confs": DEFAULT_SOURCES["confs"]})
    with hold_crawl_lock(home):
        assert main(["run", "--force"]) == 2
    err = capsys.readouterr().err
    assert "refused: another crawl is running on this data folder" in err and f"pid {os.getpid()}" in err


def test_the_daemon_skips_its_tick_while_a_manual_run_crawls(home):
    from tests.test_schedule import one_tick
    write_config(home, {"confs": DEFAULT_SOURCES["confs"]})
    env = Env(home, SAMPLE_ROUTES)
    env.scheduler.reachable = lambda host: True
    with hold_crawl_lock(home):
        one_tick(env)
        one_tick(env)
    assert env.seen.calls == []
    waits = [p for p in read_jsonl(home / "logs" / "policy.jsonl") if p["event"] == "daemon_tick_waits_for_crawl"]
    assert len(waits) == 1 and waits[0]["holder"] == f"pid {os.getpid()}"  # said once, not on every tick
    one_tick(env)
    assert env.seen.calls  # the next tick after the lock is gone crawls


def test_a_long_crawl_keeps_its_lock_fresh(tmp_path):
    """A crawl can outlast lockfile.STALE_S; without renewal a second process would take the lock over mid-crawl."""
    path = tmp_path / "crawl.lock"
    with lockfile.held(path, CrawlBusy, renew_s=0.05):
        os.utime(path, (time.time() - 10 * lockfile.STALE_S,) * 2)  # as if the crawl had run for 100 minutes
        deadline = time.time() + 5
        while lockfile.stale(path, time.time()) is not None and time.time() < deadline:
            time.sleep(0.02)
        assert lockfile.stale(path, time.time()) is None
    assert not path.exists()


def test_a_crawl_lock_left_by_a_dead_process_is_taken_over(home):
    write_config(home, {"confs": DEFAULT_SOURCES["confs"]})
    (home / CRAWL_LOCK).write_text("pid 999999999\n")  # no such process
    if os.name == "nt":  # Windows can't ask whether a pid lives (lockfile.alive): there the lock's age decides
        os.utime(home / CRAWL_LOCK, (time.time() - 2 * lockfile.STALE_S,) * 2)
    env = Env(home, SAMPLE_ROUTES)
    assert env.run_once(force=True)
    assert not (home / CRAWL_LOCK).exists()
