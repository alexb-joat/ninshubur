# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""A Retry-After holds when something else goes wrong meanwhile (G10): the computer's clock is set back or jumps, the answer comes while
another request stands in line, or the database can't take the wait."""
from __future__ import annotations

import random
import sqlite3

import httpx
import pytest

from ninshubur import pace
from ninshubur.db import connect
from ninshubur.fetch import RETRY_AFTER_MAX_S, retry_after_s
from ninshubur.pace import pace_path, stored_waits
from tests import test_explorer_ladder as ladder
from tests.conftest import NOW
from tests.test_fetch import HOST, SPEC, SRC, run
from tests.test_retry_after_hosts import FEED, PLAIN, WWW, crawl
from tests.test_retry_after_waits import PLAN, WAITING, again, fetcher

DAY = 86400.0


# -- the clock --------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("restart", [False, True])
@pytest.mark.parametrize("back", [90, 600, 3600, 5 * DAY])
def test_a_clock_set_back_ends_no_wait_early(home, policy, back, restart):
    f, conn, seen, clock = fetcher(home, policy, (429, "86400"))
    run(f.fetch(PLAN, SRC, SPEC))
    until, asked = clock.t + DAY, len(seen.calls)
    clock.t += 60 - back
    if restart:
        f = again(home, policy, connect(home), clock, seen)
    for t in (clock.t, clock.t + DAY - 1000, until - 1000):
        clock.t = t
        assert run(f.fetch(PLAN, SRC, SPEC)).error == WAITING
    assert len(seen.calls) == asked
    clock.t = until + 1
    assert run(f.fetch(PLAN, SRC, SPEC)).status == 200


def test_a_jump_ahead_and_back_deletes_no_wait(home, policy):
    f, conn, seen, clock = fetcher(home, policy, (429, "86400"))
    run(f.fetch(PLAN, SRC, SPEC))
    asked, t = len(seen.calls), clock.t
    clock.t = t + 400 * DAY
    f.gate.note_retry_after("other.example", 7200)
    clock.t = t + 600
    assert run(f.fetch(PLAN, SRC, SPEC)).error == WAITING and len(seen.calls) == asked


def test_a_clock_that_starts_in_1970_and_is_then_set_right_ends_no_wait(home, policy):
    """A computer with a dead clock battery starts in 1970 until it has the network time; a run in between must not cost the wait."""
    f, conn, seen, clock = fetcher(home, policy, (429, str(int(20 * DAY))))
    clock.t = NOW + 600  # ten minutes ahead when the site answered
    run(f.fetch(PLAN, SRC, SPEC))
    asked = len(seen.calls)
    for t in (1000.0, NOW + 60, 2000.0, NOW + 5 * DAY, NOW + 19 * DAY):
        clock.t = t
        assert run(again(home, policy, connect(home), clock, seen).fetch(PLAN, SRC, SPEC)).error == WAITING
    assert len(seen.calls) == asked


def test_a_clock_set_back_again_and_again_still_lets_the_wait_end(home, policy):
    f, conn, seen, clock = fetcher(home, policy, (429, "86400"))
    clock.t = NOW + 400 * DAY
    run(f.fetch(PLAN, SRC, SPEC))
    for t in (NOW, NOW - 600, NOW - 1200):
        clock.t = t
        assert run(again(home, policy, connect(home), clock, seen).fetch(PLAN, SRC, SPEC)).error == WAITING
    clock.t = NOW - 1200 + RETRY_AFTER_MAX_S + 1
    assert run(again(home, policy, connect(home), clock, seen).fetch(PLAN, SRC, SPEC)).status == 200


def year_ahead_once(home, policy):
    """A site that asked for an hour while the clock was a year ahead, as its row stands on the day the wait ends: 30 days later."""
    f, conn, seen, clock = fetcher(home, policy, (429, "3600"))
    clock.t = NOW + 366 * DAY
    run(f.fetch(PLAN, SRC, SPEC))
    clock.t = NOW
    assert run(again(home, policy, conn, clock, seen).fetch(PLAN, SRC, SPEC)).error == WAITING
    clock.t = NOW + RETRY_AFTER_MAX_S + 1
    return again(home, policy, conn, clock, seen), conn, seen, clock


