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
from tests.conftest import NOW, needs_linux, write_config, write_profiles

H, D = 3600.0, 86400.0
MID = NOW - NOW % D  # 00:00 UTC


@pytest.fixture
def clock(home, monkeypatch):
    """A data folder with a config, the command line's clock in ``clock[0]``, and a cycle that would find nothing to read."""
    now = [MID + 60]
    monkeypatch.setattr("ninshubur.__main__.time.time", lambda: now[0])
    monkeypatch.setattr("ninshubur.explorer.sandbox.Sandbox.unavailable", lambda self: None)
    monkeypatch.setattr("ninshubur.explorer.cli._online", lambda app: None)
    monkeypatch.setattr(heartbeat, "UPTIME_FILE", str(home / "no such file"))   # this machine started a day before, on this clock
    monkeypatch.setattr(heartbeat, "_since_boot", lambda: now[0] - (MID - D))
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
@needs_linux
def test_an_explorer_that_read_its_sites_page_for_the_day_lost_nothing_and_is_ok(home, clock):
    offer(home, clock[0], *(f"https://alder.example/{p}" for p in "abc"))
    read_page(home, clock[0], "https://alder.example/a")   # a new site: one page a day
    heartbeat.explorer_beat(home, now=clock[0], due=True, worked=True)
    runs(clock, range(1, 13))
    st = uptime.read(home, clock[0], 1).streams["explorer"]
    assert (st.worked, st.lost, st.n, st.idle) == (1, 0, 1, 12)
    assert health.check(home, clock[0]).state == "ok"


@needs_linux
def test_an_explorer_whose_only_order_is_paused_is_ok(home, clock):
    offer(home, clock[0], "https://birch.example/a", order_id="paused-one")   # no running order has this id
    runs(clock, range(1, 13))
    st = uptime.read(home, clock[0], 1).streams["explorer"]
    assert (st.lost, st.idle) == (0, 12)
    assert health.check(home, clock[0]).state == "ok"


@needs_linux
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


@needs_linux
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
    assert printed(rep).splitlines()[0].endswith("(the daemon from the window's start)")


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
def crawl_states(home, monkeypatch, *, ticks, moving):
    """What the page says each ten seconds of a crawl, in which requests finish (``moving``) or none does, and 200 s after it."""
    import asyncio

    from ninshubur import webscreen, webstate
    from tests.test_heartbeat import _daemon_env, _StandInClock
    env = _daemon_env(home)
    clock, seen = _StandInClock(monkeypatch), []
    env.scheduler.now = clock.now

    async def run_once(**_):
        for _i in range(ticks):
            await asyncio.sleep(10)
            seen.append((webstate._crawler(home, env.scheduler.cfg, None, {"active": False}, clock.now())["state"],
                         webscreen._daemon_alive(home, clock.now())))
        return []

    async def go():
        stop = asyncio.Event()
        env.scheduler.run_once = run_once
        env.scheduler._progress = lambda: (len(seen) if moving else 0, False)
        env.scheduler.after_tick = stop.set
        await env.scheduler.daemon(stop=stop, tick_s=TICK)
    clock.run(go())
    return seen, webstate._crawler(home, env.scheduler.cfg, None, {"active": False}, clock.now() + 200)["state"]


def test_the_page_says_on_in_the_middle_of_a_long_crawl(home, monkeypatch):
    assert crawl_states(home, monkeypatch, ticks=16, moving=True) == ([("on", True)] * 16, "off")   # and dead is dead


