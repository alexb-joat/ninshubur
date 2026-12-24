# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""The uptime figure is true in both directions: an explorer that may read nothing now is not broken, and a daemon that is
dead is never excused. Invented sites and orders, fake clocks, no network."""
from __future__ import annotations

import pytest

from ninshubur import health, heartbeat, uptime
from ninshubur.__main__ import main
from ninshubur.explorer import cycle, store
from ninshubur.explorer.frontier import Frontier
from ninshubur.policy import Policy
from tests.conftest import NOW, write_config, write_profiles

H, D = 3600.0, 86400.0
MID = NOW - NOW % D  # 00:00 UTC


@pytest.fixture
def clock(home, monkeypatch):
    """A data folder with a config, the command line's clock in ``clock[0]``, and a cycle that would find nothing to read."""
    now = [MID + 60]
    monkeypatch.setattr("ninshubur.__main__.time.time", lambda: now[0])
    monkeypatch.setattr("ninshubur.explorer.sandbox.Sandbox.unavailable", lambda self: None)
    monkeypatch.setattr("ninshubur.explorer.cli._online", lambda app: None)
    write_config(home, admit=False)
    write_profiles(home)
    return now


def offer(home, at, *urls, order_id=None):
    conn = store.connect(home)
    fr = Frontier(conn, Policy.load(home), home, now=lambda: at)
    for u in urls:
        assert fr.offer(u, order_id=order_id).queued
    conn.commit()
    conn.close()


def read_page(home, at, url):
    conn = store.connect(home)
    Frontier(conn, Policy.load(home), home, now=lambda: at).record(url, status=200, body=b"<html>a plain page</html>",
                                                                   outcome="ok", useful=False)
    conn.commit()
    conn.close()


def runs(clock, hours):
    for h in hours:
        clock[0] = MID + 60 + h * H
        assert main(["explore", "run"]) == 0


def explorer_beats(home):
    return [b for b in heartbeat.read(home, 0, 4e9) if b["who"] == "explorer"]


# -- finding 1: nothing it may read is not a fault -------------------------------------------------------------------------------
def test_an_explorer_that_read_its_sites_page_for_the_day_lost_nothing_and_is_ok(home, clock):
    offer(home, clock[0], *(f"https://alder.example/{p}" for p in "abc"))
    read_page(home, clock[0], "https://alder.example/a")   # a new site: one page a day
    heartbeat.explorer_beat(home, now=clock[0], due=True, worked=True)
    runs(clock, range(1, 13))
    st = uptime.read(home, clock[0], 1).streams["explorer"]
    assert (st.worked, st.lost, st.n, st.idle) == (1, 0, 1, 12)
    assert health.check(home, clock[0]).state == "ok"


def test_an_explorer_whose_only_order_is_paused_is_ok(home, clock):
    offer(home, clock[0], "https://birch.example/a", order_id="paused-one")   # no running order has this id
    runs(clock, range(1, 13))
    st = uptime.read(home, clock[0], 1).streams["explorer"]
    assert (st.lost, st.idle) == (0, 12)
    assert health.check(home, clock[0]).state == "ok"


def test_an_explorer_that_may_read_and_does_not_is_lost_and_degraded(home, clock, monkeypatch):
    offer(home, clock[0], "https://alder.example/a")

    async def nothing(gate, sandbox, limit, **kw):
        return cycle.CycleReport()
    monkeypatch.setattr("ninshubur.explorer.cycle.run_cycle", nothing)
    runs(clock, range(1, 6))
    assert uptime.read(home, clock[0], 1).streams["explorer"].lost == 5
    assert [r.code for r in health.check(home, clock[0]).why] == ["explorer_idle"]


def test_a_url_offered_a_minute_ago_has_not_waited_for_days(home, clock):
    offer(home, MID - 6 * D, "https://alder.example/a")
    read_page(home, MID - 5 * D, "https://alder.example/a")
    offer(home, clock[0], "https://alder.example/b")
    assert health.check(home, clock[0] + 60).state == "ok"
    (why,) = health.check(home, clock[0] + 4 * H).why      # nobody came for it in four hours
    assert why.code == "explorer_idle" and why.since == clock[0] and "4 awake hours while 1 URL waits" in why.text