def test_a_clock_that_was_a_year_ahead_once_shuts_a_recovered_site_only_once(home, policy):
    f, conn, seen, clock = fetcher(home, policy, (429, "3600"))
    clock.t = NOW + 366 * DAY
    run(f.fetch(PLAN, SRC, SPEC))
    shut = []
    for day in range(366):  # a new process a day
        clock.t = NOW + day * DAY
        if run(again(home, policy, conn, clock, seen).fetch(PLAN, SRC, SPEC)).error == WAITING:
            shut.append(day)
    assert shut == list(range(30))


def test_a_jump_ahead_and_an_answer_then_delete_no_wait_noted_by_a_right_clock(home, policy):
    f, conn, seen, clock = fetcher(home, policy, (429, "86400"))
    run(f.fetch(PLAN, SRC, SPEC))
    t = clock.t
    clock.t = t + 2 * DAY
    assert run(f.fetch(PLAN, SRC, SPEC)).status == 200
    clock.t = t + 600
    assert run(f.fetch(PLAN, SRC, SPEC)).error == WAITING


# -- the pause --------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("wait", [120, 7 * DAY])
def test_a_wait_that_comes_during_the_pause_holds_the_request_that_pauses(home, policy, wait):
    """``www.`` pauses for its turn while the plain address answers "come back later" for both names."""
    f, conn, seen, clock = fetcher(home, policy)
    run(f.fetch(PLAN, SRC, SPEC))
    asked, real, noted = len(seen.calls), f.gate.sleep, []

    async def sleep(s):
        await real(s)
        if not noted:
            noted.append(clock.t)
            f.gate.note_retry_after(HOST, wait)
    f.gate.sleep = sleep
    r = run(f.fetch(PLAN, SRC, SPEC))
    assert noted
    if wait == 120:
        assert r.status == 200 and clock.t >= noted[0] + 120
    else:
        assert r.error == WAITING and len(seen.calls) == asked


def test_a_pause_that_never_gets_there_sends_nothing(home, policy):
    """The clock is set back during every pause: the request gives up instead of going round for ever."""
    f, conn, seen, clock = fetcher(home, policy)
    run(f.fetch(PLAN, SRC, SPEC))
    asked = len(seen.calls)
    f.gate.note_retry_after(HOST, 300)

    async def sleep(s):
        pass
    f.gate.sleep = sleep
    assert run(f.fetch(PLAN, SRC, SPEC)).error == WAITING and len(seen.calls) == asked


# -- the file of stored waits (explorer/pace.db) ---------------------------------------------------------------------------
def locked(home) -> sqlite3.Connection:
    other = sqlite3.connect(pace_path(home), isolation_level=None)
    other.execute("BEGIN EXCLUSIVE")
    return other


@pytest.mark.parametrize("how", ["another request", "the end of the run"])
def test_a_wait_the_file_could_not_take_is_saved_later_for_the_other_processes(home, policy, monkeypatch, how):
    monkeypatch.setattr(pace, "BUSY_S", 0.05)
    f, conn, seen, clock = fetcher(home, policy)
    run(f.fetch(PLAN, SRC, SPEC))
    other = locked(home)
    f.gate.note_retry_after(HOST, DAY)
    other.execute("ROLLBACK")
    assert HOST not in stored_waits(pace_path(home))
    if how == "another request":
        assert run(f.fetch(PLAN, SRC, SPEC)).error == WAITING
    else:
        run(f.aclose())
    assert stored_waits(pace_path(home))[HOST] - clock.t > DAY - 60
    assert run(again(home, policy, connect(home), clock, seen).fetch(PLAN, SRC, SPEC)).error == WAITING


def test_a_wait_saved_late_shortens_no_longer_one_saved_meanwhile(home, policy, monkeypatch):
    monkeypatch.setattr(pace, "BUSY_S", 0.05)
    f, conn, seen, clock = fetcher(home, policy)
    run(f.fetch(PLAN, SRC, SPEC))
    held = locked(home)
    f.gate.note_retry_after(HOST, 7200)
    held.execute("ROLLBACK")
    again(home, policy, connect(home), clock, seen).gate.shared.hold(HOST, clock.t + 7 * DAY)
    assert f.gate.held(HOST) > 6 * DAY and stored_waits(pace_path(home))[HOST] - clock.t > 6 * DAY


