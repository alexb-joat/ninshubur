# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""A Retry-After counts for both names of a site (G10): the plain address and its ``www.`` one. The one often leads to the other, so
a crawler that waits on one name only goes on asking the other."""
from __future__ import annotations

import random

import httpx
import pytest

from tests import test_explorer_ladder as ladder
from tests.conftest import NOW, trust, write_config
from tests.conftest import Env as CrawlEnv

DAY = 86400.0
WEEK = str(int(7 * DAY))
PLAIN, WWW = "example.com", "www.example.com"
NO_ROBOTS = {"status": 404, "body": ""}
BUSY = {"status": 503, "headers": {"Retry-After": WEEK}, "body": "down for maintenance"}
FEED = {"headers": {"Content-Type": "application/rss+xml"},
        "body": "<rss version='2.0'><channel><title>t</title><item><title>One</title><link>https://example.com/1</link></item></channel></rss>"}


def leads_to(host: str, path: str = "/feed") -> dict:
    return {"status": 301, "headers": {"Location": f"https://{host}{path}"}, "body": ""}


def crawl(home, routes: dict, *hosts: str) -> CrawlEnv:
    """One feed source per address in ``hosts``."""
    write_config(home, {f"s{i}": {"adapter": "feed", "params": {"feeds": [f"https://{h}/feed"]},
                                  "trust": trust(2, "feed_entry.v1", "application/rss+xml")} for i, h in enumerate(hosts)})
    return CrawlEnv(home, routes)


def first_run(env: CrawlEnv) -> None:
    """Every source once, then the clock goes to the moment the first one is due again."""
    env.run_once(force=True)
    env.clock.t = max(env.clock.t, min(float(env.source(n)["next_due_at"]) for n in env.cfg.sources))


def ticks(env: CrawlEnv, seconds: float, step: float = 30.0) -> None:
    """The daemon's ticks inside the week the site asked for: only what is due runs."""
    end = env.clock.t + seconds
    assert end < NOW + 7 * DAY
    while env.clock.t < end:
        env.run_once()
        env.clock.t += step


def asked(env: CrawlEnv, host: str) -> int:
    return sum(1 for c in env.seen.calls if c[0] == host)


@pytest.mark.parametrize("first,then", [(PLAIN, WWW), (WWW, PLAIN)])
def test_an_address_that_leads_to_a_waiting_one_is_left_alone_too(home, first, then):
    """The other name's robots.txt is what answers "come back in a week"; the first name only sends the crawler there."""
    env = crawl(home, {(first, "/robots.txt"): NO_ROBOTS, (first, "/feed"): leads_to(then), (then, "*"): BUSY}, first)
    first_run(env)
    ticks(env, 2 * 3600)
    assert asked(env, first) <= 3 and asked(env, then) == 1
    env.clock.t += 5 * DAY  # still inside the week
    env.run_once(force=True)
    assert asked(env, first) <= 3 and asked(env, then) == 1


def test_a_robots_txt_that_leads_to_the_waiting_name_is_not_asked_again(home):
    env = crawl(home, {(PLAIN, "/robots.txt"): leads_to(WWW, "/robots.txt"), (WWW, "*"): BUSY}, PLAIN)
    first_run(env)
    ticks(env, 2 * 3600)
    assert asked(env, PLAIN) == 1 and asked(env, WWW) == 1


@pytest.mark.parametrize("order", [(WWW, PLAIN), (PLAIN, WWW)])
def test_two_sources_on_one_site_share_its_wait(home, order):
    env = crawl(home, {(PLAIN, "/robots.txt"): NO_ROBOTS, (WWW, "/robots.txt"): NO_ROBOTS, (PLAIN, "/feed"): leads_to(WWW),
                       (WWW, "/feed"): BUSY}, *order)
    first_run(env)
    ticks(env, 2 * 3600)
    assert asked(env, PLAIN) <= 3 and asked(env, WWW) <= 3
    before = asked(env, PLAIN), asked(env, WWW)
    ticks(env, 6 * 3600)
    assert (asked(env, PLAIN), asked(env, WWW)) == before  # a week was asked for: nothing more goes out
    for name in ("s0", "s1"):
        s = env.source(name)
        assert s["fail_count"] <= 1 and s["health"] == "ok"  # the busy answer itself may count once


def test_the_other_names_own_longer_wait_is_not_cut_short(home):
    """Only the name that answers speaks for itself: ``www.`` asking for a minute ends no week the plain address asked for."""
    def feed(req):
        env.fetcher.gate.note_retry_after(PLAIN, 7 * DAY)  # the plain address answered another request meanwhile
        return httpx.Response(429, headers={"Retry-After": "60"})
    env = crawl(home, {(WWW, "/robots.txt"): NO_ROBOTS, (WWW, "/feed"): feed}, WWW)
    env.run_once(force=True)
    gate = env.fetcher.gate
    assert gate.held(PLAIN) > 6 * DAY and gate.held(WWW) > 6 * DAY


