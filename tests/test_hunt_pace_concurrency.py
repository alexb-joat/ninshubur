# SPDX-License-Identifier: FSL-1.1-ALv2
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""Many requests to one host at once, and the book kept by several fetchers on one data folder. Written by the policy hunt of
9 Dec 2026; these hold today."""
from __future__ import annotations

import asyncio

import httpx

from ninshubur.adapters.base import FetchPlan
from ninshubur.fetch import Fetcher
from ninshubur.pace import SharedPace, pace_path
from tests.conftest import NOW, Seen, make_transport, public_resolver
from tests.test_fetch import HOST, SPEC, SRC, Clock, make, run


def test_twenty_requests_at_once_to_one_host_start_a_gap_apart(home, policy):
    starts: list[float] = []
    clock = Clock()

    def hit(req):
        starts.append(clock.t)
        return httpx.Response(200, json={"ok": 1})

    routes = {(HOST, "/robots.txt"): {"status": 404, "body": ""}, (HOST, "/p"): hit}
    f, conn, seen, clock = make(home, policy, routes, clock=clock)

    async def many():
        return await asyncio.gather(*(f.fetch(FetchPlan(url=f"https://{HOST}/p", key=f"k{i}"), SRC, SPEC) for i in range(20)))

    results = run(many())
    assert all(r.ok for r in results) and len(starts) == 20
    gaps = [b - a for a, b in zip(starts, starts[1:], strict=False)]
    assert min(gaps) >= f.gate.min_gap - 1e-6  # one request at a time per host, each after its gap


def test_two_fetchers_on_one_data_folder_never_start_closer_than_the_gap(home, policy):
    """Two ``Fetcher`` objects stand for the daemon and the explorer: one book, one pace, whichever asks."""
    from ninshubur.config import load_config
    from ninshubur.db import connect

    clock = Clock()
    starts: list[float] = []

    def hit(req):
        starts.append(clock.t)
        return httpx.Response(200, json={"ok": 1})

    def build():
        routes = {(HOST, "/robots.txt"): {"status": 404, "body": ""}, (HOST, "/p"): hit}
        return Fetcher(connect(home), policy, load_config(home, policy=policy), home, transport=make_transport(routes, Seen()),
                       sleep=clock.sleep, now=clock.now, resolve=public_resolver)

    a, b = build(), build()
    for i in range(6):
        run((a if i % 2 else b).fetch(FetchPlan(url=f"https://{HOST}/p", key=f"k{i}"), SRC, SPEC))
    gaps = [y - x for x, y in zip(starts, starts[1:], strict=False)]
    assert len(starts) == 6 and min(gaps) >= a.gate.min_gap - 1e-6


def test_the_book_survives_a_clock_set_back_a_little_and_forgets_one_set_back_a_lot(tmp_path):
    t = {"now": NOW}
    book = SharedPace(pace_path(tmp_path), lambda: t["now"])
    assert book.claim("h.example", 10.0, t["now"]) == NOW
    t["now"] = NOW - 5  # five seconds back: the booking still counts
    assert book.claim("h.example", 10.0, t["now"]) == NOW + 10
    t["now"] = NOW - 100_000  # a day and more back: the booking is from the future, and is ignored
    assert book.claim("h.example", 10.0, t["now"]) == t["now"]