# -- the machine's start, in the explorer's beats too; findings 10 and 11 ----------------------------------------------------------
@needs_linux
def test_an_explorer_run_records_when_the_machine_started_also_where_proc_is_hidden(home, clock, monkeypatch, tmp_path):
    """The explorer's unit has ``ProcSubset=pid``: there is no /proc/uptime in it."""
    monkeypatch.setattr(heartbeat, "UPTIME_FILE", str(tmp_path / "hidden"))
    monkeypatch.setattr(heartbeat, "_since_boot", lambda: 5000.0)
    runs(clock, [1])
    assert explorer_beats(home)[-1]["boot"] == clock[0] - 5000
    monkeypatch.setattr(heartbeat, "_since_boot", lambda: None)   # a system without that clock
    runs(clock, [2])
    assert explorer_beats(home)[-1]["boot"] is None


def test_the_explorers_boot_excuses_a_night_off_without_a_daemon(home):
    explorer(home, MID, MID + 10 * H, boot=MID - 60)
    explorer(home, MID + 20 * H, MID + 24 * H, boot=MID + 20 * H - 60)
    rep = uptime.read(home, MID + 23 * H + 60, 1)
    assert rep.streams["explorer"].lost == 0 and rep.excused_h == pytest.approx(11, abs=0.02)


def test_a_dead_daemon_is_lost_up_to_the_last_run_that_saw_the_same_start(home):
    """Two runs far apart with one boot time: the machine was on, however long the gap (the older rule excused it)."""
    daemon(home, MID, MID + H, step=300.0, boot=MID - 60)
    heartbeat.explorer_beat(home, now=MID + 4 * H, due=True, worked=True, boot=MID - 60)
    heartbeat.explorer_beat(home, now=MID + 9 * H, due=True, worked=True, boot=MID - 60)
    daemon(home, MID + 20 * H, MID + 21 * H, step=300.0, boot=MID + 20 * H - 60)
    st = uptime.read(home, MID + 21 * H, 1).streams["daemon"]
    assert st.lost == pytest.approx(8 * 12, abs=1)       # 01:00 to 09:00, not the night after it


def present(monkeypatch, now, boot):
    monkeypatch.setattr("ninshubur.heartbeat.time.time", lambda: now)
    monkeypatch.setattr(heartbeat, "boot_time", lambda at, **kw: boot)


def test_after_a_boot_the_night_is_excused_with_the_first_beat(home, monkeypatch):
    from ninshubur import score
    daemon(home, MID, MID + 8 * H, boot=MID - 60)
    boot = MID + 18 * H
    present(monkeypatch, boot + 20, boot)
    rep = uptime.read(home, boot + 20, 1)                 # off, or on without a daemon? Lost until the daemon is back, and said
    assert rep.streams["daemon"].lost == 1201 and "a machine that was off would look the same" in printed(rep)
    heartbeat.beat(home, "daemon", now=boot + 30, due=True, worked=True, period_s=TICK, boot=boot)
    present(monkeypatch, boot + 40, boot)
    rep = uptime.read(home, boot + 40, 1)
    assert rep.streams["daemon"].share == 1.0 and rep.excused_h == pytest.approx(10, abs=0.02)
    assert score.summary(home, boot + 40, 1)["uptime"]["daemon"]["lost"] == 0


def test_a_question_about_another_time_does_not_use_this_machines_start(home, monkeypatch):
    daemon(home, MID, MID + 8 * H, boot=MID - 60)
    present(monkeypatch, MID + 99 * D, MID + 12 * H)
    assert uptime.read(home, MID + 18 * H, 1).streams["daemon"].lost == 1200


def test_health_right_after_a_boot_does_not_count_the_night(home, monkeypatch):
    offer(home, MID, "https://alder.example/a", "https://alder.example/b")
    read_page(home, MID + 7 * H, "https://alder.example/a")
    daemon(home, MID, MID + 8 * H, boot=MID - 60, step=300.0)
    now = MID + D + 60
    present(monkeypatch, now, now - 30)
    assert health.check(home, now).state == "ok"
    present(monkeypatch, now, MID - 60)                   # the machine was never off
    assert health.check(home, now).state == "degraded"


