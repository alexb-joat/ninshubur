# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""When an event's site is no longer asked (30 Dec 2026). A byte budget of our own that ran out three times dropped an event
for good while ``health`` said ``ok``: our own refusals never count."""
from __future__ import annotations

import re

import pytest

from ninshubur.adapters.base import FetchPlan, get_adapter
from ninshubur.db import ledger_add, uj
from tests.conftest import NOW, SAMPLE_ROUTES, Env, write_config, write_profiles

LIST = ("raw.githubusercontent.com", "/tech-conferences/conference-data/main/conferences/2026/general.json")
WEEK = 8 * 86400
HOSTS = {"pycon.pt", "www.saastock.com", "growthsummit.example"}


def start(home, routes: dict) -> Env:
    """The sample events, held in summer 2027 so that they are still to come after some months of runs."""
    write_config(home)
    write_profiles(home)
    page = routes[LIST]
    routes = routes | {LIST: page | {"body": re.sub(rb"2026-1[12]", b"2027-06", page["body"])}}
    return Env(home, routes)


def week(env: Env, host: str = "pycon.pt") -> list[str]:
    """One run a week later: the paths asked of ``host``."""
    env.clock.t += WEEK
    env.seen.calls.clear()
    env.run_once()
    return [p for h, p, *_ in env.seen.calls if h == host and p != "/robots.txt"]


def state(env: Env) -> dict:
    return uj(env.source("event-sites")["state"])


def fails(env: Env) -> list[int]:
    return [st["fails"] for st in state(env)["per_event"].values()]


def test_a_spent_byte_budget_counts_against_no_event(home):
    env = start(home, dict(SAMPLE_ROUTES))
    env.run_once()
    before = fails(env)
    env.fetcher.daily_bytes = 1
    for _ in range(4):
        env.clock.t += WEEK
        ledger_add(env.conn, "bytes", 5, "confs", env.clock.now())
        env.seen.calls.clear()
        [report] = [r for r in env.run_once() if r.source == "event-sites"]
        assert env.seen.calls == [] and report.refused > 0
    assert fails(env) == before == [0, 0, 0]
    env.fetcher.daily_bytes = 200_000_000
    env.conn.execute("UPDATE sources SET next_due_at=0 WHERE name='event-sites'")  # the refused runs made its interval longer
    week(env)
    assert HOSTS <= env.seen.hosts()


@pytest.mark.parametrize("code", ["byte_budget", "no_turn", "circuit_open", "retry_after", "waits_unreadable", "source_health", "review_overdue",
                                  "host_denied"])
def test_our_own_refusals_are_no_failure_of_an_event(code):
    a, st = get_adapter("event_sites"), {}
    for key in ("event_sites:ev0:home", "event_sites:ev0:1"):
        a.update_state(st, FetchPlan(url="https://ev0.example/", key=key), ok=False, codes=(f"refused:{code}",), now=NOW)
    assert st.get("per_event", {}) == {}


def test_an_event_dropped_by_the_old_counting_is_asked_again():
    """What an older version stored: three failures of our own budget."""
    a, src = get_adapter("event_sites"), type("S", (), {"params": {}})()
    evs = [{"uid": u, "url": f"https://{u}.example/", "title": u, "start": NOW + 90 * 86400} for u in ("a", "c")]
    old = {"a": {"fails": 3, "failed_at": NOW - WEEK, "code": "refused:byte_budget"},
           "c": {"fails": 3, "last": NOW - 9 * WEEK, "failed_at": NOW - WEEK, "code": "http_404", "pages": 1}}
    assert sorted(p.url for p in a.plan(src, {"events": evs, "per_event": old}, NOW)) == ["https://a.example/"]
    failed_again = {"per_event": {"a": dict(old["a"])}}
    a.update_state(failed_again, FetchPlan(url="https://a.example/", key="event_sites:a:home"), ok=False, codes=("http_404",), now=NOW)
    assert failed_again["per_event"]["a"]["fails"] == 1
