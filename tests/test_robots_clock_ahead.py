# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""The robots cache after the clock was ahead (30 Dec 2026): rules read "in the future" were kept long past their day."""
from __future__ import annotations

import pytest

from ninshubur.adapters.base import FetchPlan
from tests.test_fetch import HOST, SPEC, SRC, make, run

DAY = 86400.0
PLAN = FetchPlan(url=f"https://{HOST}/a", key="a")


@pytest.mark.parametrize("ahead", [3600.0, 30 * DAY])
def test_rules_from_a_time_still_to_come_are_read_again(home, policy, ahead):
    robots = {"body": "", "headers": {"Content-Type": "text/plain"}}
    f, _, seen, clock = make(home, policy, {(HOST, "/robots.txt"): robots, (HOST, "/a"): {"body": "{}"}})
    right = clock.t
    clock.t = right + ahead
    assert run(f.fetch(PLAN, SRC, SPEC)).status == 200
    robots["body"] = "User-agent: *\nDisallow: /a\n"
    clock.t = right
    assert run(f.fetch(PLAN, SRC, SPEC)).error == "refused:robots_disallow"
    assert [c[1] for c in seen.calls] == ["/robots.txt", "/a", "/robots.txt"]


def test_an_unreachable_answer_from_a_time_still_to_come_does_not_hold_the_host(home, policy):
    robots = {"status": 503}
    f, _, _, clock = make(home, policy, {(HOST, "/robots.txt"): robots, (HOST, "/a"): {"body": "{}"}})
    right = clock.t
    clock.t = right + 30 * DAY
    assert run(f.fetch(PLAN, SRC, SPEC)).error
    robots["status"] = 404
    clock.t = right + 7200
    assert run(f.fetch(PLAN, SRC, SPEC)).status == 200


def test_rules_are_kept_for_their_day(home, policy):
    f, _, seen, clock = make(home, policy, {(HOST, "/robots.txt"): {"status": 404}, (HOST, "/a"): {"body": "{}"}})
    for later in (0, 3600, 80_000):
        clock.t += later
        run(f.fetch(PLAN, SRC, SPEC))
    assert [c[1] for c in seen.calls].count("/robots.txt") == 1