def test_a_clock_set_forward_is_not_downtime_but_a_dead_hour_beside_it_is(home):
    daemon(home, MID, MID + H, boot=MID - 5 * D)
    daemon(home, MID + 2 * H, MID + 3 * H, boot=MID - 5 * D + H)        # the clock went forward by an hour
    assert uptime.read(home, MID + 3 * H, 1).streams["daemon"].lost == 0
    daemon(home, MID + 6 * H, MID + 7 * H, boot=MID - 5 * D + 2 * H)    # by one more, in a gap of three
    assert uptime.read(home, MID + 7 * H, 1).streams["daemon"].lost == pytest.approx(2 * 120, abs=1)


def test_a_clock_set_forward_is_no_restart_for_the_lease():
    from ninshubur.lease import machine_excuses
    rec = {"who": "daemon", "period_s": 30.0, "awake": True, "online": None, "due": True, "worked": True}
    beats = [{**rec, "at": MID, "boot": MID - D}, {**rec, "at": MID + H, "boot": MID - D + H}]
    assert machine_excuses(beats, MID - 10, MID + H) is False


# -- finding 8: a run is on time when it starts on time ----------------------------------------------------------------------------
def long_and_short_runs(home, hours):
    for h in hours:   # every second run takes 40 minutes, the others three
        at = MID + h * H
        heartbeat.explorer_beat(home, now=at + (40 if h % 2 else 3) * 60, due=True, worked=True, began=at + 60)


def test_hourly_runs_that_start_on_time_lose_nothing_when_some_take_long(home):
    from ninshubur import score
    long_and_short_runs(home, range(24))
    now = MID + 24 * H - 60
    st = uptime.read(home, now, 1).streams["explorer"]
    assert (st.worked, st.lost, st.share) == (24, 0, 1.0)
    assert score.summary(home, now, 1)["uptime"]["explorer"]["lost"] == 0


def test_a_run_that_never_started_is_lost_also_between_a_long_and_a_short_one(home):
    long_and_short_runs(home, [1, 3, 4])                  # 02:00 did not run; the ends of 1 and 3 are 2 h apart, of 3 and 4 only 23 min
    heartbeat.explorer_beat(home, now=MID + 6 * H + 180, due=True, worked=True, began=MID + 6 * H + 60)
    st = uptime.read(home, MID + 6.5 * H, 1).streams["explorer"]
    assert (st.worked, st.lost) == (4, 2)                 # 02:00 and 05:00


def test_a_beat_without_a_start_beside_one_with_it_is_measured_from_end_to_end(home):
    heartbeat.explorer_beat(home, now=MID + 40 * 60, due=True, worked=True)
    heartbeat.explorer_beat(home, now=MID + 100 * 60, due=True, worked=True, began=MID + 61 * 60)
    heartbeat.explorer_beat(home, now=MID + 160 * 60, due=True, worked=True)
    assert uptime.read(home, MID + 170 * 60, 1).streams["explorer"].lost == 0


# -- finding 12: when the explorer looks next ---------------------------------------------------------------------------------------
@pytest.fixture
def utc(monkeypatch):
    import time
    monkeypatch.setenv("TZ", "UTC")
    if hasattr(time, "tzset"):
        time.tzset()
    yield
    monkeypatch.undo()
    if hasattr(time, "tzset"):
        time.tzset()


def test_the_next_look_is_the_timers_next_full_hour(home, utc):
    from ninshubur import webstate
    heartbeat.explorer_beat(home, now=MID + 10 * H + 23 * 60, due=True, worked=True, began=MID + 10 * H + 180)
    assert webstate.next_run(home, MID + 10.5 * H)["at"] == MID + 11 * H
    late = MID + 11 * H + 5 * 60                          # the timer waits up to ten minutes past the hour
    assert webstate.next_run(home, late)["at"] == late
    assert webstate.next_run(home, MID + 11 * H + 11 * 60)["at"] == MID + 12 * H
    heartbeat.explorer_beat(home, now=late, due=True, worked=True, began=late - 60)
    assert webstate.next_run(home, late + 60)["at"] == MID + 12 * H


