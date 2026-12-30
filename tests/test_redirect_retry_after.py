# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""``Retry-After`` on a redirect (RFC 9110 10.2.3: the least time to wait before the redirected request). It was not read, so
the next hop went out a second later (30 Dec 2026)."""
from __future__ import annotations

import pytest

from ninshubur.adapters.base import FetchPlan
from tests.test_fetch import HOST, SPEC, SRC, make, run

NO_ROBOTS = {"status": 404}
PLAN = FetchPlan(url=f"https://{HOST}/a", key="a")


def moved(status: int, wait: str | None, to: str = "/b") -> dict:
    return {"status": status, "headers": {"Location": to, **({"Retry-After": wait} if wait is not None else {})}}


def site(home, policy, page: dict, robots: dict = NO_ROBOTS):
    return make(home, policy, {(HOST, "/robots.txt"): robots, (HOST, "/a"): page, (HOST, "/b"): {"body": "{}"},
                               (HOST, "/r"): {"status": 404}})


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
def test_the_next_hop_waits_as_long_as_the_redirect_asked(home, policy, status):
    f, _, seen, clock = site(home, policy, moved(status, "300"))
    t = clock.t
    r = run(f.fetch(PLAN, SRC, SPEC))
    assert r.status == 200 and [c[1] for c in seen.calls] == ["/robots.txt", "/a", "/b"] and clock.t - t >= 300


def test_a_longer_wait_ends_the_request(home, policy):
    f, _, seen, clock = site(home, policy, moved(301, "7200"))
    assert run(f.fetch(PLAN, SRC, SPEC)).error == "refused:retry_after"
    assert [c[1] for c in seen.calls] == ["/robots.txt", "/a"]
    clock.t += 7300
    f2 = run(f.fetch(FetchPlan(url=f"https://{HOST}/b", key="b"), SRC, SPEC))
    assert f2.status == 200


def test_a_redirect_of_robots_txt_is_waited_for_too(home, policy):
    f, _, _, clock = site(home, policy, {"body": "{}"}, robots=moved(301, "300", "/r"))
    t = clock.t
    assert run(f.fetch(PLAN, SRC, SPEC)).status == 200 and clock.t - t >= 300


@pytest.mark.parametrize("wait", [None, "0"])
def test_a_redirect_that_asks_for_no_wait_goes_on_as_before(home, policy, wait):
    f, _, _, clock = site(home, policy, moved(301, wait))
    t = clock.t
    assert run(f.fetch(PLAN, SRC, SPEC)).status == 200 and clock.t - t < 30