def test_a_source_waits_for_the_later_of_the_two_names(home):
    """The plain address leads to ``www.``, which still waits: neither name is asked."""
    env = crawl(home, {(PLAIN, "/robots.txt"): NO_ROBOTS, (WWW, "/robots.txt"): NO_ROBOTS, (PLAIN, "/feed"): leads_to(WWW),
                       (WWW, "/feed"): FEED}, PLAIN)
    first_run(env)
    env.fetcher.gate.note_retry_after(WWW, 6 * DAY)
    before = asked(env, PLAIN)
    ticks(env, 2 * 3600)
    assert asked(env, PLAIN) == before and env.source("s0")["fail_count"] == 0


def test_the_explorer_leaves_the_plain_address_of_a_waiting_site_alone(home, policy):
    def plain(req):
        return httpx.Response(404) if req.url.path == "/robots.txt" else httpx.Response(301, headers={"Location": f"https://www.busy.example{req.url.path}"})
    e = ladder.Env(home, policy, {("busy.example", "*"): plain, ("www.busy.example", "*"): BUSY})
    e.fr.offer("https://busy.example/")
    counts = []
    for _ in range(6):  # a run a day, inside the week
        e.cycle()
        counts.append(sum(1 for c in e.seen.calls if c[0] == "busy.example"))
        e.clock.t += DAY
    assert counts == [2] * 6  # robots.txt and the probe page, once
    assert e.fr.conn.execute("SELECT status FROM explorer_frontier").fetchone()[0] == "queued"


# -- nothing here may make the crawler ask a site sooner --------------------------------------------------------------
@pytest.mark.parametrize("readable", [True, False])
@pytest.mark.parametrize("wait", ["0", "60", None])
@pytest.mark.parametrize("held", [PLAIN, WWW])
def test_a_shorter_answer_that_overlaps_a_longer_wait_cuts_nothing_short(home, held, wait, readable):
    """Two requests under way at once, one per name: the site asks the first for a week and the second for less, or for nothing
    it can be held to. The week stands on both names, whichever answer comes last, and whether or not its page can be read."""
    def feed(req):
        env.fetcher.gate.note_retry_after(held, 7 * DAY)  # noted while this request is under way
        return httpx.Response(429, headers={**({"Retry-After": wait} if wait else {}), **({} if readable else {"Content-Encoding": "br"})}, content=b"slow")
    env = crawl(home, {(WWW, "/robots.txt"): NO_ROBOTS, (WWW, "/feed"): feed}, WWW)
    env.run_once(force=True)
    assert env.fetcher.gate.held(held) > 6 * DAY


@pytest.mark.parametrize("seed", range(12))
def test_no_request_reaches_a_site_before_its_wait_is_over(home, seed):
    """Random sites, judged from the server's side: which name leads to the other, what answers busy, for how long, in what kind
    of page. Between an answer that asks for a wait and the end of that wait, neither name gets a request."""
    rng = random.Random(seed)
    lead, end = rng.sample([PLAIN, WWW], 2)
    robots_too, until, early, busy = rng.random() < 0.5, 0.0, [], 0

    def reply(req):
        nonlocal until, busy
        host = req.extensions["sni_hostname"]
        if env.clock.t < until:
            early.append((host, req.url.path, until - env.clock.t))
        if req.url.path == "/robots.txt" and not robots_too:
            return httpx.Response(404)
        if host == lead and rng.random() < 0.8:
            return httpx.Response(301, headers={"Location": f"https://{end}{req.url.path}"})
        if rng.random() < 0.6:
            wait = rng.choice([5, 300, 900, 901, 7200, 2 * int(DAY)])
            until, busy = max(until, env.clock.t + wait), busy + 1
            odd = rng.choice([{}, {"Content-Encoding": "br"}, {"Content-Encoding": "gzip"}])
            return httpx.Response(rng.choice([429, 503]), headers={"Retry-After": str(wait), **odd}, stream=httpx.ByteStream(b"slow down"))
        return httpx.Response(404) if req.url.path == "/robots.txt" else httpx.Response(200, headers=FEED["headers"], text=FEED["body"])
    env = crawl(home, {(PLAIN, "*"): reply, (WWW, "*"): reply}, PLAIN, WWW)
    env.scheduler.max_concurrent = 1  # one after the other: requests that overlap are the test above
    for _ in range(60):
        env.run_once(force=rng.random() < 0.3)
        env.clock.t += rng.choice([30, 600, 3600, 6 * 3600])
        env.conn.execute("UPDATE sources SET health='ok'")  # a page that cannot be read quarantines its source: not the subject here
    assert early == [] and busy
