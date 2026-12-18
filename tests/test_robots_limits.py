# SPDX-License-Identifier: FSL-1.1-ALv2
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""The two robots.txt limits the policy hunt of 9 Dec 2026 asked about, as Alex answered them on 18 Dec 2026: a
Crawl-delay over ``fetch.CRAWL_DELAY_MAX_S`` refuses the host's requests instead of being waited out, and a robots.txt
that answers 429 is unreadable, like a 5xx, not "no rules"."""
from __future__ import annotations

from ninshubur.adapters.base import FetchPlan
from ninshubur.fetch import CRAWL_DELAY_MAX_S, RobotsCache
from ninshubur.pace import SharedPace, pace_path
from tests.conftest import NOW
from tests.test_fetch import HOST, SPEC, SRC, make, run


def robots(body: str, status: int = 200) -> dict:
    return {"status": status, "body": body, "headers": {"Content-Type": "text/plain"}}


# --- question 1: a Crawl-delay over the limit --------------------------------------------------------------------------

def test_a_crawl_delay_of_a_day_does_not_hold_the_host_for_a_day(home, policy):
    routes = {(HOST, "/robots.txt"): robots("User-agent: *\nCrawl-delay: 86400\n"), (HOST, "/p"): {"body": {}}}
    f, conn, seen, clock = make(home, policy, routes)
    run(f.fetch(FetchPlan(url=f"https://{HOST}/p", key="k"), SRC, SPEC))
    run(f.fetch(FetchPlan(url=f"https://{HOST}/p", key="k2"), SRC, SPEC))
    assert max(clock.sleeps, default=0.0) <= 3600.0  # no single wait of more than an hour inside one run


def test_a_crawl_delay_over_the_limit_refuses_the_request(home, policy):
    routes = {(HOST, "/robots.txt"): robots(f"User-agent: *\nCrawl-delay: {CRAWL_DELAY_MAX_S + 1:g}\n"),
              (HOST, "/p"): {"body": {}}}
    f, conn, seen, clock = make(home, policy, routes)
    r = run(f.fetch(FetchPlan(url=f"https://{HOST}/p", key="k"), SRC, SPEC))
    assert r.error == "refused:robots_crawl_delay"
    assert [c[1] for c in seen.calls] == ["/robots.txt"]  # the page itself was never asked for
    assert max(clock.sleeps, default=0.0) < CRAWL_DELAY_MAX_S


def test_a_crawl_delay_over_the_limit_in_the_ninshubur_group_refuses_too(home, policy):
    body = f"User-agent: *\nCrawl-delay: 1\n\nUser-agent: Ninshubur\nCrawl-delay: {CRAWL_DELAY_MAX_S * 10:g}\n"
    routes = {(HOST, "/robots.txt"): robots(body), (HOST, "/p"): {"body": {}}}
    f, conn, seen, clock = make(home, policy, routes)
    assert run(f.fetch(FetchPlan(url=f"https://{HOST}/p", key="k"), SRC, SPEC)).error == "refused:robots_crawl_delay"


def test_a_crawl_delay_at_the_limit_is_waited_out(home, policy):
    routes = {(HOST, "/robots.txt"): robots(f"User-agent: *\nCrawl-delay: {CRAWL_DELAY_MAX_S:g}\n"),
              (HOST, "/p"): {"body": {}}}
    f, conn, seen, clock = make(home, policy, routes)
    first = run(f.fetch(FetchPlan(url=f"https://{HOST}/p", key="k"), SRC, SPEC))
    second = run(f.fetch(FetchPlan(url=f"https://{HOST}/p", key="k2"), SRC, SPEC))
    assert first.error is None and second.error is None
    assert any(s >= CRAWL_DELAY_MAX_S for s in clock.sleeps)


def test_bookings_for_a_long_crawl_delay_are_kept_by_the_shared_book(tmp_path):
    book = SharedPace(pace_path(tmp_path), lambda: NOW)
    starts = [book.claim("h.example", 4000.0, NOW) for _ in range(4)]
    assert starts == [NOW + 4000.0 * i for i in range(4)]


# --- question 2: a robots.txt that answers 429 -------------------------------------------------------------------------

def test_a_robots_txt_that_answers_429_is_not_read_as_no_rules():
    assert RobotsCache.evaluate("", 429, "https://h.example/x")[0] is False
    assert RobotsCache.unreachable(429) is True


def test_a_429_robots_txt_refuses_the_host_and_is_asked_again_in_ten_minutes(home, policy):
    routes = {(HOST, "/robots.txt"): robots("", 429), (HOST, "/p"): {"body": {}}}
    f, conn, seen, clock = make(home, policy, routes)
    assert run(f.fetch(FetchPlan(url=f"https://{HOST}/p", key="k"), SRC, SPEC)).error == "refused:robots_unreachable"
    clock.t += 601
    run(f.fetch(FetchPlan(url=f"https://{HOST}/p", key="k2"), SRC, SPEC))
    assert [c[1] for c in seen.calls] == ["/robots.txt", "/robots.txt"]  # asked again, never the page
