# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""A site is left alone for as long as its Retry-After says (G10): a short wait is waited out in the run, a longer one refuses the
host's requests until it is over, a restart keeps it, and it counts against neither the source nor the explorer's site."""
from __future__ import annotations

import asyncio
from email.utils import formatdate

import httpx
import pytest

from ninshubur.adapters.base import FetchPlan
from ninshubur.config import load_config
from ninshubur.db import connect, connect_readonly
from ninshubur.fetch import RETRY_AFTER_MAX_S, RETRY_AFTER_WAIT_MAX_S, Fetcher
from ninshubur.logs import read_jsonl
from tests import test_explorer_ladder as ladder
from tests.conftest import DEFAULT_SOURCES, NOW, SAMPLE_ROUTES, make_transport, public_resolver, write_config
from tests.conftest import Env as CrawlEnv
from tests.test_fetch import HOST, SPEC, SRC, make, run

DAY = 86400.0
WAITING = "refused:retry_after"
PLAN = FetchPlan(url=f"https://{HOST}/x", key="k")
NO_ROBOTS = {"status": 404, "body": ""}


def answers(*replies):
    """A page that gives each (status, Retry-After) in turn, then 200 for good."""
    left = list(replies)

    def page(req):
        status, wait = left.pop(0) if left else (200, None)
        return httpx.Response(status, headers={"Content-Type": "application/json", **({"Retry-After": wait} if wait else {})}, content=b"{}")
    return page


def fetcher(home, policy, *replies):
    return make(home, policy, {(HOST, "/robots.txt"): NO_ROBOTS, (HOST, "/x"): answers(*replies)})


def again(home, policy, conn, clock, seen, *, look=False):
    """A new process on the same data folder."""
    return Fetcher(conn, policy, load_config(home, policy=policy), home, sleep=clock.sleep, now=clock.now, resolve=public_resolver, look=look,
                   transport=make_transport({(HOST, "/robots.txt"): NO_ROBOTS, (HOST, "/x"): answers()}, seen))


@pytest.mark.parametrize("value,seconds", [("21600", 6 * 3600), (formatdate(NOW + 3 * DAY, usegmt=True), 3 * DAY)])
def test_a_wait_of_hours_or_days_is_kept_without_sleeping(home, policy, value, seconds):
    f, conn, seen, clock = fetcher(home, policy, (429, value))
    assert run(f.fetch(PLAN, SRC, SPEC)).status == 429
    asked, slept = len(seen.calls), list(clock.sleeps)
    for t in (NOW + 3700, NOW + seconds - 60 - RETRY_AFTER_WAIT_MAX_S):
        clock.t = t
        r = run(f.fetch(PLAN, SRC, SPEC))
        assert r.error == WAITING and r.status is None
    assert len(seen.calls) == asked and clock.sleeps == slept  # nothing sent, nothing slept
    clock.t = NOW + seconds + 60
    assert run(f.fetch(PLAN, SRC, SPEC)).status == 200


def test_the_refusal_says_until_when(home, policy):
    f, *_ = fetcher(home, policy, (503, "86400"))
    run(f.fetch(PLAN, SRC, SPEC))
    run(f.fetch(PLAN, SRC, SPEC))
    ev = [e for e in read_jsonl(home / "logs" / "policy.jsonl") if e["event"] == "refused_fetch"][-1]
    assert ev["code"] == "retry_after" and HOST in ev["reason"] and "2026-" in ev["reason"] and "Retry-After" in ev["reason"]


@pytest.mark.parametrize("wait", [120, int(RETRY_AFTER_WAIT_MAX_S)])
def test_a_short_wait_is_waited_out_in_the_run(home, policy, wait):
    f, conn, seen, clock = fetcher(home, policy, (429, str(wait)))
    run(f.fetch(PLAN, SRC, SPEC))
    t = clock.t
    assert run(f.fetch(PLAN, SRC, SPEC)).status == 200 and clock.t - t >= wait


@pytest.mark.parametrize("wait", ["600", "172800"])
def test_a_restart_keeps_the_wait(home, policy, wait):
    f, conn, seen, clock = fetcher(home, policy, (429, wait))
    run(f.fetch(PLAN, SRC, SPEC))
    until, asked = clock.t + int(wait), len(seen.calls)
    g = again(home, policy, connect(home), clock, seen)
    r = run(g.fetch(PLAN, SRC, SPEC))
    if wait == "600":
        assert r.status == 200 and clock.t >= until
    else:
        assert r.error == WAITING and len(seen.calls) == asked


@pytest.mark.parametrize("value", ["inf", "1e999", "9999999999999999999", str(20 * 365 * 86400), "Fri, 31 Dec 9999 23:59:59 GMT"])
def test_an_absurd_wait_ends_after_the_longest_one_kept(home, policy, value):
    f, conn, seen, clock = fetcher(home, policy, (429, value))
    run(f.fetch(PLAN, SRC, SPEC))
    clock.t = NOW + RETRY_AFTER_MAX_S - DAY
    assert run(f.fetch(PLAN, SRC, SPEC)).error == WAITING
    clock.t = NOW + RETRY_AFTER_MAX_S + 60
    assert run(f.fetch(PLAN, SRC, SPEC)).status == 200


@pytest.mark.parametrize("value,most", [("-30", 5), ("-inf", 5), ("0", 5), ("nan", 65), ("soon", 65), (None, 65)])
def test_a_negative_wait_is_none_and_an_unreadable_one_a_minute(home, policy, value, most):
    f, conn, seen, clock = fetcher(home, policy, (429, value))
    run(f.fetch(PLAN, SRC, SPEC))
    t = clock.t
    assert run(f.fetch(PLAN, SRC, SPEC)).status == 200
    assert clock.t - t <= most and (most == 5 or clock.t - t >= 60)


def test_the_latest_answer_counts(home, policy):
    f, conn, seen, clock = fetcher(home, policy, (429, "86400"), (429, "7200"))
    run(f.fetch(PLAN, SRC, SPEC))
    clock.t = t = NOW + DAY + 60
    assert run(f.fetch(PLAN, SRC, SPEC)).status == 429
    clock.t = t + 7260
    assert run(f.fetch(PLAN, SRC, SPEC)).status == 200


def test_a_wait_noted_by_a_clock_that_was_a_year_ahead_ends_after_thirty_days(home, policy):
    """It used to be ignored as soon as the clock was right, so a clock set back by minutes ended a wait of days: the wait now goes on.
    How far the clock was off nobody knows, so it ends 30 days after the first look at it with the right clock."""
    f, conn, seen, clock = fetcher(home, policy, (429, "86400"))
    clock.t = NOW + 400 * DAY  # the laptop's clock ran ahead, then was set right
    run(f.fetch(PLAN, SRC, SPEC))
    for t in (NOW, NOW + RETRY_AFTER_MAX_S - 1000):
        clock.t = t
        assert run(again(home, policy, connect(home), clock, seen).fetch(PLAN, SRC, SPEC)).error == WAITING
    clock.t = NOW + RETRY_AFTER_MAX_S + 1
    assert run(again(home, policy, connect(home), clock, seen).fetch(PLAN, SRC, SPEC)).status == 200


def test_robots_txt_can_ask_for_a_wait_too(home, policy):
    f, conn, seen, clock = make(home, policy, {(HOST, "/robots.txt"): answers((503, "86400")), (HOST, "/x"): {"body": {}}})
    assert run(f.fetch(PLAN, SRC, SPEC)).error == WAITING
    clock.t += 3600  # robots.txt that did not answer is asked again after ten minutes, but the host asked for a day
    assert run(f.fetch(PLAN, SRC, SPEC)).error == WAITING
    assert len(seen.calls) == 1


def test_a_second_source_that_waits_its_turn_does_not_sleep_out_the_wait(home, policy):
    """Two sources on one host: the second is past every check and waits for the host's lock when the first gets the 429."""
    f, conn, seen, clock = fetcher(home, policy)
    run(f.fetch(PLAN, SRC, SPEC))  # robots.txt is known now
    asked = len(seen.calls)

    async def both():
        async with f.gate.state(HOST).lock:
            second = asyncio.ensure_future(f.fetch(PLAN, SRC, SPEC))
            for _ in range(20):
                await asyncio.sleep(0)
            f.gate.note_retry_after(HOST, 7 * DAY)
        return await second
    assert run(both()).error == WAITING
    assert len(seen.calls) == asked and clock.t < NOW + 60