@pytest.mark.parametrize("stop", ["STOP", "explorer/STOP"])
def test_there_is_no_next_look_while_fetching_is_stopped(home, stop):
    from ninshubur import webstate
    heartbeat.explorer_beat(home, now=MID, due=True, worked=True)
    assert webstate.next_run(home, MID + 60) is not None
    (home / stop).write_text("{}")
    assert webstate.next_run(home, MID + 60) is None


# -- a standstill is never "nothing due" (the review of 24 Dec) ---------------------------------------------------------------------
def all_time_out(monkeypatch, cause="ConnectTimeout"):
    from ninshubur.explorer.gate import ExplorerGate

    async def silent(self, host):
        self.probe_error = cause
        return None
    monkeypatch.setattr(ExplorerGate, "probe_soft404", silent)


@needs_linux
@pytest.mark.parametrize("cause", ["ConnectTimeout", "timeout"])
def test_sixty_hours_of_requests_nobody_answers_are_lost_and_degraded(home, clock, monkeypatch, cause):
    all_time_out(monkeypatch, cause)
    offer(home, clock[0], *(f"https://s{i}.example/{p}" for i in range(6) for p in "ab"))
    states = {}
    for h in range(60):
        runs(clock, [h])
        states[h] = health.check(home, clock[0] + 1800).state
        if h == 40:
            rep = uptime.read(home, clock[0] + 1800, 7)
            assert (rep.streams["explorer"].worked, rep.streams["explorer"].lost) == (0, 41)
            assert rep.why_lost == {"no_answer": 41}
    assert {states[h] for h in range(4, 48)} == {"degraded"}
    if cause == "ConnectTimeout":                          # the sites are stopped after three days, and will be asked again
        assert {states[h] for h in range(48, 60)} == {"degraded"}


@needs_linux
def test_one_site_that_answers_makes_the_run_work_and_the_rest_of_the_day_is_idle(home, clock, monkeypatch):
    from ninshubur.explorer.gate import ExplorerGate

    async def one_answers(self, host):
        self.probe_error = "" if host == "alder.example" else "ConnectTimeout"
        if host != "alder.example":
            return None
        self.frontier.stop_site("alder.example", "soft_404: a random path answered 200")
        return True
    monkeypatch.setattr(ExplorerGate, "probe_soft404", one_answers)
    offer(home, clock[0], *(f"https://{s}.example/{p}" for s in ("alder", "birch") for p in "ab"))
    runs(clock, range(12))
    st = uptime.read(home, clock[0], 1).streams["explorer"]
    assert (st.worked, st.lost, st.idle) == (1, 0, 11)


@pytest.fixture
def web(monkeypatch):
    """The sites that give no answer (a set to change); every other one answers with a page that is not there. Real cycles."""
    from ninshubur.explorer.gate import ExplorerGate, Outcome
    dead = set()

    def silent(at):
        return "all" in dead or any(f"{d}.example" in at for d in dead)

    async def probe(self, host):
        self.probe_error = "ConnectTimeout" if silent(host) else ""
        return None if silent(host) else False

    async def fetch(self, url, record=False):
        return Outcome(url, None, "ConnectTimeout") if silent(url) else Outcome(url, 404, "http_404", bytes=9)
    monkeypatch.setattr(ExplorerGate, "probe_soft404", probe)
    monkeypatch.setattr(ExplorerGate, "fetch", fetch)
    return dead


def states_of(home, clock, hours):
    out = []
    for h in hours:
        runs(clock, [h])
        out.append(health.check(home, clock[0] + 1800).state)
    return out