# -- everything at once -------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("seed", range(12))
def test_no_request_comes_sooner_than_before_the_waits_were_kept(home, seed):
    """Ten days of a random site and a clock that is set back and ahead. The measure is what Ninshubur did before it kept waits: a host
    that answered got no request until the clock had passed the answer plus its Retry-After, an hour at most."""
    rng = random.Random(seed)
    lead, end = rng.sample([PLAIN, WWW], 2)
    before, sooner, busy, sent = {}, [], 0, 0

    def reply(req):
        nonlocal busy, sent
        host, now = req.extensions["sni_hostname"], env.clock.t
        sent += 1
        if now < before.get(host, 0.0):
            sooner.append((host, req.url.path, before[host] - now))
        if host == lead and rng.random() < 0.5:
            return httpx.Response(301, headers={"Location": f"https://{end}{req.url.path}"})
        if rng.random() < 0.5:
            wait = rng.choice(["5", "300", "901", "7200", str(int(2 * DAY)), None])
            busy += 1
            if wait or req.url.path != "/robots.txt":  # a robots.txt without the header is asked again after ten minutes, then as now
                before[host] = now + min(retry_after_s(wait, now), 3600.0)
            return httpx.Response(rng.choice([429, 503]), headers={"Retry-After": wait} if wait else {}, text="slow down")
        return httpx.Response(404) if req.url.path == "/robots.txt" else httpx.Response(200, headers=FEED["headers"], text=FEED["body"])
    env = crawl(home, {(PLAIN, "*"): reply, (WWW, "*"): reply}, PLAIN, WWW)
    env.scheduler.max_concurrent = 1
    off, gone = 0.0, 0.0
    while gone < 10 * DAY:
        env.run_once(force=rng.random() < 0.3)
        step = rng.choice([30, 600, 3600, 6 * 3600])
        gone += step
        env.clock.t += step
        if rng.random() < 0.2:
            new = rng.choice([0.0, 0.0, 600.0, -600.0, 7200.0, 2 * DAY])  # how far the clock is off from now on
            env.clock.t += new - off
            off = new
        env.conn.execute("UPDATE sources SET health='ok'")
    assert sooner == [] and busy and sent > busy


@pytest.mark.parametrize("seed", range(12))
def test_the_explorer_asks_no_site_sooner_and_no_busy_page_more_than_three_times(home, policy, seed):
    """The same for the explorer, run once an hour: a random site with a few busy pages, and a clock that is set back and ahead."""
    rng = random.Random(seed)
    paths = [f"/{c * 6}" for c in "abcdefgh"]
    odds = {p: rng.choice([0.0, 0.0, 0.5, 1.0]) for p in paths} | {rng.choice(paths): 1.0}
    before, sooner, tries, fine = 0.0, [], {}, 0

    def reply(req):
        nonlocal before, fine
        now, path = e.clock.t, req.url.path
        if now < before:
            sooner.append((path, before - now))
        if rng.random() < odds.get(path, 0.0):
            wait = rng.choice(["5", "7200", str(int(2 * DAY)), None])
            before = now + min(retry_after_s(wait, now), 3600.0)
            tries.setdefault(path, []).append(int(now // DAY))
            return httpx.Response(rng.choice([429, 503]), headers={"Retry-After": wait} if wait else {}, text="slow down")
        fine += path in odds
        return httpx.Response(200, headers={"Content-Type": "text/html"}, text=ladder.html(path * 40)["body"]) if path in odds else httpx.Response(404)
    e = ladder.Env(home, policy, {("one.example", "*"): reply})
    for p in rng.sample(paths, len(paths)):
        e.fr.offer(f"https://one.example{p}")
    off = gone = 0.0
    while gone < 10 * DAY:
        e.cycle()
        gone += 3600
        e.clock.t += 3600
        if rng.random() < 0.05:
            new = rng.choice([0.0, 0.0, 600.0, -600.0, 7200.0])
            e.clock.t += new - off
            off = new
    assert sooner == [] and tries and fine
    for at in tries.values():
        assert len(at) <= 3