def test_a_wait_the_www_twin_asks_for_holds_the_address_that_led_there(home, policy):
    www = f"www.{HOST}"
    routes = {(HOST, "/robots.txt"): NO_ROBOTS, (www, "/robots.txt"): NO_ROBOTS,
              (HOST, "/x"): {"status": 301, "headers": {"Location": f"https://{www}/x"}, "body": ""}, (www, "/x"): answers((429, "86400"))}
    f, conn, seen, clock = make(home, policy, routes)
    assert run(f.fetch(PLAN, SRC, SPEC)).status == 429
    asked = len(seen.calls)
    assert run(f.fetch(PLAN, SRC, SPEC)).error == WAITING and len(seen.calls) == asked


class BreaksOff(httpx.AsyncByteStream):
    """A body whose connection breaks, or that never goes on, after its first bytes."""

    def __init__(self, stalls: bool):
        self.stalls = stalls

    async def __aiter__(self):
        yield b"slow"
        if self.stalls:
            await asyncio.sleep(60)
        raise httpx.ReadError("connection reset")


WEEK = {"Retry-After": str(int(7 * DAY))}
UNREADABLE = {
    "an encoding nobody asked for": lambda: httpx.Response(429, headers={**WEEK, "Content-Encoding": "br"}, content=b"slow"),
    "too large, as declared": lambda: httpx.Response(429, headers=WEEK, content=b"x" * 9_000_000),
    "too large, found while reading": lambda: httpx.Response(503, headers={**WEEK, "Transfer-Encoding": "chunked"}, stream=httpx.ByteStream(b"x" * 9_000_000)),
    "a corrupt gzip body": lambda: httpx.Response(429, headers={**WEEK, "Content-Encoding": "gzip"}, stream=httpx.ByteStream(b"not gzip")),
    "cut off": lambda: httpx.Response(503, headers=WEEK, stream=BreaksOff(False)),
    "never ending": lambda: httpx.Response(429, headers=WEEK, stream=BreaksOff(True)),
}