@needs_linux
def test_one_dead_site_offered_during_the_day_does_not_break_25_healthy_ones(home, clock, web):
    web.add("dead")
    offer(home, clock[0], *(f"https://s{i}.example/{p}" for i in range(25) for p in "abcd"))
    states = states_of(home, clock, range(5))
    offer(home, clock[0], "https://dead.example/a", "https://dead.example/b")
    states += states_of(home, clock, range(5, 30))
    assert set(states) == {"ok"}
    st = uptime.read(home, clock[0], 7).streams["explorer"]
    assert st.lost == 1 and st.worked >= 2                 # the run that asked the dead site and nothing else


@needs_linux
def test_a_dead_site_left_after_eight_finished_ones_is_not_a_standstill_once_it_is_stopped(home, clock, web):
    web.add("dead")
    offer(home, clock[0], *(f"https://s{i}.example/a" for i in range(8)), "https://dead.example/a")
    states = states_of(home, clock, range(0, 72, 3))
    assert set(states[:8]) == {"ok"}                       # day 0: eight sites answered
    conn = store.connect(home)
    assert conn.execute("SELECT status FROM explorer_sites WHERE site='dead.example'").fetchone()[0] == "stopped"
    conn.close()
    assert set(states[17:]) == {"ok"}


@needs_linux
def test_every_site_silent_after_good_days_is_a_standstill_also_once_they_are_stopped(home, clock, web):
    offer(home, clock[0], *(f"https://s{i}.example/{p}" for i in range(25) for p in "abcdefgh"))
    assert set(states_of(home, clock, range(24))) == {"ok"}
    web.add("all")
    states = states_of(home, clock, range(24, 24 * 5))
    assert set(states[4:]) == {"degraded"}                 # the sites are stopped from the third day of it on
    st = uptime.read(home, clock[0], 4).streams["explorer"]
    assert (st.worked, st.lost, st.share) == (0, 96, 0.0)


@needs_linux
@pytest.mark.parametrize("answered_before", [False, True])
def test_the_only_site_of_an_install_silent_is_a_standstill(home, clock, web, answered_before):
    offer(home, clock[0], *(f"https://only.example/{p}" for p in "abcdefgh"))
    if not answered_before:
        web.add("all")
    states_of(home, clock, range(0, 24, 3))
    web.add("all")
    states = states_of(home, clock, range(24, 24 * 4))
    assert set(states[4:]) == {"degraded"}
    st = uptime.read(home, clock[0], 3).streams["explorer"]
    assert (st.worked, st.share) == (0, 0.0) and st.lost >= 71


@needs_linux
def test_an_order_paused_after_a_failed_run_has_nothing_due(home, clock):
    offer(home, clock[0], "https://birch.example/a", order_id="paused-one")
    heartbeat.explorer_beat(home, now=clock[0], due=True, worked=False, why="no_answer", began=clock[0])
    runs(clock, range(1, 6))
    assert uptime.read(home, clock[0], 1).streams["explorer"].idle == 5


@pytest.mark.parametrize(("answers", "result"), [
    ([(None, "ConnectTimeout", "")], (False, "no_answer")), ([(502, "http_502", "")], (False, "server_error")),
    ([(200, "ok", "parse")], (False, "cycle_error")), ([(None, "robots_disallow", "")], (True, "")),
    ([(502, "http_502", ""), (404, "http_404", "")], (True, "")), ([], (False, ""))])
def test_a_run_works_when_a_server_answered_it(answers, result):
    from ninshubur.explorer.due import run_result
    assert run_result([cycle.Line("https://a.example/", code, status, error_step=step) for status, code, step in answers]) == result


@needs_linux
@pytest.mark.parametrize("text", [b"id: [larks\n", b"\xff\xfe broken"])
def test_a_damaged_order_file_with_urls_queued_is_lost_and_degraded(home, clock, text):
    offer(home, clock[0], "https://birch.example/a", "https://birch.example/b", order_id="larks")
    (home / "orders").mkdir(exist_ok=True)
    (home / "orders" / "larks.yaml").write_bytes(text)
    runs(clock, range(29))
    rep = uptime.read(home, clock[0], 2)
    assert (rep.streams["explorer"].lost, rep.why_lost) == (29, {"order_refused": 29})
    (why,) = health.check(home, clock[0]).why
    assert why.code == "explorer_idle" and "2 URLs wait" in why.text and "file of an order is refused" in why.text


