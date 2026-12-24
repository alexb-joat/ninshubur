# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""The uptime figure is true in both directions: an explorer that may read nothing now is not broken, and a daemon that is
dead is never excused. Invented sites and orders, fake clocks, no network."""
from __future__ import annotations

import pytest

from ninshubur import health, heartbeat, uptime
from ninshubur.__main__ import main
from ninshubur.explorer import cycle, store
from ninshubur.explorer.frontier import Frontier
from ninshubur.policy import Policy
from tests.conftest import NOW, write_config, write_profiles

H, D = 3600.0, 86400.0
MID = NOW - NOW % D  # 00:00 UTC


@pytest.fixture
def clock(home, monkeypatch):
    """A data folder with a config, the command line's clock in ``clock[0]``, and a cycle that would find nothing to read."""
    now = [MID + 60]
    monkeypatch.setattr("ninshubur.__main__.time.time", lambda: now[0])
    monkeypatch.setattr("ninshubur.explorer.sandbox.Sandbox.unavailable", lambda self: None)
    monkeypatch.setattr("ninshubur.explorer.cli._online", lambda app: None)
    write_config(home, admit=False)
    write_profiles(home)
    return now


def offer(home, at, *urls, order_id=None):
    conn = store.connect(home)
    fr = Frontier(conn, Policy.load(home), home, now=lambda: at)
    for u in urls:
        assert fr.offer(u, order_id=order_id).queued
    conn.commit()
    conn.close()


def read_page(home, at, url):
    conn = store.connect(home)
    Frontier(conn, Policy.load(home), home, now=lambda: at).record(url, status=200, body=b"<html>a plain page</html>",
                                                                   outcome="ok", useful=False)
    conn.commit()
    conn.close()


def runs(clock, hours):
    for h in hours:
        clock[0] = MID + 60 + h * H
        assert main(["explore", "run"]) == 0


def explorer_beats(home):
    return [b for b in heartbeat.read(home, 0, 4e9) if b["who"] == "explorer"]


# -- finding 1: nothing it may read is not a fault -------------------------------------------------------------------------------
def test_an_explorer_that_read_its_sites_page_for_the_day_lost_nothing_and_is_ok(home, clock):
    offer(home, clock[0], *(f"https://alder.example/{p}" for p in "abc"))
    read_page(home, clock[0], "https://alder.example/a")   # a new site: one page a day
    heartbeat.explorer_beat(home, now=clock[0], due=True, worked=True)
    runs(clock, range(1, 13))
    st = uptime.read(home, clock[0], 1).streams["explorer"]
    assert (st.worked, st.lost, st.n, st.idle) == (1, 0, 1, 12)
    assert health.check(home, clock[0]).state == "ok"


def test_an_explorer_whose_only_order_is_paused_is_ok(home, clock):
    offer(home, clock[0], "https://birch.example/a", order_id="paused-one")   # no running order has this id
    runs(clock, range(1, 13))
    st = uptime.read(home, clock[0], 1).streams["explorer"]
    assert (st.lost, st.idle) == (0, 12)
    assert health.check(home, clock[0]).state == "ok"


def test_an_explorer_that_may_read_and_does_not_is_lost_and_degraded(home, clock, monkeypatch):
    offer(home, clock[0], "https://alder.example/a")

    async def nothing(gate, sandbox, limit, **kw):
        return cycle.CycleReport()
    monkeypatch.setattr("ninshubur.explorer.cycle.run_cycle", nothing)
    runs(clock, range(1, 6))
    assert uptime.read(home, clock[0], 1).streams["explorer"].lost == 5
    assert [r.code for r in health.check(home, clock[0]).why] == ["explorer_idle"]


def test_a_url_offered_a_minute_ago_has_not_waited_for_days(home, clock):
    offer(home, MID - 6 * D, "https://alder.example/a")
    read_page(home, MID - 5 * D, "https://alder.example/a")
    offer(home, clock[0], "https://alder.example/b")
    assert health.check(home, clock[0] + 60).state == "ok"
    (why,) = health.check(home, clock[0] + 4 * H).why      # nobody came for it in four hours
    assert why.code == "explorer_idle" and why.since == clock[0] and "4 awake hours while 1 URL waits" in why.text


def test_a_new_day_opens_the_sites_again_and_the_wait_counts_from_the_last_run_that_had_nothing(home, clock):
    offer(home, clock[0], "https://alder.example/a", "https://alder.example/b")
    read_page(home, clock[0], "https://alder.example/a")
    runs(clock, range(1, 24))
    assert health.check(home, MID + D + 120).state == "ok"               # the first run of the new day is not due yet
    (why,) = health.check(home, MID + D + 4 * H).why                     # and now the explorer is gone
    assert why.code == "explorer_idle" and why.since == MID + 60 + 23 * H


def test_old_beats_that_cannot_say_whether_a_page_was_allowed_are_named(home):
    for h in range(4):   # as written before: due whenever a URL was queued, no reason, no start of the run
        heartbeat.beat(home, "explorer", now=MID + h * H, due=True, worked=h == 0, period_s=H)
    rep = uptime.read(home, MID + 3.2 * H, 1)
    assert rep.streams["explorer"].lost == 3                             # not picked as the kind reading
    assert "3 of the explorer's lost runs were written by an older version" in "\n".join(uptime.lines(rep))
    assert rep.as_json()["unsure_runs"] == 3