@pytest.mark.parametrize("path", ["/x", "/robots.txt"])
@pytest.mark.parametrize("body", UNREADABLE)
def test_a_wait_counts_when_the_page_that_asks_for_it_cannot_be_read(home, policy, body, path):
    f, conn, seen, clock = make(home, policy, {(HOST, "/robots.txt"): NO_ROBOTS, (HOST, "/x"): NO_ROBOTS, (HOST, path): lambda req: UNREADABLE[body]()})
    f.deadline_s = 0.2
    run(f.fetch(PLAN, SRC, SPEC))
    asked = len(seen.calls)
    clock.t += 3700
    assert run(f.fetch(PLAN, SRC, SPEC)).error == WAITING and len(seen.calls) == asked
    clock.t = NOW + 7 * DAY + 60
    run(f.fetch(PLAN, SRC, SPEC))
    assert len(seen.calls) > asked


def test_a_look_keeps_to_the_wait_and_is_told_at_once(home, policy):
    f, conn, seen, clock = fetcher(home, policy, (429, "600"))
    run(f.fetch(PLAN, SRC, SPEC))
    look = again(home, policy, connect_readonly(home), clock, seen, look=True)
    clock.t += 1
    since = clock.t
    assert run(look.fetch(PLAN, SRC, SPEC)).status == 200 and clock.t - since >= 598  # a short wait is waited out


# -- the crawl: a wait is not the source's failure ---------------------------------------------------------------
STATUS_HOST = "status.claude.com"