def test_a_dead_daemons_days_stay_lost_when_the_machine_restarts(home, monkeypatch):
    from ninshubur import score
    daemon(home, MID, MID + D, step=300.0, boot=MID - 60)
    boot = MID + 6 * D
    for later in (120, 2 * H):
        present(monkeypatch, boot + later, boot)
        rep = uptime.read(home, boot + later, 7)
        st = rep.streams["daemon"]
        assert st.worked == 288 and st.lost >= 1439 and st.share < 0.17
        assert score.summary(home, boot + later, 7)["uptime"]["daemon"]["lost"] == st.lost
        assert "a machine that was off would look the same" in printed(rep)
        assert rep.as_json()["restart_hours"] == pytest.approx(120, abs=0.2)
    daemon(home, boot + 2 * H, boot + 3 * H, step=300.0, boot=boot)       # it is back: excused, and still said
    rep = uptime.read(home, boot + 3 * H, 7)
    assert rep.excused_h == pytest.approx(120, abs=0.2) and "can't tell" in printed(rep)


def test_nights_switched_off_are_not_called_unsure_but_a_longer_stretch_is_named(home):
    for d in (0, 1, 2, 5):
        boot = MID + d * D + 8 * H
        daemon(home, boot + 60, boot + 15 * H, step=300.0, boot=boot)
    nights = uptime.read(home, MID + 2 * D + 20 * H, 7)
    assert "not sure" not in printed(nights) and nights.as_json()["restart_hours"] == pytest.approx(18, abs=0.3)
    (line,) = [x for x in uptime.lines(uptime.read(home, MID + 5 * D + 20 * H, 7), lambda t: f"@{(t - MID) / H:.0f}h") if "not sure" in x]
    assert "from @71h to @128h" in line


def test_health_waits_ten_minutes_for_the_daemon_after_a_start(home, monkeypatch):
    offer(home, MID, "https://alder.example/a", "https://alder.example/b")
    read_page(home, MID + 7 * H, "https://alder.example/a")
    daemon(home, MID, MID + 8 * H, boot=MID - 60, step=300.0)
    boot = MID + D + 60
    for later, state in ((60, "ok"), (660, "degraded")):
        present(monkeypatch, boot + later, boot)
        assert health.check(home, boot + later).state == state


def test_time_away_for_longer_than_the_window_is_lost_but_said_to_be_unsure(home):
    daemon(home, MID, MID + D, step=300.0)
    daemon(home, MID + 11 * D, MID + 12 * D, step=300.0)
    rep = uptime.read(home, MID + 12 * D, 7)
    assert rep.streams["daemon"].worked == 288 and "a machine asleep or off all that time would look the same" in printed(rep)
    explorer(home, MID + D, MID + 11 * D)                                  # its runs show that the machine was on
    assert "would look the same" not in printed(uptime.read(home, MID + 12 * D, 7))


def test_a_daemon_tried_once_long_ago_has_no_share(home):
    from ninshubur import score
    daemon(home, MID, MID + 1500, step=300.0)
    explorer(home, MID + 50 * D, MID + 60 * D)
    rep = uptime.read(home, MID + 60 * D, 7)
    assert "daemon" not in rep.streams and "daemon" not in score.summary(home, MID + 60 * D, 7)["uptime"]
    assert "  daemon    no heartbeat since @0.333333h" in printed(rep)


def test_the_page_does_not_say_on_while_a_crawl_hangs(home, monkeypatch):
    states, _ = crawl_states(home, monkeypatch, ticks=60, moving=False)
    assert states[0] == ("on", True) and states[-1] == ("off", False)