def test_a_new_day_opens_the_sites_again_and_the_wait_counts_from_the_last_run_that_had_nothing(home, clock):
    offer(home, clock[0], "https://alder.example/a", "https://alder.example/b")
    read_page(home, clock[0], "https://alder.example/a")
    runs(clock, range(1, 24))
    assert health.check(home, MID + D + 120).state == "ok"               # the first run of the new day is not due yet
    (why,) = health.check(home, MID + D + 4 * H).why                     # and now the explorer is gone
    assert why.code == "explorer_idle" and why.since == MID + 60 + 23 * H


def test_old_beats_that_cannot_say_whether_a_page_was_allowed_are_named(home):
    for h in range(4):   # as written before: due whenever a URL was queued, no reason, no start of the run
        heartbeat.beat(home, "explorer", now=MID + h * H, due=True, worked=h == 0, period_s=H)
    rep = uptime.read(home, MID + 3.2 * H, 1)
    assert rep.streams["explorer"].lost == 3                             # not picked as the kind reading
    assert "3 of the explorer's lost runs were written by an older version" in "\n".join(uptime.lines(rep))
    assert rep.as_json()["unsure_runs"] == 3


# -- findings 7 and 9: a dead daemon has no excuse and is not "not yet there" ------------------------------------------------------
TICK = 30.0


def daemon(home, a, b, *, step=TICK, **kw):
    while a < b:
        heartbeat.beat(home, "daemon", now=a, period_s=step, **{"due": True, "worked": True, **kw})
        a += step


def explorer(home, a, b, **kw):
    while a < b:
        heartbeat.explorer_beat(home, now=a, **{"due": True, "worked": True, **kw})
        a += H


def printed(rep):
    return "\n".join(uptime.lines(rep, lambda t: f"@{(t - MID) / H:g}h"))


def test_both_dead_for_longer_than_the_window_is_a_standstill_not_a_beginning(home):
    daemon(home, MID, MID + H, step=300.0)
    explorer(home, MID, MID + H)
    rep = uptime.read(home, MID + 72 * H, 2)
    out = printed(rep)
    assert "no heartbeat yet" not in out and "no heartbeat in this window" in out.splitlines()[0]
    assert "no heartbeat since @0h" in out
    d, e = rep.streams["daemon"], rep.streams["explorer"]
    assert (d.worked, d.lost, d.share) == (0, 576, 0.0) and (e.worked, e.lost, e.share) == (0, 48, 0.0)
    assert "a machine asleep all that time would look the same" in out
    assert rep.as_json()["silent_since"] == {"daemon": MID + 55 * 60, "explorer": MID}


def test_a_dead_daemon_beside_a_living_explorer_is_lost(home):
    daemon(home, MID, MID + H, step=300.0)
    explorer(home, MID, MID + 72 * H)
    rep = uptime.read(home, MID + 71.5 * H, 2)
    assert rep.streams["explorer"].share == 1.0 and rep.streams["daemon"].share == 0.0
    assert "would look the same" not in printed(rep)      # the explorer's runs show the machine was on


def test_a_daemon_that_comes_back_does_not_hide_the_days_it_was_gone(home):
    daemon(home, MID, MID + H, step=300.0)
    daemon(home, MID + 71 * H, MID + 72 * H, step=300.0)
    rep = uptime.read(home, MID + 72 * H, 2)
    st = rep.streams["daemon"]
    assert (st.worked, st.lost) == (12, 47 * 12)          # the window opens at 24 h, the daemon is back at 71 h
    assert "daemon was silent since @0.916667h" in printed(rep)


def test_a_night_across_the_windows_start_is_still_excused(home):
    daemon(home, MID, MID + 12 * H, step=300.0, boot=MID - 60)
    explorer(home, MID, MID + 12 * H)
    daemon(home, MID + 24 * H, MID + 30 * H, step=300.0, boot=MID + 24 * H - 30)
    explorer(home, MID + 24 * H + 60, MID + 30 * H)
    rep = uptime.read(home, MID + 30 * H, 0.5)            # opens at 18 h, in the middle of the night
    assert [rep.streams[w].lost for w in heartbeat.WHO] == [0, 0]