def one_source(home, *replies):
    write_config(home, {"claude-status": DEFAULT_SOURCES["claude-status"]})
    at, page = (STATUS_HOST, "/api/v2/summary.json"), answers(*replies)

    def reply(req):
        r = page(req)
        return r if r.status_code != 200 else httpx.Response(200, headers={"Content-Type": "application/json"}, content=SAMPLE_ROUTES[at]["body"])
    return CrawlEnv(home, {(STATUS_HOST, "/robots.txt"): NO_ROBOTS, at: reply})


def test_a_source_whose_host_asked_for_days_loses_nothing_and_runs_again_after_them(home):
    env = one_source(home, *[(429, str(int(9 * DAY)))])
    env.run_once(force=True)
    until, before = env.clock.t + 9 * DAY, env.source("claude-status")
    asked = len(env.seen.calls)
    env.clock.t += 2 * DAY
    env.run_once(force=True)
    now = env.source("claude-status")
    assert len(env.seen.calls) == asked
    assert (now["fail_count"], now["interval_s"], now["health"]) == (before["fail_count"], before["interval_s"], before["health"])
    env.clock.t = until + 3600
    env.run_once()
    assert len(env.seen.calls) > asked and env.source("claude-status")["fail_count"] == 0


def test_a_host_that_waits_for_days_does_not_make_a_stalled_crawl_look_alive(home):
    env = one_source(home)
    env.fetcher.gate.note_retry_after(STATUS_HOST, 300)  # the short one first: it would not replace the long one
    assert env.scheduler._progress()[1] is True
    env.fetcher.gate.note_retry_after(STATUS_HOST, 5 * DAY)
    assert env.scheduler._progress()[1] is False


@pytest.mark.parametrize("wait,on", [(540, True), (5 * DAY, False), (0, False)])
def test_after_a_restart_a_crawl_in_a_short_wait_still_counts_as_working(home, wait, on):
    """The wait is in the database, not in the new process's memory: a beat must not call a crawl that waits it out stalled."""
    env = one_source(home)
    env.fetcher.gate.note_retry_after(STATUS_HOST, wait)
    new = CrawlEnv(home, {}, clock=env.clock)
    new.fetcher.gate.state(STATUS_HOST)  # its crawl stands in line for the host
    assert new.scheduler._progress()[1] is on


# -- the explorer: a wait costs the site nothing and leaves the batch to others -----------------------------------
def pages(front):
    def reply(req):
        if req.url.path == "/robots.txt":
            return httpx.Response(404)
        return front(req) if req.url.path == "/" else httpx.Response(404)
    return reply


def busy_then_fine(status, wait):
    left = [status]

    def front(req):
        if left:
            left.pop()
            return httpx.Response(status, headers={"Retry-After": wait}, text="slow down")
        return httpx.Response(200, headers={"Content-Type": "text/html"}, text=ladder.html("Home")["body"])
    return front


@pytest.mark.parametrize("status", [429, 503])
def test_the_explorer_comes_back_for_a_page_that_asked_it_to_wait(home, policy, status):
    e = ladder.Env(home, policy, {("busy.example", "*"): pages(busy_then_fine(status, str(int(2 * DAY))))})
    e.fr.offer("https://busy.example/")
    line = e.cycle().lines[0]
    assert line.code == f"http_{status}" and not line.stopped
    asked, t0 = len(e.seen.calls), e.clock.t
    e.clock.t += DAY + 60  # a new day's budget, but the site asked for two days
    assert e.cycle().lines == [] and len(e.seen.calls) == asked
    e.clock.t = t0 + 2 * DAY + 60
    assert e.cycle().lines[0].code == "ok"
    row = e.fr.conn.execute("SELECT probe_misses, since_useful FROM explorer_sites WHERE site='busy.example'").fetchone()
    assert row[0] == 0


def test_a_waiting_site_takes_no_place_in_the_explorers_batch(home, policy):
    ok = ladder.site({"/": ladder.html("Home")})
    e = ladder.Env(home, policy, {("busy.example", "*"): pages(busy_then_fine(429, "864000")), ("ok.example", "*"): ok})
    e.fr.offer("https://busy.example/")
    e.cycle()
    e.clock.t += DAY + 60
    e.fr.offer("https://ok.example/")
    assert [x.url for x in e.cycle(limit=1).lines] == ["https://ok.example/"]
