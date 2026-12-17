# SPDX-License-Identifier: FSL-1.1-ALv2
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""Behaviour the policy hunt of 9 Dec 2026 found and left for Alex to decide (see the questions in its REVIEW.md). Each test
says what a sensible rule would make true; it is a strict xfail, so the day the rule is chosen and built the test fails
until the marker is removed."""
from __future__ import annotations

import pytest

from ninshubur.adapters.base import FetchPlan
from ninshubur.fetch import RobotsCache
from ninshubur.pace import SharedPace, pace_path
from tests.conftest import NOW
from tests.test_fetch import HOST, SPEC, SRC, make, run


@pytest.mark.xfail(strict=True, reason="a robots.txt Crawl-delay of any size is waited for, however long: question 1 (what to do over a limit)")
def test_a_crawl_delay_of_a_day_does_not_hold_the_host_for_a_day(home, policy):
    routes = {(HOST, "/robots.txt"): {"body": "User-agent: *\nCrawl-delay: 86400\n", "headers": {"Content-Type": "text/plain"}},
              (HOST, "/p"): {"body": {}}}
    f, conn, seen, clock = make(home, policy, routes)
    run(f.fetch(FetchPlan(url=f"https://{HOST}/p", key="k"), SRC, SPEC))
    run(f.fetch(FetchPlan(url=f"https://{HOST}/p", key="k2"), SRC, SPEC))
    assert max(clock.sleeps, default=0.0) <= 3600.0  # no single wait of more than an hour inside one run


@pytest.mark.xfail(strict=True, reason="a booking more than an hour ahead is read as left by a clock that went back, and dropped: question 1")
def test_bookings_for_a_long_crawl_delay_are_kept_by_the_shared_book(tmp_path):
    book = SharedPace(pace_path(tmp_path), lambda: NOW)
    starts = [book.claim("h.example", 4000.0, NOW) for _ in range(4)]
    assert starts == [NOW + 4000.0 * i for i in range(4)]


@pytest.mark.xfail(strict=True, reason="a robots.txt that answers 429 is read as 'no rules' and kept for a day: question 2")
def test_a_robots_txt_that_answers_429_is_not_read_as_no_rules():
    assert RobotsCache.evaluate("", 429, "https://h.example/x")[0] is False
    assert RobotsCache.unreachable(429) is True
