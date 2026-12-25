# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""A page answered by a busy server (429, 503, any 5xx) is asked again on a later day, and a page reached by a redirect
is read for the order of the page that redirected."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from ninshubur.explorer.reach.orders import pages_left
from ninshubur.health import _readable_now
from tests.conftest import NOW
from tests.test_explorer_ladder import HTML, Env, html, site

DAY = 86400.0
URL = "https://busy.example/"


def busy_env(home, policy, status=429, headers=None, **limits):
    page = {"/": {"body": "busy", "status": status, "headers": {**HTML, **(headers or {})}}}
    e = Env(home, policy, {("busy.example", "*"): site(page)}, **limits)
    e.pages = page
    e.fr.offer(URL, order_id="tides")
    return e


def asked(e) -> int:
    return sum(1 for h, p, *_ in e.seen.calls if (h, p) == ("busy.example", "/"))


def row(e, url=URL):
    return dict(e.fr.conn.execute("SELECT * FROM explorer_frontier WHERE url=?", (url,)).fetchone())


@pytest.mark.parametrize("status", [429, 500, 503])
def test_a_busy_page_stays_queued_and_is_read_on_a_later_day(home, policy, status):
    e = busy_env(home, policy, status, {"Retry-After": "30"}, pages_per_site_day=20)
    e.ladder.probed("busy.example")
    e.fr.conn.execute("UPDATE explorer_sites SET stage='admitted'")  # a day's cap of 20, so only the row itself holds it back
    e.fr.conn.commit()
    [line] = e.cycle().lines
    assert line.code == f"http_{status}" and row(e)["status"] == "queued"
    assert pages_left(e.fr.conn, SimpleNamespace(id="tides", much={"pages_per_day": 5}), e.clock.t) == 4
    assert _readable_now(home, e.fr.conn, e.clock.t)[0] == 0
    e.clock.t += 3600
    assert e.cycle().lines == [] and asked(e) == 1
    e.pages["/"] = html("Back")
    e.clock.t += DAY
    assert [x.code for x in e.cycle().lines] == ["ok"] and row(e)["status"] == "fetched" and asked(e) == 2


def test_three_busy_days_end_as_failed_with_the_cause(home, policy):
    e = busy_env(home, policy, 503)
    for _ in range(5):
        e.cycle()
        e.clock.t += DAY
    assert asked(e) == 3 and (row(e)["status"], row(e)["outcome"]) == ("failed", "http_503")


def test_a_longer_retry_after_is_waited_out(home, policy):
    e = busy_env(home, policy, 429, {"Retry-After": str(int(3 * DAY))})
    e.cycle()
    e.clock.t += 2 * DAY
    assert e.cycle().lines == [] and asked(e) == 1
    e.clock.t += 2 * DAY
    e.cycle()
    assert asked(e) == 2


def test_a_stopped_and_reopened_site_keeps_the_count(home, policy):
    from ninshubur import stopcodes
    e = busy_env(home, policy, 429)
    e.cycle()
    e.fr.stop_site("busy.example", "probe_no_answer: 3 probes without an answer (last: ConnectTimeout)")
    assert row(e)["status"] == "dropped"
    stopcodes.requeue_site(e.fr, "busy.example", "probe_no_answer", 1, e.clock.t)
    for _ in range(4):
        e.clock.t += DAY
        e.cycle()
    assert asked(e) == 3 and row(e)["status"] == "failed"


def test_a_row_an_older_version_failed_stays_failed(home, policy):
    e = busy_env(home, policy)
    e.fr.conn.execute("UPDATE explorer_frontier SET status='failed', outcome='http_429', fetched_at=?", (NOW - 9 * DAY,))
    e.fr.conn.commit()
    assert e.cycle().lines == [] and asked(e) == 0


@pytest.mark.parametrize("host", ["jobs.busy.example", "other.example"])
def test_a_redirect_target_keeps_the_order_and_the_candidate(home, policy, host):
    target = f"https://{host}/list"
    pages = {"/": {"body": "", "status": 302, "headers": {"Location": target}}}
    e = Env(home, policy, {("busy.example", "*"): site(pages), (host, "*"): site({"/list": html("List")})})
    e.fr.offer(URL, order_id="tides", candidate_id=7)
    assert [x.code for x in e.cycle().lines] == ["redirect_offered"]
    got = row(e, target)
    assert (got["order_id"], got["candidate_id"], got["depth"]) == ("tides", 7, 1)
    assert [h for h, p, *_ in e.seen.calls if p == "/list"] == []


def test_a_redirect_to_a_denied_host_queues_nothing_for_the_order(home, policy):
    pages = {"/": {"body": "", "status": 302, "headers": {"Location": "https://www.linkedin.com/x"}}}
    e = Env(home, policy, {("busy.example", "*"): site(pages)})
    e.fr.offer(URL, order_id="tides")
    assert e.cycle().lines[0].code == "redirect_refused:host_denied"
    assert e.fr.conn.execute("SELECT COUNT(*) FROM explorer_frontier").fetchone()[0] == 1
