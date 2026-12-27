# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""One page that always answers "too busy" (429 or 503) costs the explorer that page, not the rest of its site: it goes behind the
site's other links, is asked three times at most, a day apart, and is then dropped."""
from __future__ import annotations

import httpx
import pytest

from ninshubur import health
from ninshubur.explorer.frontier import Frontier
from tests import test_explorer_ladder as ladder
from tests.conftest import NOW

HOUR, DAY = 3600.0, 86400.0
SITE = "one.example"


def explorer(home, policy, busy=("/a",), *, paths=("/b", "/a", "/c", "/d"), retry_after=None, times=None, fine_after=99):
    """A site whose ``busy`` pages answer 429, each until it was asked ``fine_after`` times. ``times`` gets (hours since the start, path)."""
    asked = {}

    def reply(req):
        path = req.url.path
        if times is not None:
            times.append((round((e.clock.t - t0) / HOUR, 1), path))
        asked[path] = asked.get(path, 0) + 1
        if path in busy and asked[path] <= fine_after:
            return httpx.Response(429, headers={"Retry-After": retry_after} if retry_after else {}, text="slow down")
        if path in paths:
            return httpx.Response(200, headers={"Content-Type": "text/html"}, text=ladder.html(f"Page {path} " + path[1:] * 40)["body"])
        return httpx.Response(404)
    e = ladder.Env(home, policy, {(SITE, "*"): reply})
    t0 = e.clock.t
    for p in paths:
        e.fr.offer(f"https://{SITE}{p}")
        e.clock.t += 1
    return e


def days(e, n, every=HOUR):
    lines, end = [], e.clock.t + n * DAY
    while e.clock.t < end:
        lines += e.cycle().lines
        e.clock.t += every
    return lines


def status(e, path):
    return e.fr.conn.execute("SELECT status FROM explorer_frontier WHERE url=?", (f"https://{SITE}{path}",)).fetchone()[0]


@pytest.mark.parametrize("retry_after,every", [(None, HOUR), ("600", 6 * HOUR), (str(int(2 * DAY)), HOUR)])
def test_a_page_that_is_always_busy_is_asked_three_times_and_the_site_stays(home, policy, retry_after, every):
    times = []
    e = explorer(home, policy, retry_after=retry_after, times=times)
    days(e, 10, every)
    tries = [t for t, p in times if p == "/a"]
    assert len(tries) == 3 and len({int((NOW + h * HOUR) // DAY) for h in tries}) == 3  # each on a later day (UTC)
    assert [status(e, p) for p in ("/b", "/c", "/d", "/a")] == ["fetched"] * 3 + ["failed"]
    assert e.stage(SITE) in ("trial", "admitted")


def test_a_busy_page_goes_behind_the_sites_other_links(home, policy):
    times = []
    e = explorer(home, policy, times=times)
    days(e, 0.5)
    assert [p for _, p in times if p in ("/a", "/b", "/c", "/d")] == ["/b", "/a", "/c", "/d"]


def test_a_page_that_was_busy_twice_is_read_when_it_answers(home, policy):
    e = explorer(home, policy, fine_after=2)
    days(e, 4)
    assert status(e, "/a") == "fetched"


def test_a_reopened_site_does_not_ask_its_busy_page_again_the_same_day(home, policy):
    times = []
    e = explorer(home, policy, times=times)
    days(e, 0.1)
    from ninshubur import stopcodes
    e.fr.stop_site(SITE, "probe_no_answer: 3 probes without an answer (last: http_429)")
    stopcodes.requeue_site(e.fr, SITE, "probe_no_answer", 1, e.clock.t)
    days(e, 0.5)
    on = [int((NOW + h * HOUR) // DAY) for h, p in times if p == "/a"]
    assert len(on) == len(set(on)) and e.stage(SITE) == "trial"  # never twice on one day


def test_the_gates_own_step_keeps_to_the_same_rule(home, policy):
    import asyncio
    times = []
    e = explorer(home, policy, paths=("/a",), times=times)
    for _ in range(10 * 4):
        asyncio.run(e.gate.step(5))
        e.clock.t += 6 * HOUR
    assert [p for _, p in times].count("/a") == 3 and status(e, "/a") == "failed"


def test_a_queue_of_busy_pages_only_is_no_idle_explorer(home, policy):
    e = explorer(home, policy, paths=("/a",))
    days(e, 0.1)
    asked = e.clock.t
    again = (asked // DAY + 1) * DAY  # the next day (UTC), when the page may be asked again
    assert e.fr.next_batch(5) == [] and health._explorer_idle(home, again + 2 * HOUR, []) is None  # three hours count from there
    assert health._explorer_idle(home, again + 4 * HOUR, []).code == "explorer_idle"  # nobody came back for it




def test_a_busy_or_unanswered_second_read_keeps_the_count_of_lost_entries(home, policy):
    from ninshubur.db import connect, rows

    fr = Frontier(connect(home), policy, home, now=lambda: NOW)
    url = "https://a.example/p"
    fr.conn.execute("INSERT INTO explorer_sites(site, first_seen) VALUES ('a.example', ?)", (NOW,))
    fr.conn.execute("INSERT INTO explorer_frontier(url, site, host, shape, depth, added_at, status, outcome, gave_at, fetched_at) VALUES "
                    "(?,'a.example','a.example','/p',0,?,'fetched','taint_high lost=3 codes=x',?,?)", (url, NOW, NOW, NOW))
    said = lambda: rows(fr.conn, "SELECT outcome FROM explorer_frontier")[0]["outcome"]  # noqa: E731
    fr.record(url, status=503, outcome="http_503", again=True)
    assert said().startswith("busy http_503 try 1 after ") and said().endswith(" | taint_high lost=3 codes=x")
    fr.unanswered(url, "no_answer")
    assert said().startswith("busy no_answer try 2 after ") and said().count("taint_high lost=3 codes=x") == 1
    fr.missed(url, "parse_error")
    assert said() == "parse_error | taint_high lost=3 codes=x"


def test_health_reads_a_waiting_page_that_also_carries_a_lost_count(home, policy):
    from ninshubur.db import connect

    fr = Frontier(connect(home), policy, home, now=lambda: NOW)
    fr.conn.execute("INSERT INTO explorer_sites(site, first_seen) VALUES ('a.example', ?)", (NOW,))
    fr.conn.execute("INSERT INTO explorer_frontier(url, site, host, shape, depth, added_at, status, outcome) VALUES "
                    "('https://a.example/p','a.example','a.example','/p',0,?,'queued',"
                    "'busy http_503 try 1 after 1 | taint_high lost=3 codes=x')", (NOW,))
    assert health._readable_now(home, fr.conn, NOW)[0] >= 0
