# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""``Crawl-delay: 10s`` and ``1,5`` were dropped, and the site was asked every second (30 Dec 2026). RFC 9309 does not know
Crawl-delay, so a value that is no plain number is read as the longest wait it can mean."""
from __future__ import annotations

import httpx
import pytest

from ninshubur.adapters.base import FetchPlan
from ninshubur.fetch import RobotsCache
from tests.test_fetch import HOST, SPEC, SRC, make, run


@pytest.mark.parametrize("value,delay", [
    ("10s", 10.0), ("10 s", 10.0), ("10 sec", 10.0), ("10 seconds", 10.0), ("2.5s", 2.5), ("10.", 10.0), (".5s", 0.5),
    ("1,5", 1.5), ("0,5", 0.5), ("1,5 s", 1.5), ("10;", 10.0), ("10 (please)", 10.0), ("\"10\"", 10.0), ("= 10", 10.0),
    ("2m", 120.0), ("2 min", 120.0), ("1 minute", 60.0), ("1h", 3600.0), ("1 day", 86400.0), ("500ms", 0.5), ("500 milliseconds", 0.5),
    ("5-10", 10.0), ("5 - 10 s", 10.0), ("1,000", 1000.0), ("0,500", 0.5), ("1e2", 100.0),
    ("10", 10.0), ("2.5", 2.5), ("0", 0.0), ("+5", 5.0),
    ("soon", None), ("-3", None), ("-3s", None), ("", None), ("nan", None), ("inf", None), ("s10", None),
])
def test_a_crawl_delay_is_read_with_its_unit(value, delay):
    assert RobotsCache.evaluate(f"User-agent: *\nCrawl-delay: {value}\n", 200, "https://h.example/x") == (True, delay)


def test_a_sloppy_delay_for_us_never_shortens_the_star_groups_delay():
    """As written, our group has no usable delay and the ``*`` one counts; the reading with ``1s`` must not undo that."""
    body = "User-agent: Ninshubur\nCrawl-delay: 1s\nUser-agent: *\nCrawl-delay: 10\n"
    assert RobotsCache.evaluate(body, 200, "https://h.example/x") == (True, 10.0)


@pytest.mark.parametrize("value,gap", [("10s", 10.0), ("1,5", 1.5), ("10", 10.0)])
def test_the_wait_is_kept_between_two_requests(home, policy, value, gap):
    at = []
    f, _, _, clock = make(home, policy, {
        (HOST, "/robots.txt"): {"body": f"User-agent: *\nCrawl-delay: {value}\n", "headers": {"Content-Type": "text/plain"}},
        (HOST, "*"): lambda req: at.append(clock.t) or httpx.Response(200, json={})})
    for n in range(3):
        run(f.fetch(FetchPlan(url=f"https://{HOST}/{n}", key=f"t:{n}"), SRC, SPEC))
    assert [round(b - a, 1) for a, b in zip(at, at[1:], strict=False)] == [gap, gap]