def test_a_daemon_dead_for_longer_than_the_beats_are_kept_is_still_named(home):
    daemon(home, MID, MID + H, step=300.0)
    assert "no heartbeat since" in printed(uptime.read(home, MID + 50 * D, 7))


def test_an_offline_explorer_run_does_not_excuse_a_dead_daemon(home):
    daemon(home, MID, MID + H)
    explorer(home, MID, MID + 1.5 * H)
    heartbeat.explorer_beat(home, now=MID + 2 * H, due=True, worked=False, why="offline", online=False)
    daemon(home, MID + 2 * H, MID + 3 * H)
    explorer(home, MID + 3 * H, MID + 3.1 * H)
    rep = uptime.read(home, MID + 3 * H, 1)
    assert rep.streams["daemon"].lost == 120              # from 01:00:00 to 01:59:30
    assert (rep.streams["explorer"].lost, rep.streams["explorer"].excused) == (0, 1)
    assert "1.0 h of it for the explorer only" in printed(rep)


def test_an_explorer_that_says_offline_while_the_daemon_is_online_is_named(home):
    daemon(home, MID, MID + 10 * H, online=True)
    explorer(home, MID + H, MID + 10 * H, worked=False, why="offline", online=False)
    rep = uptime.read(home, MID + 10 * H, 1)
    assert rep.excused_h == 0 and rep.streams["daemon"].share == 1.0
    assert "9 explorer runs said offline while the daemon was online" in printed(rep)


def test_a_network_that_came_back_right_after_the_run_is_no_contradiction(home):
    daemon(home, MID, MID + H, worked=False, why="offline", online=False)
    heartbeat.explorer_beat(home, now=MID + H, due=True, worked=False, why="offline", online=False)
    daemon(home, MID + H + 20, MID + 1.5 * H, online=True)
    rep = uptime.read(home, MID + 1.5 * H, 1)
    assert rep.contradicted == 0 and rep.excused_h == pytest.approx(1, abs=0.02)


def test_an_offline_daemon_beat_still_excuses_both(home):
    daemon(home, MID, MID + H, step=300.0, online=True)
    daemon(home, MID + H, MID + 4 * H, step=300.0, worked=False, why="offline", online=False)
    daemon(home, MID + 4 * H, MID + 5 * H, step=300.0, online=True)
    explorer(home, MID, MID + 0.5 * H)
    explorer(home, MID + 4 * H, MID + 5 * H)
    rep = uptime.read(home, MID + 5 * H, 1)
    assert [rep.streams[w].lost for w in heartbeat.WHO] == [0, 0]


def test_the_score_does_not_excuse_a_dead_daemon_by_an_offline_run_either(home):
    from ninshubur import score
    daemon(home, MID, MID + H, step=300.0)
    explorer(home, MID, MID + 1.5 * H)
    heartbeat.explorer_beat(home, now=MID + 2 * H, due=True, worked=False, why="offline", online=False)
    daemon(home, MID + 2 * H, MID + 3 * H, step=300.0)
    up = score.summary(home, MID + 3 * H, 1)["uptime"]
    assert up["daemon"]["lost"] == 12 and up["explorer"]["lost"] == 0


# -- finding 6: a long crawl is a running crawler --------------------------------------------------------------------------------
def test_the_page_says_on_in_the_middle_of_a_long_crawl(home, monkeypatch):
    import asyncio

    from ninshubur import webscreen, webstate
    from tests.test_heartbeat import _daemon_env, _StandInClock
    env = _daemon_env(home)
    clock, seen = _StandInClock(monkeypatch), []
    env.scheduler.now = clock.now

    async def run_once(**_):
        for _i in range(16):
            await asyncio.sleep(10)
            seen.append((webstate._crawler(home, env.scheduler.cfg, None, {"active": False}, clock.now())["state"],
                         webscreen._daemon_alive(home, clock.now())))
        return []

    async def go():
        stop = asyncio.Event()
        env.scheduler.run_once = run_once
        env.scheduler.after_tick = stop.set
        await env.scheduler.daemon(stop=stop, tick_s=TICK)
    clock.run(go())
    assert seen == [("on", True)] * 16
    assert webstate._crawler(home, env.scheduler.cfg, None, {"active": False}, clock.now() + 200)["state"] == "off"   # and dead is dead
