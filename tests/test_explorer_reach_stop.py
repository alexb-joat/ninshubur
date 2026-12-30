# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""``explore reach`` asks nothing while either STOP file exists: the one of all fetching, or the explorer's own. It read only
the first, so ``ninshubur explore stop`` did not halt it (30 Dec 2026)."""
from __future__ import annotations

import httpx
import pytest

from ninshubur import control
from ninshubur.explorer import killswitch, store
from ninshubur.explorer.reach.net import explorer_fetcher, reach_source
from ninshubur.explorer.reach.run import reach
from ninshubur.explorer.reach.search import SPECS, plan_for
from tests.conftest import Seen, make_transport
from tests.test_explorer_reach import ctx
from tests.test_explorer_reach_search import PROFILES, routes
from tests.test_fetch import run

STOPS = {"all": (lambda home: control.stop(home, "test"), "`ninshubur resume`"),
         "explorer": (lambda home: killswitch.stop(home, "test"), "`ninshubur explore resume`")}


@pytest.mark.parametrize("which", STOPS)
def test_reach_asks_nothing_while_either_file_exists(home, which):
    stop, fix = STOPS[which]
    stop(home)
    seen = Seen()
    rep = reach(ctx(home, routes=routes(), profiles=PROFILES, seen=seen), only="hn")
    assert seen.calls == [] and rep.requests == 0
    [note] = rep.notes
    assert fix in note and "nothing more was asked" in note
    conn = store.connect(home)
    assert conn.execute("SELECT COUNT(*) FROM robots").fetchone()[0] == 0  # not kept as a site that could not be read


def test_reach_asks_while_neither_file_exists(home):
    seen = Seen()
    rep = reach(ctx(home, routes=routes(), profiles=PROFILES, seen=seen), only="hn")
    assert {c[0] for c in seen.calls} == {"hn.algolia.com"} and rep.requests == 3


@pytest.mark.parametrize("which", STOPS)
def test_a_file_written_during_the_run_stops_the_next_request(home, which):
    seen, table = Seen(), routes()
    page = table[("hn.algolia.com", "/api/v1/search")]

    def answer(request):
        STOPS[which][0](home)
        return httpx.Response(200, json=page["body"])
    table[("hn.algolia.com", "/api/v1/search")] = answer
    rep = reach(ctx(home, routes=table, profiles=PROFILES, seen=seen), only="hn")
    assert [c[1] for c in seen.calls] == ["/robots.txt", "/api/v1/search"] and rep.requests == 1


@pytest.mark.parametrize("which", STOPS)
def test_a_file_written_while_the_request_waits_its_turn_stops_it(home, which):
    """Right before each connection the transport looks once more."""
    c, seen = ctx(home, routes=routes(), profiles=PROFILES, seen=Seen()), Seen()
    conn = store.connect(home)
    f = explorer_fetcher(conn, c.policy, c.cfg, home, transport=make_transport(routes(), seen), resolve=c.resolve, now=c.now, sleep=c.sleep)
    robots = f._read_robots

    async def slow(*a):
        out = await robots(*a)
        STOPS[which][0](home)
        return out
    f._read_robots = slow
    r = run(f.fetch(plan_for("hn", "ai"), reach_source(SPECS["hn"]), SPECS["hn"]))
    assert r.error == "stopped" and [x[1] for x in seen.calls] == ["/robots.txt"]
