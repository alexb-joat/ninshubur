# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""Too many redirects on the source's own site is a request that failed, not a source that sent us elsewhere. Leaving the
site, or going to http, is still an integrity finding that stops the source."""
from __future__ import annotations

import httpx
import pytest

from ninshubur import health
from ninshubur.db import one
from tests.conftest import Env, write_config

HOST = "blog.example.com"
FEED = (b"<?xml version='1.0'?><rss version='2.0'><channel><title>t</title><item><title>Python data role</title>"
        b"<link>https://blog.example.com/p/1</link><guid>g1</guid><pubDate>Mon, 21 Dec 2026 10:00:00 GMT</pubDate>"
        b"<description>A role for a data person.</description></item></channel></rss>")


class Site:
    def __init__(self) -> None:
        self.hops = 0
        self.to: str | None = None  # where the last hop points, when it leaves the path chain
        self.requests: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /\n")
        self.requests.append(str(request.url.path) + "?" + request.url.query.decode())
        n = int(request.url.params.get("n", 0))
        if n < self.hops:
            last = self.to if self.to and n + 1 == self.hops else f"/feed.xml?n={n + 1}"
            return httpx.Response(301, headers={"Location": last})
        return httpx.Response(200, content=FEED, headers={"Content-Type": "application/rss+xml"})


@pytest.fixture
def env(home):
    write_config(home, {"blog": {"adapter": "feed", "params": {"feeds": [f"https://{HOST}/feed.xml"]},
                                 "trust": {"tier": 2, "owner": "Lab", "owner_url": f"https://{HOST}/about",
                                           "terms_url": f"https://{HOST}/terms", "licence": "invented",
                                           "legal_basis": "public_business_info", "rate_limit": "one per 3 h",
                                           "expected_content_type": "application/rss+xml", "schema": "feed_entry.v1",
                                           "reviewed_by": "lab", "reviewed_at": "2026-11-01", "review_every_days": 90}}})
    site = Site()
    e = Env(home, {(HOST, "*"): site})
    e.site = site
    return e


def visit(env):
    env.clock.advance(86400)
    return env.run_once(force=True)[0]


def items(env) -> int:
    return one(env.conn, "SELECT COUNT(*) AS n FROM items")["n"]


@pytest.mark.parametrize("hops", [3, 99])
def test_a_long_chain_on_the_same_site_is_a_failed_request_and_heals_by_itself(env, hops):
    env.site.hops = hops
    visit(env)
    row = env.source("blog")
    assert (row["health"], items(env)) == ("ok", 0)
    assert len(env.site.requests) == 3  # the request and two hops, as before: the third is not asked for
    env.site.hops = 1
    visit(env)
    assert env.source("blog")["health"] == "ok" and items(env) == 1


def test_a_chain_that_stays_too_long_is_said_by_health_after_some_days(env):
    env.site.hops = 3
    for _ in range(4):
        visit(env)
    said = {r.code: r.text for r in health.check(env.home, env.clock.now()).why}
    assert "redirect_limit" in said["source_failing"]


@pytest.mark.parametrize("to", ["https://elsewhere.example.net/feed.xml", f"http://{HOST}/feed.xml",
                                f"https://user@{HOST}/feed.xml"])
@pytest.mark.parametrize("hops", [1, 3])
def test_leaving_the_site_still_stops_the_source_at_any_depth(env, to, hops):
    env.site.hops, env.site.to = hops, to
    visit(env)
    assert env.source("blog")["health"] == "quarantined"
