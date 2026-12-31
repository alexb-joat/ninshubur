# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""Retry-After as RFC 9110 10.2.3 reads it, found by the policy hunt of 9 Dec 2026: a date was read as 60 s, and "nan" was
stored as the time to wait."""
from __future__ import annotations

from email.utils import formatdate

import httpx
import pytest

from ninshubur.adapters.base import FetchPlan
from ninshubur.fetch import RETRY_AFTER_MAX_S, retry_after_s
from tests.conftest import NOW
from tests.test_fetch import HOST, SPEC, SRC, make, run


@pytest.mark.parametrize("value,seconds", [
    ("120", 120.0), (" 7 ", 7.0), ("0", 0.0), ("1.5", 1.5), ("-30", 0.0), ("inf", float("inf")),
    (None, 60.0), ("", 60.0), ("   ", 60.0), ("soon", 60.0), ("nan", 60.0), ("1e999", float("inf")), ("12 s", 60.0),
    (formatdate(NOW + 600, usegmt=True), 600.0),
    (formatdate(NOW - 600, usegmt=True), 0.0),  # a date already past asks for no wait
    ("Sun, 06 Nov 1994 08:49:37 GMT", 0.0),
    ("Wed, 99 Foo 2026 25:61:61 GMT", 60.0), ("Wed, 21 Oct 2026", 60.0), ("9999999999999999999", 9999999999999999999.0),
])
def test_retry_after_is_read_as_seconds_or_as_a_date(value, seconds):
    assert retry_after_s(value, NOW) == pytest.approx(seconds, abs=1.0)


def test_a_retry_after_date_is_waited_for_not_replaced_by_sixty_seconds(home, policy):
    when = formatdate(NOW + 500, usegmt=True)

    def busy(req):
        return httpx.Response(503, headers={"Retry-After": when, "Content-Type": "application/json"}, content=b"{}")

    routes = {(HOST, "/robots.txt"): {"status": 404, "body": ""}, (HOST, "/x"): busy}
    f, conn, seen, clock = make(home, policy, routes)
    plan = FetchPlan(url=f"https://{HOST}/x", key="k")
    run(f.fetch(plan, SRC, SPEC))
    t_before = clock.t
    run(f.fetch(plan, SRC, SPEC))
    assert 499 <= clock.t - t_before <= 600


@pytest.mark.parametrize("value", ["nan", "inf", "-inf", "garbage", "1e999"])
def test_an_odd_retry_after_leaves_a_finite_wait_between_zero_and_thirty_days(home, policy, value):
    def busy(req):
        return httpx.Response(429, headers={"Retry-After": value, "Content-Type": "application/json"}, content=b"{}")

    routes = {(HOST, "/robots.txt"): {"status": 404, "body": ""}, (HOST, "/x"): busy}
    f, conn, seen, clock = make(home, policy, routes)
    run(f.fetch(FetchPlan(url=f"https://{HOST}/x", key="k"), SRC, SPEC))
    until = f.gate.state(HOST).retry_after_until
    assert until == until and clock.t <= until <= clock.t + RETRY_AFTER_MAX_S  # a NaN is not equal to itself
